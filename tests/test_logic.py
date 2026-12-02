import json

from app import logic


def spool(id, location=None, archived=False, extra=None, remaining=800.0):
    s = {"id": id, "archived": archived, "extra": extra or {}, "remaining_weight": remaining,
         "filament": {"id": 1, "name": "Jade White", "material": "PLA", "color_hex": "ffffff",
                      "vendor": {"name": "Bambu Lab"}}}
    if location is not None:
        s["location"] = location
    return s


# --- Extra-Felder ------------------------------------------------------------

def test_merge_extra_keeps_existing_and_encodes_updates():
    current = {"nfc_id": '"4:a1"', "refill": "true"}
    merged = logic.merge_extra(current, {"verpackt": True})
    assert merged == {"nfc_id": '"4:a1"', "refill": "true", "verpackt": "true"}
    assert current == {"nfc_id": '"4:a1"', "refill": "true"}  # unverändert


def test_merge_extra_restores_fallback_but_current_wins():
    before = {"verpackt": "true", "refill": "false", "nfc_id": '"old"'}
    after_filaman = {"nfc_id": '"new"'}  # FilaMan hat alles andere gelöscht
    merged = logic.merge_extra(after_filaman, fallback={k: v for k, v in before.items() if k != "nfc_id"})
    assert merged == {"verpackt": "true", "refill": "false", "nfc_id": '"new"'}


def test_merge_extra_updates_override_everything():
    merged = logic.merge_extra({"verpackt": "true"}, {"verpackt": False, "nfc_id": ""},
                               fallback={"verpackt": "true"})
    assert merged == {"verpackt": "false", "nfc_id": '""'}


def test_extra_values_are_json_strings():
    assert logic.encode_extra("04:A1") == '"04:A1"'
    assert logic.decode_extra('"04:A1"') == "04:A1"
    assert logic.decode_extra("true") is True
    assert logic.decode_extra("kaputt") == "kaputt"
    assert logic.nfc_id(spool(1, extra={"nfc_id": json.dumps("4:a1")})) == "4:a1"


# --- Nummern -------------------------------------------------------------------

def test_next_free_number_fills_gap():
    spools = [spool(1, "1"), spool(2, "2"), spool(3, "4")]
    assert logic.next_free_number(spools) == 3


def test_next_free_number_without_gap_is_max_plus_one():
    assert logic.next_free_number([spool(1, "1"), spool(2, "2"), spool(3, "3")]) == 4


def test_next_free_number_empty_is_one():
    assert logic.next_free_number([]) == 1


def test_packed_counts_as_used_archived_does_not():
    spools = [
        spool(1, "1", extra={"verpackt": "true"}),     # verpackt → belegt
        spool(2, "2", archived=True),                  # archiviert → frei
        spool(3, "3"),
    ]
    assert logic.next_free_number(spools) == 2


def test_non_numeric_and_invalid_locations_are_ignored():
    spools = [spool(1, "Verpackt"), spool(2, " 1 "), spool(3, "0"), spool(4, "-2"), spool(5, "")]
    assert logic.next_free_number(spools) == 2


def test_number_conflict_detection():
    spools = [spool(1, "5"), spool(2, "6", archived=True)]
    assert logic.find_number_conflict(spools, 5)["id"] == 1
    assert logic.find_number_conflict(spools, 5, exclude_id=1) is None
    assert logic.find_number_conflict(spools, 6) is None


# --- Zustand --------------------------------------------------------------------

def test_states():
    tag = {"nfc_id": '"4:a1"'}
    assert logic.spool_state(spool(1, None, extra={"verpackt": "true"})) == logic.STATE_UNLABELED
    assert logic.spool_state(spool(1, "3", extra={"verpackt": "true", **tag})) == logic.STATE_PACKED
    assert logic.spool_state(spool(1, "3", extra={"verpackt": "false", **tag})) == logic.STATE_IN_USE
    assert logic.spool_state(spool(1, "3", extra=tag)) == logic.STATE_IN_USE  # Altbestand ohne Feld
    assert logic.spool_state(spool(1, "3", archived=True)) == logic.STATE_EMPTY
    assert logic.spool_state(spool(1, "Verpackt")) == logic.STATE_UNLABELED


def test_number_without_tag_is_never_in_use():
    for extra in ({"verpackt": "false"}, {"verpackt": "true"}, {}, {"nfc_id": '""'}):
        s = spool(1, "67", extra=extra)
        assert logic.spool_state(s) == logic.STATE_UNLABELED
        assert logic.needs_tag(s)
        summary = logic.summarize(s)
        assert summary["state_label"] == "Tag fehlt" and summary["number"] == 67
    assert not logic.needs_tag(spool(1, None))
    assert not logic.needs_tag(spool(1, "67", archived=True))


def test_filaman_payload_matches_rfid_js():
    s = spool(17)
    s["filament"]["extra"] = {"nozzle_temperature": "[190,230]"}
    assert logic.filaman_payload(s) == {"color_hex": "FFFFFF", "type": "PLA", "min_temp": "190",
                                        "max_temp": "230", "brand": "Bambu Lab", "sm_id": "17"}
    s["filament"]["extra"] = {}
    s["filament"]["settings_extruder_temp"] = 220
    assert logic.filaman_payload(s)["min_temp"] == "210"


# --- Diff ------------------------------------------------------------------------

def test_diff_tracks_relevant_fields():
    before = spool(1, "3", extra={"verpackt": "true"}, remaining=812.04)
    after = spool(1, "3", extra={"verpackt": "false", "nfc_id": '"4:a1"'}, remaining=790.0)
    diff = logic.diff_spools(before, after)
    assert diff["fields"] == {"remaining_weight": [812.0, 790.0], "verpackt": [True, False], "nfc_id": ["", "4:a1"]}
    assert diff["other"] == []


def test_diff_unknown_before_and_empty():
    s = spool(1, "3")
    assert logic.diff_is_empty(logic.diff_spools(s, dict(s)))
    d = logic.diff_spools(None, s)
    assert d["fields"]["location"] == [None, "3"]
    assert logic.diff_spools(s, None)["fields"]["location"] == ["3", None]


def test_diff_other_fields():
    a = spool(1, "3")
    b = dict(a, comment="neu")
    assert logic.diff_spools(a, b)["other"] == ["comment"]


# --- Quellen ------------------------------------------------------------------------

class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_source_scale_within_window():
    clock = Clock()
    tracker = logic.SourceTracker(clock)
    tracker.note_scale_read(5)
    clock.t += 20
    assert tracker.determine(5) == logic.SOURCE_SCALE
    clock.t += 15  # > 30 s
    assert tracker.determine(5) == logic.SOURCE_OTHER


def test_source_tool_mark_is_consumed_once():
    clock = Clock()
    tracker = logic.SourceTracker(clock)
    tracker.mark_tool(5)
    assert tracker.determine(5) == logic.SOURCE_TOOL
    assert tracker.determine(5) == logic.SOURCE_OTHER


def test_source_tool_mark_expires():
    clock = Clock()
    tracker = logic.SourceTracker(clock)
    tracker.mark_tool(5)
    clock.t += logic.TOOL_WINDOW_S + 1
    assert tracker.determine(5) == logic.SOURCE_OTHER


def test_source_tool_beats_scale_window():
    clock = Clock()
    tracker = logic.SourceTracker(clock)
    tracker.note_scale_read(5)
    tracker.mark_tool(5)
    assert tracker.determine(5) == logic.SOURCE_TOOL
    assert tracker.determine(5) == logic.SOURCE_SCALE


def test_source_write_job_nfc_change_is_scale():
    tracker = logic.SourceTracker(Clock())
    tracker.begin_write(5)
    tracker.mark_tool(5)
    assert tracker.determine(5, {"fields": {"nfc_id": ["", "x"]}}) == logic.SOURCE_SCALE
    assert tracker.determine(5, {"fields": {"verpackt": [False, True]}}) == logic.SOURCE_TOOL
    tracker.end_write(5)
    assert tracker.determine(5) == logic.SOURCE_SCALE  # Gewicht nach dem Schreiben


def test_source_added_during_tool_create_is_tool():
    clock = Clock()
    tracker = logic.SourceTracker(clock)
    assert tracker.determine(9, added=True) == logic.SOURCE_OTHER
    tracker.begin_create()
    assert tracker.determine(9, added=True) == logic.SOURCE_TOOL  # Event kommt vor der HTTP-Antwort
    tracker.end_create()
    clock.t += logic.TOOL_WINDOW_S + 1
    assert tracker.determine(10, added=True) == logic.SOURCE_OTHER
