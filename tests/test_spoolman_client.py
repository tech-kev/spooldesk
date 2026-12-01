import json

import pytest

from app import logic
from app.spoolman import SpoolmanClient, SpoolmanError
from tests.fakes import FakeSpoolman


def client_for(fake):
    return SpoolmanClient(lambda: "http://spoolman.test", logic.SourceTracker(), transport=fake.transport())


@pytest.mark.parametrize("mode", ["merge", "replace"])
async def test_update_spool_merges_extra_in_both_modes(mode):
    fake = FakeSpoolman(extra_mode=mode)
    fake.fields.append({"key": "refill", "field_type": "boolean"})
    s = fake.add_spool(location="3", extra={"nfc_id": '"4:a1"', "refill": "true"})
    client = client_for(fake)
    await client.ensure_verpackt_field()
    await client.update_spool(s["id"], extra={"verpackt": True})
    assert fake.spools[s["id"]]["extra"] == {"nfc_id": '"4:a1"', "refill": "true", "verpackt": "true"}
    # Es wurde immer das komplette Dict geschrieben
    patch = [b for m, p, b in fake.requests if m == "PATCH"][-1]
    assert patch["extra"] == {"nfc_id": '"4:a1"', "refill": "true", "verpackt": "true"}


async def test_update_spool_reads_before_write():
    fake = FakeSpoolman()
    s = fake.add_spool(extra={"nfc_id": '"x"'})
    client = client_for(fake)
    await client.ensure_verpackt_field()
    fake.requests.clear()
    await client.update_spool(s["id"], extra={"verpackt": False})
    methods = [(m, p) for m, p, _ in fake.requests]
    assert methods.index(("GET", f"/spool/{s['id']}")) < methods.index(("PATCH", f"/spool/{s['id']}"))


async def test_unknown_extra_keys_are_not_written():
    fake = FakeSpoolman()
    s = fake.add_spool(extra={"nfc_id": '"x"', "legacy": '"y"'})
    client = client_for(fake)
    await client.ensure_verpackt_field()
    await client.update_spool(s["id"], extra={"verpackt": True})
    patch = [b for m, p, b in fake.requests if m == "PATCH"][-1]
    assert "legacy" not in patch["extra"]
    assert fake.spools[s["id"]]["extra"]["legacy"] == '"y"'  # Merge-Modus lässt es stehen


async def test_ensure_verpackt_field_creates_once():
    fake = FakeSpoolman()
    client = client_for(fake)
    assert await client.ensure_verpackt_field() is True
    assert await client.ensure_verpackt_field() is False
    field = next(f for f in fake.fields if f["key"] == "verpackt")
    assert field["field_type"] == "boolean"
    posts = [p for m, p, _ in fake.requests if m == "POST"]
    assert posts == ["/field/spool/verpackt"]


@pytest.mark.parametrize("mode", ["merge", "replace"])
async def test_archive_clears_nfc_id_and_keeps_other_extras(mode):
    fake = FakeSpoolman(extra_mode=mode)
    s = fake.add_spool(location="7", extra={"nfc_id": json.dumps("4:a1"), "verpackt": "false"})
    fake.fields.append({"key": "verpackt", "field_type": "boolean"})
    client = client_for(fake)
    await client.archive_spool(s["id"])
    stored = fake.spools[s["id"]]
    assert stored["archived"] is True
    assert stored["extra"] == {"nfc_id": '""', "verpackt": "false"}
    assert logic.nfc_id(stored) == ""


async def test_errors_are_wrapped():
    fake = FakeSpoolman()
    client = client_for(fake)
    with pytest.raises(SpoolmanError) as exc:
        await client.get_spool(999)
    assert exc.value.status == 404
    empty = SpoolmanClient(lambda: "", transport=fake.transport())
    with pytest.raises(SpoolmanError):
        await empty.info()
