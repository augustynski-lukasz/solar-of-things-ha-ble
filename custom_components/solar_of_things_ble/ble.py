"""BLE transport for the Solar of Things RWB1 data logger."""
from __future__ import annotations

import asyncio
import base64
import logging
from typing import Any

from bleak import BleakClient
from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant

from .const import (
    CAPTURED_READ_PROBE_B64,
    ENUM_LABELS,
    NOTIFY_UUID,
    READ_COMMANDS,
    SERVICE_UUID,
    WRITE_UUID,
)
from .protocol import (
    is_refusal,
    REQUEST_MODES,
    build_read_request,
    decrypt_envelope,
    encrypt_envelope,
    extract_serial_response,
    finalise_telemetry,
    fragment_payload,
    frame_matches,
    parse_h_response,
)

_LOGGER = logging.getLogger(__name__)


class SolarOfThingsBLEError(RuntimeError):
    """Base BLE transport error."""


def _window(raw: str) -> str:
    """Turn the packed schedule field into a readable range ('' means disabled)."""
    raw = (raw or "").strip()
    if len(raw) != 4 or not raw.isdigit():
        return raw
    if raw == "0000":
        return "off"
    return f"{raw[:2]}:00-{raw[2:]}:00"


class SolarOfThingsBLEClient:
    """Maintain one local BLE connection and issue sequential read commands."""

    def __init__(
        self,
        hass: HomeAssistant,
        address: str,
        aes_key: str | None = None,
    ) -> None:
        self.hass = hass
        self.address = address.upper()
        self.aes_key = aes_key or None
        self._client: BleakClient | None = None
        self._command_lock = asyncio.Lock()
        self._decoded_response_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._raw_response_queue: asyncio.Queue[bytes] = asyncio.Queue()
        self._rx_parts: dict[int, bytes] = {}
        self._rx_total: int | None = None
        self._req_mode: str | None = None
        self._last_values: dict[str, Any] = {}
        self._rejected_frames = 0
        self._poll_cycle = 0

    def _disconnected(self, _client: BleakClient) -> None:
        _LOGGER.debug("Solar of Things BLE device %s disconnected", self.address)
        self._client = None
        self._rx_parts.clear()
        self._rx_total = None

    async def _ensure_connected(self) -> BleakClient:
        if self._client is not None and self._client.is_connected:
            return self._client

        ble_device = bluetooth.async_ble_device_from_address(
            self.hass, self.address, connectable=True
        )
        if ble_device is None:
            raise SolarOfThingsBLEError(
                f"Bluetooth device {self.address} is not currently reachable "
                "by a connectable Home Assistant Bluetooth adapter"
            )

        client = BleakClient(
            ble_device,
            disconnected_callback=self._disconnected,
            timeout=20.0,
        )
        try:
            await client.connect()
            service = client.services.get_service(SERVICE_UUID)
            write_char = client.services.get_characteristic(WRITE_UUID)
            notify_char = client.services.get_characteristic(NOTIFY_UUID)
            if service is None:
                raise SolarOfThingsBLEError(
                    f"Device {self.address} does not expose Solar of Things service FEE7"
                )
            if write_char is None:
                raise SolarOfThingsBLEError(
                    "Solar of Things write characteristic FED5 not found"
                )
            if notify_char is None:
                raise SolarOfThingsBLEError(
                    "Solar of Things response characteristic FED6 not found"
                )

            _LOGGER.debug(
                "Solar of Things GATT ready: address=%s write_properties=%s "
                "notify_properties=%s",
                self.address,
                list(write_char.properties),
                list(notify_char.properties),
            )
            await client.start_notify(NOTIFY_UUID, self._notification)
            # The Android app has a small gap between enabling indications and
            # the first application write. Give the RWB1 the same settling time.
            await asyncio.sleep(0.15)
        except Exception:
            try:
                await client.disconnect()
            except Exception:  # pragma: no cover - best effort cleanup
                pass
            raise

        self._client = client
        _LOGGER.debug(
            "Connected to Solar of Things BLE device %s (MTU %s)",
            self.address,
            client.mtu_size,
        )
        return client

    async def async_validate_gatt(self) -> dict[str, Any]:
        """Verify that HA can connect and access the expected RWB1 GATT service."""
        client = await self._ensure_connected()
        return {
            "ble_connected": bool(client.is_connected),
            "probe_status": "gatt_connected",
            "probe_response_bytes": 0,
        }

    def _notification(self, _sender: Any, data: bytearray) -> None:
        raw = bytes(data)
        if len(raw) < 3:
            _LOGGER.debug(
                "Solar of Things received short FED6 notification: %s", raw.hex()
            )
            return

        index, total, length = raw[0], raw[1], raw[2]
        fragment = raw[3 : 3 + length]
        _LOGGER.debug(
            "Solar of Things FED6 fragment index=%s total=%s length=%s actual=%s",
            index,
            total,
            length,
            len(fragment),
        )
        if index < 1 or total < 1 or index > total or len(fragment) != length:
            _LOGGER.debug("Ignoring malformed Solar of Things BLE fragment")
            return

        if index == 1:
            self._rx_parts = {}
            self._rx_total = total
        if self._rx_total != total:
            self._rx_parts = {}
            self._rx_total = total

        self._rx_parts[index] = fragment
        if not all(part in self._rx_parts for part in range(1, total + 1)):
            return

        payload = b"".join(self._rx_parts[part] for part in range(1, total + 1))
        self._rx_parts = {}
        self._rx_total = None

        self._raw_response_queue.put_nowait(payload)

        if not self.aes_key:
            return

        try:
            decoded = decrypt_envelope(payload, self.aes_key)
        except Exception as err:
            _LOGGER.debug("Could not decrypt Solar of Things BLE response: %s", err)
            return
        self._decoded_response_queue.put_nowait(decoded)

    def _clear_response_queues(self) -> None:
        for queue in (self._raw_response_queue, self._decoded_response_queue):
            while not queue.empty():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    break

    async def _write_application_payload(
        self, client: BleakClient, payload: bytes
    ) -> None:
        # ATT Write Request leaves MTU-3 bytes for the characteristic value.
        # The RWB1 then uses three value bytes for [index,total,length], so the
        # application payload per fragment is MTU-6. The Android HCI capture
        # shows the same 216-byte request being sent as 12x18-byte fragments at
        # a small MTU and as one 216-byte fragment after a larger MTU was
        # negotiated. Do not artificially cap this at 192 bytes.
        mtu = int(getattr(client, "mtu_size", 23) or 23)
        chunk_size = max(1, min(255, mtu - 6))
        fragments = fragment_payload(payload, chunk_size)
        _LOGGER.debug(
            "Solar of Things FED5 write: payload=%s bytes mtu=%s chunk=%s fragments=%s",
            len(payload),
            mtu,
            chunk_size,
            len(fragments),
        )
        for fragment in fragments:
            await client.write_gatt_char(WRITE_UUID, fragment, response=True)

    async def async_probe(self) -> dict[str, Any]:
        """Replay a captured read-only packet and report whether the logger answers."""
        async with self._command_lock:
            client = await self._ensure_connected()
            self._clear_response_queues()
            payload = CAPTURED_READ_PROBE_B64.encode("ascii")
            await self._write_application_payload(client, payload)

            try:
                async with asyncio.timeout(4.0):
                    response = await self._raw_response_queue.get()
            except TimeoutError:
                _LOGGER.debug(
                    "Solar of Things BLE application probe timed out; GATT connection remains valid"
                )
                return {
                    "ble_connected": bool(client.is_connected),
                    "probe_status": "no_response",
                    "probe_response_bytes": 0,
                    "probe_response_base64": None,
                }

            try:
                base64.b64decode(response, validate=True)
                response_is_base64 = True
            except Exception:
                response_is_base64 = False

            _LOGGER.debug(
                "Solar of Things keyless probe response: %d bytes, base64=%s, prefix=%r",
                len(response),
                response_is_base64,
                response[:24],
            )
            return {
                "ble_connected": True,
                "probe_status": "responding",
                "probe_response_bytes": len(response),
                "probe_response_base64": response_is_base64,
            }

    async def _send_read(self, command: str, cmd_no: str) -> str:
        if not self.aes_key:
            raise SolarOfThingsBLEError(
                "Decoded reads require the Solar of Things application AES key"
            )

        async with self._command_lock:
            client = await self._ensure_connected()
            self._clear_response_queues()

            modes = [self._req_mode] if self._req_mode else list(REQUEST_MODES)
            last_rc: Any = None
            for mode in modes:
                envelope = build_read_request(command, cmd_no, mode)
                encrypted = encrypt_envelope(envelope, self.aes_key)
                await self._write_application_payload(client, encrypted)

                try:
                    async with asyncio.timeout(4.0):
                        response = await self._decoded_response_queue.get()
                except TimeoutError as err:
                    if not self._raw_response_queue.empty():
                        raise SolarOfThingsBLEError(
                            f"{command} replied, but the response could not be decrypted; "
                            "check the AES key"
                        ) from err
                    raise SolarOfThingsBLEError(
                        f"Timed out waiting for {command} response"
                    ) from err

                try:
                    raw = extract_serial_response(response)
                except ValueError as err:
                    last_rc = response.get("RC")
                    _LOGGER.debug("%s rejected in mode %s (RC=%s)", command, mode, last_rc)
                    self._clear_response_queues()
                    continue
                self._req_mode = mode
                return raw

            raise SolarOfThingsBLEError(
                f"{command} rejected by the bridge (last RC={last_rc}); "
                "no supported request mode was accepted"
            )

    async def async_send_raw(self, req_hex: str, cmd_no: str = "ABCD",
                             timeout: float = 20.0, full: bool = False) -> str | dict:
        """Send one raw serial frame through the bridge and return the ASCII reply.

        With ``full=True`` the whole decrypted envelope is returned instead of the
        UART text, so metadata the dongle attaches (device identity, counters) can
        be inspected.

        Reads that exist in the protocol table pass their own ``CmdNo``; measured on
        this logger, ``dHrK`` for HEEP2 answered 3 times out of 8 where the unused
        placeholder answered none. Writes have no ``CmdNo`` in that table at all, and
        there an unused one is required: it makes the dongle forward ``Req`` verbatim
        to the inverter UART instead of running a command of its own.
        """
        async with self._command_lock:
            client = await self._ensure_connected()
            # The dongle sometimes emits the answer to the *previous* request a
            # moment late; clearing twice around a short pause keeps a stale frame
            # from being mistaken for this request's reply.
            self._clear_response_queues()
            await asyncio.sleep(0.25)
            self._clear_response_queues()
            envelope = {
                "CID": 30024,
                "PL": {
                    "Req": req_hex.upper(),
                    "Uart": {
                        "BaudRate": 2400,
                        "DataBit": 8,
                        "ParityBit": "NONE",
                        "StopBit": 1,
                    },
                    "CmdType": "gatherSingleDevProps",
                    "CmdNo": cmd_no,
                },
            }
            await self._write_application_payload(
                client, encrypt_envelope(envelope, self.aes_key or "")
            )
            try:
                async with asyncio.timeout(timeout):
                    response = await self._decoded_response_queue.get()
            except TimeoutError as err:
                raise SolarOfThingsBLEError(
                    f"Timed out waiting for {req_hex} reply"
                ) from err

        if full:
            return response
        return extract_serial_response(response)

    async def async_send_envelope(self, cmd_type: str, payload: dict | None = None,
                                  cmd_no: str = "ABCD", timeout: float = 15.0) -> dict:
        """Send a custom envelope and return the whole decrypted reply.

        Used to probe whether the dongle understands property-based requests
        (``PL`` carrying field names) in addition to the raw UART tunnel.
        """
        async with self._command_lock:
            client = await self._ensure_connected()
            self._clear_response_queues()
            await asyncio.sleep(0.25)
            self._clear_response_queues()
            envelope = {
                "CID": 30024,
                "PL": {
                    **(payload or {}),
                    "Uart": {
                        "BaudRate": 2400,
                        "DataBit": 8,
                        "ParityBit": "NONE",
                        "StopBit": 1,
                    },
                    "CmdType": cmd_type,
                    "CmdNo": cmd_no,
                },
            }
            await self._write_application_payload(
                client, encrypt_envelope(envelope, self.aes_key or "")
            )
            try:
                async with asyncio.timeout(timeout):
                    return await self._decoded_response_queue.get()
            except TimeoutError:
                return {}

    async def _read_with_reconnect(self, command: str, cmd_no: str) -> str:
        """Read one command; a link-level error triggers one reconnect + retry.

        The ESP32 Bluetooth proxy drops the GATT link now and then (error 133 on
        the notify handle). Without this, a single dropped link fails the whole
        poll and every entity falls back to unavailable for the next cycle, even
        though the logger answers again half a second later.
        """
        try:
            return await self._send_read(command, cmd_no)
        except SolarOfThingsBLEError as err:
            if "rejected by the bridge" in str(err):
                raise  # the logger answered; reconnecting will not help
            _LOGGER.debug("Link error on %s (%s); reconnecting once", command, err)
        except Exception as err:  # noqa: BLE001 - bleak/proxy level
            _LOGGER.debug("Link error on %s (%s); reconnecting once", command, err)

        await self.async_disconnect()
        await asyncio.sleep(0.4)
        return await self._send_read(command, cmd_no)

    def _frame_ok(self, command: str, text: str) -> bool:
        """Check that a reply belongs to the command, counting the ones that do not."""
        ok, reason = frame_matches(command, text)
        if not ok:
            self._rejected_frames += 1
            _LOGGER.debug("%s reply rejected: %s", command, reason)
        return ok

    async def _read_checked(self, command: str, cmd_no: str) -> str | None:
        """Read one command and make sure the answer actually belongs to it.

        The logger occasionally hands back the frame of the previous request, which
        is valid ASCII but answers another question — parsed as HBAT, a HEEP1 block
        once produced 50 V and a 14-billion-amp charging current. One retry covers
        it: a stale frame is a leftover, not a state the logger settles into.
        """
        for attempt in (1, 2):
            raw = await self._read_with_reconnect(command, cmd_no)
            ok, reason = frame_matches(command, raw)
            if ok:
                return raw
            self._rejected_frames += 1
            _LOGGER.debug(
                "%s answered by another frame (%s), attempt %d", command, reason, attempt
            )
            await asyncio.sleep(0.3)
        return None

    async def _read_config(self, values: dict[str, Any]) -> None:
        """Read the raw frames that carry identity and configuration."""
        # Identity: this firmware has no named CmdNo for HIMSG1, so read it raw.
        try:
            info = await self.async_send_raw("48494d5347310d", cmd_no="hR6Y")  # HIMSG1
            _LOGGER.debug("HIMSG1 raw -> %s", info)
            parts = [] if is_refusal(info) else info.strip().lstrip("(").split()
            if len(parts) >= 2 and self._frame_ok("HIMSG1", str(info)):
                values["software_version"] = parts[0]
                values["software_date"] = parts[1]
                if len(parts) > 2:
                    values["hardware_variant"] = parts[2]
        except Exception as err:  # noqa: BLE001 - identity is optional
            _LOGGER.debug("HIMSG1 read failed: %s", err)

        # QPRTL carries the device type code ("HPVINV08" here);
        # HBMS1 carries the BMS limits, which are otherwise invisible locally.
        try:
            dtype = await self.async_send_raw(b"QPRTL\r".hex().upper(), cmd_no="SUCV")
            _LOGGER.debug("QPRTL raw -> %s", dtype)
            if dtype and not is_refusal(dtype) and self._frame_ok("QPRTL", str(dtype)):
                values["device_type"] = dtype.strip().lstrip("(").strip()
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("QPRTL read failed: %s", err)

        try:
            bms = await self.async_send_raw(b"HBMS1\r".hex().upper(), cmd_no="Yavb")
            _LOGGER.debug("HBMS1 raw -> %s", bms)
            parts = bms.strip().lstrip("(").split() if bms and not is_refusal(bms) else []
            if len(parts) >= 6 and self._frame_ok("HBMS1", str(bms)):
                def _num(text: str) -> float | str:
                    try:
                        return round(float(text), 1)
                    except ValueError:
                        return text

                values["bms_discharge_voltage_limit"] = _num(parts[2])
                values["bms_charge_voltage_limit"] = _num(parts[3])
                values["bms_charge_current_limit"] = _num(parts[4])
                values["bms_soc"] = _num(parts[5])
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("HBMS1 read failed: %s", err)

        # HEEP1 holds the enum settings as characters inside packed fields; they are
        # published as their labels ("USE", "SNU") because a bare digit says nothing.
        try:
            heep1 = await self.async_send_raw(b"HEEP1\r".hex().upper(), cmd_no="93VQ")
            _LOGGER.debug("HEEP1 raw -> %s", heep1)
            parts = heep1.strip().lstrip("(").split() if heep1 and not is_refusal(heep1) else []
            if parts and self._frame_ok("HEEP1", str(heep1)):
                packed, freq = parts[3], parts[4]
                values["output_source_priority"] = ENUM_LABELS["output_source_priority"].get(
                    parts[0], parts[0]
                )
                if len(packed) > 2:
                    values["grid_working_range"] = ENUM_LABELS["grid_working_range"].get(
                        packed[0], packed[0]
                    )
                    values["battery_type"] = ENUM_LABELS["battery_type"].get(packed[2], packed[2])
                if len(freq) > 2:
                    values["charger_priority"] = ENUM_LABELS["charger_priority"].get(
                        freq[2], freq[2]
                    )
                values["bms_function"] = "On" if parts[9] == "1" else "Off"
                if len(packed) > 3:
                    values["pv_energy_feeding_priority"] = ENUM_LABELS[
                        "pv_energy_feeding_priority"
                    ].get(packed[3], packed[3])
                values["output_mode"] = ENUM_LABELS["output_mode"].get(parts[8], parts[8])
                if len(parts[18]) > 0:
                    values["grid_connection_function"] = ENUM_LABELS[
                        "grid_connection_function"
                    ].get(parts[18][0], parts[18][0])
                # Rated voltage and frequency are readable but deliberately not writable
                # (V230 / F50 are the frames behind the 230->120 V mistake), so they are
                # published as diagnostics that stay disabled until asked for.
                if len(packed) >= 11:
                    values["rated_voltage"] = packed[8:11]
                values["rated_frequency"] = "60" if freq[0] == "1" else "50"
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("HEEP1 read failed: %s", err)

        # HEEP2 carries the schedule windows, which are read-only for us: the logger
        # only accepts them from its own server link. Showing them is still useful.
        try:
            heep2 = await self.async_send_raw(b"HEEP2\r".hex().upper(), cmd_no="dHrK")
            _LOGGER.debug("HEEP2 raw -> %s", heep2)
            parts = heep2.strip().lstrip("(").split() if heep2 and not is_refusal(heep2) else []
            if parts and self._frame_ok("HEEP2", str(heep2)):
                values["equalization_enable"] = "On" if parts[6] == "1" else "Off"
                values["ac_charging_window"] = _window(parts[11])
                values["output_window"] = _window(parts[12])
                values["output_open_stop_window"] = _window(parts[14])
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("HEEP2 read failed: %s", err)


    async def async_poll(self) -> dict[str, Any]:
        """Poll decoded telemetry, or run the keyless application-level probe."""
        if not self.aes_key:
            return await self.async_probe()

        # Sticky telemetry: a command that fails in this cycle keeps its previous
        # value instead of publishing 'unknown' and repainting the history with a
        # gap, which is what a dropped BLE link produces on its own.
        values: dict[str, Any] = dict(self._last_values)
        try:
            for command, cmd_no in READ_COMMANDS:
                try:
                    raw = await self._read_checked(command, cmd_no)
                    if raw is None:
                        continue
                    _LOGGER.debug("%s -> %s", command, raw)
                    values.update(parse_h_response(command, raw))
                except SolarOfThingsBLEError as err:
                    # A single rejected record must not blank every sensor: some
                    # firmwares omit individual commands (HGEN on the SMT family
                    # answers, HTEMP may not on others).
                    _LOGGER.debug("Command %s failed: %s", command, err)
        except Exception:
            await self.async_disconnect()
            raise

        # Configuration blocks change when someone changes them, not every cycle:
        # reading all five raw commands on each poll is what made the logger fall
        # behind at a ten-second interval. They are refreshed every sixth cycle.
        self._poll_cycle += 1
        read_config_blocks = self._poll_cycle == 1 or self._poll_cycle % 6 == 0

        if read_config_blocks:
            await self._read_config(values)

        values["rejected_frames"] = self._rejected_frames
        self._last_values = dict(values)
        values["ble_connected"] = True
        values["probe_status"] = "decoded"
        return finalise_telemetry(values)

    async def async_disconnect(self) -> None:
        """Stop notifications and close the active GATT connection."""
        client = self._client
        self._client = None
        self._rx_parts.clear()
        self._rx_total = None
        if client is not None and client.is_connected:
            try:
                await client.stop_notify(NOTIFY_UUID)
            except Exception:
                pass
            try:
                await client.disconnect()
            except Exception:
                pass
