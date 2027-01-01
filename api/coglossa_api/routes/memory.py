"""A set's past approved translations (CGL-92): import a TMX file for a language pair, see
what the set holds, and remove a pair (CGL-208). Runs of the set give the closest ones to the
translators and the reviewer as examples. CGL-287: look for a word or a term in them."""

import uuid
from typing import Annotated, Any

from coglossa import catalog
from coglossa.schema.views import (
    LANGUAGE_CODE_PATTERN,
    MemoryFound,
    MemoryImportResult,
    MemoryPair,
    MemoryRemoveResult,
    MemoryTerm,
)
from coglossa.store.search import MAX_SEARCH
from fastapi import APIRouter, Query, UploadFile

from coglossa_api.context import Ctx
from coglossa_api.models import ErrorBody
from coglossa_api.routes.projects import LanguageField, read_upload

router = APIRouter(tags=["memory"])

_IMPORT_ERRORS: dict[int | str, dict[str, Any]] = {
    404: {"model": ErrorBody, "description": "No such set."},
    413: {"model": ErrorBody, "description": "The file is larger than the upload limit."},
    422: {
        "model": ErrorBody,
        "description": "The file is not a TMX file Coglossa can read, has no translations in "
        "the two languages, or would take the set past 50,000 for the pair; or a language is "
        "missing.",
    },
}

_REMOVE_ERRORS: dict[int | str, dict[str, Any]] = {
    404: {"model": ErrorBody, "description": "No such set."},
    422: {"model": ErrorBody, "description": "A language is missing or not a language code."},
}

# a removal names exactly the pair it deletes: both languages are required, with no default
PairLanguage = Annotated[str, Query(pattern=LANGUAGE_CODE_PATTERN, max_length=35)]


_LOOK_ERRORS: dict[int | str, dict[str, Any]] = {
    404: {"model": ErrorBody, "description": "No such set."},
    422: {
        "model": ErrorBody,
        "description": "The words are too long or hold a character no text can, or a language "
        "is missing or not a language code. The answer never repeats the words.",
    },
}

# the limit is checked in the service: FastAPI's own refusal would repeat the words
_MAX: dict[str, Any] = {"maxLength": MAX_SEARCH}

SourceLanguage = Annotated[
    str | None,
    Query(
        pattern=LANGUAGE_CODE_PATTERN,
        max_length=35,
        description="The originals' language; without it, any language the set has past "
        "translations from into `target_lang`.",
    ),
]


@router.get("/projects/{project_id}/memory")
async def memory_pairs(project_id: uuid.UUID, ctx: Ctx) -> list[MemoryPair]:
    """The language pairs of the set's past translations, with how many each holds."""
    return await catalog.memory_pairs(ctx.db, project_id)


@router.post("/projects/{project_id}/memory", responses=_IMPORT_ERRORS)
async def import_memory(
    project_id: uuid.UUID,
    file: UploadFile,
    ctx: Ctx,
    source_lang: LanguageField = None,
    target_lang: LanguageField = None,
) -> MemoryImportResult:
    """Add a TMX file's translations in `source_lang` and `target_lang` (default: the set's
    source language and its first language) to the set's past translations, all or nothing.
    Units in other languages are skipped and counted, as are units missing a side or with a
    side over 2,000 characters; units the set already has are counted, not added again.
    Remove a pair's with DELETE, or all of them by deleting the set."""
    data = await read_upload(file, ctx.cfg.api.max_upload_mb)
    return await catalog.import_memory(
        ctx.db,
        project_id,
        data,
        file.filename or "",
        source_lang=source_lang,
        target_lang=target_lang,
    )


@router.get("/projects/{project_id}/memory/found", responses=_LOOK_ERRORS)
async def found_in_memory(
    project_id: uuid.UUID,
    target_lang: PairLanguage,
    ctx: Ctx,
    source_lang: SourceLanguage = None,
    q: Annotated[
        str | None,
        Query(
            json_schema_extra=_MAX,
            description="Words to look for. Without any, only `units` is counted.",
        ),
    ] = None,
) -> MemoryFound:
    """The set's past translations for the languages that have `q` in their original or their
    translation, ignoring case and accents: how many, and the newest 20. The pair is the one a
    run in these languages takes its examples from, so past translations for `pt` serve `pt-BR`.
    `units` 0: the set has none for these languages."""
    return await catalog.found_in_memory(
        ctx.db, project_id, q, source_lang=source_lang, target_lang=target_lang
    )


@router.get("/projects/{project_id}/memory/term", responses=_LOOK_ERRORS)
async def term_in_memory(
    project_id: uuid.UUID,
    q: Annotated[str, Query(json_schema_extra=_MAX, description="The term, as a guide has it.")],
    target_lang: PairLanguage,
    ctx: Ctx,
    source_lang: SourceLanguage = None,
) -> MemoryTerm:
    """How the set's past translations for the languages translate a term: how many have it in
    their original, as the guide's checks find a term (case ignored, accents kept, nothing that
    only starts inside another word), its most common translation if one stands out, and up to
    five of them: first those whose original is the term alone, then the newest. `at_least`: only
    the newest 10,000 that may have it were looked through. It changes nothing in the guide."""
    return await catalog.term_in_memory(
        ctx.db, project_id, q, source_lang=source_lang, target_lang=target_lang
    )


@router.delete("/projects/{project_id}/memory", responses=_REMOVE_ERRORS)
async def remove_memory(
    project_id: uuid.UUID, source_lang: PairLanguage, target_lang: PairLanguage, ctx: Ctx
) -> MemoryRemoveResult:
    """Remove every past translation the set holds from `source_lang` into `target_lang`
    (exactly that pair, never a related regional one), and say how many. Later runs of the set
    take no examples from them. A pair the set does not hold removes nothing (`removed` 0)."""
    return await catalog.remove_memory(ctx.db, project_id, source_lang, target_lang)
