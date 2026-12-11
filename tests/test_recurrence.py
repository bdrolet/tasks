from datetime import date, datetime
from types import SimpleNamespace

import pytest
from dateutil.relativedelta import relativedelta

import clients.asana as asana
from services import recurrence


@pytest.mark.parametrize(
    "tag,expected",
    [
        ("repeat:10d", relativedelta(days=10)),
        ("repeat:1day", relativedelta(days=1)),
        ("repeat:3days", relativedelta(days=3)),
        ("repeat:2w", relativedelta(weeks=2)),
        ("repeat:2weeks", relativedelta(weeks=2)),
        ("repeat:3mo", relativedelta(months=3)),
        ("repeat:3mon", relativedelta(months=3)),
        ("repeat:1month", relativedelta(months=1)),
        ("repeat:6months", relativedelta(months=6)),
        ("repeat:1y", relativedelta(years=1)),
        ("repeat:2yr", relativedelta(years=2)),
        ("repeat:1year", relativedelta(years=1)),
        ("REPEAT:3MO", relativedelta(months=3)),
        ("repeat: 3 mo ", relativedelta(months=3)),
    ],
)
def test_parse_accepts_every_unit_and_alias(tag, expected):
    assert recurrence.parse(tag) == expected


@pytest.mark.parametrize(
    "tag",
    [
        "repeat:3m",  # bare m — ambiguous between minutes and months
        "repeat:0d",
        "repeat:-3mo",
        "repeat:3651d",
        "repeat:mo",
        "repeat:3",
        "repeat:three months",
        "repeat:",
        "repeat:3fortnights",
        "urgent",  # not a repeat tag at all
        "",
    ],
)
def test_parse_rejects_malformed_rules(tag):
    assert recurrence.parse(tag) is None


def test_find_rule_returns_gid_and_interval():
    tags = [{"gid": "t1", "name": "home"}, {"gid": "t2", "name": "repeat:3mo"}]
    assert recurrence.find_rule(tags) == ("t2", relativedelta(months=3))


def test_find_rule_without_a_repeat_tag_is_none():
    assert recurrence.find_rule([{"gid": "t1", "name": "home"}]) is None
    assert recurrence.find_rule([]) is None


def test_two_repeat_tags_are_ambiguous_and_ignored(caplog):
    tags = [{"gid": "t1", "name": "repeat:3mo"}, {"gid": "t2", "name": "repeat:1y"}]
    assert recurrence.find_rule(tags) is None
    assert "repeat tags" in caplog.text


def test_unparseable_repeat_tag_is_ignored():
    assert recurrence.find_rule([{"gid": "t1", "name": "repeat:3months?"}]) is None


def test_parse_never_raises_on_a_pathological_digit_run():
    # int() on a run this long hits CPython's 4300-digit conversion limit and
    # raises ValueError — which would violate parse()'s "never raises"
    # contract and 500 both the API validator and the completion webhook.
    assert recurrence.parse("repeat:" + "9" * 5000 + "d") is None


def test_find_rule_never_raises_on_a_pathological_digit_run():
    # Exercised through find_rule too, since that's the call on the
    # completion path (handlers/task_complete.py), not parse() directly.
    tags = [{"gid": "t1", "name": "repeat:" + "9" * 5000 + "d"}]
    assert recurrence.find_rule(tags) is None


def test_next_due_adds_days():
    assert recurrence.next_due("2026-09-03T14:00:00.000Z", relativedelta(days=10)) == date(
        2026, 9, 13
    )


def test_next_due_clamps_to_end_of_month():
    # Jan 31 + 1 month has no Feb 31 to land on; relativedelta clamps.
    assert recurrence.next_due("2026-01-31T14:00:00.000Z", relativedelta(months=1)) == date(
        2026, 2, 28
    )


def test_next_due_handles_leap_year():
    assert recurrence.next_due("2024-01-31T14:00:00.000Z", relativedelta(months=1)) == date(
        2024, 2, 29
    )


def test_next_due_uses_the_local_completion_date_not_utc():
    # 23:30 UTC on the 3rd is 19:30 ET on the 3rd — same calendar day.
    # This tests the ordinary (non-boundary) path.
    assert recurrence.next_due("2026-09-03T23:30:00.000Z", relativedelta(days=1)) == date(
        2026, 9, 4
    )


def test_next_due_crosses_utc_et_date_boundary():
    # 02:00 UTC on the 4th is 22:00 ET on the 3rd — different calendar days.
    # This boundary case proves the conversion to local TZ is actually used:
    # without it, an implementation taking the UTC date would wrongly return 2026-09-05.
    assert recurrence.next_due("2026-09-04T02:00:00.000Z", relativedelta(days=1)) == date(
        2026, 9, 4
    )


def test_next_due_treats_a_naive_timestamp_as_utc():
    assert recurrence.next_due("2026-09-03T23:30:00", relativedelta(days=1)) == date(2026, 9, 4)


def test_next_due_falls_back_to_the_local_date_without_a_timestamp():
    # Regression: a bare date.today() is UTC on Cloud Functions, which is
    # already tomorrow after 8pm ET — one day late, the exact bug LOCAL_TZ
    # exists to prevent. Compare against LOCAL_TZ "now", not a second bare
    # date.today() call (which also removes midnight-boundary flakiness).
    assert recurrence.next_due(None, relativedelta(days=1)) == datetime.now(
        recurrence.LOCAL_TZ
    ).date() + relativedelta(days=1)


class FakeCreated:
    def __init__(self, gid: str, permalink_url: str):
        self.gid = gid
        self.permalink_url = permalink_url


@pytest.fixture(autouse=True)
def _no_target_writes(monkeypatch):
    """No test here may reach the real custom-field API; asana_stub records instead."""
    monkeypatch.setattr(recurrence.custom_fields, "set_target_date", lambda gid, day: None)


@pytest.fixture
def asana_stub(monkeypatch):
    """Records every Asana write the successor path makes."""
    calls: dict = {
        "created": [],
        "sections": [],
        "removed_tags": [],
        "stories": [],
        "refreshed": [],
        "targets": [],
    }
    monkeypatch.setattr(
        recurrence.custom_fields,
        "set_target_date",
        lambda gid, day: calls["targets"].append((gid, day)),
    )
    monkeypatch.setattr(asana, "ASANA_PROJECT_ID", "proj-1")
    monkeypatch.setattr(asana, "find_task_by_external", lambda ext: None)
    monkeypatch.setattr(
        asana,
        "create_task_from_fields",
        lambda fields: (
            calls["created"].append(fields),
            FakeCreated("new-1", "https://app.asana.com/0/1/new-1"),
        )[1],
    )
    monkeypatch.setattr(asana, "add_task_to_section", lambda t, s: calls["sections"].append((t, s)))
    monkeypatch.setattr(asana, "remove_tag", lambda t, g: calls["removed_tags"].append((t, g)))
    monkeypatch.setattr(
        asana, "create_story", lambda gid, **kw: calls["stories"].append((gid, kw)) or {}
    )
    monkeypatch.setattr(
        recurrence.task_index, "refresh", lambda gid: calls["refreshed"].append(gid)
    )
    return calls


def _task(**over):
    base = {
        "gid": "old-1",
        "name": "[P2] Change the furnace filter",
        "completed": True,
        "completed_at": "2026-09-03T14:00:00.000Z",
    }
    return {**base, **over}


def _detail(**over):
    base = {
        "name": "[P2] Change the furnace filter",
        "html_notes": "<body>Filter size 16x25x1</body>",
        "tags": [{"gid": "t-home", "name": "home"}, {"gid": "t2", "name": "repeat:3mo"}],
        "assignee": {"gid": "u-1", "name": "Ben"},
    }
    return {**base, **over}


def test_spawn_next_creates_a_dated_copy(asana_stub, monkeypatch):
    # A due:hard series: the cadence is imposed from outside, so the successor
    # keeps a hard due_on (hard-due-dates-only spec, D2).
    monkeypatch.setenv("ASANA_SECTION_DONE_GID", "sec-done")
    detail = _detail(tags=[*_detail()["tags"], {"gid": "t-hard", "name": "due:hard"}])
    new_gid = recurrence.spawn_next(
        _task(), detail, {"gid": "sec-review", "name": "Review"}, ("t2", relativedelta(months=3))
    )

    assert new_gid == "new-1"
    fields = asana_stub["created"][0]
    assert fields["name"] == "[P2] Change the furnace filter"
    assert fields["html_notes"] == "<body>Filter size 16x25x1</body>"
    assert fields["due_on"] == "2026-12-03"
    assert fields["external"] == {"gid": "recur:old-1"}
    assert fields["projects"] == ["proj-1"]
    assert fields["assignee"] == "u-1"
    # The repeat tag rides along, so the successor inherits the rule.
    assert set(fields["tags"]) == {"t-home", "t2", "t-hard"}
    assert asana_stub["targets"] == []


def test_spawn_next_places_the_successor_in_the_previous_section(asana_stub, monkeypatch):
    monkeypatch.setenv("ASANA_SECTION_DONE_GID", "sec-done")
    recurrence.spawn_next(
        _task(), _detail(), {"gid": "sec-review", "name": "Review"}, ("t2", relativedelta(months=3))
    )
    assert asana_stub["sections"] == [("new-1", "sec-review")]


def test_spawn_next_leaves_the_successor_unsectioned_when_the_old_one_was_in_done(
    asana_stub, monkeypatch
):
    monkeypatch.setenv("ASANA_SECTION_DONE_GID", "sec-done")
    recurrence.spawn_next(
        _task(), _detail(), {"gid": "sec-done", "name": "Done"}, ("t2", relativedelta(months=3))
    )
    assert asana_stub["sections"] == []


def test_spawn_next_strips_the_tag_and_links_forward(asana_stub, monkeypatch):
    monkeypatch.setenv("ASANA_SECTION_DONE_GID", "sec-done")
    recurrence.spawn_next(_task(), _detail(), None, ("t2", relativedelta(months=3)))

    assert asana_stub["removed_tags"] == [("old-1", "t2")]
    gid, kwargs = asana_stub["stories"][0]
    assert gid == "old-1"
    assert "https://app.asana.com/0/1/new-1" in kwargs["text"]
    assert asana_stub["refreshed"] == ["new-1"]


def test_spawn_next_is_idempotent_via_the_external_gid(asana_stub, monkeypatch):
    monkeypatch.setattr(asana, "find_task_by_external", lambda ext: "already-there")
    assert recurrence.spawn_next(_task(), _detail(), None, ("t2", relativedelta(months=3))) is None
    assert asana_stub["created"] == []
    assert asana_stub["removed_tags"] == []


def test_a_failed_tag_strip_does_not_lose_the_successor(asana_stub, monkeypatch):
    def boom(task_gid, tag_gid):
        raise RuntimeError("asana down")

    monkeypatch.setattr(asana, "remove_tag", boom)
    assert (
        recurrence.spawn_next(_task(), _detail(), None, ("t2", relativedelta(months=3))) == "new-1"
    )


def test_spawn_next_falls_back_to_task_tags_when_detail_has_none(asana_stub, monkeypatch):
    # get_task_detail can 404 (delete race) and hand back {} — the successor
    # must still carry the repeat tag, taken from `task` (get_task) instead,
    # or the chain dies silently: successor created, no tag, nothing logged.
    monkeypatch.setenv("ASANA_SECTION_DONE_GID", "sec-done")
    task = _task(tags=[{"gid": "t-home", "name": "home"}, {"gid": "t2", "name": "repeat:3mo"}])
    recurrence.spawn_next(task, {}, None, ("t2", relativedelta(months=3)))
    fields = asana_stub["created"][0]
    assert set(fields["tags"]) == {"t-home", "t2"}


def test_spawn_next_copies_no_comments_or_subtasks(asana_stub):
    recurrence.spawn_next(_task(), _detail(num_subtasks=3), None, ("t2", relativedelta(months=3)))
    fields = asana_stub["created"][0]
    assert "parent" not in fields
    assert "num_subtasks" not in fields
    assert "due_at" not in fields
    assert "completed" not in fields


def test_successor_lands_in_the_source_projects(monkeypatch):
    monkeypatch.setattr(asana, "find_task_by_external", lambda e: None)
    monkeypatch.setattr(asana, "ASANA_PROJECT_ID", "p-ben")
    captured = {}

    def fake_create(fields):
        captured.update(fields)
        return SimpleNamespace(gid="new", permalink_url="https://asana/new")

    monkeypatch.setattr(asana, "create_task_from_fields", fake_create)
    monkeypatch.setattr(asana, "remove_tag", lambda *a: None)
    monkeypatch.setattr(asana, "create_story", lambda *a, **k: None)
    monkeypatch.setattr(recurrence.task_index, "refresh", lambda gid: None)

    task = {"gid": "old", "name": "Renew", "completed_at": "2026-09-08T12:00:00.000Z"}
    detail = {
        "name": "Renew",
        "memberships": [{"project": {"gid": "p-family"}}, {"project": {"gid": "p-ben"}}],
    }
    recurrence.spawn_next(task, detail, None, ("tag1", relativedelta(months=3)), "p-family")
    assert captured["projects"] == ["p-family", "p-ben"]
    assert "parent" not in captured


def test_subtask_successor_goes_under_the_same_parent(monkeypatch):
    monkeypatch.setattr(asana, "find_task_by_external", lambda e: None)
    monkeypatch.setattr(asana, "ASANA_PROJECT_ID", "p-ben")
    captured = {}
    sectioned = []

    def fake_create(fields):
        captured.update(fields)
        return SimpleNamespace(gid="new", permalink_url="https://asana/new")

    monkeypatch.setattr(asana, "create_task_from_fields", fake_create)
    monkeypatch.setattr(asana, "add_task_to_section", lambda *a: sectioned.append(a))
    monkeypatch.setattr(asana, "remove_tag", lambda *a: None)
    monkeypatch.setattr(asana, "create_story", lambda *a, **k: None)
    monkeypatch.setattr(recurrence.task_index, "refresh", lambda gid: None)

    task = {"gid": "old", "name": "Water plants", "completed_at": "2026-09-08T12:00:00.000Z"}
    detail = {"name": "Water plants", "parent": {"gid": "parent-1"}, "memberships": []}
    recurrence.spawn_next(
        task, detail, {"gid": "s-any", "name": "Any"}, ("tag1", relativedelta(weeks=1)), None
    )
    assert captured["parent"] == "parent-1"
    assert "projects" not in captured
    assert sectioned == []


def test_follow_ups_target_the_task_not_one_of_its_projects(monkeypatch):
    """Regression: the memberships comprehension used a walrus named `gid`, and
    PEP 572 binds that in the enclosing function scope — clobbering the task gid
    `spawn_next` still needed. The tag strip and forward link were POSTed against
    the last project gid instead of the completed task; Asana answered 400 and
    `_try` swallowed both. Stubs here must capture their arguments: stubbing with
    `lambda *a: None` is what let this reach production."""
    monkeypatch.setattr(asana, "find_task_by_external", lambda e: None)
    monkeypatch.setattr(asana, "ASANA_PROJECT_ID", "p-ben")
    monkeypatch.setattr(
        asana,
        "create_task_from_fields",
        lambda fields: SimpleNamespace(gid="new", permalink_url="https://asana/new"),
    )
    removed: list[tuple] = []
    story_targets: list[str] = []
    monkeypatch.setattr(asana, "remove_tag", lambda t, g: removed.append((t, g)))
    monkeypatch.setattr(asana, "create_story", lambda gid, **kw: story_targets.append(gid) or {})
    monkeypatch.setattr(recurrence.task_index, "refresh", lambda gid: None)

    task = {"gid": "task-old", "name": "Renew", "completed_at": "2026-09-08T12:00:00.000Z"}
    detail = {
        "name": "Renew",
        # More than one membership is what made the rebind visible.
        "memberships": [{"project": {"gid": "p-family"}}, {"project": {"gid": "p-ben"}}],
    }

    recurrence.spawn_next(task, detail, None, ("tag1", relativedelta(months=3)), "p-family")

    assert removed == [("task-old", "tag1")]
    assert story_targets == ["task-old"]


def test_spawn_next_gives_a_self_set_cadence_a_target_date_not_a_due_date(asana_stub):
    new_gid = recurrence.spawn_next(
        _task(), _detail(), {"gid": "sec-review", "name": "Review"}, ("t2", relativedelta(months=3))
    )
    assert new_gid == "new-1"
    assert "due_on" not in asana_stub["created"][0]
    assert asana_stub["targets"] == [("new-1", date(2026, 12, 3))]


def test_a_failed_target_write_does_not_lose_the_successor(asana_stub, monkeypatch, caplog):
    def boom(gid, day):
        raise RuntimeError(
            "custom field 'Target date' missing — run scripts/setup_custom_fields.py"
        )

    monkeypatch.setattr(recurrence.custom_fields, "set_target_date", boom)
    new_gid = recurrence.spawn_next(
        _task(), _detail(), {"gid": "sec-review", "name": "Review"}, ("t2", relativedelta(months=3))
    )
    assert new_gid == "new-1"
    assert asana_stub["removed_tags"] == [("old-1", "t2")]
    assert "setup_custom_fields" in caplog.text
