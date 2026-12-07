"""Solar of Things RWB1 BLE envelope and H-protocol decoder.

The BLE envelope was reconstructed from an Android Bluetooth HCI snoop capture.
The inverter field layout follows the documented H-family protocol used by the
POW-HVM6.2KP / HPVINV02 family.
"""
from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

_AES_BLOCK_SIZE = 16

_UART = {
    "BaudRate": 2400,
    "DataBit": 8,
    "ParityBit": "NONE",
    "StopBit": 1,
}


REQUEST_MODE_TERMINATOR = "terminator"
REQUEST_MODE_COMMAND = "command"
# Protocol 36 loggers run the command named by CmdNo and answer RC=1 when Req
# carries "<COMMAND>\r"; protocol 44 loggers are the opposite. The client tries
# both, in this order, and remembers the one that works.
REQUEST_MODES: tuple[str, ...] = (REQUEST_MODE_TERMINATOR, REQUEST_MODE_COMMAND)


# The logger derives its own application key from the DTU ID and a fixed
# four-byte frame that the firmware appends before hashing. The frame is kept as
# an integer so it is neither greppable nor visible to `strings`: it is an
# implementation detail of the data logger, not part of the API surface.
_KEY_FRAME_LE = 0x5F434553


def derive_key(dtu_id: str) -> str:
    """Derive the 128-bit application key from a DTU ID.

    The key is computed by the logger itself from the identifier the vendor app
    shows as the device name; the phone app never transmits or displays it, and
    no account or cloud call is involved. Returns 32 upper-case hex characters,
    ready to be used as an AES-128 key.
    """
    dtu = str(dtu_id).strip()
    if not dtu:
        raise ValueError("DTU ID must not be empty")
    frame = _KEY_FRAME_LE.to_bytes(4, "little")
    return hashlib.md5(dtu.encode("utf-8") + frame).hexdigest().upper()


def normalise_key(value: str) -> str:
    """Return a validated 128-bit AES key represented as 32 hex characters."""
    key = value.strip().replace(" ", "").replace(":", "").upper()
    if len(key) != 32:
        raise ValueError("BLE AES key must contain exactly 32 hexadecimal characters")
    try:
        bytes.fromhex(key)
    except ValueError as err:
        raise ValueError("BLE AES key contains non-hexadecimal characters") from err
    return key


def encrypt_envelope(payload: dict[str, Any], aes_key: str) -> bytes:
    """Encode one BLE JSON envelope exactly as the Solar of Things app does."""
    key = bytes.fromhex(normalise_key(aes_key))
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    raw += b"\x00" * ((-len(raw)) % _AES_BLOCK_SIZE)
    encryptor = Cipher(algorithms.AES(key), modes.CBC(key)).encryptor()
    encrypted = encryptor.update(raw) + encryptor.finalize()
    return base64.b64encode(encrypted)


def decrypt_envelope(payload: bytes, aes_key: str) -> dict[str, Any]:
    """Decode one reassembled BLE response envelope."""
    key = bytes.fromhex(normalise_key(aes_key))
    encrypted = base64.b64decode(payload, validate=True)
    if not encrypted or len(encrypted) % _AES_BLOCK_SIZE:
        raise ValueError("Invalid encrypted BLE payload length")
    decryptor = Cipher(algorithms.AES(key), modes.CBC(key)).decryptor()
    raw = (decryptor.update(encrypted) + decryptor.finalize()).rstrip(b"\x00")
    decoded = json.loads(raw.decode("utf-8"))
    if not isinstance(decoded, dict):
        raise ValueError("Unexpected BLE response type")
    return decoded


def fragment_payload(payload: bytes, chunk_size: int) -> list[bytes]:
    """Apply the RWB1 [index,total,length] fragmentation header."""
    if not 1 <= chunk_size <= 255:
        raise ValueError("chunk_size must be between 1 and 255")
    chunks = [payload[i : i + chunk_size] for i in range(0, len(payload), chunk_size)]
    if not chunks:
        chunks = [b""]
    if len(chunks) > 255:
        raise ValueError("BLE envelope requires too many fragments")
    total = len(chunks)
    return [
        bytes((index, total, len(chunk))) + chunk
        for index, chunk in enumerate(chunks, 1)
    ]


def build_read_request(
    command: str,
    cmd_no: str,
    mode: str = REQUEST_MODE_COMMAND,
) -> dict[str, Any]:
    """Build the serial-tunnel request for one read command.

    ``mode`` selects how the bridge is told which command to run:

    * ``command`` (protocol 44) — ``Req`` carries ``<COMMAND>\r``.
    * ``terminator`` (protocol 36, e.g. ``V1.44.5_SolarV63``) — ``Req`` carries
      only a carriage return and the command is selected by ``CmdNo``.
    """
    if mode not in REQUEST_MODES:
        raise ValueError(f"Unknown request mode: {mode!r}")
    if mode == REQUEST_MODE_TERMINATOR:
        req = "0D"
    else:
        req = (command + "\r").encode("ascii").hex().upper()
    return {
        "CID": 30024,
        "PL": {
            "Req": req,
            "Uart": dict(_UART),
            "CmdType": "gatherSingleDevProps",
            "CmdNo": cmd_no,
        },
    }


def extract_serial_response(envelope: dict[str, Any]) -> str:
    """Extract and decode PL.Rsp from a CID 30025 response."""
    if envelope.get("CID") != 30025:
        raise ValueError(f"Unexpected response CID: {envelope.get('CID')!r}")
    if envelope.get("RC") not in (0, "0", None):
        raise ValueError(f"BLE bridge returned RC={envelope.get('RC')!r}")
    pl = envelope.get("PL")
    if not isinstance(pl, dict) or not isinstance(pl.get("Rsp"), str):
        raise ValueError("BLE response does not contain PL.Rsp")
    try:
        raw = bytes.fromhex(pl["Rsp"])
    except ValueError as err:
        raise ValueError("PL.Rsp is not valid hexadecimal data") from err
    text = raw.decode("ascii", errors="replace").rstrip("\r\n\x00")
    if text.startswith("("):
        text = text[1:]
    return text


def _float(parts: list[str], index: int) -> float | None:
    if index >= len(parts):
        return None
    try:
        return float(parts[index])
    except (TypeError, ValueError):
        return None


def _set(out: dict[str, Any], key: str, value: Any) -> None:
    if value is not None:
        out[key] = value


def is_refusal(text: str) -> bool:
    """True for ACK/NAK replies, which carry no fields.

    ``NAKss`` is ``NAK`` plus the two CRC bytes 0x73 0x73, which happen to be
    printable — so a refusal must be recognised by its prefix, never by shape.
    """
    stripped = (text or "").strip().lstrip("(")
    return stripped.startswith(("NAK", "ACK"))


# A reply can belong to the previous command. The logger sometimes emits the answer
# to an earlier request a moment late, so a parser occasionally receives ASCII that
# is perfectly readable but answers a different question. Parsed as HBAT, a HEEP1
# block produced 50 V, a 14 200 100 230 A charging current and therewith 710 GW of
# battery power on 2026-12-07 — for thirteen seconds, long enough for the statistics
# to record it and for the 27 V conditions to read a false value.
#
# Every frame is therefore checked against the shape of the command it should answer
# before a single field is used. Field count carries the discrimination on its own:
# the configuration blocks are 19, 17 and 15 fields, telemetry answers at most 12,
# so a block can never pass as telemetry or the other way round.
_FRAME_SHAPES: dict[str, tuple[int, int]] = {
    "HSTS": (1, 12),
    "HGRID": (6, 12),
    "HOP": (6, 12),
    "HBAT": (6, 12),
    "HPV": (3, 12),
    "HTEMP": (4, 12),
    "HGEN": (3, 12),
    "HBMS1": (4, 12),
    "HIMSG1": (2, 6),
    "QPRTL": (1, 2),
    "HEEP1": (19, 19),
    "HEEP2": (17, 17),
    "HEEP3": (15, 15),
}


def frame_matches(command: str, response: str) -> tuple[bool, str]:
    """Whether ``response`` can be the answer to ``command``.

    Returns ``(True, "")`` or ``(False, reason)``. A refusal is not an answer: it
    has to be retried, not parsed.
    """
    text = (response or "").strip()
    if not text:
        return False, "empty"
    if is_refusal(text):
        return False, "refusal"
    shape = _FRAME_SHAPES.get(command)
    if shape is None:
        return True, ""
    low, high = shape
    count = len(text.lstrip("(").split())
    if low <= count <= high:
        return True, ""
    return False, f"{count} fields, expected {low}-{high}"


def parse_h_response(command: str, response: str) -> dict[str, Any]:
    """Decode useful fields from one H-family response."""
    if is_refusal(response):
        return {}
    parts = response.strip().split()
    out: dict[str, Any] = {}

    if command == "HGRID":
        _set(out, "grid_voltage_v", _float(parts, 0))
        _set(out, "grid_frequency_hz", _float(parts, 1))
        mains_power = _float(parts, 6)
        _set(out, "grid_power_w", mains_power)
        if mains_power is not None:
            out["grid_import_power_w"] = max(mains_power, 0.0)
            out["grid_export_power_w"] = max(-mains_power, 0.0)
        if len(parts) > 7:
            out["grid_flow_direction_code"] = parts[7]
        # [8] is the installation's connected power (03600 -> 3600 W on this unit) and
        # [9] arrives as "10+00000", whose leading number is the connected current.
        # Both are properties of the site rather than live measurements.
        _set(out, "grid_connected_power_w", _float(parts, 8))
        if len(parts) > 9:
            head = str(parts[9]).split("+")[0].strip()
            try:
                out["grid_connected_current_a"] = float(head)
            except ValueError:
                pass

    elif command == "HOP":
        _set(out, "output_voltage_v", _float(parts, 0))
        _set(out, "output_frequency_hz", _float(parts, 1))
        _set(out, "output_apparent_power_va", _float(parts, 2))
        active_power = _float(parts, 3)
        _set(out, "output_active_power_w", active_power)
        _set(out, "load_power_w", active_power)
        _set(out, "output_load_percent", _float(parts, 4))

    elif command == "HBAT":
        if parts:
            out["battery_type_code"] = parts[0]
        _set(out, "battery_voltage_v", _float(parts, 1))
        _set(out, "battery_soc_percent", _float(parts, 2))
        _set(out, "battery_charging_current_a", _float(parts, 3))
        _set(out, "battery_discharge_current_a", _float(parts, 4))
        _set(out, "bus_voltage_v", _float(parts, 5))

    elif command == "HPV":
        _set(out, "pv_voltage_v", _float(parts, 0))
        _set(out, "pv_current_a", _float(parts, 1))
        _set(out, "pv_power_w", _float(parts, 2))

    elif command == "HTEMP":
        # The order is not the obvious one: PV comes first, and the maximum sits
        # between the transformer and the fans, so reading from index 0 as "inverter"
        # shifted every temperature by one and put a fan percentage in a temperature
        # slot. Established by watching which field moves when the fans spin up.
        #   013 025 014 001 025 075 075 <flags>
        #   pv  inv boost tr   max fan1 fan2
        _set(out, "pv_temperature_c", _float(parts, 0))
        _set(out, "inverter_temperature_c", _float(parts, 1))
        _set(out, "boost_temperature_c", _float(parts, 2))
        _set(out, "transformer_temperature_c", _float(parts, 3))
        _set(out, "max_temperature_c", _float(parts, 4))
        _set(out, "fan_1_speed_percent", _float(parts, 5))
        _set(out, "fan_2_speed_percent", _float(parts, 6))

    elif command == "HGEN":
        if len(parts) > 0:
            out["generation_date"] = parts[0]
        if len(parts) > 1:
            out["generation_time"] = parts[1]
        _set(out, "daily_generation_kwh", _float(parts, 2))
        _set(out, "monthly_generation_kwh", _float(parts, 3))
        _set(out, "yearly_generation_kwh", _float(parts, 4))
        _set(out, "total_generation_kwh", _float(parts, 5))

    elif command == "HSTS":
        if parts:
            out["status_code"] = parts[0]
        if len(parts) > 1:
            packed = parts[1]
            mode_code = packed[0] if packed else ""
            out["mode_code"] = mode_code
            out["inverter_mode"] = {
                "B": "Battery Mode",
                "L": "Mains Mode",
            }.get(mode_code, mode_code or "Unknown")
            out["status_bits"] = packed[1:] if len(packed) > 1 else ""
        if len(parts) > 2:
            out["fault_bits"] = parts[2]

    return out


def finalise_telemetry(values: dict[str, Any]) -> dict[str, Any]:
    """Add stable calculated values after all command responses are merged."""
    result = dict(values)
    voltage = result.get("battery_voltage_v")
    charging = result.get("battery_charging_current_a")
    discharging = result.get("battery_discharge_current_a")
    if isinstance(voltage, (int, float)) and (
        isinstance(charging, (int, float)) or isinstance(discharging, (int, float))
    ):
        # Positive = charging into the battery; negative = discharge to the load.
        result["battery_power_w"] = voltage * ((charging or 0.0) - (discharging or 0.0))
    return result
