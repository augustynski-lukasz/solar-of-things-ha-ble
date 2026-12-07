# Security

The RWB1 **DTU ID** is used locally to derive the Bluetooth protocol key. Treat it as private data:
never publish a real DTU ID, `secrets.yaml`, compiled firmware, diagnostic bundles, Bluetooth
addresses, packet captures or complete device logs.

## What this integration stores

| | |
|---|---|
| BLE address | in the Home Assistant config entry (`.storage/core.config_entries`) |
| DTU ID | optional, in the config entry — only to recompute the key locally |
| derived AES key | computed at startup from the DTU ID, held in memory, never logged |
| pre-derived key | only if you paste one instead of the DTU ID, in the config entry |

Nothing is written to YAML, and the key never appears in log output at any level.

## Scope

Read-only. The integration connects over GATT, subscribes to notifications and sends the seven
documented read commands; there is no code path that writes an inverter setting. Charging current,
AC input enable and similar registers are out of scope because they live in the inverter's EEPROM and
a rewrite on every poll would wear it out.

Any future write support must be opt-in, allow-listed and tested on real hardware first.

## Reporting

Open an issue without real identifiers. Replace DTU IDs and BLE addresses with placeholders
(`<DTU_ID>`, `AA:BB:CC:DD:EE:FF`) before pasting logs.
