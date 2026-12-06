"""Services for the Solar of Things BLE integration.

Two services:

``solar_of_things_ble.set_charge_current``
    The supported way to change the inverter's maximum charging current. It
    reads the current value first (``HEEP1`` index 1), writes ``MNCHGC<nnn>``,
    requires an ``(ACK`` reply and then re-reads the value to prove the write
    landed. Nothing else in the configuration is touched, and a mismatch raises
    instead of being reported as success.

``solar_of_things_ble.send_raw``
    Diagnostics only. Pushes an arbitrary serial frame through the encrypted
    envelope — no validation, no read-back, no undo. It exists to explore the
    inverter's command set; do **not** call it from automations.

Background: an unused ``CmdNo`` makes the RWB1 forward ``PL.Req`` verbatim to
the inverter UART, and write frames are ``<CMD><VALUE>`` + CRC-16/XMODEM
big-endian + ``0x0D``, answered with ``(ACK…`` or ``(NAK…``.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError

from .ble import SolarOfThingsBLEClient, SolarOfThingsBLEError
from .const import CONF_ADDRESS, CONF_AES_KEY, CONF_DTU_ID, DOMAIN
from .protocol import derive_key, normalise_key

_LOGGER = logging.getLogger(__name__)

SERVICE_SET_CHARGE_CURRENT = "set_charge_current"
SERVICE_SEND_RAW = "send_raw"

HEEP1 = "HEEP1"
HEEP1_FIELDS = 19
HEEP1_CHARGE_CURRENT_INDEX = 1
WRITE_COOLDOWN_S = 60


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
    """Wrap a command + value into the inverter's writable frame (hex)."""
    data = body.encode("ascii")
    return (data + crc16_xmodem(data).to_bytes(2, "big") + b"\r").hex().upper()


def read_frame(command: str) -> str:
    """Read commands carry no checksum."""
    return (command + "\r").encode("ascii").hex().upper()


def _fields(text: str) -> list[str]:
    return text.strip().lstrip("(").rstrip("\r").split()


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
    client = SolarOfThingsBLEClient(hass, entry.data[CONF_ADDRESS], key)
    return entry, client


async def _read_charge_current(client: SolarOfThingsBLEClient) -> str:
    for _attempt in range(4):
        try:
            text = await client.async_send_raw(read_frame(HEEP1))
        except SolarOfThingsBLEError:
            await asyncio.sleep(1.0)
            continue
        parts = _fields(text)
        if len(parts) == HEEP1_FIELDS:
            return parts[HEEP1_CHARGE_CURRENT_INDEX]
    raise HomeAssistantError("Could not read a valid HEEP1 block from the inverter")


async def _handle_set_charge_current(call: ServiceCall) -> dict[str, Any]:
    hass: HomeAssistant = call.hass
    value = int(call.data["value"])
    entry, client = await _client_for(hass, call.data.get("entry_id"))
    state = hass.data.setdefault(f"{DOMAIN}_write_guard", {})
    last = state.get(entry.entry_id, 0.0)
    if time.monotonic() - last < WRITE_COOLDOWN_S:
        raise HomeAssistantError(
            f"Refusing to write again within {WRITE_COOLDOWN_S} s (EEPROM protection)"
        )
    try:
        old = await _read_charge_current(client)
        if int(old) == value:
            return {"changed": False, "value": old}
        state[entry.entry_id] = time.monotonic()
        reply = await client.async_send_raw(write_frame(f"MNCHGC{value:03d}"))
        if not reply.lstrip("(").startswith("ACK"):
            raise HomeAssistantError(f"Inverter refused the write: {reply!r}")
        new = await _read_charge_current(client)
        if int(new) != value:
            raise HomeAssistantError(
                f"Write not confirmed: asked for {value} A, HEEP1[1] reads {new!r}"
            )
        _LOGGER.info("Charge current %s A -> %s A (verified)", old, new)
        return {"changed": True, "old": old, "new": new, "ack": reply}
    finally:
        await client.async_disconnect()


async def _handle_send_raw(call: ServiceCall) -> dict[str, Any]:
    """Diagnostics: push an arbitrary frame, return whatever comes back."""
    hass: HomeAssistant = call.hass
    client = SolarOfThingsBLEClient(
        hass,
        str(call.data["address"]).upper(),
        derive_key(call.data["dtu_id"]),
    )
    try:
        text = await client.async_send_raw(
            str(call.data["req"]).upper(),
            str(call.data.get("cmd_no") or "ABCD"),
            float(call.data.get("timeout") or 20.0),
        )
        return {"req": call.data["req"], "reply": text}
    finally:
        await client.async_disconnect()


SCHEMA_SET = vol.Schema(
    {
        vol.Required("value"): vol.All(vol.Coerce(int), vol.Range(min=1, max=120)),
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
    }
)


async def async_setup_services(hass: HomeAssistant) -> None:
    """Register the services once."""
    if not hass.services.has_service(DOMAIN, SERVICE_SET_CHARGE_CURRENT):
        hass.services.async_register(
            DOMAIN,
            SERVICE_SET_CHARGE_CURRENT,
            _handle_set_charge_current,
            schema=SCHEMA_SET,
            supports_response=SupportsResponse.ONLY,
        )
    if not hass.services.has_service(DOMAIN, SERVICE_SEND_RAW):
        hass.services.async_register(
            DOMAIN,
            SERVICE_SEND_RAW,
            _handle_send_raw,
            schema=SCHEMA_RAW,
            supports_response=SupportsResponse.ONLY,
        )
