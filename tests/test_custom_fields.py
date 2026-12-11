from datetime import date

import clients.asana as asana
from services import custom_fields as cf

FIELDS = [
    {"gid": "cf-points", "name": "Story points", "resource_subtype": "number"},
    {"gid": "cf-started", "name": "Started at", "resource_subtype": "date"},
    {"gid": "cf-other", "name": "Estimated time", "resource_subtype": "number"},
]


def _fields(monkeypatch):
    calls = []
    monkeypatch.setattr(asana, "list_custom_fields", lambda: (calls.append(1), list(FIELDS))[1])
    cf.gids(refresh=True)
    return calls


def test_gids_resolve_by_name_and_cache(monkeypatch):
    calls = _fields(monkeypatch)
    assert cf.gids() == {"Story points": "cf-points", "Started at": "cf-started"}
    cf.gids()
    cf.gids()
    assert len(calls) == 1


def test_read_values_from_task(monkeypatch):
    _fields(monkeypatch)
    task = {
        "custom_fields": [
            {"gid": "cf-points", "name": "Story points", "number_value": 3.0},
            {"gid": "cf-started", "name": "Started at", "date_value": {"date": "2026-09-22"}},
        ]
    }
    assert cf.read(task) == (3, date(2026, 9, 22))
    assert cf.read({"custom_fields": []}) == (None, None)
    assert cf.read({}) == (None, None)


def test_setters_send_the_field_map(monkeypatch):
    _fields(monkeypatch)
    sent = []
    monkeypatch.setattr(asana, "update_task", lambda gid, fields: sent.append((gid, fields)))
    cf.set_story_points("t1", 5)
    cf.set_started_at("t1", date(2026, 9, 23))
    cf.set_started_at("t1", None)
    assert sent == [
        ("t1", {"custom_fields": {"cf-points": 5}}),
        ("t1", {"custom_fields": {"cf-started": {"date": "2026-09-23"}}}),
        ("t1", {"custom_fields": {"cf-started": None}}),
    ]


def test_date_value():
    assert cf.date_value(date(2026, 9, 23)) == {"date": "2026-09-23"}
    assert cf.date_value("2026-09-23") == {"date": "2026-09-23"}
    assert cf.date_value(None) is None


def test_ensure_creates_missing_and_attaches(monkeypatch):
    existing = [FIELDS[2]]
    created, attached = [], []
    monkeypatch.setattr(asana, "list_custom_fields", lambda: list(existing))

    def create(name, subtype, *, precision=None):
        f = {"gid": f"cf-{name}", "name": name, "resource_subtype": subtype}
        existing.append(f)
        created.append((name, subtype, precision))
        return f

    monkeypatch.setattr(asana, "create_custom_field", create)
    monkeypatch.setattr(asana, "add_custom_field_to_project", lambda p, f: attached.append((p, f)))
    out = cf.ensure(["p-a", "p-b"])
    names = ["Story points", "Started at", "Target date"]
    assert created == [
        ("Story points", "number", 0),
        ("Started at", "date", None),
        ("Target date", "date", None),
    ]
    assert set(attached) == {(p, f"cf-{n}") for p in ("p-a", "p-b") for n in names}
    assert out == {n: f"cf-{n}" for n in names}


def test_field_gid_refreshes_on_miss_then_raises(monkeypatch):
    import pytest

    calls = _fields(monkeypatch)
    assert cf.field_gid("Story points") == "cf-points"
    assert len(calls) == 1  # cached
    monkeypatch.setattr(asana, "list_custom_fields", lambda: (calls.append(1), [])[1])
    cf.gids(refresh=True)
    with pytest.raises(RuntimeError, match="setup_custom_fields"):
        cf.field_gid("Story points")


def test_target_date_reads_and_writes(monkeypatch):
    monkeypatch.setattr(
        asana,
        "list_custom_fields",
        lambda: [*FIELDS, {"gid": "cf-target", "name": "Target date", "resource_subtype": "date"}],
    )
    cf.gids(refresh=True)
    task = {"custom_fields": [{"name": "Target date", "date_value": {"date": "2026-12-18"}}]}
    assert cf.read_target(task) == date(2026, 12, 18)
    assert cf.read_target({"custom_fields": [{"name": "Target date", "date_value": None}]}) is None
    assert cf.read_target({}) is None
    sent = []
    monkeypatch.setattr(asana, "update_task", lambda gid, fields: sent.append((gid, fields)))
    cf.set_target_date("t1", date(2026, 12, 18))
    cf.set_target_date("t1", None)
    assert sent == [
        ("t1", {"custom_fields": {"cf-target": {"date": "2026-12-18"}}}),
        ("t1", {"custom_fields": {"cf-target": None}}),
    ]
