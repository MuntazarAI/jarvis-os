"""Built-in generator families and their registry."""

from __future__ import annotations

from .base import Family
from .connector import ConnectorFamily
from .machine import MachineFamily
from .record import RecordFamily

FAMILIES: dict[str, Family] = {
    "connector": ConnectorFamily(),
    "machine": MachineFamily(),
    "record": RecordFamily(),
}


def get_family(name: str) -> Family:
    """Return the registered family for *name* or raise KeyError."""
    return FAMILIES[name]


def family_names() -> tuple[str, ...]:
    """Return every registered family name in sorted order."""
    return tuple(sorted(FAMILIES))


__all__ = [
    "FAMILIES",
    "ConnectorFamily",
    "Family",
    "MachineFamily",
    "RecordFamily",
    "family_names",
    "get_family",
]
