"""The "do next" scorer — pure: no I/O, no clock, no config file read.
handlers/prioritize.py feeds it facts from the DB; api/routers/next.py reruns
select() from stored components. Every constant comes from Config.
Design: docs/superpowers/specs/2026-09-23-next-prioritizer-design.md"""

import math
import re
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from models.prioritize import Enrichment, Overrides, ScoredSet, ScoredTask, Stats, TaskFacts
from models.strategy import Strategy
from services.due_digest import LOCAL_TZ
from services.prioritize_config import Config

_PRIORITY_RE = re.compile(r"^\[P([0-3])\]")
_TAG_FIELDS = ("waiting", "energy", "impact", "role")
ROLE_RANK = {"path": 3, "derisk": 2, "support": 1}
IMPACTS = ("low", "medium", "high")
ENERGIES = ("deep", "shallow")


def parse_priority(name: str) -> str | None:
    m = _PRIORITY_RE.match(name or "")
    return f"P{m.group(1)}" if m else None


@dataclass(frozen=True)
class Effective:
    points: int
    points_source: str  # field | estimate | default
    points_confidence: str
    waiting_on: str | None
    waiting_source: str  # tag | override | model | none
    due_date_inferred: date | None
    due_date_inferred_confidence: str
    impact: str
    energy: str
    serves: tuple[str, ...] = ()
    role: str | None = None
    necessity_source: str = "default"  # tag | override | model | default
    necessity_confidence: str = "low"


def _serves_tags(tags: tuple[str, ...]) -> tuple[str, ...]:
    out = []
    for tag in tags:
        key, sep, value = tag.partition(":")
        if sep and key.strip().casefold() == "serves" and value.strip():
            out.append(value.strip())
    return tuple(out)


def _tag_values(tags: tuple[str, ...]) -> dict[str, str]:
    out: dict[str, str] = {}
    for tag in tags:
        key, sep, value = tag.partition(":")
        key, value = key.strip().casefold(), value.strip()
        if sep and key in _TAG_FIELDS and value:
            out[key] = value
    return out


def effective(
    facts: TaskFacts,
    enrichment: Enrichment,
    overrides: Overrides,
    config: Config,
    strategy: Strategy = Strategy.EMPTY,
) -> Effective:
    """tag > override > model > default, per field. A wait also records its
    source: a model wait at low confidence is no wait at all, and an override
    of "" is an explicit "not waiting" that only a tag outranks."""
    tags = _tag_values(facts.tags)
    o = overrides.fields

    def pick(tag_key: str, field: str, model_value, valid=None):
        for value in (tags.get(tag_key), o.get(field)):
            if value is not None and (valid is None or value in valid):
                return value
        return model_value

    if facts.story_points is not None:
        points, source, conf = facts.story_points, "field", "high"
    elif o.get("story_points") is not None:
        points, source, conf = int(o["story_points"]), "field", "high"
    elif facts.points_estimated is not None:
        points, source, conf = facts.points_estimated, "estimate", enrichment.points_confidence
    elif enrichment.story_points_suggested is not None:
        points, source, conf = (
            enrichment.story_points_suggested,
            "estimate",
            enrichment.points_confidence,
        )
    else:
        points, source, conf = config.default_points, "default", "low"

    inferred = o.get("due_date_inferred", enrichment.due_date_inferred)
    if isinstance(inferred, str):
        try:
            inferred = date.fromisoformat(inferred)
        except ValueError:
            inferred = None
    inferred_conf = (
        "high"
        if "due_date_inferred" in o and o["due_date_inferred"]
        else enrichment.due_date_inferred_confidence
    )
    known = {g.id for g in strategy.goals}
    tag_serves = tuple(s for s in _serves_tags(facts.tags) if s in known)
    tag_role = tags.get("role") if tags.get("role") in ROLE_RANK else None
    role: str | None
    if _serves_tags(facts.tags) or tag_role:
        serves, role, nsource = tag_serves, tag_role or "support", "tag"
    elif o.get("serves") is not None:
        serves = tuple(s for s in o["serves"] if s in known)
        role = o.get("role") if o.get("role") in ROLE_RANK else "support"
        nsource = "override"
    elif enrichment.serves:
        # A low-confidence model judgment is a suggestion for grooming, not
        # an attachment; only medium/high counts toward the effective serves.
        ok = (
            [s for s in enrichment.serves if s.goal in known]
            if enrichment.necessity_confidence in ("medium", "high")
            else []
        )
        serves = tuple(s.goal for s in ok)
        role = max((s.role for s in ok), key=lambda r: ROLE_RANK[r], default=None)
        nsource = "model"
    else:
        serves, role = (), None
        nsource = "model" if not enrichment.unenriched else "default"
    if not strategy.goals:
        serves, role, nsource = (), None, "default"
    waiting_on: str | None
    if tags.get("waiting"):
        waiting_on, waiting_source = tags["waiting"], "tag"
    elif o.get("waiting_on") is not None:
        waiting_on, waiting_source = (o["waiting_on"] or None), "override"
    elif enrichment.waiting_on and enrichment.waiting_confidence != "low":
        waiting_on, waiting_source = enrichment.waiting_on, "model"
    else:
        waiting_on, waiting_source = None, "none"

    return Effective(
        serves=serves,
        role=role,
        necessity_source=nsource,
        necessity_confidence=enrichment.necessity_confidence,
        points=points,
        points_source=source,
        points_confidence=conf,
        waiting_on=waiting_on,
        waiting_source=waiting_source,
        due_date_inferred=inferred,
        due_date_inferred_confidence=inferred_conf,
        impact=pick("impact", "impact", enrichment.impact, IMPACTS),
        energy=pick("energy", "energy", enrichment.energy, ENERGIES),
    )


def necessity(eff: Effective, strategy: Strategy, config: Config) -> tuple[float, bool]:
    """(N, grooming). Unattached when nothing known is served; grooming when
    the judgment is uncertain or a tag names an unknown goal."""
    if not strategy.goals or not eff.serves:
        uncertain = (
            eff.necessity_source in ("model", "default") and eff.necessity_confidence == "low"
        )
        groomed = uncertain or (eff.necessity_source == "tag")  # a tag with no known goal
        return config.necessity_unattached, groomed
    role_factor = config.necessity_role[eff.role or "support"]
    weight = max(g.weight for g in (strategy.get(s) for s in eff.serves) if g)
    return weight * role_factor, False


def effective_weights(config: Config) -> dict[str, float]:
    """flag mode: drop the necessity term and divide the rest by (1 - w),
    which recovers the pre-strategy weights to the digit (spec D6)."""
    w = dict(config.weights)
    n = w.pop("necessity", 0.0)
    if config.necessity_mode == "flag":
        return {k: v / (1.0 - n) for k, v in w.items()} | {"necessity": 0.0}
    return config.weights if "necessity" in config.weights else {**config.weights, "necessity": 0.0}


def _local_date(ts: datetime) -> date:
    return ts.astimezone(ZoneInfo(LOCAL_TZ)).date()


def _goal_due(eff: Effective, strategy: Strategy) -> date | None:
    """Nearest outcome-goal horizon among the goals a path/derisk task serves."""
    if eff.role not in ("path", "derisk"):
        return None
    dues = [
        g.horizon
        for g in (strategy.get(s) for s in eff.serves)
        if g and g.kind == "outcome" and g.horizon
    ]
    return min(dues) if dues else None


def _effective_due(
    facts: TaskFacts,
    eff: Effective,
    config: Config,
    ancestors: list[tuple[str, "_State"]],
    strategy: Strategy = Strategy.EMPTY,
) -> tuple[date | None, str, str | None]:
    """(date, source, from): hard due_on; else the nearest ancestor's hard
    due_on, still "hard" (D16 — the parent's deadline binds the work under
    it); else the task's own "Target date" field, soft and never inherited
    (hard-due-dates-only spec D1); else a medium/high-confidence inferred date; else the horizon
    created_at + horizon[priority]; else none. `from` names the ancestor
    whose date was taken, else None."""
    if facts.due_on:
        return facts.due_on, "hard", None
    for gid, st in ancestors:
        if st.due_on:
            return st.due_on, "hard", gid
    if facts.target_date:
        return facts.target_date, "target", None
    if eff.due_date_inferred and eff.due_date_inferred_confidence in ("medium", "high"):
        return eff.due_date_inferred, "inferred", None
    horizon = config.horizon_days.get(facts.priority or config.default_priority)
    prio_due = (
        _local_date(facts.created_at) + timedelta(days=horizon) if horizon is not None else None
    )
    goal_due = _goal_due(eff, strategy)
    # Flag mode reproduces the pre-strategy ranking exactly (spec D6), so the
    # goal horizon only becomes a due date outside it.
    if goal_due and config.necessity_mode != "flag":
        if prio_due is None or goal_due < prio_due:
            return goal_due, "goal_horizon", None
    if prio_due is None:
        return None, "none", None
    return prio_due, "horizon", None


MAX_SUBTASK_DEPTH = 3


@dataclass(frozen=True)
class _State:
    """A task's OWN inheritable state (D16)."""

    snoozed: bool
    blocked: bool
    waiting_on: str | None
    waiting_source: str  # tag | override | model | none
    completed: bool
    due_on: date | None


@dataclass(frozen=True)
class _Bucketed:
    bucket: str
    pinned_despite: str | None
    inherited: dict | None  # {"state": ..., "from": ancestor gid} when inheritance decided
    waiting_on: str | None  # effective, after inheritance
    waiting_source: str  # effective, after inheritance


def _own_state(
    facts: TaskFacts, eff: Effective, ov: Overrides, open_gids: set[str], today: date
) -> _State:
    return _State(
        snoozed=bool(ov.snooze_until and ov.snooze_until > today),
        blocked=any(d in open_gids for d in facts.dependencies),
        waiting_on=eff.waiting_on,
        waiting_source=eff.waiting_source,
        completed=facts.completed,
        due_on=facts.due_on,
    )


def _ancestors(
    gid: str, parent_of: dict[str, str | None], states: dict[str, _State]
) -> list[tuple[str, _State]]:
    """(gid, state) nearest-first, at most MAX_SUBTASK_DEPTH levels, stopping
    at the first ancestor with no row in the set or that is completed — a
    done parent's leftover snooze, wait or dependency binds nothing."""
    out: list[tuple[str, _State]] = []
    cur = parent_of.get(gid)
    while cur and len(out) < MAX_SUBTASK_DEPTH and cur in states and not states[cur].completed:
        out.append((cur, states[cur]))
        cur = parent_of.get(cur)
    return out


def _bucket(
    facts: TaskFacts,
    own: _State,
    ov: Overrides,
    ancestors: list[tuple[str, _State]],
    config: Config,
) -> _Bucketed:
    """Order: completed, snoozed (own, then inherited), excluded project,
    blocked (own, then inherited), parent, waiting. For waiting, a hand-set
    (tag or override) wait beats a model wait at any level and the nearer
    hand-set wait wins: an own tag/override decides outright (a "" override
    means not waiting and stops the walk); otherwise the nearest hand-set
    ancestor wait; otherwise the task's own model wait. A model's guess
    about a parent never inherits. A pin overrides only the last three, own
    or inherited (D15, D16)."""
    waiting_on, waiting_source = own.waiting_on, own.waiting_source

    def first(attr: str) -> str | None:
        return next((gid for gid, st in ancestors if getattr(st, attr)), None)

    def first_hand_set_wait() -> str | None:
        return next(
            (
                gid
                for gid, st in ancestors
                if st.waiting_on and st.waiting_source in ("tag", "override")
            ),
            None,
        )

    if facts.completed:
        return _Bucketed("excluded:completed", None, None, waiting_on, waiting_source)
    if own.snoozed:
        return _Bucketed("snoozed", None, None, waiting_on, waiting_source)
    if src := first("snoozed"):
        return _Bucketed(
            "snoozed", None, {"state": "snoozed", "from": src}, waiting_on, waiting_source
        )
    if facts.project_name in config.excluded_projects:
        return _Bucketed("excluded:project", None, None, waiting_on, waiting_source)
    if any(tag in config.excluded_tags for tag in facts.tags):
        return _Bucketed("excluded:tag", None, None, waiting_on, waiting_source)
    reason, inherited = None, None
    if own.blocked:
        reason = "blocked"
    elif src := first("blocked"):
        reason, inherited = "blocked", {"state": "blocked", "from": src}
    elif facts.num_open_subtasks > 0:
        reason = "parent"
    elif own.waiting_source in ("tag", "override"):
        # An own hand-set answer wins outright — including a "" override,
        # which says "not waiting" and stops the ancestor walk.
        if own.waiting_on:
            reason = "waiting"
    elif src := first_hand_set_wait():
        # A hand-set ancestor wait beats this task's own model guess.
        reason, inherited = "waiting", {"state": "waiting", "from": src}
        waiting_on = dict(ancestors)[src].waiting_on
        waiting_source = dict(ancestors)[src].waiting_source
    elif own.waiting_on:
        reason = "waiting"
    if reason is None:
        return _Bucketed("next", None, None, waiting_on, waiting_source)
    if ov.pinned_rank is not None:
        return _Bucketed("next", reason, inherited, waiting_on, waiting_source)
    bucket = "nudge" if reason == "waiting" else f"excluded:{reason}"
    return _Bucketed(bucket, None, inherited, waiting_on, waiting_source)


def _sigmoid(x: float) -> float:
    """Numerically safe logistic function: ``math.exp`` overflows past ~709,
    which a due date two years out reaches, so saturate instead of raising."""
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    e = math.exp(x)
    return e / (1.0 + e)


def score_set(
    facts: list[TaskFacts],
    enrichments: dict[str, Enrichment],
    overrides: dict[str, Overrides],
    stats: dict[str, Stats],
    config: Config,
    today: date,
    project_last_offered: dict[str, date] | None = None,
    *,
    strategy: Strategy = Strategy.EMPTY,
    below_the_line: frozenset[str] = frozenset(),
) -> ScoredSet:
    """`project_last_offered` maps project name -> the last day one of its
    tasks was in a daily pick; a project absent from it has never been
    offered and gets the full starvation boost (D14)."""
    last_offered = project_last_offered or {}
    open_gids = {f.gid for f in facts if not f.completed}
    # A parent's stored num_open_subtasks is only refreshed when the parent
    # itself is gathered; a subtask completing moves only the subtask's row.
    # Where any subtask row exists for a parent, the rows are the truth.
    children_seen: set[str] = set()
    open_children: dict[str, int] = {}
    for f in facts:
        if f.parent_gid:
            children_seen.add(f.parent_gid)
            if not f.completed:
                open_children[f.parent_gid] = open_children.get(f.parent_gid, 0) + 1
    tasks: list[ScoredTask] = []
    pending: list[tuple[TaskFacts, Effective, ScoredTask, date | None, str]] = []

    prepared: list[tuple[TaskFacts, Enrichment, Overrides, Effective]] = []
    for f in facts:
        if f.gid in children_seen:
            f = replace(f, num_open_subtasks=open_children.get(f.gid, 0))
        e = enrichments.get(f.gid, Enrichment.DEFAULT)
        ov = overrides.get(f.gid, Overrides.NONE)
        prepared.append((f, e, ov, effective(f, e, ov, config, strategy)))
    # D16: a subtask inherits snoozed / blocked / waiting, and a hard due
    # date when it has none of its own, from its ancestors.
    parent_of = {f.gid: f.parent_gid for f in facts}
    states = {f.gid: _own_state(f, eff, ov, open_gids, today) for f, _, ov, eff in prepared}

    for f, e, ov, eff in prepared:
        ancestors = _ancestors(f.gid, parent_of, states)
        bk = _bucket(f, states[f.gid], ov, ancestors, config)
        bucket, despite = bk.bucket, bk.pinned_despite
        if (bk.waiting_on, bk.waiting_source) != (eff.waiting_on, eff.waiting_source):
            eff = replace(eff, waiting_on=bk.waiting_on, waiting_source=bk.waiting_source)
        n_val, grooming = necessity(eff, strategy, config)
        confident_none = (
            strategy.goals
            and not eff.serves
            and not e.serves  # the model actually said "none", not unknown goals
            and eff.necessity_source == "model"
            and eff.necessity_confidence in ("medium", "high")
        )
        if eff.necessity_source == "model" and not eff.serves and e.serves:
            grooming = True  # the model named goals, none of them known
        if confident_none and bucket == "next" and config.necessity_mode == "suppress":
            if ov.pinned_rank is not None:
                despite = despite or "stop_doing"
            else:
                bucket = "stop_doing"
        known = {g.id for g in strategy.goals}
        due, source, due_from = _effective_due(f, eff, config, ancestors, strategy)
        effort = eff.points / config.points_per_day
        if eff.points_source != "field" and eff.points_confidence == "low":
            effort *= config.low_confidence_multiplier
        # A model's guess may not hide a hard deadline: inside the slack
        # window the task comes back to `next`, wait kept and flagged. A tag
        # or override wait is an instruction and holds. Raw slack here — the
        # task was outside the EDF queue when it was bucketed. A date already
        # past is a stale nudge, not an imminent deadline: it stays put.
        released = None
        if bucket == "nudge" and eff.waiting_source == "model" and source == "hard" and due:
            raw_slack = (due - today).days - effort
            if raw_slack <= config.hard_due_slack_days and (due - today).days >= 0:
                bucket = "next"
                released = {"waiting_on": eff.waiting_on, "slack": raw_slack}
        days_stale = max(0, (today - _local_date(f.modified_at)).days)
        offered = last_offered.get(f.project_name or "")
        days_offered = (today - offered).days if offered is not None else None
        boost = (
            config.starvation_max_boost
            if days_offered is None
            else min(
                config.starvation_max_boost,
                config.starvation_boost_per_day * max(0, days_offered),
            )
        )
        t = ScoredTask(
            gid=f.gid,
            bucket=bucket,
            score=None,
            position=0,
            rank=None,
            components={
                "priority": f.priority or config.default_priority,
                "points": eff.points,
                "points_source": eff.points_source,
                "points_confidence": eff.points_confidence,
                "effort_days": effort,
                "effective_due": due.isoformat() if due else None,
                "due_source": source,
                "due_from": due_from,
                "soft": source != "hard",
                "days_until_due": (due - today).days if due else None,
                "days_stale": days_stale,
                "impact": eff.impact,
                "energy": eff.energy,
                "waiting_on": eff.waiting_on,
                "waiting_source": eff.waiting_source,
                "waiting_confidence": (
                    e.waiting_confidence if eff.waiting_source == "model" else None
                ),
                "unenriched": e.unenriched,
                "reason": e.reason,
                "override": {
                    "pinned_rank": ov.pinned_rank,
                    "snooze_until": ov.snooze_until.isoformat() if ov.snooze_until else None,
                    "fields": sorted(ov.fields),
                },
                "pinned_despite": despite,
                "inherited": bk.inherited,
                "wait_released": released,
                "starvation_boost": boost,
                "days_since_project_offered": days_offered,
                "necessity": n_val,
                "N": n_val,
                "serves": list(eff.serves),
                "serves_suggested": [s.goal for s in e.serves if s.goal in known],
                "role": eff.role,
                "necessity_source": eff.necessity_source,
                "necessity_confidence": eff.necessity_confidence,
                "grooming": grooming,
                "confident_none": bool(confident_none),
                "below_the_line": bool(
                    config.necessity_mode != "flag"
                    and eff.role in ("path", "derisk")
                    and any(s in below_the_line for s in eff.serves)
                ),
                "goal_horizon": (gd.isoformat() if (gd := _goal_due(eff, strategy)) else None),
            },
            project_name=f.project_name,
            points=eff.points,
            energy=eff.energy,
            pinned_rank=ov.pinned_rank,
        )
        tasks.append(t)
        pending.append((f, eff, t, due, source))

    # Feasibility (D13): earliest-deadline-first over actionable HARD dates
    # only. A horizon or inferred date is a nudge toward urgency, not a
    # commitment; queueing them made nearly everything "overcommitted".
    for f, eff, t, due, source in pending:
        c = t.components
        c["simulated_start"] = None
        c["slack"] = c["effective_slack"] = (
            c["days_until_due"] - c["effort_days"] if due is not None else None
        )
    hard = [p for p in pending if p[2].bucket == "next" and p[4] == "hard"]
    hard.sort(key=lambda p: p[3] or date.max)
    cursor = 0.0
    for f, eff, t, due, source in hard:
        c = t.components
        c["simulated_start"] = cursor
        c["effective_slack"] = c["days_until_due"] - (cursor + c["effort_days"])
        t.overcommitted = c["effective_slack"] < 0
        cursor += c["effort_days"]

    caps = {
        "target": config.soft_cap_inferred,
        "inferred": config.soft_cap_inferred,
        "horizon": config.soft_cap_horizon,
        "goal_horizon": config.soft_cap_horizon,
    }
    # Score every non-completed task so nudge/excluded rows are explainable too.
    for f, eff, t, due, source in pending:
        if t.bucket == "excluded:completed":
            continue
        c = t.components
        p_weight = config.priority_weight.get(
            c["priority"], config.priority_weight[config.default_priority]
        )
        if due is None:
            u = config.no_due_urgency
        else:
            # effective_slack is the EDF result for hard dates in the pass and
            # raw slack for everything else.
            eslack = c["effective_slack"]
            u = _sigmoid(-config.urgency_k * (eslack - config.urgency_s0))
            if source in caps:
                u = min(u, caps[source])
        a = min(1.0, c["days_stale"] / config.stale_days)
        cat = config.category_weight.get(f.project_name or "", config.default_category_weight)
        i = config.impact_weight[eff.impact]
        open_dependents = sum(1 for d in f.dependents if d in open_gids)
        b = min(1.0, config.unblock_per_task * open_dependents)
        w = effective_weights(config)
        cod = (
            w["priority"] * p_weight
            + w["urgency"] * u
            + w["impact"] * i
            + w["unblock"] * b
            + w["aging"] * a
            + w["category"] * cat
            + w["necessity"] * c["N"]
        )
        if c["below_the_line"] and config.necessity_mode != "flag":
            cod *= config.below_the_line_boost
        c.update({"P": p_weight, "U": u, "A": a, "C": cat, "I": i, "B": b, "cost_of_delay": cod})
        t.score = cod / max(c["effort_days"], config.min_effort_days)

        if t.bucket in ("next", "nudge"):
            deferred = stats.get(f.gid, Stats.NONE).times_deferred
            if c["priority"] in ("P2", "P3") and c["days_stale"] > config.stale_after_days:
                t.stale, t.stale_reason = True, "aged"
            elif deferred >= config.deferred_limit:
                t.stale, t.stale_reason = True, "deferred"
            elif source in ("target", "inferred") and due is not None and due < today:
                t.stale, t.stale_reason = True, "soft_due_passed"

    # Positions: the next list with pins at their pinned_rank (the same
    # placement select() uses), then everything else by score. Ranks: the
    # default selection.
    nxt = [t for t in tasks if t.bucket == "next"]
    rest = [t for t in tasks if t.bucket != "next"]
    unpinned = sorted((t for t in nxt if t.pinned_rank is None), key=lambda t: -(t.score or 0))
    ordered_next = _place_pins(unpinned, _sorted_pins(nxt))
    rest.sort(key=lambda t: -(t.score or 0))
    for pos, t in enumerate([*ordered_next, *rest], start=1):
        t.position = pos
    for rank, t in enumerate(select(ordered_next, config), start=1):
        t.rank = rank
    return ScoredSet(today=today, tasks=ordered_next + rest)


def select(
    candidates: list[ScoredTask], config: Config, *, n: int | None = None, energy: str | None = None
) -> list[ScoredTask]:
    """Must-dos first, then a greedy fill; pins inserted at their rank
    afterwards and count toward neither n nor capacity (P5).

    Must-dos are hard-dated tasks whose effective_slack is within
    hard_due_slack_days (overdue included), in _order_musts order: the
    ones that can still finish by their due day, then the late ones by
    cost of delay. They are placed whatever n, energy or diversity say, but
    only while the day has capacity, and they count as a pick of their
    project. The fill ranks by score * (1 + starvation_boost) * energy
    factor, with the same-project diversity haircut after every pick, and
    stops at n total picks or a full day. Reads only ScoredTask fields and
    components, so api/routers/next.py re-selects stored rows identically."""
    n = n or config.default_n
    pool = {t.gid: t for t in candidates if t.pinned_rank is None and t.score is not None}
    must = _order_musts([t for t in pool.values() if _is_must(t, config)], config)
    adjusted = {
        gid: (t.score or 0)
        * (1.0 + float(t.components.get("starvation_boost") or 0.0))
        * (config.energy_penalty if energy and t.energy != energy else 1.0)
        for gid, t in pool.items()
    }
    picked: list[ScoredTask] = []
    used = 0.0

    def take(t: ScoredTask) -> None:
        nonlocal used
        del pool[t.gid]
        picked.append(t)
        used += t.points
        for g, other in pool.items():
            if other.project_name == t.project_name:
                adjusted[g] *= config.diversity_penalty

    for t in must:
        if used >= config.points_per_day:
            break
        take(t)
    while pool and len(picked) < n and used < config.points_per_day:
        take(pool[max(pool, key=lambda g: adjusted[g])])
    return _place_pins(picked, _sorted_pins(candidates))


def _order_musts(musts: list[ScoredTask], config: Config) -> list[ScoredTask]:
    """On-time tier, then late tier.

    The on-time tier is built earliest-deadline-first (ties by cost of
    delay) with a running cursor of effort: a task is on time when it would
    finish by the end of its due day. When a task would be late, the lowest
    cost-of-delay task among the set plus the newcomer is dropped until the
    newcomer fits or is itself the one dropped — so a statutory deadline
    displaces a blog draft rather than the other way round. Dropping an
    earlier task never makes a later one late. Overdue tasks can never be on
    time. The late tier is everything else by cost of delay: once the cliff
    has passed, only how much being later hurts distinguishes them."""

    def cod(t: ScoredTask) -> float:
        v = t.components.get("cost_of_delay")
        return float(v if v is not None else (t.score or 0.0))

    def effort(t: ScoredTask) -> float:
        v = t.components.get("effort_days")
        return float(v if v is not None else t.points / config.points_per_day)

    def due(t: ScoredTask) -> float:
        return float(t.components.get("days_until_due") or 0)

    on_time: list[ScoredTask] = []
    late: list[ScoredTask] = []
    for t in sorted(musts, key=lambda t: (due(t), -cod(t))):
        if due(t) < 0:
            late.append(t)
            continue
        trial = [*on_time, t]
        while sum(effort(x) for x in trial) > due(t) + 1:
            weakest = min(reversed(trial), key=cod)  # equal cost: drop the newcomer
            trial.remove(weakest)
            late.append(weakest)
            if weakest is t:
                break
        on_time = trial
    late.sort(key=lambda t: -cod(t))
    return on_time + late


def _is_must(t: ScoredTask, config: Config) -> bool:
    """Hard-dated and, after the EDF pass, within hard_due_slack_days of
    being too late — so a day of work gets a week's notice and an hour's
    gets a few days'. Overdue is negative slack."""
    c = t.components
    slack = c.get("effective_slack")
    return (
        c.get("due_source") == "hard" and slack is not None and slack <= config.hard_due_slack_days
    )


def _sorted_pins(tasks: list[ScoredTask]) -> list[ScoredTask]:
    """Pinned tasks by pinned_rank; two pins on one position keep score order."""
    return sorted(
        (t for t in tasks if t.pinned_rank is not None),
        key=lambda t: (t.pinned_rank, -(t.score or 0)),
    )


def _place_pins(
    unpinned_sorted: list[ScoredTask], pinned_sorted: list[ScoredTask]
) -> list[ScoredTask]:
    """Insert each pin at index pinned_rank - 1 (clamped to the list end);
    same-position pins stack in the order given."""
    out = list(unpinned_sorted)
    inserted_at: dict[int, int] = {}
    for t in pinned_sorted:
        base = max((t.pinned_rank or 1) - 1, 0)
        idx = min(base + inserted_at.get(base, 0), len(out))
        out.insert(idx, t)
        inserted_at[base] = inserted_at.get(base, 0) + 1
    return out


def side_lists(scored: ScoredSet) -> dict[str, list[ScoredTask]]:
    active = [t for t in scored.tasks if t.bucket in ("next", "nudge")]
    return {
        "overcommitted": [t for t in active if t.overcommitted],
        "stale": [t for t in active if t.stale],
        "nudge": sorted(
            (t for t in active if t.bucket == "nudge"), key=lambda t: -t.components["days_stale"]
        ),
        "grooming": [t for t in active if t.components.get("grooming")],
        "stop_doing": [
            t
            for t in scored.tasks
            if t.bucket == "stop_doing"
            or (t.bucket in ("next", "nudge") and t.components.get("confident_none"))
        ],
    }
