"""Experimental observation fields of I3b (MCP interface plan, 2026-11-16). Off by default.

``ILLUSTRATOR_MCP_EXPERIMENTAL`` names the features to switch on, comma-separated:

* ``after_state``: rows for the items a raw script changed, from the Q6 snapshots;
* ``summaries``: repetition summaries in the default ``get_document`` result and observe map;
* ``overview``: accepted for compatibility. The overview became part of the default interface on
  2026-11-17 (``OVERVIEW_ON_OPEN``, on by default); naming it here only turns it on where that
  setting is off.

They are for validation only. A result shaped by one of them names it in ``experimental``. An
unknown name is an error, so a typo cannot silently leave a feature off.
"""
from __future__ import annotations

import os
from typing import FrozenSet

ENV = "ILLUSTRATOR_MCP_EXPERIMENTAL"
FEATURES = ("after_state", "overview", "summaries")

#: After-state rows per raw-script result (plan, I3b stage 1: median 2 changed items, p90 18).
AFTER_STATE_ROWS = 10
#: Characters of the overview returned with open/activate.
OVERVIEW_BUDGET_CHARS = 1500
#: Items with the same type and appearance before they collapse into a summary class.
SUMMARY_MIN_COUNT = 3


def enabled_features() -> FrozenSet[str]:
    names = frozenset(name.strip().lower() for name in (os.environ.get(ENV) or "").split(",") if name.strip())
    unknown = names - set(FEATURES)
    if unknown:
        raise ValueError(f"{ENV} names unknown features {sorted(unknown)}; known: {', '.join(FEATURES)}")
    return names


def enabled(feature: str) -> bool:
    if feature not in FEATURES:
        raise ValueError(f"unknown experimental feature {feature!r}")
    return feature in enabled_features()
