"""CGL-151: what a person searches for stays out of the server's access log. Uvicorn logs each
request line with its query string; a search (`q=`) can quote the documents being translated,
so its value is replaced before the line is written."""

import logging
import re

ACCESS_LOGGER = "uvicorn.access"
# `q`, or `q` percent-encoded (%71), which the server reads as `q` too
_SEARCH = re.compile(r"(?<=[?&])(?:q|%71)=[^&#\s]*", re.IGNORECASE)
HIDDEN = "q=[hidden]"


def hide_search(target: str) -> str:
    return _SEARCH.sub(HIDDEN, target)


class HideSearch(logging.Filter):
    """Uvicorn's access record: args = (client, method, path with query, http version, status)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(hide_search(a) if isinstance(a, str) else a for a in record.args)
        if isinstance(record.msg, str):
            record.msg = hide_search(record.msg)
        return True


def install() -> None:
    """Idempotent: one filter on the access logger, whatever configured it before."""
    logger = logging.getLogger(ACCESS_LOGGER)
    if not any(isinstance(f, HideSearch) for f in logger.filters):
        logger.addFilter(HideSearch())
