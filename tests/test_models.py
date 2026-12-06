"""Unit tests for the battery-family model (no Home Assistant required)."""
from __future__ import annotations

import importlib.util
from pathlib import Path

MODELS_PATH = (
    Path(__file__).parents[1]
    / "custom_components"
    / "solar_of_things_ble"
    / "models.py"
)
SPEC = importlib.util.spec_from_file_location("solar_of_things_ble_models", MODELS_PATH)
assert SPEC is not None and SPEC.loader is not None
models = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(models)


def test_detects_24_v_pack():
    assert models.detect_family(29.1) == "24"
    assert models.detect_family("27.2") == "24"
    assert models.detect_family(20.2) == "24"


def test_detects_48_v_pack():
    assert models.detect_family(56.4) == "48"
    assert models.detect_family("54.3") == "48"
    assert models.detect_family(41.0) == "48"


def test_rejects_unusable_input():
    for value in (None, 0, -5, 200, "abc", ""):
        assert models.detect_family(value) is None


def test_ranges_are_family_specific():
    cv24 = models.resolve_range("voltage_cv", "24")
    cv48 = models.resolve_range("voltage_cv", "48")
    assert cv24 and cv48
    assert cv24[1] < 40 < cv48[0], "the two domains must not overlap around 40 V"

    # A 48 V value has to be rejected by the 24 V table and vice versa.
    value = 56.4
    assert not (cv24[0] <= value <= cv24[1])
    assert cv48[0] <= value <= cv48[1]

    cutoff48 = models.resolve_range("voltage_low_cutoff", "48")
    assert cutoff48[0] >= 40.0


def test_current_ranges_are_family_independent():
    assert models.resolve_range("charge_current_total", "24") is None
    assert models.resolve_range("charge_current_total", "48") is None
    assert {"charge_current_total", "charge_current_mains",
            "discharge_current_limit"} == models.FAMILY_INDEPENDENT


def test_every_family_covers_the_same_voltage_settings():
    assert set(models.FAMILY_RANGES["24"]) == set(models.FAMILY_RANGES["48"])


if __name__ == "__main__":
    failures = 0
    for name in sorted(globals()):
        if name.startswith("test_") and callable(globals()[name]):
            try:
                globals()[name]()
                print(f"ok   {name}")
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print(f"FAIL {name}: {exc}")
    raise SystemExit(1 if failures else 0)
