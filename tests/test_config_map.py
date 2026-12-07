"""Regression tests for the configuration decoder, using blocks captured from the
SMT-4KW-24V-WIFI on 2026-12-06 and cross-checked against the vendor cloud payload.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

MAP_PATH = (
    Path(__file__).parents[1]
    / "custom_components"
    / "solar_of_things_ble"
    / "config_map.py"
)
SPEC = importlib.util.spec_from_file_location("sot_config_map", MAP_PATH)
assert SPEC is not None and SPEC.loader is not None
config_map = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(config_map)

BLOCKS = {
    "HEEP1": "0 050 090 14200100230 011 1 1 0 0 0 010 020 095 050 029.1 027.2 020.2 010 000",
    "HEEP2": "1 022.0 020 022.0 022.5 027.0 0 029.2 060 120 030 0000 0000 05 0000 26.0 95000",
    "HEEP3": "2048 2048 2048 0150 026.5 03600 150 1028 001 01520 2066 0000 000 03600 0000000",
}


def decoded() -> dict:
    return config_map.decode_all(BLOCKS)


def test_charge_settings_match_the_unit():
    h1 = decoded()["HEEP1"]
    assert h1["constant_charge_voltage_v"] == 29.1
    assert h1["float_charge_voltage_v"] == 27.2
    assert h1["low_dc_cutoff_voltage_v"] == 20.2
    assert h1["max_total_charge_current_a"] == 50
    assert h1["max_mains_charge_current_a"] == 90


def test_return_thresholds_match_the_unit():
    h2 = decoded()["HEEP2"]
    assert h2["return_to_mains_voltage_v"] == 22.5
    assert h2["return_to_battery_voltage_v"] == 27.0
    assert h2["low_battery_alarm_voltage_v"] == 22.0


def test_packed_field_three_matches_the_cloud():
    h1 = decoded()["HEEP1"]
    assert h1["rated_voltage_v"] == 230
    assert h1["grid_working_range"] == "ups"
    assert h1["grid_connection_protocol"] == 4
    assert h1["battery_type"] == "user"
    assert h1["input_source_prompt"] is True
    assert h1["overload_auto_restart"] is False


def test_packed_field_four_matches_the_cloud():
    h1 = decoded()["HEEP1"]
    assert h1["rated_frequency_hz"] == 0  # 0 = 50 Hz, as the cloud reports it
    assert h1["lcd_returns_home"] is True
    assert h1["charger_priority"] == "solar_first"


def test_equalization_and_second_output():
    h2 = decoded()["HEEP2"]
    assert h2["equalization_voltage_v"] == 29.2
    assert h2["equalization_time_min"] == 60
    assert h2["equalization_timeout_min"] == 120
    assert h2["equalization_interval_days"] == 30
    assert h2["second_output_voltage_v"] == 26.0
    assert h2["second_output_off_soc"] == 20


def test_heep3_grid_and_discharge():
    h3 = decoded()["HEEP3"]
    assert h3["restart_voltage_after_low_power_v"] == 26.5
    assert h3["grid_connected_power_w"] == 3600
    assert h3["discharge_current_limit_a"] == 150


def test_unknown_fields_are_reported_not_invented():
    h1 = decoded()["HEEP1"]
    assert set(h1["_undecoded"]) == {"8", "18"}
    assert h1["_packed_raw"] == {"3": "14200100230", "4": "011"}
    h3 = decoded()["HEEP3"]
    assert "0" in h3["_undecoded"]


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
