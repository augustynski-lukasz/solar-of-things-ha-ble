# Changelog

All notable changes to this fork. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and the project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

The baseline is upstream [`keiprojects/solar-of-things-ha-ble`](https://github.com/keiprojects/solar-of-things-ha-ble)
at **0.1.2**; everything below is what this fork adds on top of it.

## [0.3.12] — 2026-12-07

### Added

- **Grid Connected Power** (`HGRID[8]`, 3600 W) and **Grid Connected Current** (`HGRID[9]`, the
  leading number of `10+00000`), as diagnostics: both describe the installation, not a live reading.
- The raw replies of the five configuration commands are logged at debug level. Without them the
  frames could only be reached with the diagnostic service, which fails while the coordinator holds
  the link.
- `docs/PROTOCOL.md` lists the positions that are still unidentified, so the next session does not
  re-derive them: `HSTS[3]`, four of `HOP`, `HTEMP`'s flag word, most of `HPV`, the `HBAT` bitfields
  and `HGEN[6]`.

## [0.3.11] — 2026-12-07

### Added

- **BUS Voltage** (`HBAT[5]`, ~410 V on this unit) — parsed since the first release, never published.
- **Grid Flow Direction** (`HGRID[7]`) and **Status Bits** (`HSTS[1]` tail) as diagnostic entities: both
  were decoded into the data and then dropped, which is why they were invisible.

## [0.3.10] — 2026-12-07

### Changed

- **No reference to the vendor cloud anywhere in this repository.** The 0.3.9 notes quoted an
  endpoint and a field name from the vendor's own service; that knowledge is operational rather than
  protocol and does not belong here. Removed from `docs/PROTOCOL.md`, `README.md`, `CHANGELOG.md`,
  the test comments and two code comments, which now describe the frames themselves.

## [0.3.9] — 2026-12-07

Documentation only; no behaviour change.

### Changed

- `docs/PROTOCOL.md` gains the `HTEMP` layout with the frame that proves it, and the note that
  `HTEMP[3]` is a dead sensor on this unit.
- The quirks section now records the measured rate of stale replies (about one frame in five while
  charging) and why twelve frames per poll was too many.
- README counts 56 entities.

## [0.3.8] — 2026-12-07

### Changed

- **Transformer Temperature is hidden by default.** The value is in the frame, but on this unit it
  reads a flat 1 °C — an unconnected sensor rather than a measurement. It stays available as a
  diagnostic entity for anyone who enables it.

## [0.3.7] — 2026-12-07

### Fixed

- **The `HTEMP` frame was read from the wrong end, so every temperature was wrong.** The layout is
  `pv, inverter, boost, transformer, max, fan1, fan2`, not `inverter, boost, transformer, pv, fan1,
  fan2` — the maximum temperature sits between the transformer and the fans. Read from index 0 as
  "inverter", a 25 °C inverter showed as **13 °C**, the boost as 26 °C and the first fan as a
  temperature. Established by watching the fields move: the value in a temperature slot tracked the
  fans, not the heatsink.
- The test carried a hand-made frame built around the wrong order, which is why it kept passing;
  it now uses a real captured frame and the seven values it produces.

### Added

- **Max Temperature** sensor, which the frame carries at index 4.

## [0.3.6] — 2026-12-07

### Fixed

- **A reply is now checked against the command it answers.** The logger sometimes hands back
  the frame of the previous request a moment late. That is valid ASCII, so it parsed cleanly and
  produced nonsense: a `HEEP1` block landing in the `HBAT` parser gave 50 V, a 14 200 100 230 A
  charging current and 710 GW of battery power for thirteen seconds — long enough for long-term
  statistics to record it and for the 27 V conditions to read a false value. Field count is the
  discrimination: configuration blocks carry 19, 17 and 15 fields, telemetry at most 12, so neither
  can pass for the other. A rejected frame is retried once and then dropped, keeping the previous
  value.
- A `HEEP1`/`HEEP2` reply with the wrong number of fields no longer parses those fields anyway;
  the old `>= 10` / `>= 15` guards let a 17-field block be read as `HEEP1`, silently shifting every
  enum by one position.

### Changed

- **Poll interval 10 s → 30 s, and the five raw configuration frames (identity, type code, BMS
  limits, `HEEP1`, `HEEP2`) are read every sixth cycle (3 min) instead of every poll.** Twelve
  frames per poll on a 2400 baud UART behind a Bluetooth bridge is what made the logger fall behind
  in the first place; the interval is a floor, not a default to tune downwards.
- New diagnostic sensor **Frames Rejected** counts the frames dropped by that check.

## [0.3.5] — 2026-12-07

Documentation accuracy; no code change.

### Changed

- `docs/PROTOCOL.md` now opens with a scope table, because two independent things decide whether the
  notes hold and they are easy to conflate: the **inverter** (EASUN SMT-4KW-24V-WIFI) and the **logger
  firmware** (`V1.44.5_SolarV63`, gather protocol 36, UART tunnel). Other dongle firmware speaks
  Modbus instead, and other inverter models may store the schedule windows themselves.
- Two conclusions are scoped accordingly: the charge and feed-in windows being held by the logger is a
  property of this pair of devices, not of the protocol, and nothing here rules out an inverter that
  implements `ACCT`. The same caveat was applied to `README.md` and `docs/CREDITS.md`.

### Fixed

- `README.md` said "four services"; the integration registers five (`write_setting`,
  `set_charge_current`, `read_config`, `send_raw`, `send_envelope`).

## [0.3.4] — 2026-12-07

### Fixed

- `manifest.json` keys are ordered the way hassfest requires: `domain`, `name`, then alphabetical.
  The previous release had them in their historical order, which hassfest rejects.

## [0.3.3] — 2026-12-07

First release that passes `hassfest` and the HACS validation workflow.

### Fixed

- `manifest.json` carried a `homeassistant` key, which is not valid there — the minimum core version
  belongs in `hacs.json`. hassfest rejected the whole manifest with
  `not a valid option at 'homeassistant'`. The key was inherited from upstream, which does not run
  the validator.
- The integration registers five services but shipped no `services.yaml`, so hassfest failed with
  `Registers services but has no services.yaml`. The file now describes every field, and the
  `setting` selector lists all 39 allow-listed names.
- `async_setup` had no `CONFIG_SCHEMA`, which hassfest reports as a warning; it now declares
  `cv.config_entry_only_config_schema`.

### Added

- Brand assets (`brand/icon.png`, `brand/logo.png`) so HACS does not fall back to the Home Assistant
  brands repository.
- Repository description, topics and issues, which the HACS validation requires.

## [0.3.2] — 2026-12-07

### Fixed

- The options flow field had no label, so the toggle added in 0.3.0 appeared as the raw key
  `extended_settings`. `strings.json` and the English translation now describe it, including what the
  six extended settings are and that each write still needs `confirm: true`.

## [0.3.1] — 2026-12-07

Packaging only; nothing in the integration changed.

### Changed

- `manifest.json` now points at this repository for `documentation` and `issue_tracker`, and lists both
  the upstream author and this fork's maintainer as code owners — bug reports no longer land upstream
  when they belong here.
- `hacs.json` declares the minimum Home Assistant version, so an unsupported core is refused at
  install time instead of failing at runtime.
- Added `hassfest` and HACS validation workflows, which check the manifest and the HACS requirements
  on every push.

## [0.3.0] — 2026-12-07

Read and guarded write, verified on an EASUN SMT-4KW-24V-WIFI (24 V) with an RWB1 logger.

### Added

- **`write_setting` service** covering 39 allow-listed settings — 22 numeric, 8 enum, 9 flags — each
  with a range taken from this 24 V machine, a step, a per-write delta and the cross-field invariants
  (`CV > float > cut-off`, `alarm >= cut-off`, `equalization > float`).
- **Verification on every write**: snapshot of four blocks, `ACK` required, re-read of every block and
  a diff of every field; anything that moved outside the target field is restored and the call fails.
  A write that has not read back blocks the next one until it does.
- **Extended tier**: six settings that change how the machine sources power refuse to run unless the
  call carries `allow_extended: true` or the integration option is on — output source priority,
  output mode, charger priority, battery type, PV feeding priority, grid connection function.
- **`read_config` service** returning the four raw blocks plus a decoded view; fields that are still
  unidentified appear under `_undecoded` by index instead of being guessed.
- **Configuration in the poll**: `HEEP1`, `HEEP2`, `HBMS1`, `QPRTL` and `HIMSG1` are read with the
  telemetry, so the enum settings are published as labels (`USE`, `SNU`, `UPS`, `SUB`, `On`/`Off`)
  rather than raw digits — 53 entities in total.
- **Schedule windows as sensors** (read-only) and **rated output voltage/frequency** as read-only
  sensors that ship disabled.
- **45 offline tests** — no Home Assistant, no dongle: protocol framing and checksums, the 24 V/48 V
  range model, the block decoder, and the whole write cycle against a fake BLE client.
- **`docs/PROTOCOL.md`**: transport, all 18 `CmdNo` values, framing, block field maps including the
  packed words, the enum value lists, the proof that this firmware refuses the `^Snnn` framing, and a
  table of every frame tried and refused.
- **`docs/CREDITS.md`**: sources, links and their MIT notices.

### Changed

- Replies that are refusals (`NAK…`, `ACK…`) are recognised by prefix and never parsed as data, so a
  rejected read cannot publish `NAKss` as a value.
- Reads that exist in the protocol table send their real `CmdNo`; only writes use the placeholder,
  which is what makes the bridge forward the frame verbatim.
- README rewritten around what the integration actually is; version, entity count and test count are
  no longer those of the read-only beta.

### Fixed

- Restore sends the command's own formatting (`PCVV29.1`) rather than the block's padded field
  (`029.1`), which the inverter refuses with `NAKss`.
- Two settings that shared a field or a command with another were removed — `equalization_enable`
  (the field belongs to `backlight`, and `PBEQE` is already `equalization_mode`) and `bms_function`
  (`bms_enable` covers the same field). A test now refuses any new duplicate.

### Security

- The integration makes **no network calls**: no HTTP client is imported and `iot_class` is
  `local_polling`. Settings the logger only accepts from its own server link stay read-only.
- Rated output voltage and frequency are **not in the allow-list at all**, so no flag can unlock
  them; the firmware accepts `V230` and `F50`, and one frame would re-rate the machine.

## [0.2.0] — 2026-12-06

First working version for the protocol-36 logger.

### Added

- **gather protocol 36 support**: this generation selects the command with `CmdNo` and wants a bare
  `0D` in `PL.Req`, while protocol 44 puts `<COMMAND>\r` there. Both shapes are tried at runtime and
  the accepted one is remembered — no option to set, no firmware detection.
- **AES key derived from the DTU ID**, so setup needs neither the vendor app nor a cloud account. The
  derivation lives in `protocol.py`; a test pins it to a fixed vector.
- Decoded telemetry for the seven read commands, battery power with the charging-positive sign
  convention, and a 30 s poll.
- `PROTOCOL_NOTES.md`: the second capture, what `RC=1` actually means, and the raw responses.

### Fixed

- A protocol-36 logger answering the protocol-44 request with `RC=1` is no longer reported as a key
  problem — it is a payload problem, and the integration now retries the other shape.

## [0.1.2] — upstream baseline

Read-only BLE bridge for the RWB1 logger: GATT service, AES envelope, fragmentation, the seven
decoded read commands and the keyless diagnostic mode. See the upstream repository.
