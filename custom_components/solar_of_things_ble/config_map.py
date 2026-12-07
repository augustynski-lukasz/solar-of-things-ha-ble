"""Decode the EEPROM configuration blocks into named fields.

Index semantics come from ljulina/esphome-easun-smt-iii and were cross-checked
against the vendor cloud's device-properties payload for this unit, where every
numeric setting matched the block value field for field. Names follow the cloud's
wording so the two can be compared without a translation table.

Fields still unknown are reported with their index and raw value rather than being
guessed at.
"""
from __future__ import annotations

# index -> (key, kind, extra)
#   kind "num"  : plain number
#   kind "enum" : integer mapped through the dict in extra
#   kind "bool" : 0/1
BLOCKS: dict[str, dict[int, tuple[str, str, dict[int, str] | None]]] = {
    "HEEP1": {
        0: ("output_source_priority", "enum", {0: "SUB", 1: "SBU", 2: "SOL"}),
        1: ("max_total_charge_current_a", "num", None),
        2: ("max_mains_charge_current_a", "num", None),
        5: ("buzzer", "bool", None),
        6: ("lcd_backlight", "bool", None),
        7: ("overload_to_bypass", "bool", None),
        9: ("bms_enable", "bool", None),
        10: ("bms_low_power_soc", "num", None),
        11: ("bms_return_to_mains_soc", "num", None),
        12: ("bms_return_to_battery_soc", "num", None),
        13: ("bms_auto_start_soc", "num", None),
        14: ("constant_charge_voltage_v", "num", None),
        15: ("float_charge_voltage_v", "num", None),
        16: ("low_dc_cutoff_voltage_v", "num", None),
        17: ("restart_delay", "num", None),
    },
    "HEEP2": {
        0: ("dual_output_mode", "bool", None),
        1: ("second_output_shutdown_voltage_v", "num", None),
        2: ("second_output_off_soc", "num", None),
        3: ("low_battery_alarm_voltage_v", "num", None),
        4: ("return_to_mains_voltage_v", "num", None),
        5: ("return_to_battery_voltage_v", "num", None),
        6: ("equalization_mode", "bool", None),
        7: ("equalization_voltage_v", "num", None),
        8: ("equalization_time_min", "num", None),
        9: ("equalization_timeout_min", "num", None),
        10: ("equalization_interval_days", "num", None),
        13: ("second_output_delay_min", "num", None),
        15: ("second_output_voltage_v", "num", None),
    },
    "HEEP3": {
        4: ("restart_voltage_after_low_power_v", "num", None),
        5: ("grid_connected_power_w", "num", None),
        6: ("discharge_current_limit_a", "num", None),
    },
}

# HEEP1[3] is eleven characters, one setting per position.
PACKED1_3 = {
    0: ("grid_working_range", "enum", {0: "appliance", 1: "ups"}),
    1: ("grid_connection_protocol", "enum", None),
    2: ("battery_type", "enum", {0: "AGM", 1: "flooded", 2: "user", 3: "lithium"}),
    4: ("overload_auto_restart", "bool", None),
    5: ("input_source_prompt", "bool", None),
    6: ("overtemperature_auto_restart", "bool", None),
}

# HEEP1[4] holds the rated frequency plus two flags.
PACKED1_4 = {
    0: ("rated_frequency_hz", "num", None),
    1: ("lcd_returns_home", "bool", None),
    2: ("charger_priority", "enum", {0: "utility_first", 1: "solar_first", 2: "solar_and_utility", 3: "solar_only"}),
}


def _numbers(text: str) -> tuple[list[float], float] | None:
    """Split a block into floats, keeping the voltage step where it applies."""
    parts = text.strip().lstrip("(").split()
    values: list[float] = []
    for part in parts:
        try:
            values.append(float(part))
        except ValueError:
            values.append(float("nan"))
    return values, 1.0


def decode_block(name: str, text: str) -> dict:
    """Return a decoded dictionary for one configuration block."""
    table = BLOCKS.get(name, {})
    parts = text.strip().lstrip("(").split()
    out: dict[str, object] = {}
    remaining: dict[str, str] = {}
    packed_raw: dict[str, str] = {}
    for index, part in enumerate(parts):
        if name == "HEEP1" and index in (3, 4):
            packed_raw[str(index)] = part
            continue
        spec = table.get(index)
        if spec is None:
            remaining[str(index)] = part
            continue
        try:
            raw = float(part)
        except ValueError:
            remaining[str(index)] = part
            continue
        key, kind, enum_map = spec
        if kind == "bool":
            out[key] = bool(int(raw))
        elif kind == "enum" and enum_map:
            out[key] = enum_map.get(int(raw), f"unknown({int(raw)})")
        else:
            out[key] = round(raw, 1) if raw != int(raw) else int(raw)
    if packed_raw:
        out["_packed_raw"] = packed_raw
    if remaining:
        out["_undecoded"] = remaining
    return out


def decode_packed(name: str, text: str) -> dict:
    """Decode the packed characters of HEEP1[3] and HEEP1[4]."""
    parts = text.strip().lstrip("(").split()
    out: dict[str, object] = {}
    if name == "HEEP1" and len(parts) > 4:
        packed3 = parts[3]
        for pos, (key, kind, enum_map) in PACKED1_3.items():
            if pos >= len(packed3):
                continue
            char = packed3[pos]
            if kind == "bool":
                out[key] = char == "1"
            elif kind == "enum" and enum_map:
                out[key] = enum_map.get(int(char), f"unknown({char})")
            else:
                out[key] = int(char)
        out["rated_voltage_v"] = int(packed3[8:11]) if len(packed3) >= 11 else None

        packed4 = parts[4]
        for pos, (key, kind, enum_map) in PACKED1_4.items():
            if pos >= len(packed4):
                continue
            char = packed4[pos]
            if kind == "bool":
                out[key] = char == "1"
            elif kind == "enum" and enum_map:
                out[key] = enum_map.get(int(char), f"unknown({char})")
            else:
                out[key] = int(char)
    return out


def decode_all(blocks: dict[str, str]) -> dict[str, dict]:
    """Decode every block that was read successfully."""
    result: dict[str, dict] = {}
    for name, text in blocks.items():
        if not text:
            continue
        decoded = decode_block(name, text)
        if name == "HEEP1":
            decoded.update(decode_packed(name, text))
        result[name] = decoded
    return result
