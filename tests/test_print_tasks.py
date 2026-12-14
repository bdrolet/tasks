import importlib.util
from pathlib import Path

PATH = Path(__file__).parents[1] / ".claude/skills/printing-tasks/scripts/print_tasks.py"
spec = importlib.util.spec_from_file_location("print_tasks", PATH)
pt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pt)


def _task(gid="1", **kw):
    return {"task_gid": gid, "name": "Do <it>", "project": "Family", "section": "Soon", **kw}


def _row(ref="abc", **kw):
    row = pt.build_row(_task(), {}, {"1": {"position": 3, "points": 2}})
    return {**row, "ref": ref, **kw}


def test_parent_rolls_up_open_subtasks_only():
    detail = {
        "subtasks": [
            {"task_gid": "2", "name": "a", "completed": False},
            {"task_gid": "3", "name": "b", "completed": False},
            {"task_gid": "4", "name": "done", "completed": True},
        ]
    }
    ranking = {
        "1": {"position": 200, "points": 8},
        "2": {"position": 13, "points": 2},
        "3": {"position": 75, "points": 1},
        "4": {"position": 1, "points": 5},
    }
    row = pt.build_row(_task(), detail, ranking)
    assert (row["points"], row["rank"], len(row["subs"])) == (3, 13, 2)


def test_soft_due_is_marked_and_unranked_task_survives():
    soft = pt.build_row(_task(), {}, {"1": {"effective_due": "2026-12-24", "soft": True}})
    assert soft["due"] == "2026-12-24~"
    bare = pt.build_row(_task(due_on="2026-12-20"), {}, {})
    assert (bare["due"], bare["points"], bare["rank"]) == ("2026-12-20", None, None)


def test_missing_bullets_skips_parents():
    parent = _row("par", subs=[{"name": "s", "points": 1, "rank": 1}])
    assert pt.missing_bullets([_row("abc"), _row("def"), parent], {"abc": ["Why: x"]}) == ["def"]


def test_html_orders_sections_totals_and_escapes():
    rows = [_row("abc"), _row("def", section="Today", points=None)]
    page = pt.build_html({"rows": rows, "scored_at": None}, {"abc": ["Why: a & b"], "def": ["x"]})
    assert page.index("Today — 0 pts · 1 task (1 unpointed)") < page.index("Soon — 2 pts · 1 task")
    assert "Do &lt;it&gt;" in page and "a &amp; b" in page


def test_safe_notes_drops_token_links():
    assert pt.safe_notes("keep\nhttps://x/label?id=1&token=secret") == "keep"
