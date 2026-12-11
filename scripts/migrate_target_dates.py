#!/usr/bin/env python3
"""Move Ben's soft dates from the prioritizer override to the Asana "Target date" field.

Hard-due-dates-only spec, D3. Until 2026-12-11 a target Ben set lived in the
`due_date_inferred` override on `task_overrides`; it now lives in the "Target
date" custom field. For every override carrying that key this copies the date
onto the task's field, then clears the override (audited, source `migration`).

Run once, after scripts/setup_custom_fields.py has attached the field:

  (set -a; source .env; set +a; .venv/bin/python scripts/migrate_target_dates.py)          # dry run
  (set -a; source .env; set +a; .venv/bin/python scripts/migrate_target_dates.py --apply)  # writes

Heavy imports stay inside main() so tests can import `decide` by file path.
"""

import argparse
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

KEY = "due_date_inferred"


def decide(soft: str, task: dict | None, current: date | None) -> str:
    """What to do with one override: `move` (set the field, clear the
    override), `clear` (the field already holds that date), `skip:<why>` (leave
    both alone and report)."""
    if task is None:
        return "skip:task not found"
    if task.get("completed"):
        return "skip:completed"
    try:
        want = date.fromisoformat(str(soft))
    except ValueError:
        return "skip:unparseable override date"
    if current == want:
        return "clear"
    if current is not None:
        return f"skip:field already holds {current.isoformat()}"
    return "move"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="write (default: dry run)")
    args = parser.parse_args()

    import clients.asana as asana
    import clients.pubsub as pubsub
    from clients.db import get_conn
    from repo import prioritize as repo
    from services import custom_fields as cf

    if args.apply:
        cf.field_gid(cf.TARGET_DATE)  # RuntimeError naming setup_custom_fields.py if missing
    with get_conn() as conn:
        rows = {g: o for g, o in repo.list_overrides(conn).items() if o.fields.get(KEY)}
        print(f"{len(rows)} override(s) carry {KEY}")
        for gid, o in sorted(rows.items()):
            soft = o.fields[KEY]
            task = asana.get_task_detail(gid)
            action = decide(soft, task or None, cf.read_target(task or {}))
            name = (task or {}).get("name") or "?"
            print(f"{gid}\t{soft}\t{action}\t{name}")
            if not args.apply or action.startswith("skip:"):
                continue
            if action == "move":
                cf.set_target_date(gid, soft)
            repo.merge_overrides(conn, gid, {KEY: None}, source="migration")
            conn.commit()
            try:
                pubsub.publish_task_changed(gid, "migration")
            except Exception as exc:  # noqa: BLE001 — the day-changed tick rescores anyway
                print(f"  rescore publish failed: {exc}")
    if not args.apply:
        print("dry run: nothing written (pass --apply)")


if __name__ == "__main__":
    main()
