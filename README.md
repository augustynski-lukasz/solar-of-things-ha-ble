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

## Next target

Write support for the same firmware family (charge current limit, AC input enable/disable).
Read-only is deliberate: those settings live in the inverter's EEPROM, and a rewrite on every poll
would wear it out.

## License

MIT
