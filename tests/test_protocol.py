"""Small protocol regression tests that do not require Home Assistant."""
from __future__ import annotations

import importlib.util
from pathlib import Path

PROTOCOL_PATH = (
    Path(__file__).parents[1]
    / "custom_components"
    / "solar_of_things_ble"
    / "protocol.py"
)
SPEC = importlib.util.spec_from_file_location("solar_of_things_ble_protocol", PROTOCOL_PATH)
assert SPEC is not None and SPEC.loader is not None
protocol = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(protocol)

KEY = "00112233445566778899AABBCCDDEEFF"


def test_envelope_round_trip():
    payload = protocol.build_read_request("HSTS", "eo8w")
    assert protocol.decrypt_envelope(protocol.encrypt_envelope(payload, KEY), KEY) == payload


def test_fragmentation_round_trip():
    payload = b"abcdefghijklmnopqrstuvwxyz"
    frames = protocol.fragment_payload(payload, 10)
    assert b"".join(frame[3:] for frame in frames) == payload
    assert [frame[:3] for frame in frames] == [
        bytes((1, 3, 10)),
        bytes((2, 3, 10)),
        bytes((3, 3, 6)),
    ]


def test_core_h_fields():
    grid = protocol.parse_h_response(
        "HGRID", "240.2 49.9 280 090 70 40 +00291 0 06500 11+00000"
    )
    assert grid["grid_voltage_v"] == 240.2
    assert grid["grid_import_power_w"] == 291.0
    assert grid["grid_export_power_w"] == 0.0

    output = protocol.parse_h_response("HOP", "240.2 49.9 00216 00177 003")
    assert output["load_power_w"] == 177.0

    status = protocol.parse_h_response(
        "HSTS", "00 B010000000000 10211002100B127000000"
    )
    assert status["inverter_mode"] == "Battery Mode"
    assert status["status_code"] == "00"


def test_battery_power_sign():
    charging = protocol.finalise_telemetry(
        {
            "battery_voltage_v": 50.0,
            "battery_charging_current_a": 10.0,
            "battery_discharge_current_a": 0.0,
        }
    )
    discharging = protocol.finalise_telemetry(
        {
            "battery_voltage_v": 50.0,
            "battery_charging_current_a": 0.0,
            "battery_discharge_current_a": 10.0,
        }
    )
    assert charging["battery_power_w"] == 500.0
    assert discharging["battery_power_w"] == -500.0


def test_derive_key_matches_firmware_behaviour():
    """Fixed vector so a refactor cannot silently change the derived key."""
    assert protocol.derive_key("12345678901234567890") == "7C4F68401C4900A0FA24F82E90315D29"
    assert protocol.derive_key(" 12345678901234567890 ") == "7C4F68401C4900A0FA24F82E90315D29"
    assert len(protocol.derive_key("1")) == 32


def test_request_modes():
    """Protocol 36 selects the command by CmdNo; protocol 44 puts it in Req."""
    terminator = protocol.build_read_request(
        "HBAT", "2ONL", protocol.REQUEST_MODE_TERMINATOR
    )
    assert terminator["CID"] == 30024
    assert terminator["PL"]["Req"] == "0D"
    assert terminator["PL"]["CmdNo"] == "2ONL"
    assert terminator["PL"]["CmdType"] == "gatherSingleDevProps"

    command = protocol.build_read_request("HBAT", "2ONL", protocol.REQUEST_MODE_COMMAND)
    assert command["PL"]["Req"] == "484241540D"

    # The default stays compatible with the previously captured protocol-44 traffic.
    assert protocol.build_read_request("HBAT", "2ONL")["PL"]["Req"] == "484241540D"


def test_rc_one_is_rejected_not_parsed():
    """A bridge-level rejection must raise, never be parsed as telemetry."""
    for envelope in (
        {"CID": 30025, "RC": 1},
        {"CID": 30025, "RC": "1"},
        {"CID": 30024, "RC": 0, "PL": {"Rsp": "300D"}},
        {"CID": 30025, "RC": 0},
    ):
        try:
            protocol.extract_serial_response(envelope)
        except ValueError:
            continue
        raise AssertionError(f"accepted an invalid envelope: {envelope!r}")


def test_real_smt4kw_payloads():
    """Captured from an EASUN SMT-4KW-24V-WIFI, firmware V1.44.5_SolarV63 (protocol 36)."""
    cases = {
        "HSTS": (
            "00 L010000000000 01011001010L1120 1300",
            {"status_code": "00"},
        ),
        "HGRID": (
            "233.5 50.0 264 090 65 45 +00421 0 03600 10+00000",
            {
                "grid_voltage_v": 233.5,
                "grid_frequency_hz": 50.0,
                "grid_import_power_w": 421.0,
                "grid_export_power_w": 0.0,
            },
        ),
        "HOP": (
            "232.8 50.0 00465 00521 014 420 03600 000.7 00018",
            {
                "output_voltage_v": 232.8,
                "output_frequency_hz": 50.0,
                "load_power_w": 521.0,
                "output_load_percent": 14.0,
            },
        ),
        "HBAT": (
            "02 027.2 100 000 00000 410 101002200000 00000000",
            {
                "battery_voltage_v": 27.2,
                "battery_soc_percent": 100.0,
                "battery_charging_current_a": 0.0,
                "battery_discharge_current_a": 0.0,
            },
        ),
        "HPV": (
            "000.0 00.0 00000 00000.0 00000 0 000.0 015 05000",
            {"pv_voltage_v": 0.0, "pv_power_w": 0.0},
        ),
        "HTEMP": (
            # a real frame; the portal reported pv 13, inverter 26, boost 14,
            # transformer 1, max 26, both fans 75 at the same moment
            "013 025 014 001 025 075 075 11000000000000000000",
            {
                "pv_temperature_c": 13.0,
                "inverter_temperature_c": 25.0,
                "boost_temperature_c": 14.0,
                "transformer_temperature_c": 1.0,
                "max_temperature_c": 25.0,
                "fan_1_speed_percent": 75.0,
                "fan_2_speed_percent": 75.0,
            },
        ),
        "HGEN": (
            "261206 03:01 00.000 0000.0 0000.0 000000000.0 000000000000",
            {"generation_date": "261206", "daily_generation_kwh": 0.0},
        ),
    }
    for command, (raw, expected) in cases.items():
        parsed = protocol.parse_h_response(command, raw)
        for key, value in expected.items():
            assert parsed.get(key) == value, f"{command}: {key}={parsed.get(key)!r} != {value!r}"


def test_refusal_is_never_parsed_as_data():
    """NAKss is NAK plus the CRC bytes 0x73 0x73; it must not become a field."""
    assert protocol.is_refusal("NAKss")
    assert protocol.is_refusal("(NAKss")
    assert protocol.is_refusal("ACK")
    assert not protocol.is_refusal("217.2 50.0 00477 00403 013 420 03600 000.7 00016")
    assert protocol.parse_h_response("HOP", "NAKss") == {}
    assert protocol.parse_h_response("HINFO", "ACK") == {}





# --- frame identity -------------------------------------------------------
#
# The logger sometimes answers a request with the frame of the previous one. On
# 2026-12-07 a HEEP1 block reached the HBAT parser and produced 50 V with a
# 14200100230 A charging current, i.e. 710 GW of battery power for thirteen
# seconds. Field count tells the two apart: blocks carry more fields than any
# telemetry answer.

HEEP1 = "0 050 090 14200100230 011 1 1 0 0 0 010 020 095 050 029.1 027.2 020.2 010 000"
HEEP2 = "1 022.0 020 022.0 022.5 027.0 0 029.2 060 120 030 0000 0000 05 0000 26.0 95000"
HOP = "220.8 49.9 264 090 65 45 +01807 0 03600 10+00000"
HBAT = "02 027.2 095 050 00000 410 101002200000 00000000"


def test_block_rejected_when_parsed_as_battery():
    ok, reason = protocol.frame_matches("HBAT", HEEP1)
    assert not ok
    assert "19 fields" in reason


def test_block_rejected_when_parsed_as_output():
    ok, _ = protocol.frame_matches("HOP", HEEP2)
    assert not ok


def test_telemetry_rejected_when_parsed_as_block():
    assert not protocol.frame_matches("HEEP1", HBAT)[0]
    assert not protocol.frame_matches("HEEP2", HOP)[0]


def test_real_frames_match_their_command():
    assert protocol.frame_matches("HEEP1", HEEP1)[0]
    assert protocol.frame_matches("HEEP2", HEEP2)[0]
    assert protocol.frame_matches("HOP", HOP)[0]
    assert protocol.frame_matches("HBAT", HBAT)[0]
    assert protocol.frame_matches("HOP", "(" + HOP)[0], "leading ( is part of a reply"


def test_refusal_is_never_an_answer():
    ok, reason = protocol.frame_matches("HBAT", "NAKss")
    assert not ok and reason == "refusal"
    assert not protocol.frame_matches("HBAT", "")[0]


def test_unknown_command_is_not_judged():
    # A command outside the table has no shape to compare against; refusing it
    # would break anything new that is added later.
    assert protocol.frame_matches("HXYZ", "1 2 3")[0]


if __name__ == "__main__":
    # pytest is not installed everywhere; the tests are plain asserts on purpose.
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
