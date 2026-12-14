#!/usr/bin/env python3
"""Printable task sheet: boards and sections with story-point totals.

    print_tasks.py fetch  DIR [--board NAME ...] [--section NAME ...]
    print_tasks.py render DIR [--print] [--printer NAME]

`fetch` writes DIR/tasks.json and prints each task's notes, so the caller can
write DIR/bullets.json: {"<ref>": ["Why: ...", "Next: ..."]}. `render` joins the
two into DIR/tasks.pdf and refuses when a task that needs bullets has none.
Stdlib only; runs under macOS's python3 3.9."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path

API_BASE = "https://tasks-api.drolet.cloud"
BOARDS = ["Ben's Board", "Family"]
SECTION_ORDER = ["Today", "This Week", "Soon", "Inbox", "Someday"]
BUCKETS = ["next", "nudge", "snoozed", "excluded"]
SEARCH_LIMIT = 100
CHROME = os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
CSS = """
body{font:9.5pt/1.3 -apple-system,"Helvetica Neue",Arial,sans-serif;color:#1a1a1a;margin:0}
h1{font-size:16pt;margin:0 0 4px}
h1.board{font-size:15pt;margin:22px 0 4px;padding:3px 6px;background:#eee;border-left:4px solid #1a1a1a;break-after:avoid}
h2{font-size:11.5pt;border-bottom:1px solid #1a1a1a;padding-bottom:2px;margin:18px 0 6px;break-after:avoid}
.card{border-top:1px solid #ccc;padding:4px 0 3px;break-inside:avoid}
.head{display:flex;gap:8px;align-items:baseline;font-size:8.5pt;color:#555}
.rank{font-weight:700;color:#1a1a1a;min-width:34px;font-size:9.5pt}
.ref{font-family:Menlo,monospace}
.title{font-weight:600;margin:1px 0 2px 42px}
ul{margin:0 0 0 42px;padding-left:14px}
@page{size:letter;margin:0.5in}
"""


def task_refs(gids: list[str]) -> dict[str, str]:
    if not gids:
        return {}
    out = subprocess.run(["task-ref", *gids], capture_output=True, text=True, check=True).stdout
    return {gid: ref for ref, gid in (line.split("\t") for line in out.splitlines())}


def api(token: str, path: str, body: dict | None = None) -> dict:
    request = urllib.request.Request(
        API_BASE + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def build_row(task: dict, detail: dict, ranking: dict[str, dict]) -> dict:
    """One card. A parent takes its open subtasks' points and best rank, since
    the prioritizer excludes the parent itself."""
    own = ranking.get(task["task_gid"], {})
    subs = [
        {
            "name": s["name"],
            "points": ranking.get(s["task_gid"], {}).get("points"),
            "rank": ranking.get(s["task_gid"], {}).get("position"),
        }
        for s in detail.get("subtasks") or []
        if not s.get("completed")
    ]
    ranks = [s["rank"] for s in subs if s["rank"]]
    flags = []
    if subs:
        flags.append(f"{len(subs)} open subtask{'s' if len(subs) > 1 else ''}, points rolled up")
    if own.get("overcommitted"):
        flags.append("overcommitted")
    if own.get("stale"):
        flags.append(f"stale:{own.get('stale_reason')}")
    if own.get("waiting_on"):
        flags.append(f"waiting:{own['waiting_on']}")
    due = own.get("effective_due") or task.get("due_on")
    return {
        "gid": task["task_gid"],
        "name": task["name"],
        "board": task["project"],
        "section": task.get("section") or "(no section)",
        "due": f"{due}{'~' if own.get('soft') else ''}" if due else None,
        "points": sum(s["points"] or 0 for s in subs) if subs else own.get("points"),
        "rank": min(ranks) if ranks else own.get("position"),
        "flags": flags,
        "subs": subs,
    }


def safe_notes(text: str) -> str:
    """Email-derived descriptions carry label-action links with a live token."""
    return "\n".join(line for line in text.splitlines() if "token=" not in line)


def fetch(args: argparse.Namespace) -> None:
    token = subprocess.run(
        ["gcloud", "auth", "print-identity-token"], capture_output=True, text=True, check=True
    ).stdout.strip()
    ranking: dict[str, dict] = {}
    scored_at = None
    for bucket in BUCKETS:
        page = api(token, f"/ranking?bucket={bucket}&limit=500")
        scored_at = scored_at or page.get("scored_at")
        for t in page["tasks"]:
            ranking.setdefault(t["task_gid"], t)
    wanted = {s.lower() for s in args.section or []}
    rows, details = [], {}
    for board in args.board or BOARDS:
        found = api(token, "/search", {"project": board, "limit": SEARCH_LIMIT})["results"]
        if len(found) >= SEARCH_LIMIT:
            print(f"WARNING: {board} hit the {SEARCH_LIMIT}-task limit; list may be short")
        for t in found:
            if t.get("parent") or (wanted and (t.get("section") or "").lower() not in wanted):
                continue
            detail = api(token, f"/tasks/{t['task_gid']}")
            details[t["task_gid"]] = detail
            rows.append(build_row(t, detail, ranking))
    refs = task_refs([r["gid"] for r in rows])
    for r in rows:
        r["ref"] = refs[r["gid"]]
    args.dir.mkdir(parents=True, exist_ok=True)
    (args.dir / "tasks.json").write_text(json.dumps({"scored_at": scored_at, "rows": rows}))
    for r in rows:
        print(f"\n## {r['ref']} | {r['name']} | {r['board']}/{r['section']} | due {r['due']}")
        for s in r["subs"]:
            print(f"  open subtask: {s['name']} ({s['points'] or '?'}p)")
        print(safe_notes(details[r["gid"]].get("description") or "")[:1200])
        for c in (details[r["gid"]].get("comments") or [])[-3:]:
            text = safe_notes(c.get("text") or "")[:500]
            print(f"  comment {(c.get('created_at') or '')[:10]}: {text}")
    print(f"\n{len(rows)} tasks -> {args.dir / 'tasks.json'}")


def totals(rows: list[dict]) -> str:
    unpointed = sum(1 for r in rows if not r["points"])
    text = f"{sum(r['points'] or 0 for r in rows)} pts · {len(rows)} task{'s' if len(rows) != 1 else ''}"
    return text + (f" ({unpointed} unpointed)" if unpointed else "")


def missing_bullets(rows: list[dict], bullets: dict) -> list[str]:
    return [r["ref"] for r in rows if not r["subs"] and not bullets.get(r["ref"])]


def card(r: dict, bullets: list[str] | None) -> str:
    esc = html.escape
    if not bullets:
        subs = "; ".join(f"{s['name']} ({s['points'] or '?'}p)" for s in r["subs"])
        bullets = [f"Open: {subs}"]
    rank = f"#{r['rank']}" if r["rank"] else "—"
    points = f"{r['points']}p" if r["points"] else "—"
    title = " · ".join([r["name"], *([", ".join(r["flags"])] if r["flags"] else [])])
    items = "".join(f"<li>{esc(b)}</li>" for b in bullets)
    return (
        f'<div class="card"><div class="head"><span class="rank">{rank}</span>'
        f'<span class="ref">{r["ref"]}</span><span>due {r["due"] or "—"} · {points}</span></div>'
        f'<div class="title">{esc(title)}</div><ul>{items}</ul></div>'
    )


def build_html(data: dict, bullets: dict) -> str:
    rows = data["rows"]
    boards = list(dict.fromkeys(r["board"] for r in rows))
    scored = data.get("scored_at")
    when = datetime.fromisoformat(scored.replace("Z", "+00:00")).astimezone() if scored else None
    out = [f"<h1>{html.escape(' & '.join(boards))}</h1>"]
    stamp = f", ranked {when:%Y-%m-%d %H:%M}" if when else ""
    out.append(f"<p><strong>Printed {datetime.now():%Y-%m-%d}{stamp} · ~ = soft date</strong></p>")
    for board in boards:
        mine = [r for r in rows if r["board"] == board]
        out.append(f'<h1 class="board">{html.escape(board)} — {totals(mine)}</h1>')
        sections = sorted(
            dict.fromkeys(r["section"] for r in mine),
            key=lambda s: SECTION_ORDER.index(s) if s in SECTION_ORDER else len(SECTION_ORDER),
        )
        for section in sections:
            here = [r for r in mine if r["section"] == section]
            here.sort(key=lambda r: r["rank"] or 10**6)
            out.append(f"<h2>{html.escape(section)} — {totals(here)}</h2>")
            out += [card(r, bullets.get(r["ref"])) for r in here]
    return (
        f'<!doctype html><html><head><meta charset="utf-8"><title>Tasks</title>'
        f"<style>{CSS}</style></head><body>{''.join(out)}</body></html>"
    )


def send(pdf: Path, printer: str | None) -> None:
    cmd = ["lp", "-o", "media=Letter", "-t", "Tasks", *(["-d", printer] if printer else [])]
    out = subprocess.run([*cmd, str(pdf)], capture_output=True, text=True, check=True).stdout
    job = re.search(r"request id is (\S+)", out).group(1)
    for _ in range(30):
        time.sleep(2)
        queued = subprocess.run(["lpstat", "-o"], capture_output=True, text=True).stdout
        if job not in [line.split()[0] for line in queued.splitlines() if line.strip()]:
            print(f"job {job} left the queue")
            return
    raise SystemExit(f"job {job} is still queued after 60s; check `lpstat -p`")


def render(args: argparse.Namespace) -> None:
    data = json.loads((args.dir / "tasks.json").read_text())
    path = args.dir / "bullets.json"
    bullets = json.loads(path.read_text()) if path.exists() else {}
    if not data["rows"]:
        raise SystemExit("no tasks matched; nothing to print")
    if missing := missing_bullets(data["rows"], bullets):
        raise SystemExit(f"no bullets for: {' '.join(missing)}")
    page, pdf = (args.dir / "tasks.html").resolve(), (args.dir / "tasks.pdf").resolve()
    page.write_text(build_html(data, bullets))
    pdf.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory() as profile:
        subprocess.run(
            [
                CHROME,
                "--headless=new",
                "--disable-gpu",
                f"--user-data-dir={profile}",
                "--no-pdf-header-footer",
                f"--print-to-pdf={pdf}",
                page.as_uri(),
            ],
            capture_output=True,
            check=True,
            timeout=90,
        )
    if not pdf.exists():
        raise SystemExit("Chrome wrote no PDF")
    print(f"{pdf}\n{totals(data['rows'])}")
    if args.print:
        send(pdf, args.printer)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("dir", type=Path)
    f.add_argument("--board", action="append", help=f"repeatable; default {BOARDS}")
    f.add_argument("--section", action="append", help="repeatable; default every section")
    f.set_defaults(run=fetch)
    r = sub.add_parser("render")
    r.add_argument("dir", type=Path)
    r.add_argument("--print", action="store_true", help="send to the printer")
    r.add_argument("--printer", help="default: the system default printer")
    r.set_defaults(run=render)
    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
