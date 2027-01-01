import asyncio

from sqlalchemy import text


async def wait_for_a_lock_wait(db):
    """Until a session of this test database is waiting for a lock (deadlines a hung test)."""
    query = text(
        "SELECT count(*) FROM pg_stat_activity"
        " WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    for _ in range(500):
        async with db.session() as s:
            if await s.scalar(query):
                return
        await asyncio.sleep(0.01)
    raise AssertionError("no session waited for a lock")
