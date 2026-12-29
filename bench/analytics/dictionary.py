"""Require a definition before any new measurement is published."""

from . import football, transcripts


def dictionary(units):
    definitions = {
        "risk_order_v2": "Safer-first pairs divided by all comparable unequal pairs in the same turn. Ties excluded.",
        **getattr(football, "DEFINITIONS", {}),
        **getattr(transcripts, "DEFINITIONS", {}),
    }
    missing = sorted(set(units) - definitions.keys())
    if missing:
        raise ValueError(f"Missing metric definitions: {missing}")
    return {
        key: dict(label=key.replace("_", " ").capitalize(), definition=definitions[key], unit=unit)
        for key, unit in sorted(units.items())
    }
