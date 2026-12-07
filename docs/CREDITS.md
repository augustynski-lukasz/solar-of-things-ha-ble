# Credits and licences

This integration is a fork of [`keiprojects/solar-of-things-ha-ble`](https://github.com/keiprojects/solar-of-things-ha-ble)
and none of the protocol knowledge below is original work of this repository. Everything that
matters was published first by other people; this fork adds the transport detail that lets the same
commands run over the dongle's BLE link, plus a guarded write path.

All upstream projects are **MIT licensed**, which requires keeping their copyright notice and the
licence text. The notices are reproduced below, and every repository referenced here ships its own
`LICENSE` with the full text.

---

## Code and protocol sources

### keiprojects/solar-of-things-ha-ble — base of this fork

The BLE envelope (CID 30024/30025, AES-128-CBC with the key as IV, Base64, fragment header), the
GATT layout (FEE7 / FED5 / FED6), the UART parameters, the `H*` command decoder and the Home
Assistant entity set all come from here.

```
MIT License

Copyright (c) 2026 keiprojects
```

### ljulina/esphome-easun-smt-iii — the serial protocol and the write commands

`docs/PROTOCOL.md` in that repository documents the frame format, the read commands (`HOP`, `HGRID`,
`HBAT`, `HPV`, `HTEMP`, `HGEN`, `HSTS`, `HSTS2`, `HIMSG1`, `HEEP1`–`HEEP3`, `HBMS1`–`HBMS3`), the
`HEEP1`/`HEEP2`/`HEEP3` field tables, the write commands, the ACK/NAK shapes and the CRC-16/XMODEM
checksum used by writes (`components/easun_smt_iii/easun_checksum.cpp`). The write-command map in
`docs/PROTOCOL.md` of this fork is derived from that work and was re-verified on our hardware.

```
MIT License

Copyright (c) 2026 Ladislav Julina (ljulina@email.cz)
```

### filipsworks/SoT-RWB1-Server-Emulator — the write payload encoding

Documents the `dev_rpc` request with a `ci` payload, `build_read_ci` / `build_write_ci` and the same
CRC-16/XMODEM-over-`<CMD><VALUE>` rule used here. It also confirmed that the dongle's server link is
plain MQTT on port 1883 — the reason the transport question could be split from the command question.

```
MIT License

Copyright (c) 2026 Filip Jabłoński
```

### zaskar2097/easun_rwb1 — the cloud-replacement architecture

Shows the full local replacement path for this dongle family (DNS answer, HTTP bootstrap, MQTT
broker). Not used by this BLE integration at runtime, but it defined what "no cloud" has to cover.

```
MIT License

Copyright (c) 2026 zaskar2097
```

### Jpedrotas/easun-rwb1-esphome — the AES key derivation

First published implementation of the application-key derivation from the DTU ID (ESPHome C++
component). This fork computes the same value locally so no phone app or cloud account is needed.

```
MIT License

Copyright (c) 2026 EASUN RWB1 ESPHome contributors
```

### Conexo-Casa/solar-of-things-ha — the vendor-side control surface

Lists which settings the vendor API exposes as writable and their semantics (output source priority,
charger source priority, charge/discharge limits). Used as a cross-check for what a user is expected
to be able to change — not for code.

```
MIT License

Copyright (c) 2024 Solar of Things Home Assistant Integration Contributors
```

### Voltronic / EASUN communication protocol documents

The `PO P<NN><CRC><cr>` → `(ACK<CRC>` / `(NAK<CRC>` framing and the program-number names come from
the manufacturer's published RS232 protocol documents for the Axpert/MAX family, referenced by
ljulina's notes. Documentation only; no code was copied.

---

## What this fork adds

* The discovery that an **unused `CmdNo` turns the BLE bridge into a raw serial tunnel**, so the
  documented serial commands can be used over BLE without any write-specific command code — and the
  measurement that a command's **real** `CmdNo` answers more reliably than the placeholder
  (`HEEP2`: 3 of 8 against 0 of 8).
* A guarded write layer covering **39 settings** (22 numeric, 8 enum, 9 flags), each with a range, a
  step, a per-write delta, cross-field invariants, an `ACK` requirement and a full read-back diff that
  restores the old value when anything but the target field moves. Six settings are gated behind an
  extended-settings flag because they change how the machine sources power.
* Live verification of the command→field mapping on an EASUN SMT-4KW-24V-WIFI (24 V), whose voltage
  ranges differ from the 48 V unit the upstream notes were written on, including the character
  positions inside the packed words and the ten-entry battery-type enum.
* The **`^S` refusal proof** (a working command turns into `NAKss` when the `^Snnn` prefix is added),
  which separates "unsupported command" from "wrong framing" for anyone hitting the same wall.
* The observation, on this unit, that the charge and feed-in windows are held by the logger rather than
  the inverter — hence readable here but deliberately read-only. This is a property of one hardware
  combination, not of the protocol.
* An **offline test suite** (45 tests, no Home Assistant, no dongle) that exercises the allow-list, the
  diff, the restore path and the pending-write guard, plus a duplicate-detection test that refuses two
  settings sharing one field or one command.

## Licence of this fork

MIT, retaining all notices above. See `LICENSE`.

```
MIT License

Copyright (c) 2026 Łukasz Augustyński
```
