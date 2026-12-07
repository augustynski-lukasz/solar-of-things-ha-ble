"""Services for the Solar of Things BLE integration.

``solar_of_things_ble.write_setting``
    The only supported way to change an inverter setting. Every writable field is
    declared below with its command, the block/index used to verify it, a range
    derived from *this* 24 V unit and a maximum delta per single write. Anything
    not in that table is refused — there is no way to pass a raw command through
    this service.

``solar_of_things_ble.set_charge_current``
    Convenience alias for ``write_setting`` with ``setting="charge_current_total"``.

``solar_of_things_ble.send_raw``
    Diagnostics only: pushes an arbitrary serial frame, no validation, no
    read-back, no undo. Never call it from an automation.

Procedure for every write: snapshot the four configuration blocks → refuse if any
block is unreadable → validate range, step and cross-field invariants → send
``<CMD><VALUE>`` + CRC-16/XMODEM big-endian + ``0x0D`` → require ``ACK`` → re-read
and diff **all** fields of all blocks → if anything other than the target field
changed, restore the previous value and raise.
"""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
import logging
import time
from dataclasses import dataclass
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError

from .ble import SolarOfThingsBLEClient, SolarOfThingsBLEError
from .const import (
    CONF_ADDRESS, CONF_AES_KEY, CONF_DTU_ID, CONF_EXTENDED, CONF_MODEL, DOMAIN,
)
from . import config_map, models
from .protocol import derive_key, normalise_key

_LOGGER = logging.getLogger(__name__)

SERVICE_WRITE = "write_setting"
SERVICE_SET_CHARGE_CURRENT = "set_charge_current"
SERVICE_SEND_RAW = "send_raw"
SERVICE_READ_CONFIG = "read_config"
SERVICE_SEND_ENVELOPE = "send_envelope"

# Field counts that identify a healthy block. A reply with a different shape is a
# stale frame left over from a previous command, not data.
BLOCK_SHAPE = {"HSTS": 4, "HEEP1": 19, "HEEP2": 17, "HEEP3": 15}
BLOCKS = tuple(BLOCK_SHAPE)

WRITE_COOLDOWN_S = 60

# The logger handles a single BLE connection at a time and starts refusing when
# calls arrive back to back, so every device-touching service call is rate limited
# independently of the EEPROM budget (which belongs to the automation).
RATE_LIMIT_PER_MINUTE = 6
RATE_LIMIT_WINDOW_S = 60.0

# Writes are queued instead of refused: one BLE session at a time, at least
# DEVICE_MIN_INTERVAL_S apart, with a bounded queue so a stuck link cannot pile up
# requests forever.
DEVICE_MIN_INTERVAL_S = 10.0
MAX_QUEUED_CALLS = 12

# A write stays "pending" until the inverter has been read back and shows either the
# new value (it landed) or the old one (it did not). Until then no further write is
# accepted, so a silent failure can never be compounded by a second change.
PENDING_KEY = f"{DOMAIN}_pending_write"


@dataclass(frozen=True)
class Setting:
    """One writable field, with the guard rails that make it safe to expose."""

    command: str          # serial command prefix, e.g. "MNCHGC"
    fmt: str              # value formatting, e.g. "{:03d}" or "{:.1f}"
    block: str            # block used to verify, e.g. "HEEP1"
    index: int            # field index inside that block
    minimum: float
    maximum: float
    step: float = 1
    max_delta: float | None = None   # biggest change allowed in one write
    verified: bool = False           # exercised on real hardware
    family_dependent: bool = False   # range comes from models.py (24 V vs 48 V)
    packed_pos: int | None = None    # value lives inside block[index] at this char
    enum: tuple[int, ...] | None = None  # allowed integers for enum settings
    literals: dict[int, str] | None = None  # value -> whole frame body, e.g. {0: "PDa", 1: "PEa"}
    dangerous: bool = False          # changes charging behaviour; needs confirm
    tier: int = 0                    # 0 = always available, 1 = needs the extended option


# Ranges belong to a 24 V (8S LiFePO4) SMT-4KW-24V-WIFI. Read them off the unit,
# never from the 48 V notes the upstream project was written on.
SETTINGS: dict[str, Setting] = {
    "charge_current_total": Setting("MNCHGC", "{:03d}", "HEEP1", 1, 1, 90, 10, 40, True),
    "charge_current_mains": Setting("MUCHGC", "{:03d}", "HEEP1", 2, 2, 90, 2, 40, True),
    "voltage_cv": Setting("PCVV", "{:.1f}", "HEEP1", 14, 27.2, 29.4, 0.1, 0.4),
    "voltage_float": Setting("PBFT", "{:.1f}", "HEEP1", 15, 26.8, 27.8, 0.1, 0.4),
    "voltage_low_cutoff": Setting("PSDV", "{:.1f}", "HEEP1", 16, 20.0, 26.0, 0.1, 0.5),
    "voltage_alarm": Setting("PSLV", "{:.1f}", "HEEP2", 3, 20.0, 26.5, 0.1, 0.5),
    "voltage_return_to_mains": Setting("PBCV", "{:.1f}", "HEEP2", 4, 21.0, 27.0, 0.1, 0.5),
    "voltage_return_to_battery": Setting("PBDV", "{:.1f}", "HEEP2", 5, 24.0, 28.0, 0.1, 0.5),
    "discharge_current_limit": Setting("DISCC", "{:03d}", "HEEP3", 6, 20, 200, 10, 50),
    # Enum settings live inside HEEP1[3] and HEEP1[4], one character each, and the
    # commands take a two-digit value: PBT2/PGR1/PCP1 answer NAKss, PBT02/PGR01/PCP01
    # answer ACK. HEEP1[3] positions: 0 grid range, 1 protocol, 2 battery type.
    # HEEP1[4] positions: 0 rated frequency, 1 display, 2 charger priority.
    "battery_type": Setting("PBT", "{:02d}", "HEEP1", 3, 0, 9, 1, None, True,
                            packed_pos=2, enum=(0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
                            dangerous=True),
    "grid_working_range": Setting("PGR", "{:02d}", "HEEP1", 3, 0, 1, 1, None, True,
                                  packed_pos=0, enum=(0, 1)),
    # Located by editing the block and re-parsing it: HEEP1[3] pos 3, HEEP1[18] pos 0,
    # HEEP1[8] pos 0. grid_connection_protocol_type is absent on purpose: its frame is
    # ^S???RS02, the ^S family this firmware refuses.
    "pv_energy_feeding_priority": Setting("PVENGUSE", "{:02d}", "HEEP1", 3, 0, 1, 1, None,
                                          False, packed_pos=3, enum=(0, 1), tier=1),
    "grid_connection_function": Setting("GRIDFEED", "{:02d}", "HEEP1", 18, 0, 1, 1, None,
                                        False, packed_pos=0, enum=(0, 1),
                                        dangerous=True, tier=1),
    "output_mode": Setting("POPM", "{:02d}", "HEEP1", 8, 0, 4, 1, None, False,
                           enum=(0, 1, 2, 3, 4), dangerous=True, tier=1),
    # Whole fields again: HEEP1[6] equalisation enable, HEEP1[9] BMS function.
    "equalization_enable": Setting("PBEQE", "{:d}", "HEEP1", 6, 0, 1, 1, None, False,
                                   enum=(0, 1), dangerous=True, tier=1),
    "bms_function": Setting("BMSC", "{:02d}", "HEEP1", 9, 0, 1, 1, None, False,
                            enum=(0, 1), dangerous=True, tier=1),
    # HEEP1[0] is a whole field, not packed: 0 SUB, 1 SBU, 2 SOL, 3 PEC on this unit.
    "output_source_priority": Setting("POP", "{:02d}", "HEEP1", 0, 0, 3, 1, None, False,
                                      enum=(0, 1, 2, 3), dangerous=True, tier=1),
    "charger_priority": Setting("PCP", "{:02d}", "HEEP1", 4, 0, 3, 1, None, True,
                                packed_pos=2, enum=(0, 1, 2, 3), dangerous=True),
    # Commands below come from the vendor's own frame generator (see
    # docs/PROTOCOL.md, section "Command table"). Formats are copied from the
    # frames it produced byte for byte, and our CRC matched the server's on
    # every one of them.
    "equalization_mode": Setting("PBEQE", "{:d}", "HEEP2", 6, 0, 1, 1, None, True,
                                 enum=(0, 1)),
    "equalization_voltage": Setting("PBEQV", "{:.2f}", "HEEP2", 7, 27.0, 30.0, 0.1, 0.4, True),
    "equalization_time": Setting("PBEQT", "{:03d}", "HEEP2", 8, 5, 900, 1, None, True),
    "equalization_timeout": Setting("PBEQOT", "{:03d}", "HEEP2", 9, 5, 900, 1, None, True),
    "equalization_interval": Setting("PBEQP", "{:03d}", "HEEP2", 10, 1, 90, 1, None, True),
    "second_output_voltage": Setting("PDSRV", "{:.1f}", "HEEP2", 15, 24.0, 28.0, 0.1, 0.5, True),
    "second_output_off_soc": Setting("PDSDS", "{:03d}", "HEEP2", 2, 5, 95, 1, None, True),
    "bms_low_power_soc": Setting("BMSSDC", "{:03d}", "HEEP1", 10, 5, 95, 1, None, True),
    "bms_return_to_mains_soc": Setting("BMSB2UC", "{:03d}", "HEEP1", 11, 5, 95, 1, None, True),
    "bms_return_to_battery_soc": Setting("BMSU2BC", "{:03d}", "HEEP1", 12, 5, 100, 1, None, True),
    "bms_auto_start_soc": Setting("BMSSRC", "{:03d}", "HEEP1", 13, 5, 95, 1, None, True),
    # Flags: the frame body is a fixed literal ("PD<flag>" off, "PE<flag>" on), not a
    # prefix plus a number, so they carry the literal in the table instead.
    "buzzer": Setting("", "", "HEEP1", 5, 0, 1, 1, None, True,
                      literals={0: "PDa", 1: "PEa"}),
    "backlight": Setting("", "", "HEEP1", 6, 0, 1, 1, None, True,
                         literals={0: "PDx", 1: "PEx"}),
    "display_returns_home": Setting("", "", "HEEP1", 4, 0, 1, 1, None, True,
                                    packed_pos=1, literals={0: "PDk", 1: "PEk"}),
    "overload_to_bypass": Setting("", "", "HEEP1", 7, 0, 1, 1, None, True,
                                  literals={0: "PDb", 1: "PEb"}),
    "overload_auto_restart": Setting("", "", "HEEP1", 3, 0, 1, 1, None, True,
                                     packed_pos=4, literals={0: "PDu", 1: "PEu"}),
    "input_source_prompt": Setting("", "", "HEEP1", 3, 0, 1, 1, None, True,
                                   packed_pos=5, literals={0: "PDy", 1: "PEy"}),
    "overtemperature_auto_restart": Setting("", "", "HEEP1", 3, 0, 1, 1, None, True,
                                            packed_pos=6, literals={0: "PDv", 1: "PEv"}),
    "bms_enable": Setting("", "", "HEEP1", 9, 0, 1, 1, None, True,
                          literals={0: "BMSC00", 1: "BMSC01"}, dangerous=True),
    "dual_output_mode": Setting("", "", "HEEP2", 0, 0, 1, 1, None, True,
                                literals={0: "PDAULC00", 1: "PDAULC01"}, dangerous=True),
    "second_output_shutdown_voltage": Setting("PDSDV", "{:.1f}", "HEEP2", 1, 20.0, 26.0, 0.1, 0.5, True),
    "second_output_restore_delay": Setting("PDDLYT", "{:03d}", "HEEP2", 13, 0, 60, 1, None, True),
    "grid_connected_power_limit": Setting("PGFP", "{:05d}", "HEEP3", 5, 0, 5000, 10, 500, True),
}

# Cross-field sanity: a value inside its own range can still break the battery or
# the safety chain when it contradicts a neighbouring setting.
INVARIANTS = (
    ("voltage_cv", "voltage_float", ">", "constant-charge voltage must stay above float"),
    ("voltage_float", "voltage_low_cutoff", ">", "float must stay above the low DC cut-off"),
    ("voltage_return_to_mains", "voltage_return_to_battery", "<",
     "return-to-mains must stay below return-to-battery"),
    ("voltage_alarm", "voltage_low_cutoff", ">=", "alarm must not sit below the cut-off"),
)


def crc16_xmodem(data: bytes) -> int:
    """CRC-16/XMODEM: poly 0x1021, init 0, no reflection, xorout 0."""
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if (crc & 0x8000) else (crc << 1)
            crc &= 0xFFFF
    return crc


def write_frame(body: str) -> str:
    """Wrap ``<CMD><VALUE>`` into the inverter's writable frame (hex)."""
    data = body.encode("ascii")
    return (data + crc16_xmodem(data).to_bytes(2, "big") + b"\r").hex().upper()


def read_frame(command: str) -> str:
    """Read commands carry no checksum."""
    return (command + "\r").encode("ascii").hex().upper()


def _fields(text: str | None, block: str) -> list[str] | None:
    if not text:
        return None
    parts = text.strip().lstrip("(").rstrip("\r").split()
    return parts if len(parts) == BLOCK_SHAPE[block] else None


def _as_number(value: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float("nan")


def _packed_char(text: str, position: int) -> str | None:
    """Character at ``position`` inside a packed field, or None when out of range."""
    text = str(text)
    return text[position] if 0 <= position < len(text) else None


def _field_number(setting: "Setting", text: str) -> float:
    """Numeric view of a setting inside its field (packed char or whole field)."""
    if setting.packed_pos is None:
        return _as_number(text)
    char = _packed_char(text, setting.packed_pos)
    return _as_number(char) if char is not None else float("nan")


def _same_value(a: str, b: str) -> bool:
    """Compare a block field with a command value.

    The block zero-pads its fields ('029.1', '022.0', '03600') while the command
    takes the bare number ('29.1', '22.0', '3600'), so a string comparison would
    always report a mismatch.
    """
    try:
        return abs(float(a) - float(b)) < 1e-9
    except (TypeError, ValueError):
        return a == b


async def _client_for(hass: HomeAssistant, entry_id: str | None) -> tuple[ConfigEntry, SolarOfThingsBLEClient]:
    entries = [e for e in hass.config_entries.async_entries(DOMAIN) if entry_id in (None, e.entry_id)]
    if not entries:
        raise HomeAssistantError(f"No {DOMAIN} config entry{' for ' + entry_id if entry_id else ''}")
    if len(entries) > 1:
        raise HomeAssistantError(f"Several {DOMAIN} entries exist; pass entry_id")
    entry = entries[0]
    raw_key = entry.data.get(CONF_AES_KEY)
    dtu_id = entry.data.get(CONF_DTU_ID)
    key = normalise_key(raw_key) if raw_key else (derive_key(dtu_id) if dtu_id else None)
    if not key:
        raise HomeAssistantError("This entry has neither a DTU ID nor an AES key")
    return entry, SolarOfThingsBLEClient(hass, entry.data[CONF_ADDRESS], key)


async def _read_block(client: SolarOfThingsBLEClient, block: str, retries: int = 8) -> list[str]:
    for _attempt in range(retries):
        try:
            text = await client.async_send_raw(read_frame(block))
        except SolarOfThingsBLEError as err:
            last = err
            await asyncio.sleep(2.0)
            continue
        parts = _fields(text, block)
        if parts:
            return parts
        await asyncio.sleep(1.5)   # stale or truncated reply — give the link time
    raise HomeAssistantError(f"Could not read a healthy {block} block from the inverter")


async def _snapshot(client: SolarOfThingsBLEClient) -> dict[str, list[str]]:
    return {block: await _read_block(client, block) for block in BLOCKS}


def _diff(before: dict[str, list[str]], after: dict[str, list[str]]) -> list[str]:
    out: list[str] = []
    for block in BLOCKS:
        for idx in range(min(len(before[block]), len(after[block]))):
            if before[block][idx] != after[block][idx]:
                out.append(f"{block}[{idx}]: {before[block][idx]} -> {after[block][idx]}")
    return out


def _validate(name: str, value: float, snapshot: dict[str, list[str]],
              family: str) -> tuple[str, tuple[float, float, float, float]]:
    """Validate one requested change; return the command value and the range used."""
    setting = SETTINGS[name]
    current = _field_number(setting, snapshot[setting.block][setting.index])

    if setting.literals is not None:
        minimum, maximum, step, max_delta = 0.0, 1.0, 1, None
        if value != int(value) or int(value) not in setting.literals:
            raise HomeAssistantError(f"{name}: {value:g} is not one of {sorted(setting.literals)}")
    elif setting.enum is not None:
        minimum, maximum, step, max_delta = float(min(setting.enum)), float(max(setting.enum)), 1, None
        if value != int(value) or int(value) not in setting.enum:
            raise HomeAssistantError(f"{name}: {value:g} is not one of {list(setting.enum)}")
    elif setting.family_dependent:
        resolved = models.resolve_range(name, family)
        if resolved is None:
            raise HomeAssistantError(f"{name}: no range is known for a {family} V pack")
        minimum, maximum, step, max_delta = resolved
    else:
        minimum, maximum, step, max_delta = (
            setting.minimum, setting.maximum, setting.step, setting.max_delta
        )

    if not (minimum <= value <= maximum):
        raise HomeAssistantError(
            f"{name}: {value:g} is outside the allowed range {minimum:g}..{maximum:g}"
        )
    if max_delta is not None and abs(value - current) > max_delta + 1e-9:
        raise HomeAssistantError(
            f"{name}: one write may move at most {max_delta} (requested {current} -> {value})"
        )
    if step and abs(value / step - round(value / step)) > 1e-9:
        raise HomeAssistantError(f"{name}: {value:g} is not a multiple of {step:g}")

    proposed = {key: _field_number(s, snapshot[s.block][s.index]) for key, s in SETTINGS.items()}
    proposed[name] = value
    for left, right, op, reason in INVARIANTS:
        a, b = proposed[left], proposed[right]
        satisfied = {">": a > b, "<": a < b, ">=": a >= b}[op]
        if not satisfied:
            raise HomeAssistantError(f"{name}: {reason} ({left}={a}, {right}={b})")
    if setting.literals is not None:
        command_value = str(int(value))
    else:
        command_value = setting.fmt.format(int(value) if step >= 1 else value)
    return command_value, (minimum, maximum, step, max_delta)


def _check_rate_limit(hass: HomeAssistant) -> None:
    """Refuse more than RATE_LIMIT_PER_MINUTE device calls per minute."""
    window: list[float] = hass.data.setdefault(f"{DOMAIN}_rate_window", [])
    now = time.monotonic()
    window[:] = [stamp for stamp in window if now - stamp < RATE_LIMIT_WINDOW_S]
    if len(window) >= RATE_LIMIT_PER_MINUTE:
        wait = RATE_LIMIT_WINDOW_S - (now - window[0])
        raise HomeAssistantError(
            f"Rate limit: at most {RATE_LIMIT_PER_MINUTE} device calls per minute "
            f"(the logger handles one BLE connection at a time). Retry in {wait:.0f} s."
        )
    window.append(now)



@asynccontextmanager
async def _device_slot(hass: HomeAssistant):
    """Serialise device work and keep successive calls DEVICE_MIN_INTERVAL_S apart.

    Callers wait their turn in FIFO order instead of failing, which is what the
    automations want: a write issued at the same moment as a poll simply runs a
    few seconds later.
    """
    lock: asyncio.Lock = hass.data.setdefault(f"{DOMAIN}_device_lock", asyncio.Lock())
    queued: list[int] = hass.data.setdefault(f"{DOMAIN}_device_queue", [0])
    if queued[0] >= MAX_QUEUED_CALLS:
        raise HomeAssistantError(
            f"Too many device calls queued ({MAX_QUEUED_CALLS}); try again in a moment."
        )
    queued[0] += 1
    try:
        async with lock:
            last: list[float] = hass.data.setdefault(f"{DOMAIN}_device_last", [0.0])
            gap = DEVICE_MIN_INTERVAL_S - (time.monotonic() - last[0])
            if gap > 0:
                await asyncio.sleep(gap)
            last[0] = time.monotonic()
            yield
    finally:
        queued[0] = max(0, queued[0] - 1)


async def _handle_write(call: ServiceCall) -> dict[str, Any]:
    hass: HomeAssistant = call.hass
    name = str(call.data["setting"])
    if name not in SETTINGS:
        raise HomeAssistantError(f"Unknown setting {name!r}. Known: {', '.join(sorted(SETTINGS))}")
    setting = SETTINGS[name]
    value = float(call.data["value"])
    dry_run = bool(call.data.get("dry_run"))

    entry, client = await _client_for(hass, call.data.get("entry_id"))
    guard = hass.data.setdefault(f"{DOMAIN}_write_guard", {})
    lock: asyncio.Lock = hass.data.setdefault(f"{DOMAIN}_write_lock", asyncio.Lock())
    if not dry_run and time.monotonic() - guard.get(entry.entry_id, 0.0) < WRITE_COOLDOWN_S:
        raise HomeAssistantError(f"Refusing to write again within {WRITE_COOLDOWN_S} s")

    # One BLE session at a time, paced; queued callers wait instead of failing.
    async with _device_slot(hass):
        return await _do_write(hass, entry, client, setting, name, value, dry_run, guard, call)



async def _resolve_pending_write(hass, entry, client, setting: "Setting", name: str) -> None:
    """Refuse a new write while the previous one is still unconfirmed."""
    pending: dict[str, dict[str, float | str]] = hass.data.setdefault(PENDING_KEY, {})
    state = pending.get(entry.entry_id)
    if not state:
        return
    other = SETTINGS[str(state["setting"])]
    values = await _read_block(client, other.block)
    current = _field_number(other, values[other.index])
    target = float(state["target"])
    original = float(state["original"])
    if abs(current - target) < 1e-9 or abs(current - original) < 1e-9:
        pending.pop(entry.entry_id, None)
        return
    raise HomeAssistantError(
        f"Previous write to {state['setting']} is still unconfirmed: the inverter shows "
        f"{current:g}, expected {target:g} (applied) or {original:g} (unchanged). "
        "Refusing another write until it is read back."
    )


async def _do_write(hass, entry, client, setting, name, value, dry_run, guard, call) -> dict[str, Any]:
    try:
        unlocked = (entry.options or {}).get(CONF_EXTENDED, False) or bool(
            (call.data or {}).get("allow_extended")
        )
        if setting.tier > 0 and not unlocked:
            # Extended settings change how the machine sources power or treats the pack;
            # they stay locked until the option is turned on deliberately.
            raise HomeAssistantError(
                f"{name} is an extended setting: turn on 'extended settings' in the "
                "integration options first"
            )
        before = await _snapshot(client)
        family = models.detect_family(_as_number(before["HEEP1"][14]))
        if family is None:
            raise HomeAssistantError(
                "Cannot determine the battery family from HEEP1[14]; refusing to write"
            )
        current_text = before[setting.block][setting.index]
        current_view = (
            _packed_char(current_text, setting.packed_pos)
            if setting.packed_pos is not None else current_text
        )
        command_value, resolved = _validate(name, value, before, family)
        plan = {
            "setting": name,
            "model": entry.data.get(CONF_MODEL) or None,
            "battery_family_v": int(family),
            "block": setting.block,
            "index": setting.index,
            "current": current_view,
            "target": command_value,
            "allowed_range": resolved,
            "verified_on_hardware": setting.verified and family == "24",
            "dangerous": setting.dangerous,
        }
        if setting.dangerous and not dry_run and not call.data.get("confirm"):
            raise HomeAssistantError(
                f"{name} changes how the inverter charges; pass confirm: true to allow it"
            )
        if dry_run:
            return {"dry_run": True, **plan}
        if _same_value(command_value, current_view):
            return {"changed": False, **plan}

        await _resolve_pending_write(hass, entry, client, setting, name)

        guard[entry.entry_id] = time.monotonic()
        pending = hass.data.setdefault(PENDING_KEY, {})
        pending[entry.entry_id] = {
            "setting": name,
            "target": float(value),
            "original": _field_number(setting, current_text),
        }
        frame_body = (
            setting.literals[int(value)] if setting.literals is not None
            else f"{setting.command}{command_value}"
        )
        reply = await client.async_send_raw(write_frame(frame_body))
        if not reply.lstrip("(").startswith("ACK"):
            raise HomeAssistantError(f"Inverter refused the write: {reply!r}")

        after = await _snapshot(client)
        changed = _diff(before, after)
        prefix = f"{setting.block}[{setting.index}]:"
        touched = [line for line in changed if line.startswith(prefix)]
        unexpected = [line for line in changed if not line.startswith(prefix)]
        if setting.packed_pos is not None:
            after_char = _packed_char(after[setting.block][setting.index], setting.packed_pos)
            landed = after_char == (command_value.lstrip("0") or "0")
            # Inside a packed field only the target character may move.
            packed_ok = len(after[setting.block][setting.index]) == len(current_text) and [
                i for i, (a, b) in enumerate(
                    zip(current_text, after[setting.block][setting.index])
                ) if a != b
            ] == [setting.packed_pos]
            if touched and not packed_ok:
                unexpected = unexpected + touched
        else:
            landed = bool(touched) and _same_value(
                after[setting.block][setting.index], command_value
            )

        if unexpected or not landed:
            # Restore with the command's own formatting, never the block's padded
            # field ('029.1' in the block, '29.1' on the wire).
            if setting.packed_pos is not None:
                old_char = _packed_char(current_text, setting.packed_pos) or "0"
                current_cmd = setting.fmt.format(int(old_char))
            else:
                current_cmd = setting.fmt.format(
                    int(_as_number(current_text)) if setting.step >= 1 else _as_number(current_text)
                )
            restore = await client.async_send_raw(write_frame(f"{setting.command}{current_cmd}"))
            residual = _diff(before, await _snapshot(client))
            if not residual:
                hass.data.get(PENDING_KEY, {}).pop(entry.entry_id, None)
            raise HomeAssistantError(
                f"Write not confirmed: changed={changed or 'nothing'} "
                f"unexpected={unexpected or 'none'} restore={restore!r} "
                f"residual={residual or 'clean'}"
            )

        hass.data.get(PENDING_KEY, {}).pop(entry.entry_id, None)
        _LOGGER.info("%s: %s -> %s (verified)", name, current_text, command_value)
        return {"changed": True, **plan, "ack": reply}
    except HomeAssistantError:
        # Our own refusals (range, invariant, tier, dangerous) must reach the caller
        # verbatim; wrapping them in "Unexpected error" hides the reason.
        raise
    except SolarOfThingsBLEError as err:
        raise HomeAssistantError(
            f"BLE transport error while writing {name}: {err}. The logger accepts one "
            "connection at a time — space write calls out and retry."
        ) from err
    except Exception as err:  # noqa: BLE001 - bleak timeouts and gatt errors land here
        raise HomeAssistantError(
            f"Unexpected error while writing {name}: {type(err).__name__}: {err}"
        ) from err
    finally:
        await client.async_disconnect()


async def _handle_set_charge_current(call: ServiceCall) -> dict[str, Any]:
    data: dict[str, Any] = {"setting": "charge_current_total", "value": call.data["value"]}
    if call.data.get("entry_id"):
        data["entry_id"] = call.data["entry_id"]
    return await _handle_write(
        ServiceCall(hass=call.hass, domain=DOMAIN, service=SERVICE_WRITE, data=data)
    )


async def _handle_send_raw(call: ServiceCall) -> dict[str, Any]:
    """Diagnostics: push an arbitrary frame, return whatever comes back."""
    hass: HomeAssistant = call.hass
    _check_rate_limit(hass)
    client = SolarOfThingsBLEClient(
        hass, str(call.data["address"]).upper(), derive_key(call.data["dtu_id"])
    )
    try:
        text = await client.async_send_raw(
            str(call.data["req"]).upper(),
            str(call.data.get("cmd_no") or "ABCD"),
            float(call.data.get("timeout") or 20.0),
            bool(call.data.get("full") or False),
        )
        return {"req": call.data["req"], "reply": text}
    finally:
        await client.async_disconnect()


SCHEMA_WRITE = vol.Schema(
    {
        vol.Required("setting"): vol.In(sorted(SETTINGS)),
        vol.Required("value"): vol.Coerce(float),
        vol.Optional("dry_run", default=False): bool,
        vol.Optional("confirm", default=False): bool,
        vol.Optional("allow_extended", default=False): bool,
        vol.Optional("entry_id"): str,
    }
)

SCHEMA_SET_CHARGE = vol.Schema(
    {
        vol.Required("value"): vol.All(vol.Coerce(int), vol.Range(min=1, max=120)),
        vol.Optional("entry_id"): str,
    }
)

SCHEMA_READ_CONFIG = vol.Schema({vol.Optional("entry_id"): str})

SCHEMA_SEND_ENVELOPE = vol.Schema(
    {
        vol.Required("cmd_type"): str,
        vol.Optional("payload"): vol.Any(dict, str),
        vol.Optional("cmd_no", default="ABCD"): str,
        vol.Optional("timeout", default=15.0): vol.Coerce(float),
        vol.Optional("entry_id"): str,
    }
)

SCHEMA_RAW = vol.Schema(
    {
        vol.Required("address"): str,
        vol.Required("dtu_id"): str,
        vol.Required("req"): str,
        vol.Optional("cmd_no", default="ABCD"): str,
        vol.Optional("timeout", default=20.0): vol.Coerce(float),
        vol.Optional("full", default=False): bool,
    }
)


async def _handle_send_envelope(call: ServiceCall) -> dict[str, Any]:
    """Diagnostics: send a custom envelope (cmd_type + payload) and return the reply."""
    hass: HomeAssistant = call.hass
    _check_rate_limit(hass)
    entry, client = await _client_for(hass, call.data.get("entry_id"))
    payload = call.data.get("payload") or {}
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError as err:
            raise HomeAssistantError(f"payload is not valid JSON: {err}") from err
    try:
        reply = await client.async_send_envelope(
            str(call.data["cmd_type"]),
            dict(payload),
            str(call.data.get("cmd_no") or "ABCD"),
            float(call.data.get("timeout") or 15.0),
        )
        return {"cmd_type": call.data["cmd_type"], "reply": reply}
    except SolarOfThingsBLEError as err:
        raise HomeAssistantError(f"BLE transport error: {err}") from err
    finally:
        await client.async_disconnect()


async def _handle_read_config(call: ServiceCall) -> dict[str, Any]:
    """Return the whole configuration, decoded into named fields."""
    hass: HomeAssistant = call.hass
    entry, client = await _client_for(hass, call.data.get("entry_id"))
    try:
        async with _device_slot(hass):
            return await _read_config_body(entry, client)
    finally:
        await client.async_disconnect()


async def _read_config_body(entry, client) -> dict[str, Any]:
    try:
        blocks = {name: " ".join(await _read_block(client, name)) for name in BLOCKS}
        return {
            "model": entry.data.get(CONF_MODEL) or None,
            "blocks": blocks,
            "decoded": config_map.decode_all(blocks),
        }
    except SolarOfThingsBLEError as err:
        raise HomeAssistantError(f"BLE transport error: {err}") from err


async def async_setup_services(hass: HomeAssistant) -> None:
    """Register the services once."""
    registrations = (
        (SERVICE_WRITE, _handle_write, SCHEMA_WRITE),
        (SERVICE_SET_CHARGE_CURRENT, _handle_set_charge_current, SCHEMA_SET_CHARGE),
        (SERVICE_SEND_RAW, _handle_send_raw, SCHEMA_RAW),
        (SERVICE_READ_CONFIG, _handle_read_config, SCHEMA_READ_CONFIG),
        (SERVICE_SEND_ENVELOPE, _handle_send_envelope, SCHEMA_SEND_ENVELOPE),
    )
    for name, handler, schema in registrations:
        if not hass.services.has_service(DOMAIN, name):
            hass.services.async_register(
                DOMAIN, name, handler, schema=schema, supports_response=SupportsResponse.ONLY
            )
