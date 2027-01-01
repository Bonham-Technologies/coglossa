"""Projects, their documents, uploads that start a run (spec §8.1, §8.2) and checks of a
translation made elsewhere (CGL-145)."""

import uuid
from typing import Annotated

from coglossa import catalog, service
from coglossa.config import AuthConfig
from coglossa.people import team_key
from coglossa.schema import PipelineProfile
from coglossa.schema.views import LANGUAGE_CODE_PATTERN, DocumentSummary, ProjectInfo, RunSummary
from coglossa.storage import display_name
from fastapi import APIRouter, Form, HTTPException, Query, Response, UploadFile

from coglossa_api.auth import ViewerDep
from coglossa_api.context import Ctx
from coglossa_api.errors import UploadTooLargeError
from coglossa_api.models import AddLanguage, CreateProject, ErrorBody, UpdateProject
from coglossa_api.routes._common import run_options

router = APIRouter(tags=["projects"])
_PIECE = 1024 * 1024
LanguageField = Annotated[str | None, Form(pattern=LANGUAGE_CODE_PATTERN, max_length=35)]


def _check_team(auth: AuthConfig, team: str | None) -> None:
    """CGL-74: a set goes only to a team the configured filter allows (admins included), so no
    set lands in a group that is never a team and later shows to everyone in it."""
    if team is not None and not auth.team_filter().allows(team):
        if team_key(team) == team_key(auth.admin_group):
            raise service.InvalidRequestError(
                f"'{team}' is the administrators' group, not a team: choose another team"
            )
        rule = auth.team_rule()
        allowed = f"only groups whose names {rule} are teams" if rule else "there are no teams"
        raise service.InvalidRequestError(f"'{team}' is not a team in Coglossa: {allowed}")


@router.get("/projects")
async def list_projects(ctx: Ctx, viewer: ViewerDep) -> list[ProjectInfo]:
    """The sets the person may see (CGL-26)."""
    return await catalog.list_projects(ctx.db, viewer)


@router.post("/projects", status_code=201)
async def create_project(body: CreateProject, ctx: Ctx, viewer: ViewerDep) -> ProjectInfo:
    """A new set in one of the person's teams (admins: any team), or, without a team, personal
    to the person who makes it (CGL-26)."""
    if body.team is not None and not viewer.admin and team_key(body.team) not in viewer.teams:
        raise service.InvalidRequestError(f"you are not in team '{body.team}'")
    _check_team(ctx.cfg.auth, body.team)
    return await catalog.create_project(
        ctx.db,
        body.name,
        target_lang=body.target_lang,
        source_lang=body.source_lang,
        pipeline_profile=body.pipeline_profile,
        team=body.team,
        created_by=viewer.name,
    )


@router.get("/projects/{project_id}")
async def get_project(project_id: uuid.UUID, ctx: Ctx) -> ProjectInfo:
    return await catalog.get_project(ctx.db, project_id)


@router.patch(
    "/projects/{project_id}",
    responses={
        403: {"model": ErrorBody, "description": "Only an administrator moves a set."},
        404: {"model": ErrorBody, "description": "No such project."},
        409: {"model": ErrorBody, "description": "Another project already has that name."},
    },
)
async def update_project(
    project_id: uuid.UUID, body: UpdateProject, ctx: Ctx, viewer: ViewerDep
) -> ProjectInfo:
    """Rename a project (names stay unique, 409, and cannot be blank, 422); admins can also
    move it to another team, or with `team: null` make it personal to its creator (CGL-26)."""
    move = "team" in body.model_fields_set
    if move and not viewer.admin:
        raise HTTPException(
            status_code=403, detail="only an administrator can move a set to another team"
        )
    if move:
        _check_team(ctx.cfg.auth, body.team)
    # One transaction (CGL-31): a taken name never leaves the set moved but not renamed.
    return await catalog.update_project(
        ctx.db, project_id, name=body.name, team=body.team, move=move
    )


@router.delete("/projects/{project_id}", status_code=204)
async def delete_project(
    project_id: uuid.UUID, ctx: Ctx, confirm: Annotated[str, Query()] = ""
) -> Response:
    """Deletes every document, run, stored file and model-call payload of the project
    (spec §5). `confirm` must repeat the project's name."""
    project = await catalog.get_project(ctx.db, project_id)
    if confirm != project.name:
        raise service.InvalidRequestError(
            f"to delete project '{project.name}', pass confirm={project.name}"
        )
    await service.delete_project_id(ctx.db, ctx.storage, project_id)
    return Response(status_code=204)


@router.get("/projects/{project_id}/documents")
async def list_documents(project_id: uuid.UUID, ctx: Ctx) -> list[DocumentSummary]:
    return await catalog.list_documents(ctx.db, project_id)


async def read_upload(
    file: UploadFile, max_mb: int, limit_name: str = "api.max_upload_mb"
) -> bytes:
    limit = max_mb * _PIECE
    pieces: list[bytes] = []
    size = 0
    while piece := await file.read(_PIECE):
        size += len(piece)
        if size > limit:
            name = display_name(file.filename or "") or "the upload"
            raise UploadTooLargeError(
                f"{name} is larger than the {max_mb} MB upload limit ({limit_name})"
            )
        pieces.append(piece)
    return b"".join(pieces)


@router.post("/projects/{project_id}/runs", status_code=202)
async def upload(
    project_id: uuid.UUID,
    file: UploadFile,
    ctx: Ctx,
    target_lang: LanguageField = None,
    source_lang: LanguageField = None,
    pipeline_profile: Annotated[PipelineProfile | None, Form()] = None,
    checkpoint: Annotated[bool | None, Form()] = None,
    use_project_guide: Annotated[bool, Form()] = False,
    all_languages: Annotated[bool, Form()] = False,
    instructions: Annotated[str | None, Form()] = None,
) -> RunSummary:
    """Upload a document and queue a run. Form fields left out take the project's defaults.
    `all_languages`: also start the file in every other language of the set (CGL-24); the run
    returned is the one in `target_lang`. `instructions` (CGL-284): the set's instructions for the
    translators from here on, in that language only, at most 2,000 characters; left out or blank,
    the set's stay as they are."""
    project = await catalog.get_project(ctx.db, project_id)
    opts = run_options(
        project,
        target_lang=target_lang,
        source_lang=source_lang,
        pipeline_profile=pipeline_profile,
        checkpoint=checkpoint,
        use_project_guide=use_project_guide,
    )
    data = await read_upload(file, ctx.cfg.api.max_upload_mb)
    run_id = await service.submit_bytes(
        ctx.db,
        ctx.storage,
        ctx.queue,
        ctx.cfg,
        ctx.prompts,
        file.filename or "",
        data,
        opts,
        project=project_id,
        all_languages=all_languages,
        instructions=instructions,
    )
    return (await catalog.run_detail(ctx.db, run_id)).run


@router.post(
    "/projects/{project_id}/checks",
    status_code=202,
    responses={
        404: {"model": ErrorBody, "description": "No such project."},
        413: {
            "model": ErrorBody,
            "description": "The file, or the two files together, are larger than the upload limit.",
        },
        422: {
            "model": ErrorBody,
            "description": "Not a TMX, CSV or Excel file of pairs, no usable pairs, or none in "
            "the two languages. With `translation`: a file that can't be read or compared.",
        },
    },
)
async def check_translation(
    project_id: uuid.UUID,
    file: UploadFile,
    ctx: Ctx,
    target_lang: LanguageField = None,
    source_lang: LanguageField = None,
    translation: UploadFile | None = None,
) -> RunSummary:
    """CGL-145: check a translation made outside Coglossa. The file holds pairs: a TMX
    translation memory, or a CSV or Excel (.xlsx) sheet with the original in the first column
    and its translation in the second (a header row naming the two columns, by word or language,
    picks them, in any order). The run asks no translator or reviewer: each pair gets the judge,
    back-translation, scorer and exact checks a translated passage gets, and the run is marked
    `translated_elsewhere`. Languages left out take the project's defaults; the original's
    language is required.

    With `translation` (CGL-285), `file` is the original alone and `translation` its translation,
    each a file Coglossa reads (not a recording): the run matches their passages by meaning, in
    order, and checks the pairs. `GET /runs/{run_id}/pairing` lists the passages of either file
    with no counterpart. Without a scorer that can compare meanings, only two files with the same
    layout are matched, and any others fail with the reason."""
    project = await catalog.get_project(ctx.db, project_id)
    target = target_lang or project.target_lang
    source = source_lang or project.source_lang
    if target is None:
        raise service.InvalidRequestError("choose the language the file was translated into")
    if source is None:
        raise service.InvalidRequestError("choose the language of the original")
    limit = ctx.cfg.api.max_upload_mb
    data = await read_upload(file, limit)
    if translation is not None:
        translated = await read_upload(translation, limit)
        names = [file.filename or "", translation.filename or ""]
        if len(data) + len(translated) > limit * 1024 * 1024:
            shown = " and ".join(display_name(n) for n in names)
            raise UploadTooLargeError(
                f"{shown} together are larger than the {limit} MB upload limit (api.max_upload_mb)"
            )
        run_id = await service.submit_two_files(
            ctx.db,
            ctx.storage,
            ctx.queue,
            ctx.cfg,
            ctx.prompts,
            (names[0], data),
            (names[1], translated),
            project=project_id,
            source_lang=source,
            target_lang=target,
        )
        return (await catalog.run_detail(ctx.db, run_id)).run
    run_id = await service.submit_pairs(
        ctx.db,
        ctx.storage,
        ctx.queue,
        ctx.cfg,
        ctx.prompts,
        file.filename or "",
        data,
        project=project_id,
        source_lang=source,
        target_lang=target,
    )
    return (await catalog.run_detail(ctx.db, run_id)).run


@router.post(
    "/projects/{project_id}/languages",
    status_code=202,
    responses={
        404: {"model": ErrorBody, "description": "No such project."},
        409: {"model": ErrorBody, "description": "The set is already in that language."},
    },
)
async def add_language(project_id: uuid.UUID, body: AddLanguage, ctx: Ctx) -> list[RunSummary]:
    """Translate every file of the set into another language, with nothing uploaded again
    (CGL-24). Each language has its own translation guide. Refused: a language the set already
    has (409, code `language_exists`), a set with no files (422)."""
    project = await catalog.get_project(ctx.db, project_id)
    opts = run_options(
        project,
        target_lang=body.target_lang,
        source_lang=None,
        pipeline_profile=None,
        checkpoint=False,
        use_project_guide=False,
    )
    run_ids = await service.add_language(ctx.db, ctx.queue, ctx.cfg, ctx.prompts, project_id, opts)
    return await catalog.run_summaries(ctx.db, run_ids)


@router.post(
    "/documents/{document_id}/versions",
    status_code=202,
    responses={
        404: {"model": ErrorBody, "description": "No such document."},
        409: {"model": ErrorBody, "description": "The file already has a newer version."},
        413: {"model": ErrorBody, "description": "The file is larger than the upload limit."},
    },
)
async def add_version(document_id: uuid.UUID, file: UploadFile, ctx: Ctx) -> list[RunSummary]:
    """Upload a new version of a file of the set (CGL-244). It is translated into every language
    the file is in, one run each, with the set's translation guide. A passage whose original is
    unchanged and whose translation a person checked in the earlier version is kept, with its
    scores and without a model call, unless the guide no longer allows it; the rest is
    translated. `RunDetail.versions` counts them and lists what was removed. Refused: a file that
    already has a newer version (409), and one that brings its own translations (422)."""
    await catalog.document_project(ctx.db, document_id)
    data = await read_upload(file, ctx.cfg.api.max_upload_mb)
    run_ids = await service.submit_version(
        ctx.db,
        ctx.storage,
        ctx.queue,
        ctx.cfg,
        ctx.prompts,
        document_id,
        file.filename or "",
        data,
    )
    return await catalog.run_summaries(ctx.db, run_ids)


@router.delete(
    "/documents/{document_id}",
    status_code=204,
    responses={
        404: {"model": ErrorBody, "description": "No such document."},
        409: {
            "model": ErrorBody,
            "description": "The file's first version, a version that has a later one, or one "
            "whose translation was just started (try again).",
        },
    },
)
async def remove_version(
    document_id: uuid.UUID, ctx: Ctx, confirm: Annotated[str, Query()] = ""
) -> Response:
    """Remove the newest version of a file (CGL-293): its stored file, its translation in every
    language and every review decision made in it. The version before it is the newest again, with
    its checked passages, and takes a new version. `confirm` must repeat the file's name. Refused
    (409): the first version of a file, and a version that has a later one."""
    doc = await service.removable_version(ctx.db, document_id)
    if confirm != doc.filename:
        raise service.InvalidRequestError(
            f"to remove version {doc.version} of '{doc.filename}', pass confirm={doc.filename}"
        )
    await service.remove_version(ctx.db, ctx.storage, document_id)
    return Response(status_code=204)
