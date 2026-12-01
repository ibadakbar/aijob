"""QueryPack type + legacy helpers.

Live search packs are built from the dashboard profile only
(`agent.profile.packs.packs_from_profile`). This module keeps the shared
dataclass and empty legacy lists so old imports do not break.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class QueryPack:
    id: str
    label: str
    approach: str  # title | sponsorship | domain | seniority | market | hybrid
    freehire_q: str
    freehire_extra: dict[str, Any] = field(default_factory=dict)
    jobspy_query: str = ""
    notes: str = ""


# Optional country hint for freehire --country (profile markets override this)
TARGET_COUNTRIES = (
    "DE,NL,GB,IE,US,CA,AU,NZ,SE,DK,FI,NO,BE,CH,CZ,AE,SA,QA,PK,SG"
)

# Deprecated: do not hardcode a profession. Use agent.profile.packs instead.
QUERY_PACKS: list[QueryPack] = []

SPONSORSHIP_PACK_IDS: set[str] = set()
EMERGENCY_PACK_IDS: set[str] = set()


def pack_by_id(pack_id: str) -> QueryPack | None:
    for p in QUERY_PACKS:
        if p.id == pack_id:
            return p
    return None


def rotate_packs(cursor: int, n: int = 3) -> tuple[list[QueryPack], int]:
    """Legacy rotator — empty unless QUERY_PACKS is populated."""
    if not QUERY_PACKS:
        return [], 0
    out: list[QueryPack] = []
    i = cursor % len(QUERY_PACKS)
    for _ in range(min(n, len(QUERY_PACKS))):
        out.append(QUERY_PACKS[i])
        i = (i + 1) % len(QUERY_PACKS)
    return out, i


def pick_packs_for_dry_streak(
    cursor: int,
    *,
    dry_streak: int,
    pack_stats: dict[str, Any] | None = None,
    base_n: int = 3,
) -> tuple[list[QueryPack], int, str]:
    """Legacy dry-streak picker — prefer ``pick_profile_packs`` from profile.packs."""
    from agent.profile.packs import pick_profile_packs

    return pick_profile_packs(cursor, dry_streak=dry_streak, base_n=base_n)
