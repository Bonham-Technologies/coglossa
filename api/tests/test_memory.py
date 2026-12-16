"""CGL-92: a set's past approved translations, imported from TMX; CGL-208: one pair removed."""

import pytest
from coglossa.store.models import MemoryUnitRow
from coglossa.testing.seed import seed_run
from sqlalchemy import func, select

from tests.test_access import AUTH, _desk_set, as_


@pytest.fixture
def people(tmp_path):
    (tmp_path / "people.yaml").write_text(
        "admins: [root]\nteams:\n  pacific: [tevita]\n", encoding="utf-8"
    )


def _tmx(*units: tuple[str, str], other: bool = False) -> bytes:
    body = "".join(
        f'<tu><tuv xml:lang="fr"><seg>{s}</seg></tuv><tuv xml:lang="en"><seg>{t}</seg></tuv></tu>'
        for s, t in units
    )
    if other:
        body += '<tu><tuv xml:lang="de"><seg>Hund</seg></tuv><tuv xml:lang="es"><seg>perro</seg>'
        body += "</tuv></tu>"
    return f'<tmx version="1.4"><header srclang="fr"/><body>{body}</body></tmx>'.encode()


def _tmx_into(lang: str, source: str, target: str) -> bytes:
    body = f'<tu><tuv xml:lang="fr"><seg>{source}</seg></tuv><tuv xml:lang="{lang}">'
    body += f"<seg>{target}</seg></tuv></tu>"
    return f'<tmx version="1.4"><header srclang="fr"/><body>{body}</body></tmx>'.encode()


def _upload(data: bytes, name: str = "past.tmx") -> dict:
    return {"file": (name, data, "application/xml")}


async def test_import_then_list_the_pairs(api, db):
    seeded = await seed_run(db)
    url = f"/api/projects/{seeded.project_id}/memory"
    assert (await api.client.get(url)).json() == []
    data = _tmx(("Chapitre un", "Chapter One"), ("Fin.", "The End."), other=True)
    first = await api.client.post(url, files=_upload(data), data={"source_lang": "fr"})
    assert first.status_code == 200, first.text
    assert first.json() == {
        "source_lang": "fr",
        "target_lang": "en",
        "added": 2,
        "already_there": 0,
        "other_languages": 1,
        "left_out": 0,
        "units": 2,
    }
    again = await api.client.post(url, files=_upload(data), data={"source_lang": "fr"})
    assert (again.json()["added"], again.json()["already_there"]) == (0, 2)
    assert (await api.client.get(url)).json() == [
        {"source_lang": "fr", "target_lang": "en", "units": 2}
    ]


async def test_an_exact_match_shows_in_the_passage(api, db):
    seeded = await seed_run(db)
    span = f"/api/runs/{seeded.run_id}/spans/{seeded.span_ids[0]}"
    assert (await api.client.get(span)).json()["approved_before"] is None
    url = f"/api/projects/{seeded.project_id}/memory"
    data = _tmx(("Chapitre  un", "Chapter 1"))  # spaces as the import normalises them
    await api.client.post(url, files=_upload(data), data={"source_lang": "fr"})
    assert (await api.client.get(span)).json()["approved_before"] == "Chapter 1"


async def test_bad_files_and_missing_languages_are_refused(api, db):
    seeded = await seed_run(db)
    url = f"/api/projects/{seeded.project_id}/memory"
    not_tmx = await api.client.post(
        url, files=_upload(b"a,b\n", "past.csv"), data={"source_lang": "fr"}
    )
    assert not_tmx.status_code == 422
    assert "past.csv is not a TMX file" in not_tmx.json()["detail"]
    entity = b'<!DOCTYPE tmx [<!ENTITY x "y">]><tmx><body/></tmx>'
    refused = await api.client.post(url, files=_upload(entity), data={"source_lang": "fr"})
    assert refused.status_code == 422
    none = await api.client.post(url, files=_upload(_tmx(other=True)), data={"source_lang": "fr"})
    assert none.status_code == 422
    nameless = await api.client.post(url, files=_upload(_tmx(("a", "b"))))
    assert nameless.status_code == 422
    assert nameless.json()["detail"].startswith("say which language the originals are in")
    bad_lang = await api.client.post(url, files=_upload(_tmx()), data={"source_lang": "french!"})
    assert bad_lang.status_code == 422
    missing = "/api/projects/00000000-0000-0000-0000-000000000000/memory"
    assert (await api.client.get(missing)).status_code == 404
    gone = await api.client.post(missing, files=_upload(_tmx(("a", "b"))), data={})
    assert gone.status_code == 404


async def test_memory_uploads_keep_to_the_upload_limit(make_api, db):
    seeded = await seed_run(db)
    url = f"/api/projects/{seeded.project_id}/memory"
    big = _upload(b"x" * (1024 * 1024 + 1), "big.tmx")
    async with make_api(api={"max_upload_mb": 1}) as api:
        response = await api.client.post(url, files=big, data={"source_lang": "fr"})
    assert response.status_code == 413
    assert response.json()["detail"] == (
        "big.tmx is larger than the 1 MB upload limit (api.max_upload_mb)"
    )


async def test_deleting_the_set_deletes_its_memory(api, db):
    seeded = await seed_run(db, project="demo")
    url = f"/api/projects/{seeded.project_id}/memory"
    await api.client.post(url, files=_upload(_tmx(("a", "b"))), data={"source_lang": "fr"})
    assert (await api.client.get(url)).json()[0]["units"] == 1
    deleted = await api.client.delete(
        f"/api/projects/{seeded.project_id}", params={"confirm": "demo"}
    )
    assert deleted.status_code == 204
    assert (await api.client.get(url)).status_code == 404
    async with db.session() as s:
        assert await s.scalar(select(func.count()).select_from(MemoryUnitRow)) == 0


async def test_only_those_who_see_the_set_import_or_list_its_memory(people, make_api, db):
    seeded = await _desk_set(db)
    url = f"/api/projects/{seeded.project_id}/memory"
    form = {"source_lang": "fr"}
    async with make_api(auth=AUTH) as api:
        outsider = [
            await api.client.get(url, headers=as_("maria", "spanish")),
            await api.client.post(
                url, files=_upload(_tmx(("a", "b"))), data=form, headers=as_("maria", "spanish")
            ),
        ]
        member = await api.client.post(
            url, files=_upload(_tmx(("a", "b"))), data=form, headers=as_("tevita")
        )
        pair = {"source_lang": "fr", "target_lang": "en"}
        outsider.append(await api.client.delete(url, params=pair, headers=as_("maria", "spanish")))
        pairs = await api.client.get(url, headers=as_("tevita"))
        removed = await api.client.delete(url, params=pair, headers=as_("tevita"))
        after = await api.client.get(url, headers=as_("tevita"))
    assert [r.status_code for r in outsider] == [404, 404, 404]
    assert all(r.json()["detail"].startswith("project ") for r in outsider)
    assert member.status_code == 200, member.text
    assert pairs.json() == [{"source_lang": "fr", "target_lang": "en", "units": 1}]
    assert removed.status_code == 200, removed.text
    assert removed.json()["removed"] == 1
    assert after.json() == []


async def test_remove_a_pair_and_say_how_many(api, db):
    seeded = await seed_run(db)
    url = f"/api/projects/{seeded.project_id}/memory"
    data = _tmx(("Chapitre un", "Chapter One"), ("Fin.", "The End."))
    await api.client.post(url, files=_upload(data), data={"source_lang": "fr"})
    for lang in ("de", "en-GB"):
        added = await api.client.post(
            url,
            files=_upload(_tmx_into(lang, "Fin.", "Ende.")),
            data={"source_lang": "fr", "target_lang": lang},
        )
        assert added.status_code == 200, added.text
    removed = await api.client.delete(url, params={"source_lang": "FR", "target_lang": "en"})
    assert removed.status_code == 200, removed.text
    assert removed.json() == {"source_lang": "fr", "target_lang": "en", "removed": 2}
    assert (await api.client.get(url)).json() == [
        {"source_lang": "fr", "target_lang": "de", "units": 1},
        {"source_lang": "fr", "target_lang": "en-gb", "units": 1},
    ]
    again = await api.client.delete(url, params={"source_lang": "fr", "target_lang": "en"})
    assert (again.status_code, again.json()["removed"]) == (200, 0)
    no_target = await api.client.delete(url, params={"source_lang": "fr"})
    assert no_target.status_code == 422
    bad = await api.client.delete(url, params={"source_lang": "no_such!", "target_lang": "en"})
    assert bad.status_code == 422
    missing = "/api/projects/00000000-0000-0000-0000-000000000000/memory"
    gone = await api.client.delete(missing, params={"source_lang": "fr", "target_lang": "en"})
    assert gone.status_code == 404
    assert len((await api.client.get(url)).json()) == 2
