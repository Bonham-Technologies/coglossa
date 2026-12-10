"""A set's past approved translations (CGL-92): import a TMX file for a language pair, and see
what the set holds. Runs of the set give the closest ones to the translators and the reviewer
as examples."""

import uuid
from typing import Any

from coglossa import catalog
from coglossa.schema.views import MemoryImportResult, MemoryPair
from fastapi import APIRouter, UploadFile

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
    Deleting the set deletes them."""
    data = await read_upload(file, ctx.cfg.api.max_upload_mb)
    return await catalog.import_memory(
        ctx.db,
        project_id,
        data,
        file.filename or "",
        source_lang=source_lang,
        target_lang=target_lang,
    )
