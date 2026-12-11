import pytest
from fastapi.testclient import TestClient

import clients.asana as asana
import clients.pubsub as ps
from api.main import app
from models.events import CreatedTask
from services import custom_fields as cf

client = TestClient(app)
AUTH = {"Authorization": "Bearer sekrit"}


@pytest.fixture(autouse=True)
def token(monkeypatch):
    monkeypatch.setenv("ASANA_PROJECT_ID", "p-email")


@pytest.fixture(autouse=True)
def no_db(monkeypatch):
    from api.routers import tasks as tasks_router

    monkeypatch.setattr(tasks_router, "email_context", lambda gids: {})


@pytest.fixture(autouse=True)
def fields(monkeypatch):
    monkeypatch.setattr(
        cf,
        "gids",
        lambda refresh=False: {
            "Story points": "cf-points",
            "Started at": "cf-started",
            "Target date": "cf-target",
        },
    )
    published = []
    monkeypatch.setattr(
        ps, "publish_task_changed", lambda gid, source: published.append((gid, source))
    )
    return published


DETAIL = {
    "gid": "t1",
    "name": "[P1] Budget review",
    "notes": "plain body",
    "html_notes": "<body>plain body</body>",
    "completed": False,
    "due_on": "2026-07-20",
    "due_at": None,
    "created_at": "2026-07-10T00:00:00Z",
    "modified_at": "2026-07-15T00:00:00Z",
    "permalink_url": "https://app.asana.com/x/t1",
    "tags": [{"gid": "tag1", "name": "finance"}],
    "assignee": {"gid": "u1", "name": "Ben"},
    "memberships": [
        {"project": {"gid": "p-email", "name": "Inbox"}, "section": {"gid": "s1", "name": "Review"}}
    ],
}

STORIES = [
    {"gid": "s-sys", "type": "system", "text": "added to Inbox", "created_at": "…"},
    {
        "gid": "s-c1",
        "type": "comment",
        "text": "looks fine",
        "created_by": {"name": "Ben"},
        "created_at": "2026-07-11T00:00:00Z",
        "is_editable": True,
    },
]


def test_get_task_detail_with_comments(monkeypatch):
    monkeypatch.setattr(asana, "get_task_detail", lambda gid, opt_fields=None: dict(DETAIL))
    monkeypatch.setattr(asana, "get_stories", lambda gid: list(STORIES))

    resp = client.get("/tasks/t1", headers=AUTH)
    assert resp.status_code == 200
    body = resp.json()
    assert body["name"] == "[P1] Budget review"
    assert body["project"] == "Inbox"
    assert body["section"] == "Review"
    assert body["tags"] == ["finance"]
    assert body["assignee"] == "Ben"
    # system stories filtered out
    assert [c["gid"] for c in body["comments"]] == ["s-c1"]
    assert body["comments"][0]["created_by"] == "Ben"


def test_get_task_includes_completed_at(monkeypatch):
    done = dict(DETAIL, completed=True, completed_at="2026-07-16T12:00:00Z")
    monkeypatch.setattr(asana, "get_task_detail", lambda gid, opt_fields=None: done)
    monkeypatch.setattr(asana, "get_stories", lambda gid: [])

    body = client.get("/tasks/t1", headers=AUTH).json()
    assert body["completed_at"] == "2026-07-16T12:00:00Z"


def test_get_task_completed_at_null_when_open(monkeypatch):
    monkeypatch.setattr(asana, "get_task_detail", lambda gid, opt_fields=None: dict(DETAIL))
    monkeypatch.setattr(asana, "get_stories", lambda gid: [])

    assert client.get("/tasks/t1", headers=AUTH).json()["completed_at"] is None


def test_get_task_404(monkeypatch):
    monkeypatch.setattr(asana, "get_task_detail", lambda gid, opt_fields=None: None)
    assert client.get("/tasks/nope", headers=AUTH).status_code == 404


def test_create_task_renders_structured_content(monkeypatch):
    captured = {}

    def fake_create(fields):
        captured.update(fields)
        return CreatedTask(gid="t9", permalink_url="https://a/t9")

    monkeypatch.setattr(asana, "list_projects", lambda: [{"gid": "p-email", "name": "Inbox"}])
    monkeypatch.setattr(asana, "create_task_from_fields", fake_create)

    resp = client.post(
        "/tasks",
        json={
            "name": "Renew passport",
            "context": "expires in October",
            "key_points": ["book appointment"],
            "due_on": "2026-08-01",
        },
        headers=AUTH,
    )
    assert resp.status_code == 201
    assert captured["projects"] == ["p-email"]
    assert captured["due_on"] == "2026-08-01"
    assert captured["name"] == "Renew passport"  # no priority → plain title
    assert captured["html_notes"].startswith("<body>")
    assert "expires in October" in captured["html_notes"]
    assert "<li>book appointment</li>" in captured["html_notes"]
    assert "Created manually" in captured["html_notes"]  # mandatory source footer


def test_create_task_empty_content_gets_source_footer(monkeypatch):
    captured = {}
    monkeypatch.setattr(asana, "list_projects", lambda: [{"gid": "p-email", "name": "Inbox"}])
    monkeypatch.setattr(
        asana,
        "create_task_from_fields",
        lambda fields: (
            captured.update(fields) or CreatedTask(gid="t9", permalink_url="https://a/t9")
        ),
    )
    client.post("/tasks", json={"name": "Bare task"}, headers=AUTH)
    assert captured["html_notes"] == "<body><strong>Source:</strong> Created manually</body>"


def test_create_task_priority_prefixes_title(monkeypatch):
    captured = {}
    monkeypatch.setattr(asana, "list_projects", lambda: [{"gid": "p-email", "name": "Inbox"}])
    monkeypatch.setattr(
        asana,
        "create_task_from_fields",
        lambda fields: (
            captured.update(fields) or CreatedTask(gid="t9", permalink_url="https://a/t9")
        ),
    )
    client.post("/tasks", json={"name": "Ship it", "priority": "P1"}, headers=AUTH)
    assert captured["name"] == "[P1] Ship it"


def test_create_task_with_section_and_tags(monkeypatch):
    from api.routers import tasks as tasks_router

    moved = {}
    monkeypatch.setattr(asana, "list_projects", lambda: [{"gid": "p2", "name": "Chores"}])
    monkeypatch.setattr(asana, "get_sections", lambda gid: [{"gid": "sec1", "name": "This week"}])
    monkeypatch.setattr(
        asana,
        "create_task_from_fields",
        lambda fields: CreatedTask(gid="t9", permalink_url="https://a/t9"),
    )
    monkeypatch.setattr(
        asana,
        "add_task_to_section",
        lambda task_gid, section_gid: moved.update(t=task_gid, s=section_gid),
    )
    monkeypatch.setattr(tasks_router.tags_service, "resolve_gids", lambda names: ["tg1"])

    resp = client.post(
        "/tasks",
        json={"name": "X", "project": "Chores", "section": "this week", "tags": ["home"]},
        headers=AUTH,
    )
    assert resp.status_code == 201
    assert moved == {"t": "t9", "s": "sec1"}


def test_create_task_unknown_section_400(monkeypatch):
    monkeypatch.setattr(asana, "list_projects", lambda: [{"gid": "p2", "name": "Chores"}])
    monkeypatch.setattr(asana, "get_sections", lambda gid: [{"gid": "sec1", "name": "This week"}])
    resp = client.post(
        "/tasks", json={"name": "X", "project": "Chores", "section": "nope"}, headers=AUTH
    )
    assert resp.status_code == 400
    assert "This week" in str(resp.json()["detail"])


def _patch_env(monkeypatch, detail=None):
    captured = {"update": None, "added_tags": [], "removed_tags": [], "moved": None}
    monkeypatch.setattr(
        asana, "get_task_detail", lambda gid, opt_fields=None: detail or dict(DETAIL)
    )
    monkeypatch.setattr(
        asana, "update_task", lambda gid, fields: captured.__setitem__("update", fields)
    )
    monkeypatch.setattr(asana, "add_tag", lambda gid, tag: captured["added_tags"].append(tag))
    monkeypatch.setattr(asana, "remove_tag", lambda gid, tag: captured["removed_tags"].append(tag))
    monkeypatch.setattr(
        asana,
        "add_task_to_section",
        lambda task_gid, section_gid: captured.__setitem__("moved", section_gid),
    )
    return captured


def test_patch_name_and_completion(monkeypatch):
    captured = _patch_env(monkeypatch)
    resp = client.patch("/tasks/t1", json={"name": "New name", "completed": True}, headers=AUTH)
    assert resp.status_code == 200
    assert captured["update"] == {"name": "New name", "completed": True}


def test_patch_explicit_null_clears_due(monkeypatch):
    captured = _patch_env(monkeypatch)
    client.patch("/tasks/t1", json={"due_on": None}, headers=AUTH)
    assert captured["update"] == {"due_on": None}


def test_patch_rewrites_description_from_content(monkeypatch):
    captured = _patch_env(monkeypatch)
    client.patch("/tasks/t1", json={"key_points": ["new point"]}, headers=AUTH)
    assert "<li>new point</li>" in captured["update"]["html_notes"]


def test_patch_without_content_leaves_description(monkeypatch):
    captured = _patch_env(monkeypatch)
    client.patch("/tasks/t1", json={"name": "New name"}, headers=AUTH)
    assert captured["update"] == {"name": "New name"}  # no html_notes touched


def test_patch_section_move(monkeypatch):
    captured = _patch_env(monkeypatch)
    monkeypatch.setattr(asana, "get_sections", lambda gid: [{"gid": "s-done", "name": "Done"}])
    client.patch("/tasks/t1", json={"section": "done"}, headers=AUTH)
    assert captured["moved"] == "s-done"
    assert captured["update"] is None  # no PUT when only moving section


def test_patch_tags_add_and_remove(monkeypatch):
    from api.routers import tasks as tasks_router

    captured = _patch_env(monkeypatch)
    monkeypatch.setattr(tasks_router.tags_service, "resolve_gids", lambda names: ["tg-new"])
    client.patch(
        "/tasks/t1",
        json={"add_tags": ["urgent"], "remove_tags": ["finance", "ghost"]},
        headers=AUTH,
    )
    assert captured["added_tags"] == ["tg-new"]
    # "finance" resolves from the task's current tags (gid tag1); "ghost" ignored
    assert captured["removed_tags"] == ["tag1"]


def test_patch_unknown_task_404(monkeypatch):
    monkeypatch.setattr(asana, "get_task_detail", lambda gid, opt_fields=None: None)
    assert client.patch("/tasks/nope", json={"name": "x"}, headers=AUTH).status_code == 404


def test_patch_section_move_task_without_project_400(monkeypatch):
    detail = dict(DETAIL, memberships=[])
    _patch_env(monkeypatch, detail=detail)
    resp = client.patch("/tasks/t1", json={"section": "Done"}, headers=AUTH)
    assert resp.status_code == 400


def test_create_task_invalid_priority_400(monkeypatch):
    monkeypatch.setattr(asana, "list_projects", lambda: [{"gid": "p-email", "name": "Inbox"}])
    resp = client.post("/tasks", json={"name": "X", "priority": "P9"}, headers=AUTH)
    assert resp.status_code == 400
    assert "invalid priority" in str(resp.json()["detail"])


def test_patch_priority_requires_name_400(monkeypatch):
    _patch_env(monkeypatch)
    resp = client.patch("/tasks/t1", json={"priority": "P1"}, headers=AUTH)
    assert resp.status_code == 400
    assert "priority requires name" in str(resp.json()["detail"])


def test_patch_invalid_priority_400(monkeypatch):
    _patch_env(monkeypatch)
    resp = client.patch("/tasks/t1", json={"name": "n", "priority": "P9"}, headers=AUTH)
    assert resp.status_code == 400
    assert "invalid priority" in str(resp.json()["detail"])


def test_create_task_links_and_action_items_render(monkeypatch):
    captured = {}
    monkeypatch.setattr(asana, "list_projects", lambda: [{"gid": "p-email", "name": "Inbox"}])
    monkeypatch.setattr(
        asana,
        "create_task_from_fields",
        lambda fields: (
            captured.update(fields) or CreatedTask(gid="t9", permalink_url="https://a/t9")
        ),
    )
    client.post(
        "/tasks",
        json={
            "name": "X",
            "links": [["https://x", "Doc"]],
            "action_items": [["Do it", "https://y"]],
        },
        headers=AUTH,
    )
    assert '<a href="https://x">Doc</a>' in captured["html_notes"]
    assert '<a href="https://y">Do it</a>' in captured["html_notes"]


def test_create_subtask_with_parent(monkeypatch):
    captured: dict = {}

    def fake_create(fields):
        captured.update(fields)
        return CreatedTask(gid="sub-1", permalink_url="https://app.asana.com/x/sub-1")

    monkeypatch.setattr(asana, "create_task_from_fields", fake_create)
    monkeypatch.setattr(
        asana,
        "add_task_to_section",
        lambda *a, **k: pytest.fail("subtask must not be sectioned"),
    )
    monkeypatch.setattr(
        asana,
        "list_projects",
        lambda: pytest.fail("subtask must not resolve a project"),
    )

    resp = client.post(
        "/tasks",
        headers=AUTH,
        json={"name": "Rent dumpster", "parent": "t-parent", "key_points": ["book online"]},
    )

    assert resp.status_code == 201
    assert resp.json()["task_gid"] == "sub-1"
    assert captured["parent"] == "t-parent"
    assert "projects" not in captured
    assert "<body>" in captured["html_notes"]  # rendered content still applies


def test_get_task_includes_parent_and_subtasks(monkeypatch):
    detail = dict(DETAIL, num_subtasks=2, parent={"gid": "t0", "name": "[P1] Plan trip"})
    monkeypatch.setattr(asana, "get_task_detail", lambda gid, opt_fields=None: detail)
    monkeypatch.setattr(asana, "get_stories", lambda gid: [])
    monkeypatch.setattr(
        asana,
        "get_subtasks",
        lambda gid: [
            {
                "gid": "s1",
                "name": "Book flights",
                "completed": False,
                "due_on": "2026-08-01",
                "permalink_url": "https://app.asana.com/x/s1",
            },
            {
                "gid": "s2",
                "name": "Reserve hotel",
                "completed": True,
                "due_on": None,
                "permalink_url": "https://app.asana.com/x/s2",
            },
        ],
    )

    body = client.get("/tasks/t1", headers=AUTH).json()
    assert body["parent"] == {"gid": "t0", "name": "[P1] Plan trip"}
    assert [s["task_gid"] for s in body["subtasks"]] == ["s1", "s2"]
    assert body["subtasks"][1]["completed"] is True
    assert body["subtasks"][0]["due_on"] == "2026-08-01"


def test_get_task_skips_subtask_fetch_when_none(monkeypatch):
    monkeypatch.setattr(asana, "get_task_detail", lambda gid, opt_fields=None: dict(DETAIL))
    monkeypatch.setattr(asana, "get_stories", lambda gid: [])

    def boom(gid):
        raise AssertionError("get_subtasks must not be called")

    monkeypatch.setattr(asana, "get_subtasks", boom)

    body = client.get("/tasks/t1", headers=AUTH).json()
    assert body["parent"] is None
    assert body["subtasks"] == []


def test_create_task_refreshes_index(monkeypatch):
    from api.routers import tasks as tasks_router

    monkeypatch.setattr(asana, "list_projects", lambda: [{"gid": "p-email", "name": "Inbox"}])
    monkeypatch.setattr(
        asana,
        "create_task_from_fields",
        lambda fields: CreatedTask(gid="t9", permalink_url="https://a/t9"),
    )
    refreshed = []
    monkeypatch.setattr(tasks_router.task_index, "refresh", refreshed.append)

    resp = client.post("/tasks", json={"name": "Bare task"}, headers=AUTH)
    assert resp.status_code == 201
    assert refreshed == ["t9"]


def test_patch_task_refreshes_index(monkeypatch):
    from api.routers import tasks as tasks_router

    monkeypatch.setattr(asana, "get_task_detail", lambda gid, opt_fields=None: dict(DETAIL))
    monkeypatch.setattr(asana, "update_task", lambda gid, fields: None)
    refreshed = []
    monkeypatch.setattr(tasks_router.task_index, "refresh", refreshed.append)

    resp = client.patch("/tasks/t1", json={"completed": True}, headers=AUTH)
    assert resp.status_code == 200
    assert refreshed == ["t1"]


# --- project moves -------------------------------------------------------


def test_patch_moves_task_to_another_project(monkeypatch):
    calls = {}
    monkeypatch.setattr(
        asana,
        "get_task_detail",
        lambda gid, opt_fields=None: {
            "gid": gid,
            "name": "Complete portal documents",
            "memberships": [{"project": {"gid": "p_inbox", "name": "Inbox"}}],
        },
    )
    monkeypatch.setattr(
        asana,
        "list_projects",
        lambda: [{"gid": "p_inbox", "name": "Inbox"}, {"gid": "p_board", "name": "Ben's Board"}],
    )
    monkeypatch.setattr(
        asana,
        "add_task_to_project",
        lambda gid, project, section=None: calls.update(added=(gid, project, section)),
    )
    monkeypatch.setattr(
        asana,
        "remove_task_from_project",
        lambda gid, project: calls.update(removed=(gid, project)),
    )

    resp = client.patch("/tasks/t1", json={"project": "Ben's Board"}, headers=AUTH)
    assert resp.status_code == 200
    assert calls["added"] == ("t1", "p_board", None)
    assert calls["removed"] == ("t1", "p_inbox")


def test_patch_project_move_places_the_task_in_a_section_of_the_new_project(monkeypatch):
    calls = {}
    monkeypatch.setattr(
        asana,
        "get_task_detail",
        lambda gid, opt_fields=None: {"gid": gid, "name": "x", "memberships": []},
    )
    monkeypatch.setattr(asana, "list_projects", lambda: [{"gid": "p_board", "name": "Ben's Board"}])
    monkeypatch.setattr(asana, "get_sections", lambda gid: [{"gid": "s_inbox", "name": "Inbox"}])
    monkeypatch.setattr(
        asana,
        "add_task_to_project",
        lambda gid, project, section=None: calls.update(added=(gid, project, section)),
    )

    resp = client.patch(
        "/tasks/t1", json={"project": "Ben's Board", "section": "Inbox"}, headers=AUTH
    )
    assert resp.status_code == 200
    assert calls["added"] == ("t1", "p_board", "s_inbox")


def test_patch_refuses_to_move_a_subtask_between_projects(monkeypatch):
    monkeypatch.setattr(
        asana,
        "get_task_detail",
        lambda gid, opt_fields=None: {
            "gid": gid,
            "name": "x",
            "parent": {"gid": "p", "name": "Parent"},
        },
    )
    monkeypatch.setattr(asana, "list_projects", lambda: [{"gid": "p_board", "name": "Ben's Board"}])

    resp = client.patch("/tasks/t1", json={"project": "Ben's Board"}, headers=AUTH)
    assert resp.status_code == 400
    assert "parent" in resp.json()["detail"]


def test_patch_rejects_an_unknown_field_instead_of_silently_dropping_it(monkeypatch):
    """A 200 that ignored the only field the caller sent is the bug this guards."""
    monkeypatch.setattr(
        asana, "get_task_detail", lambda gid, opt_fields=None: {"gid": gid, "name": "x"}
    )
    resp = client.patch("/tasks/t1", json={"proejct": "Ben's Board"}, headers=AUTH)
    assert resp.status_code == 422


def test_create_rejects_a_malformed_repeat_tag():
    resp = client.post(
        "/tasks", json={"name": "Change the filter", "tags": ["repeat:3months?"]}, headers=AUTH
    )
    assert resp.status_code == 400
    assert "repeat:" in str(resp.json()["detail"])


def test_create_rejects_bare_m():
    resp = client.post(
        "/tasks", json={"name": "Change the filter", "tags": ["repeat:3m"]}, headers=AUTH
    )
    assert resp.status_code == 400


def test_patch_rejects_a_malformed_repeat_tag(monkeypatch):
    _patch_env(monkeypatch)
    resp = client.patch("/tasks/t1", json={"add_tags": ["repeat:soon"]}, headers=AUTH)
    assert resp.status_code == 400


def test_a_valid_repeat_tag_is_accepted(monkeypatch):
    from api.routers import tasks as tasks_router

    captured = {}
    monkeypatch.setattr(asana, "list_projects", lambda: [{"gid": "p-email", "name": "Inbox"}])
    monkeypatch.setattr(
        asana,
        "create_task_from_fields",
        lambda fields: (
            captured.update(fields) or CreatedTask(gid="t9", permalink_url="https://a/t9")
        ),
    )
    monkeypatch.setattr(tasks_router.tags_service, "resolve_gids", lambda names: ["tg-repeat"])

    resp = client.post(
        "/tasks", json={"name": "Change the filter", "tags": ["repeat:3mo"]}, headers=AUTH
    )
    assert resp.status_code == 201
    assert captured["tags"] == ["tg-repeat"]


def test_ordinary_tags_are_untouched(monkeypatch):
    from api.routers import tasks as tasks_router

    captured = {}
    monkeypatch.setattr(asana, "list_projects", lambda: [{"gid": "p-email", "name": "Inbox"}])
    monkeypatch.setattr(
        asana,
        "create_task_from_fields",
        lambda fields: (
            captured.update(fields) or CreatedTask(gid="t9", permalink_url="https://a/t9")
        ),
    )
    monkeypatch.setattr(tasks_router.tags_service, "resolve_gids", lambda names: ["tg1", "tg2"])

    resp = client.post(
        "/tasks", json={"name": "Change the filter", "tags": ["home", "urgent"]}, headers=AUTH
    )
    assert resp.status_code == 201
    assert captured["tags"] == ["tg1", "tg2"]


# --- story points / started-at / dependencies -----------------------------


def test_detail_exposes_points_started_and_dependencies(monkeypatch):
    detail = dict(
        DETAIL,
        custom_fields=[
            {"gid": "cf-points", "name": "Story points", "number_value": 3},
            {"gid": "cf-started", "name": "Started at", "date_value": {"date": "2026-09-22"}},
        ],
        start_on="2026-09-20",
        dependencies=[{"gid": "d1", "name": "Other", "completed": False}],
    )
    monkeypatch.setattr(asana, "get_task_detail", lambda gid, opt_fields=None: detail)
    monkeypatch.setattr(asana, "get_stories", lambda gid: [])
    body = client.get("/tasks/t1", headers=AUTH).json()
    assert (
        body["story_points"] == 3
        and body["started_at"] == "2026-09-22"
        and body["start_on"] == "2026-09-20"
    )
    assert body["dependencies"] == [{"gid": "d1", "name": "Other", "completed": False}]


def test_patch_sets_points_and_started_and_publishes(monkeypatch, fields):
    monkeypatch.setattr(asana, "get_task_detail", lambda gid, opt_fields=None: dict(DETAIL))
    sent = []
    monkeypatch.setattr(asana, "update_task", lambda gid, f: sent.append(f))
    monkeypatch.setattr("api.routers.tasks.task_index.refresh", lambda gid: None)
    resp = client.patch(
        "/tasks/t1", headers=AUTH, json={"story_points": 5, "started_at": "2026-09-23"}
    )
    assert resp.status_code == 200
    assert {"custom_fields": {"cf-points": 5, "cf-started": {"date": "2026-09-23"}}} in sent
    assert fields == [("t1", "api")]


def test_patch_clears_started_at_with_null(monkeypatch, fields):
    monkeypatch.setattr(asana, "get_task_detail", lambda gid, opt_fields=None: dict(DETAIL))
    sent = []
    monkeypatch.setattr(asana, "update_task", lambda gid, f: sent.append(f))
    monkeypatch.setattr("api.routers.tasks.task_index.refresh", lambda gid: None)
    client.patch("/tasks/t1", headers=AUTH, json={"started_at": None})
    assert {"custom_fields": {"cf-started": None}} in sent


def test_create_with_points_sets_field_after_create(monkeypatch, fields):
    monkeypatch.setattr(
        asana, "create_task_from_fields", lambda f: CreatedTask(gid="n1", permalink_url="u")
    )
    monkeypatch.setattr(asana, "add_task_to_section", lambda *a: None)
    sent = []
    monkeypatch.setattr(asana, "update_task", lambda gid, f: sent.append((gid, f)))
    monkeypatch.setattr("api.routers.tasks.task_index.refresh", lambda gid: None)
    resp = client.post("/tasks", headers=AUTH, json={"name": "Do it", "story_points": 2})
    assert resp.status_code == 201
    assert sent == [("n1", {"custom_fields": {"cf-points": 2}})]
    assert fields == [("n1", "api")]


def test_patch_missing_custom_field_is_503_before_any_write(monkeypatch, fields):
    def missing(name):
        raise RuntimeError(f"custom field {name!r} missing — run scripts/setup_custom_fields.py")

    monkeypatch.setattr(cf, "field_gid", missing)
    monkeypatch.setattr(asana, "get_task_detail", lambda gid, opt_fields=None: dict(DETAIL))
    sent = []
    monkeypatch.setattr(asana, "update_task", lambda gid, f: sent.append(f))
    resp = client.patch("/tasks/t1", headers=AUTH, json={"name": "Renamed", "story_points": 3})
    assert resp.status_code == 503 and "setup_custom_fields" in resp.json()["detail"]
    assert sent == [] and fields == []


def test_patch_without_custom_fields_never_resolves_them(monkeypatch, fields):
    def missing(name):
        raise RuntimeError("missing")

    monkeypatch.setattr(cf, "field_gid", missing)
    monkeypatch.setattr(asana, "get_task_detail", lambda gid, opt_fields=None: dict(DETAIL))
    monkeypatch.setattr(asana, "update_task", lambda gid, f: None)
    monkeypatch.setattr("api.routers.tasks.task_index.refresh", lambda gid: None)
    assert client.patch("/tasks/t1", headers=AUTH, json={"name": "Renamed"}).status_code == 200


def test_detail_exposes_dependents(monkeypatch):
    detail = dict(DETAIL, dependents=[{"gid": "x1", "name": "Waits on me", "completed": True}])
    seen = {}

    def fake_detail(gid, opt_fields=None):
        seen["opt_fields"] = opt_fields
        return detail

    monkeypatch.setattr(asana, "get_task_detail", fake_detail)
    monkeypatch.setattr(asana, "get_stories", lambda gid: [])
    body = client.get("/tasks/t1", headers=AUTH).json()
    assert body["dependents"] == [{"gid": "x1", "name": "Waits on me", "completed": True}]
    assert "dependents.name" in seen["opt_fields"] and "dependents.completed" in seen["opt_fields"]


def test_patch_adds_and_removes_dependencies_and_publishes_each(monkeypatch, fields):
    _patch_env(monkeypatch)
    monkeypatch.setattr("api.routers.tasks.task_index.refresh", lambda gid: None)
    added, removed = [], []
    monkeypatch.setattr(asana, "add_dependencies", lambda gid, deps: added.append((gid, deps)))
    monkeypatch.setattr(asana, "remove_dependencies", lambda gid, deps: removed.append((gid, deps)))
    resp = client.patch(
        "/tasks/t1",
        headers=AUTH,
        json={"add_dependencies": ["d1", "d2"], "remove_dependencies": ["d3"]},
    )
    assert resp.status_code == 200
    assert added == [("t1", ["d1", "d2"])]
    assert removed == [("t1", ["d3"])]
    assert fields[0] == ("t1", "api")
    assert sorted(fields[1:]) == [("d1", "api"), ("d2", "api"), ("d3", "api")]


def test_patch_without_dependencies_never_calls_the_client(monkeypatch, fields):
    _patch_env(monkeypatch)
    monkeypatch.setattr("api.routers.tasks.task_index.refresh", lambda gid: None)

    def boom(*a):
        raise AssertionError("should not be called")

    monkeypatch.setattr(asana, "add_dependencies", boom)
    monkeypatch.setattr(asana, "remove_dependencies", boom)
    assert client.patch("/tasks/t1", headers=AUTH, json={"name": "x"}).status_code == 200
    assert fields == [("t1", "api")]


@pytest.mark.parametrize("key", ["add_dependencies", "remove_dependencies"])
def test_patch_self_dependency_is_400_before_any_write(monkeypatch, fields, key):
    captured = _patch_env(monkeypatch)
    monkeypatch.setattr(asana, "add_dependencies", lambda *a: captured.__setitem__("dep", a))
    monkeypatch.setattr(asana, "remove_dependencies", lambda *a: captured.__setitem__("dep", a))
    resp = client.patch("/tasks/t1", headers=AUTH, json={"name": "x", key: ["d1", "t1"]})
    assert resp.status_code == 400
    assert "cannot depend on itself" in resp.json()["detail"]
    assert captured["update"] is None and "dep" not in captured and fields == []


# --- target date (hard-due-dates-only spec, D1) ---------------------------


def test_detail_exposes_target_date(monkeypatch):
    detail = dict(
        DETAIL,
        custom_fields=[
            {"gid": "cf-target", "name": "Target date", "date_value": {"date": "2026-12-18"}}
        ],
    )
    monkeypatch.setattr(asana, "get_task_detail", lambda gid, opt_fields=None: detail)
    monkeypatch.setattr(asana, "get_stories", lambda gid: [])
    assert client.get("/tasks/t1", headers=AUTH).json()["target_date"] == "2026-12-18"


def test_patch_sets_and_clears_target_date(monkeypatch, fields):
    monkeypatch.setattr(asana, "get_task_detail", lambda gid, opt_fields=None: dict(DETAIL))
    sent = []
    monkeypatch.setattr(asana, "update_task", lambda gid, f: sent.append(f))
    monkeypatch.setattr("api.routers.tasks.task_index.refresh", lambda gid: None)
    assert (
        client.patch("/tasks/t1", headers=AUTH, json={"target_date": "2026-12-18"}).status_code
        == 200
    )
    client.patch("/tasks/t1", headers=AUTH, json={"target_date": None})
    assert sent == [
        {"custom_fields": {"cf-target": {"date": "2026-12-18"}}},
        {"custom_fields": {"cf-target": None}},
    ]


def test_create_with_target_date_sets_field_not_due_on(monkeypatch, fields):
    created = {}
    monkeypatch.setattr(
        asana,
        "create_task_from_fields",
        lambda f: created.update(f) or CreatedTask(gid="n1", permalink_url="u"),
    )
    monkeypatch.setattr(asana, "add_task_to_section", lambda *a: None)
    sent = []
    monkeypatch.setattr(asana, "update_task", lambda gid, f: sent.append((gid, f)))
    monkeypatch.setattr("api.routers.tasks.task_index.refresh", lambda gid: None)
    resp = client.post("/tasks", headers=AUTH, json={"name": "Do it", "target_date": "2026-12-18"})
    assert resp.status_code == 201
    assert "due_on" not in created
    assert sent == [("n1", {"custom_fields": {"cf-target": {"date": "2026-12-18"}}})]


def test_create_with_target_date_but_no_field_is_503_before_creating(monkeypatch, fields):
    def missing(name):
        raise RuntimeError(f"custom field {name!r} missing — run scripts/setup_custom_fields.py")

    monkeypatch.setattr(cf, "field_gid", missing)
    created = []
    monkeypatch.setattr(asana, "create_task_from_fields", lambda f: created.append(f))
    resp = client.post("/tasks", headers=AUTH, json={"name": "Do it", "target_date": "2026-12-18"})
    assert resp.status_code == 503 and created == []


def test_target_date_must_be_iso(monkeypatch, fields):
    resp = client.patch("/tasks/t1", headers=AUTH, json={"target_date": "next week"})
    assert resp.status_code == 422
