"""Battery-family model for the EASUN SMT inverters.

The serial protocol is identical across the 24 V and 48 V machines; only the
numeric domains differ (charge voltages, cut-off, return thresholds). This module
holds those domains and the detection that picks one, with no Home Assistant
imports so it can be unit-tested on its own.

Detection uses the constant-charge voltage from ``HEEP1`` index 14: a 24 V pack
sits around 27–29 V, a 48 V pack around 54–58 V, so the split at 40 V is
unambiguous. ``HIMSG1``/``HSTS2`` (which the SMT-III notes use for software
information) do not answer on the SMT-4KW-24V-WIFI firmware, so the model string
is not available here.
"""
from __future__ import annotations

FAMILY_SPLIT_V = 40.0

# (minimum, maximum, step, max_delta) per setting, per battery family.
# 24 V numbers come from the unit this integration was verified on; 48 V numbers
# are the ranges published by ljulina/esphome-easun-smt-iii for the SMT-III and
# have NOT been exercised on hardware here.
FAMILY_RANGES: dict[str, dict[str, tuple[float, float, float, float]]] = {
    "24": {
        "voltage_cv": (27.2, 29.4, 0.1, 0.4),
        "voltage_float": (26.8, 27.8, 0.1, 0.4),
        "voltage_low_cutoff": (20.0, 26.0, 0.1, 0.5),
        "voltage_alarm": (20.0, 26.5, 0.1, 0.5),
        "voltage_return_to_mains": (21.0, 27.0, 0.1, 0.5),
        "voltage_return_to_battery": (24.0, 28.0, 0.1, 0.5),
    },
    "48": {
        "voltage_cv": (54.0, 58.8, 0.1, 0.8),
        "voltage_float": (53.0, 55.6, 0.1, 0.8),
        "voltage_low_cutoff": (40.0, 52.0, 0.1, 1.0),
        "voltage_alarm": (40.0, 54.0, 1.0, 1.0),
        "voltage_return_to_mains": (44.0, 51.0, 1.0, 1.0),
        "voltage_return_to_battery": (48.0, 58.0, 1.0, 1.0),
    },
}

# Settings whose allowed range does not depend on the battery family.
FAMILY_INDEPENDENT = {
    "charge_current_total",   # MNCHGC, amperes
    "charge_current_mains",   # MUCHGC, amperes
    "discharge_current_limit",  # DISCC, amperes
}


# HIMSG1 index 2 on the two units we have data for: '11' on this 24 V SMT-4KW,
# '12' on the 48 V SMT-III the upstream notes were written on. Two data points
# only, so this corroborates the voltage-based detection and never overrides it.
VARIANT_FAMILY = {"11": "24", "12": "48"}


def variant_family(variant: str | None) -> str | None:
    """Map a HIMSG1 hardware variant to a battery family, if known."""
    return VARIANT_FAMILY.get(str(variant or "").strip())


def detect_family(cv_value: float | None) -> str | None:
    """Return '24' or '48' from a constant-charge voltage, or None if unusable."""
    if cv_value is None:
        return None
    try:
        cv = float(cv_value)
    except (TypeError, ValueError):
        return None
    if cv <= 0 or cv > 100:
        return None
    return "48" if cv >= FAMILY_SPLIT_V else "24"


def resolve_range(name: str, family: str) -> tuple[float, float, float, float] | None:
    """Return (min, max, step, max_delta) for a setting in a family."""
    table = FAMILY_RANGES.get(family, {})
    return table.get(name)
