"""scripts/migrate_target_dates.py: the per-override decision (spec D3)."""

import importlib.util
from datetime import date
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "migrate_target_dates",
    Path(__file__).parent.parent / "scripts" / "migrate_target_dates.py",
)
assert _spec and _spec.loader
mig = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mig)

OPEN = {"gid": "t1", "completed": False}


def test_moves_a_soft_date_onto_an_empty_field():
    assert mig.decide("2026-11-09", OPEN, None) == "move"


def test_only_clears_when_the_field_already_holds_the_date():
    assert mig.decide("2026-11-09", OPEN, date(2026, 11, 9)) == "clear"


def test_never_overwrites_a_different_target():
    assert mig.decide("2026-11-09", OPEN, date(2026, 12, 1)).startswith("skip:")


def test_skips_missing_completed_and_garbage():
    assert mig.decide("2026-11-09", None, None) == "skip:task not found"
    assert mig.decide("2026-11-09", {"completed": True}, None) == "skip:completed"
    assert mig.decide("soon", OPEN, None).startswith("skip:")
