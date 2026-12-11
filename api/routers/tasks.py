import os
from datetime import date

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

import clients.asana as asana
import clients.pubsub as pubsub
from api.errors import translate_asana_errors
from api.routers.search import email_context, membership
from models.task_content import TaskContent
from services import custom_fields as cf
from services import recurrence, task_index, task_search
from services import tags as tags_service
from services.task_content import render_html_notes

router = APIRouter()


class Comment(BaseModel):
    gid: str
    text: str | None = None
    created_by: str | None = None
    created_at: str | None = None
    is_editable: bool | None = None


class TaskParent(BaseModel):
    gid: str
    name: str | None = None


class SubtaskSummary(BaseModel):
    task_gid: str
    name: str
    completed: bool = False
    due_on: str | None = None
    permalink_url: str | None = None


class DependencySummary(BaseModel):
    gid: str
    name: str | None = None
    completed: bool = False


class TaskDetail(BaseModel):
    task_gid: str
    name: str
    notes: str | None = None
    html_notes: str | None = None
    completed: bool = False
    due_on: str | None = None
    due_at: str | None = None
    created_at: str | None = None
    modified_at: str | None = None
    completed_at: str | None = None
    permalink_url: str | None = None
    project: str | None = None
    section: str | None = None
    tags: list[str] = []
    assignee: str | None = None
    comments: list[Comment] = []
    message_id: str | None = None
    category: str | None = None
    importance: str | None = None
    parent: TaskParent | None = None
    subtasks: list[SubtaskSummary] = []
    story_points: int | None = None
    started_at: str | None = None
    target_date: str | None = None  # "Target date" field: a soft date, never a deadline
    start_on: str | None = None
    dependencies: list[DependencySummary] = []
    dependents: list[DependencySummary] = []


class CreateTaskRequest(BaseModel):
    name: str = Field(min_length=1)
    priority: str | None = None  # "P0".."P3" — prefixes the title
    context: str | None = None
    key_points: list[str] = []
    links: list[tuple[str, str]] = []  # (url, label)
    action_items: list[tuple[str, str]] = []  # (label, url)
    project: str | None = None  # name or GID; default = configured tasks project
    section: str | None = None  # name or GID within the project
    due_on: str | None = None
    due_at: str | None = None
    tags: list[str] = []
    assignee: str | None = None  # "me", email, or GID — passed through to Asana
    parent: str | None = None  # task GID; when set, created as a subtask (no project/section)
    story_points: int | None = Field(default=None, ge=1)
    target_date: date | None = None  # Ben's soft date; due_on is for hard external deadlines


class CreatedTaskResponse(BaseModel):
    task_gid: str
    permalink_url: str


class UpdateTaskRequest(BaseModel):
    # Reject unknown fields rather than accepting them silently: a PATCH that
    # returns "updated" while quietly dropping the one field the caller cared
    # about is worse than a 422.
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    project: str | None = None  # name or GID; moves the task to that project
    priority: str | None = None  # requires name in the same request
    context: str | None = None
    key_points: list[str] = []
    links: list[tuple[str, str]] = []
    action_items: list[tuple[str, str]] = []
    completed: bool | None = None
    due_on: str | None = None  # explicit null clears
    due_at: str | None = None  # explicit null clears
    section: str | None = None
    add_tags: list[str] = []
    remove_tags: list[str] = []
    assignee: str | None = None  # explicit null unassigns
    story_points: int | None = Field(default=None, ge=1)
    started_at: str | None = None  # explicit null clears
    target_date: date | None = None  # explicit null clears
    add_dependencies: list[str] = []  # task GIDs this task is blocked by
    remove_dependencies: list[str] = []


def wrap_html_body(html: str) -> str:
    """Asana html_notes/html_text require a <body> root element."""
    return html if html.lstrip().startswith("<body>") else f"<body>{html}</body>"


_VALID_PRIORITIES = {"P0", "P1", "P2", "P3"}


# Manual/API title assembly. Follow the "Title" section of
# docs/task-content-standard.md (authoritative — doc wins): callers should pass a
# verb-first {verb} {object} name; this applies the [PX] prefix.
def _title(name: str, priority: str | None) -> str:
    if priority is None:
        return name
    if priority not in _VALID_PRIORITIES:
        raise HTTPException(status_code=400, detail=f"invalid priority: {priority}")
    return f"[{priority}] {name}"


def _validate_repeat_tags(tag_names: list[str]) -> None:
    """400 on a malformed repeat: tag rather than creating a dead one.

    tags_service.resolve_gids creates tags that do not exist, so an
    unvalidated `repeat:3months` becomes a real workspace tag that looks live
    in the UI and never fires."""
    for name in tag_names:
        if (
            name.strip().casefold().startswith(recurrence.TAG_PREFIX)
            and recurrence.parse(name) is None
        ):
            raise HTTPException(
                status_code=400,
                detail={
                    "error": f"malformed repeat tag: {name}",
                    "expected": "repeat:<count><unit>, unit one of d|w|mo|y "
                    "(e.g. repeat:10d, repeat:2w, repeat:3mo, repeat:1y)",
                },
            )


def _content_fields_set(body) -> bool:
    """True if any description-content field was provided in the request."""
    return bool(body.model_fields_set & {"context", "key_points", "links", "action_items"})


def _render_content(body) -> str:
    return render_html_notes(
        TaskContent(
            context=body.context,
            key_points=body.key_points,
            links=[tuple(pair) for pair in body.links],
            action_items=[tuple(pair) for pair in body.action_items],
        )
    )


def resolve_section(project_gid: str, ref: str) -> str:
    """Section ref (name or GID) → GID; 400 with candidates when unknown."""
    sections = asana.get_sections(project_gid)
    for s in sections:
        if s["gid"] == ref or s["name"].casefold() == ref.casefold():
            return s["gid"]
    raise HTTPException(
        status_code=400,
        detail={
            "error": f"unknown section: {ref}",
            "known_sections": [s["name"] for s in sections],
        },
    )


def _resolve_project_gid(ref: str | None) -> str:
    if ref is None:
        default = os.environ.get("ASANA_PROJECT_ID")
        if not default:
            raise HTTPException(
                status_code=400, detail="no project given and no default configured"
            )
        return default
    projects = asana.list_projects()
    project = task_search.resolve_project(projects, ref)
    if project is None:
        raise HTTPException(
            status_code=400,
            detail={
                "error": f"unknown project: {ref}",
                "known_projects": [p["name"] for p in projects],
            },
        )
    return project["gid"]


@router.get("/tasks/{gid}", response_model=TaskDetail)
def get_task(gid: str) -> TaskDetail:
    with translate_asana_errors():
        task = asana.get_task_detail(
            gid,
            opt_fields=asana.PRIORITIZE_OPT_FIELDS
            + ",dependencies.name,dependencies.completed,dependents.name,dependents.completed",
        )
        if task is None:
            raise HTTPException(status_code=404, detail=f"unknown task: {gid}")
        stories = asana.get_stories(gid)
        raw_subtasks = asana.get_subtasks(gid) if task.get("num_subtasks") else []

    project_name, section_name = membership(task)
    email = email_context([gid]).get(gid, {})
    comments = [
        Comment(
            gid=s["gid"],
            text=s.get("text"),
            created_by=(s.get("created_by") or {}).get("name"),
            created_at=s.get("created_at"),
            is_editable=s.get("is_editable"),
        )
        for s in stories
        if s.get("type") == "comment"
    ]
    points, started = cf.read(task)
    return TaskDetail(
        task_gid=task["gid"],
        name=task.get("name") or "",
        notes=task.get("notes"),
        html_notes=task.get("html_notes"),
        completed=bool(task.get("completed")),
        due_on=task.get("due_on"),
        due_at=task.get("due_at"),
        created_at=task.get("created_at"),
        modified_at=task.get("modified_at"),
        completed_at=task.get("completed_at"),
        permalink_url=task.get("permalink_url"),
        project=project_name,
        section=section_name,
        tags=[t["name"] for t in task.get("tags") or []],
        assignee=(task.get("assignee") or {}).get("name"),
        comments=comments,
        message_id=email.get("message_id"),
        category=email.get("category"),
        importance=email.get("importance"),
        parent=(
            TaskParent(gid=task["parent"]["gid"], name=task["parent"].get("name"))
            if task.get("parent")
            else None
        ),
        subtasks=[
            SubtaskSummary(
                task_gid=s["gid"],
                name=s.get("name") or "",
                completed=bool(s.get("completed")),
                due_on=s.get("due_on"),
                permalink_url=s.get("permalink_url"),
            )
            for s in raw_subtasks
        ],
        story_points=points,
        started_at=started.isoformat() if started else None,
        target_date=(t.isoformat() if (t := cf.read_target(task)) else None),
        start_on=task.get("start_on"),
        dependencies=[
            DependencySummary(gid=d["gid"], name=d.get("name"), completed=bool(d.get("completed")))
            for d in task.get("dependencies") or []
        ],
        dependents=[
            DependencySummary(gid=d["gid"], name=d.get("name"), completed=bool(d.get("completed")))
            for d in task.get("dependents") or []
        ],
    )


@router.post("/tasks", response_model=CreatedTaskResponse, status_code=201)
def create_task(body: CreateTaskRequest) -> CreatedTaskResponse:
    title = _title(body.name, body.priority)  # validates priority before any Asana I/O
    _validate_repeat_tags(body.tags)
    with translate_asana_errors():
        # Resolve the field before creating, so a missing one fails with no task made.
        target_gid: str | None = None
        if body.target_date is not None:
            try:
                target_gid = cf.field_gid(cf.TARGET_DATE)
            except RuntimeError as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc
        fields: dict = {
            "name": title,
            "html_notes": _render_content(body),
        }
        if body.due_on is not None:
            fields["due_on"] = body.due_on
        if body.due_at is not None:
            fields["due_at"] = body.due_at
        if body.assignee is not None:
            fields["assignee"] = body.assignee
        if body.tags:
            gids = tags_service.resolve_gids(body.tags)
            if gids:
                fields["tags"] = gids

        if body.parent is not None:
            # Subtask: belongs to its parent, not a project section.
            fields["parent"] = body.parent
            created = asana.create_task_from_fields(fields)
        else:
            project_gid = _resolve_project_gid(body.project)
            fields["projects"] = [project_gid]
            section_gid = resolve_section(project_gid, body.section) if body.section else None
            created = asana.create_task_from_fields(fields)
            if section_gid:
                asana.add_task_to_section(created.gid, section_gid)

        if body.story_points is not None:
            cf.set_story_points(created.gid, body.story_points)
        if target_gid is not None:
            asana.update_task(
                created.gid, {"custom_fields": {target_gid: cf.date_value(body.target_date)}}
            )
    task_index.refresh(created.gid)
    pubsub.publish_task_changed(created.gid, "api")

    return CreatedTaskResponse(task_gid=created.gid, permalink_url=created.permalink_url)


@router.patch("/tasks/{gid}")
def patch_task(gid: str, body: UpdateTaskRequest) -> dict:
    if body.priority is not None and body.name is None:
        raise HTTPException(status_code=400, detail="priority requires name in the same request")
    _validate_repeat_tags(body.add_tags)
    if gid in body.add_dependencies or gid in body.remove_dependencies:
        raise HTTPException(status_code=400, detail="a task cannot depend on itself")

    with translate_asana_errors():
        # Resolve the custom-field gids before any mutation, so a missing
        # field fails cleanly instead of after the name/section/tag writes.
        field_gids: dict[str, str] = {}
        try:
            for name, key in (
                (cf.STORY_POINTS, "story_points"),
                (cf.STARTED_AT, "started_at"),
                (cf.TARGET_DATE, "target_date"),
            ):
                if key in body.model_fields_set:
                    field_gids[key] = cf.field_gid(name)
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        task = asana.get_task_detail(gid)
        if task is None:
            raise HTTPException(status_code=404, detail=f"unknown task: {gid}")

        fields: dict = {}
        if body.name is not None:
            fields["name"] = _title(body.name, body.priority)
        if _content_fields_set(body):
            fields["html_notes"] = _render_content(body)
        if body.completed is not None:
            fields["completed"] = body.completed
        # Nullable fields: explicit null in the request body clears the value.
        for field in ("due_on", "due_at", "assignee"):
            if field in body.model_fields_set:
                fields[field] = getattr(body, field)
        if fields:
            asana.update_task(gid, fields)

        memberships = task.get("memberships") or []
        if body.project:
            if task.get("parent"):
                raise HTTPException(
                    status_code=400,
                    detail="subtasks belong to their parent, not a project — cannot move",
                )
            target_gid = _resolve_project_gid(body.project)
            # Add first, then drop the old memberships: a task briefly in two
            # projects is recoverable, a task in none is orphaned.
            asana.add_task_to_project(
                gid,
                target_gid,
                resolve_section(target_gid, body.section) if body.section else None,
            )
            for m in memberships:
                current_gid = (m.get("project") or {}).get("gid")
                if current_gid and current_gid != target_gid:
                    asana.remove_task_from_project(gid, current_gid)
        elif body.section:
            project_gid = (memberships[0].get("project") or {}).get("gid") if memberships else None
            if not project_gid:
                raise HTTPException(
                    status_code=400, detail="task is in no project — cannot move sections"
                )
            asana.add_task_to_section(gid, resolve_section(project_gid, body.section))

        if body.add_tags:
            for tag_gid in tags_service.resolve_gids(body.add_tags):
                asana.add_tag(gid, tag_gid)
        if body.remove_tags:
            current: dict[str, str] = {
                (t.get("name") or "").casefold(): t["gid"] for t in task.get("tags") or []
            }
            for name in body.remove_tags:
                tag_gid_opt = current.get(name.casefold())
                if tag_gid_opt:  # unknown removes are ignored (idempotent)
                    asana.remove_tag(gid, tag_gid_opt)

        if body.add_dependencies:
            asana.add_dependencies(gid, body.add_dependencies)
        if body.remove_dependencies:
            asana.remove_dependencies(gid, body.remove_dependencies)

        custom: dict = {}
        if "story_points" in field_gids:
            custom[field_gids["story_points"]] = body.story_points
        if "started_at" in field_gids:
            custom[field_gids["started_at"]] = cf.date_value(body.started_at)
        if "target_date" in field_gids:
            custom[field_gids["target_date"]] = cf.date_value(body.target_date)
        if custom:
            asana.update_task(gid, {"custom_fields": custom})
    task_index.refresh(gid)
    pubsub.publish_task_changed(gid, "api")
    # Each dependency's `dependents` changed too, which feeds its unblock bonus.
    for dep_gid in dict.fromkeys([*body.add_dependencies, *body.remove_dependencies]):
        pubsub.publish_task_changed(dep_gid, "api")

    return {"status": "updated", "task_gid": gid}
