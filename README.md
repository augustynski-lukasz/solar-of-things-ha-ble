# Solar of Things BLE for Home Assistant

Local Bluetooth integration for the Siseli / WiFi Relabs **RWB1** data logger used by Solar of Things with the **POW-HVM6.2KP / HPVINV02** H-family inverter protocol.

> **This is a fork** of [keiprojects/solar-of-things-ha-ble](https://github.com/keiprojects/solar-of-things-ha-ble)
> (`augustynski-lukasz/solar-of-things-ha-ble`, `v0.2.0`) that adds two things on top of upstream:
> a **DTU-ID → AES key** derivation so the vendor app is not needed, and support for **gather
> protocol 36** loggers (EASUN SMT-4KW-24V-WIFI, firmware `V1.44.5_SolarV63`), which select the
> command from `CmdNo` and reject the upstream request shape with `RC=1`. Install it as a HACS
> custom repository. Everything upstream does still works: the request shape is chosen at runtime.

## Current status

**v0.2.0 — hardware-specific read-only beta**

Two modes are available:

- **Keyless diagnostic mode:** only the BLE address is required. Setup validates the real RWB1 GATT service (`FEE7`, `FED5`, `FED6`) and adds the device even if the encrypted application probe does not answer.
- **Decoded telemetry mode:** when the Solar of Things application AES key is available, requests and responses are encrypted/decrypted and inverter telemetry is exposed.

No inverter setting writes are enabled.

## What the Android HCI capture proves

The official Solar of Things app uses:

- Service: `0000fee7-0000-1000-8000-00805f9b34fb`
- Write characteristic: `0000fed5-0000-1000-8000-00805f9b34fb`
- Indication characteristic: `0000fed6-0000-1000-8000-00805f9b34fb`
- UART tunnel: **2400 baud, 8-N-1**
- Request CID: `30024`
- Response CID: `30025`
- AES: **128-bit CBC**
- Encoding: Base64
- RWB1 fragment header: `[index, total, payload length]`

The capture also shows the same 216-byte application request being sent as many small fragments at a small ATT MTU and as **one 216-byte fragment** once a larger MTU is available. v0.1.2 now uses the negotiated MTU instead of artificially capping request fragments at 192 bytes.

## Install / update through HACS

1. Open **HACS → Integrations**.
2. Open **Solar of Things BLE**.
3. Update/redownload to **v0.1.2**.
4. Restart Home Assistant.
5. Go to **Settings → Devices & services**.
6. Use the automatically discovered **Solar of Things BLE** device, or add the integration manually.

## Test without an AES key

1. Completely close **Solar of Things Proximal Monitoring** on the phone.
2. Add the discovered RWB1.
3. Leave **BLE AES key** blank.
4. Submit.

If Home Assistant can connect to the expected `FEE7/FED5/FED6` GATT service, setup now succeeds even if the encrypted replay receives no reply.

After setup, inspect:

- **BLE Probe Status**
  - `responding` = an encrypted `FED6` application response was received
  - `no_response` = GATT is connected but the replay did not receive an application response
- **BLE Probe Response Bytes**
  - greater than `0` when a complete encrypted application response was received

This distinction lets us debug the real logger without Home Assistant rejecting the integration during setup.

## Debug logging

```yaml
logger:
  default: info
  logs:
    custom_components.solar_of_things_ble: debug
```

v0.1.2 debug output includes:

- successful GATT connection
- `FED5` write size, negotiated MTU, chunk size and fragment count
- every `FED6` fragment index/total/length
- completed encrypted response size

The AES key is never logged.

## Decoded read commands

| Command | Captured CmdNo |
|---|---|
| `HSTS` | `eo8w` |
| `HGRID` | `WdRR` |
| `HOP` | `2l0E` |
| `HBAT` | `2ONL` |
| `HPV` | `Mpod` |
| `HTEMP` | `V4W3` |
| `HGEN` | `COST` |

When decoded mode is available, the integration exposes PV, load, grid, battery, operating mode, temperatures, energy generation and status/fault data.

Battery power uses:

```text
battery_voltage × (charging_current - discharge_current)
```

So **charging is positive** and **discharging is negative**.

## Firmware compatibility (protocol 36 vs 44)

The RWB1 bridge uses one of two request shapes, and they are mutually exclusive:

| Logger firmware | `PL.Req` | command selection |
|---|---|---|
| gather protocol 44 (captured 2026-08) | `<COMMAND>\r` as hex — `HBAT\r` = `484241540D` | from `Req` |
| gather protocol 36 (verified 2026-12, `V1.44.5_SolarV63`) | a bare carriage return `0D` | from `CmdNo` |

A protocol-36 logger answers the protocol-44 shape with `{"CID":30025,"RC":1}` and no payload. The
AES key is irrelevant in that case, so the failure looks like a key problem when it is a payload
problem. This integration tries both shapes, remembers the one that was accepted, and only fails when
neither works — no option to set, no firmware detection needed.

Verified end to end on an **EASUN SMT-4KW-24V-WIFI** with an RWB1 logger and an ESPHome
`bluetooth_proxy` (no extra hardware, no cloud): all seven read commands answer, 30 s polling,
zero rejections. Raw responses are in `PROTOCOL_NOTES.md`; the parsers are covered by
`tests/test_protocol.py`.

### The AES key comes from the DTU ID

The DTU ID is the 20-digit identifier the vendor app shows as the logger's device name. Enter it in
the config flow and the integration computes the application key locally, the same way the logger
firmware does — no phone app, no cloud call, no key extraction. The derivation lives in
`protocol.py`; it is a device implementation detail and is deliberately not documented here.

The portal's `DTU Secret` and `BLE Password` fields are **not** key material.

Treat the DTU ID as private data: it is per-device and it derives the protocol key. Do not commit a
real DTU ID, packet captures or device logs (see `SECURITY.md`).

## No cloud, by construction

The integration makes **no network calls at all** — no HTTP client is imported, `manifest.json` declares
`iot_class: local_polling`, and everything goes over the BLE link to the logger. Settings that the
logger only accepts from its own server link (the charge and feed-in windows) are therefore exposed as
**read-only**: they appear in `read_config`, and no service can change them.

## Writes (opt-in, guarded)

Four services, registered once the integration is set up:

```yaml
# change a setting (allow-listed, verified by read-back)
service: solar_of_things_ble.write_setting
data:
  setting: charge_current_total     # see the table in docs/PROTOCOL.md
  value: 50
  dry_run: false                    # true = validate and report, write nothing

# enum settings need confirm: true — they change how the inverter charges
service: solar_of_things_ble.write_setting
data:
  setting: battery_type              # 0=AGM 1=flooded 2=user 3=lithium
  value: 2
  confirm: true

# convenience alias for setting=charge_current_total
service: solar_of_things_ble.set_charge_current
data:
  value: 50
```

```yaml
# read the whole configuration, decoded into named fields
service: solar_of_things_ble.read_config
response_variable: easun_config
# easun_config.decoded.HEEP1.constant_charge_voltage_v -> 29.1
# easun_config.decoded.HEEP1.battery_type -> "user"
# easun_config.decoded.HEEP3.restart_voltage_after_low_power_v -> 26.5
```

`read_config` returns the raw blocks plus `config_map`'s decoding: every field whose meaning is known
gets a name, anything still unidentified appears under `_undecoded` by index rather than being guessed.

Device work is **queued, not refused**: one BLE session at a time, with at least 10 s between calls
(`DEVICE_MIN_INTERVAL_S`) and a queue depth of 12. A write issued while a poll is running simply waits
its turn — which is what an automation wants — instead of failing or racing the logger. Beyond 12
waiting calls the service answers with a clear "too many queued" message. The EEPROM budget (one write
per cycle, ≥20 min apart, ≤20/day) stays in the automation, where it belongs.

Every write follows the same procedure: snapshot `HSTS`/`HEEP1`/`HEEP2`/`HEEP3` → refuse when a block
is unreadable → validate the range, the step and the cross-field invariants (`CV > float > cut-off`,
`return-to-mains < return-to-battery`) → send `<CMD><VALUE>` + CRC-16/XMODEM → require `ACK` → re-read
and diff **every** field of **every** block → if anything other than the target field moved, restore
the old value and raise. A 60 s cooldown applies, and the EEPROM budget (one write per cycle, ≥20 min
apart, ≤20/day) stays in the automation, not here.

Writable: nine numeric settings plus three enums (`battery_type`, `grid_working_range`,
`charger_priority`). The enum commands take **two digits** — `PBT02`, not `PBT2`; the one-digit forms
are answered `NAKss`. `battery_type` and `charger_priority` require `confirm: true` because they
change charging behaviour.

**What is deliberately not writable:** rated voltage and rated frequency (the firmware accepts
`V%03u` and `F%u` — proven with the current values — and they stay unreachable on purpose), CT
zero-power, the packed configuration words and the BLE/dongle settings. Turning 240 V
into 120 V or a 24 V battery into a 48 V one is one frame away, and no automation of this integration
can reach those commands. The generic `send_raw` service exists for diagnostics only and must not be
called from automations.

The full protocol — envelope, frame format, every `HEEP*` field with the values captured from a
24 V unit — is in [`docs/PROTOCOL.md`](docs/PROTOCOL.md). Sources and their MIT notices are in
[`docs/CREDITS.md`](docs/CREDITS.md).

## Next target

Per-setting Home Assistant entities (numbers/selects) on top of `write_setting`, so the write automations
can use ``number.*`` instead of service calls. The service layer stays the single place where validation
and read-back verification live.

## License

MIT
