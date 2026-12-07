"""Service-level tests: allow-list, snapshot, diff, restore and the write cycle.

No Home Assistant, no dongle, no sleep: the BLE client is replaced by a fake that
replays recorded blocks and applies whatever the test wants the inverter to do.
"""
from __future__ import annotations

import asyncio
import importlib
import sys
import types
from pathlib import Path

COMPONENT = Path(__file__).parents[1] / "custom_components" / "solar_of_things_ble"


# --- Home Assistant and bleak are stubbed so the package imports outside HA ----
class HomeAssistantError(Exception):
    pass


def _module(name: str, **attrs) -> types.ModuleType:
    mod = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(mod, key, value)
    sys.modules[name] = mod
    return mod


class _SupportsResponse:
    ONLY = "only"
    OPTIONAL = "optional"


if "homeassistant" not in sys.modules:
    _module("homeassistant")
    _module("homeassistant.core", HomeAssistant=object, ServiceCall=object,
            SupportsResponse=_SupportsResponse)
    _module("homeassistant.config_entries", ConfigEntry=object)
    _module("homeassistant.exceptions", HomeAssistantError=HomeAssistantError)
    _module("homeassistant.components")
    _module("homeassistant.components.bluetooth")
    _module("bleak", BleakClient=object)

PACKAGE = types.ModuleType("sotble")
PACKAGE.__path__ = [str(COMPONENT)]
sys.modules.setdefault("sotble", PACKAGE)

tap = importlib.import_module("sotble.services")

BASELINE = {
    "HSTS": "0 0 0 0".split(),
    "HEEP1": "0 050 090 14200100230 011 1 1 0 0 0 010 020 095 050 029.1 027.2 020.2 010 000".split(),
    "HEEP2": "1 022.0 020 022.0 022.5 027.0 0 029.2 060 120 030 0000 0000 05 0000 26.0 95000".split(),
    "HEEP3": "2048 2048 2048 0150 026.5 03600 150 1028 001 01520 2066 0000 000 03600 0000000".split(),
}


class FakeClient:
    """Replays blocks and lets a test script the effect of each write."""

    def __init__(self, blocks=None, writes=None, reply="ACK"):
        self.blocks = {k: list(v) for k, v in (blocks or BASELINE).items()}
        self.writes = list(writes or [])
        self.reply = reply
        self.sent: list[str] = []
        self.disconnected = False
        self.reads: dict[str, int] = {}

    async def async_send_raw(self, frame_hex: str) -> str:
        raw = bytes.fromhex(frame_hex)
        # Reads go out as the bare command + CR; writes carry a CRC before the CR.
        body = raw[:-1] if raw.endswith(b"\r") else raw
        text = body.decode("latin-1")
        if text not in self.blocks and len(body) > 2:
            text = body[:-2].decode("latin-1")    # writes carry a CRC before the CR
        self.sent.append(text)
        if text in self.blocks:
            self.reads[text] = self.reads.get(text, 0) + 1
            return f"({' '.join(self.blocks[text])}"
        if self.writes:
            self.writes.pop(0)(self, text)
        return f"({self.reply}"

    async def async_disconnect(self) -> None:
        self.disconnected = True


def run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def fake_hass():
    return types.SimpleNamespace(data={})


def fake_entry(entry_id="e1", model="SMT-4KW-24V", options=None):
    # ConfigEntry always carries an options dict; mirror that here.
    return types.SimpleNamespace(entry_id=entry_id, data={"model": model}, options=options or {})


class Call:
    def __init__(self, **data):
        self.data = data


def writes_of(client):
    """Only the frames that are not block reads."""
    return [frame for frame in client.sent if frame not in tap.BLOCKS]


def write(client, name, value, *, dry_run=False, confirm=False, allow_extended=False):
    return run(tap._do_write(
        fake_hass(), fake_entry(), client, tap.SETTINGS[name], name, value,
        dry_run, {}, Call(confirm=confirm, allow_extended=allow_extended),
    ))


# --- framing ---------------------------------------------------------------
def test_crc_matches_the_inverter():
    assert tap.crc16_xmodem(b"NAK") == 0xC1FE
    assert tap.write_frame("PCVV29.1").upper() == "5043565632392E3172E60D"


def test_same_value_bridges_block_padding():
    assert tap._same_value("029.1", "29.1")
    assert tap._same_value("03600", "3600")
    assert not tap._same_value("029.1", "29.2")
    assert tap._same_value("user", "user")


def test_fields_rejects_a_short_block():
    assert tap._fields("(1 2 3 4", "HSTS") == ["1", "2", "3", "4"]
    assert tap._fields("(1 2 3", "HSTS") is None
    assert tap._fields("(NAKss", "HEEP1") is None


# --- allow-list ------------------------------------------------------------
def test_validate_accepts_an_in_range_value():
    command, resolved = tap._validate("voltage_cv", 29.2, BASELINE, "24")
    assert command == "29.2"
    assert resolved[0] <= 29.2 <= resolved[1]


def test_validate_rejects_out_of_range():
    for name, value in (("voltage_cv", 32.0), ("charge_current_total", 100), ("battery_type", 10)):
        try:
            tap._validate(name, value, BASELINE, "24")
        except HomeAssistantError:
            continue
        raise AssertionError(f"{name}={value} should have been refused")


def test_validate_rejects_a_large_jump():
    # The block holds 29.1, so 27.3 is a 1.8 V jump while one write may move 0.4 V.
    try:
        tap._validate("voltage_cv", 27.3, BASELINE, "24")
    except HomeAssistantError as err:
        assert "at most" in str(err)
        return
    raise AssertionError("a 2.2 V jump should have been refused")


def test_validate_enforces_the_ordering():
    # float above the constant-charge voltage must be refused
    try:
        tap._validate("voltage_float", 27.8, BASELINE, "24")
    except HomeAssistantError:
        return
    raise AssertionError("float >= CV should have been refused")


def test_enum_settings_take_two_digits():
    command, _ = tap._validate("battery_type", 2, BASELINE, "24")
    assert command == "02"


def test_diff_reports_only_changed_fields():
    after = {k: list(v) for k, v in BASELINE.items()}
    after["HEEP1"][1] = "010"
    assert tap._diff(BASELINE, after) == ["HEEP1[1]: 050 -> 010"]


# --- reading ---------------------------------------------------------------
def test_read_block_retries_past_a_refusal():
    client = FakeClient()

    async def fake_send(frame_hex):
        raw = bytes.fromhex(frame_hex)
        text = (raw[:-1] if raw.endswith(b"\r") else raw).decode("latin-1")
        client.sent.append(text)
        if client.sent.count(text) == 1:
            return "(NAKss"
        return f"({' '.join(client.blocks[text])}"

    client.async_send_raw = fake_send
    assert run(tap._read_block(client, "HEEP1", retries=3))[1] == "050"


# --- the write cycle -------------------------------------------------------
def test_write_success_is_verified_and_recorded():
    def apply(client, _cmd):
        client.blocks["HEEP1"][1] = "010"

    client = FakeClient(writes=[apply])
    result = write(client, "charge_current_total", 10)
    assert result["changed"] is True and result["ack"].lstrip("(") == "ACK"
    assert writes_of(client) == ["MNCHGC010"]
    assert client.disconnected is True


def test_write_is_skipped_when_the_value_is_already_there():
    client = FakeClient()
    result = write(client, "charge_current_total", 50)
    assert result["changed"] is False
    assert writes_of(client) == []    # nothing was written
    assert client.disconnected is True


def test_write_restores_when_another_field_moves():
    def apply(client, _cmd):
        client.blocks["HEEP1"][1] = "010"
        client.blocks["HEEP2"][5] = "028.0"      # collateral damage

    def undo(client, cmd):
        assert cmd == "MNCHGC050"                # restore in command format
        client.blocks["HEEP1"][1] = "050"
        client.blocks["HEEP2"][5] = "027.0"

    client = FakeClient(writes=[apply, undo])
    try:
        write(client, "charge_current_total", 10)
    except HomeAssistantError as err:
        assert "residual=clean" in str(err), err
        return
    raise AssertionError("a collateral change should have aborted the write")


def test_write_restores_when_the_value_does_not_land():
    def apply(client, _cmd):
        pass                                     # ACK, but nothing changes

    def undo(client, _cmd):
        pass

    client = FakeClient(writes=[apply, undo])
    try:
        write(client, "charge_current_total", 10)
    except HomeAssistantError as err:
        assert "not confirmed" in str(err)
        return
    raise AssertionError("an ACK without effect should have been refused")


def test_refused_write_does_not_restore():
    client = FakeClient(reply="NAKss")
    try:
        write(client, "charge_current_total", 10)
    except HomeAssistantError as err:
        assert "refused" in str(err)
        assert writes_of(client) == ["MNCHGC010"]
        return
    raise AssertionError("NAK should have been refused")


def test_dry_run_touches_nothing():
    client = FakeClient()
    result = write(client, "charge_current_total", 10, dry_run=True)
    assert result["dry_run"] is True and result["target"] == "010"
    assert writes_of(client) == []                # only the block reads


def test_dangerous_setting_needs_confirmation():
    client = FakeClient()
    try:
        write(client, "battery_type", 2)
    except HomeAssistantError as err:
        assert "confirm" in str(err)
        assert writes_of(client) == []
        return
    raise AssertionError("a dangerous setting should need confirm")


def test_extended_setting_is_locked_by_default():
    client = FakeClient()
    try:
        write(client, "output_source_priority", 1, confirm=True)
    except HomeAssistantError as err:
        assert "extended" in str(err)
        assert writes_of(client) == []
        return
    raise AssertionError("an extended setting should be locked by default")


def test_extended_setting_opens_with_the_flag():
    def apply(client, _cmd):
        client.blocks["HEEP1"][0] = "1"

    client = FakeClient(writes=[apply])
    result = write(client, "output_source_priority", 1, confirm=True, allow_extended=True)
    assert result["changed"] is True
    assert writes_of(client) == ["POP01"]


def test_pop_is_a_whole_field_not_packed():
    command, _ = tap._validate("output_source_priority", 2, BASELINE, "24")
    assert command == "02"


def test_no_two_settings_share_a_field_or_a_command():
    """A duplicate would let one setting silently rewrite another's field."""
    fields = {}
    commands = {}
    for name, setting in tap.SETTINGS.items():
        spot = (setting.block, setting.index, setting.packed_pos)
        assert spot not in fields, f"{name} and {fields.get(spot)} share {spot}"
        fields[spot] = name
        if setting.command:
            assert setting.command not in commands, (
                f"{name} and {commands.get(setting.command)} both use {setting.command}"
            )
            commands[setting.command] = name


def test_enum_labels_cover_every_accepted_value():
    from sotble.const import ENUM_LABELS
    for name, labels in ENUM_LABELS.items():
        allowed = set(tap.SETTINGS[name].enum or ())
        assert allowed == {int(k) for k in labels}, name


def test_pending_write_blocks_a_second_change():
    hass, entry, client = fake_hass(), fake_entry(), FakeClient()
    hass.data[tap.PENDING_KEY] = {
        entry.entry_id: {"setting": "charge_current_total", "target": 10.0, "original": 40.0}
    }
    try:
        run(tap._do_write(hass, entry, client, tap.SETTINGS["voltage_cv"], "voltage_cv",
                          29.2, False, {}, Call(confirm=False)))
    except HomeAssistantError as err:
        assert "unconfirmed" in str(err)
        return
    raise AssertionError("an unconfirmed previous write should block the next one")


if __name__ == "__main__":
    import signal

    def _timeout(_signum, _frame):
        raise TimeoutError("test exceeded 15 s")

    signal.signal(signal.SIGALRM, _timeout)

    failures = 0
    for name, func in sorted(globals().items()):
        if name.startswith("test_") and callable(func):
            signal.alarm(15)
            try:
                func()
                print(f"ok   {name}")
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print(f"FAIL {name}: {type(exc).__name__}: {exc}")
            finally:
                signal.alarm(0)
    raise SystemExit(1 if failures else 0)
