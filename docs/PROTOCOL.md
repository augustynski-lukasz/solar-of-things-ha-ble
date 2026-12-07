# RWB1 protocol notes (BLE + serial)

Everything below was verified on an **EASUN SMT-4KW-24V-WIFI** with an **RWB1** data logger
(firmware `V1.44.5_SolarV63`, gather protocol 36), reached from Home Assistant through an ESPHome
`bluetooth_proxy`. Statements taken from other projects are listed in [`CREDITS.md`](CREDITS.md).

Where this document says "verified", it means observed on the unit described above, not read in a
datasheet.

### What this applies to

Two independent things decide whether these notes hold, and they are easy to conflate:

| axis | this document | elsewhere |
|---|---|---|
| inverter | EASUN SMT-4KW-24V-WIFI, 24 V pack, `HPVINV08` type code | other models may store the schedule windows themselves, in which case `ACCT`-style commands could be supported — nothing here rules that out |
| logger firmware | RWB1 `V1.44.5_SolarV63`, gather protocol 36 — a raw UART tunnel at 2400 8N1 | other RWB1 firmware speaks **Modbus** over its link instead; `zaskar2097/easun_rwb1` documents that variant, and none of the framing below applies to it |

Everything here is a description of one inverter plus one logger firmware, not of "the EASUN protocol".

---

## 1. Transport: BLE

| | |
|---|---|
| Service | `0000fee7-0000-1000-8000-00805f9b34fb` |
| Write characteristic | `0000fed5-0000-1000-8000-00805f9b34fb` |
| Notify characteristic | `0000fed6-0000-1000-8000-00805f9b34fb` |
| Cipher | AES-128-CBC, IV = key, zero padding, then Base64 |
| Fragment header | `[index, total, length]`, 1-based index |
| Request / response CID | `30024` / `30025` |
| UART | 2400 baud, 8 data bits, no parity, 1 stop bit |

Request envelope:

```json
{"CID": 30024,
 "PL": {"Req": "<hex of the serial payload>",
        "Uart": {"BaudRate": 2400, "DataBit": 8, "ParityBit": "NONE", "StopBit": 1},
        "CmdType": "gatherSingleDevProps",
        "CmdNo": "<4 characters>"}}
```

Response: `{"CID": 30025, "RC": 0, "PL": {"Rsp": "<hex of the serial reply>"}}`. `RC != 0` means the
bridge rejected the request and carries no data.

The AES key is derived from the logger's **DTU ID** (the 20-digit device name in the vendor app). The
derivation lives in `protocol.py` (`derive_key`) and is deliberately not spelled out here. The
portal's `DTU Secret` and `BLE Password` are not key material.

## 2. Two ways to reach the inverter

**a) Named commands.** The bridge runs the command itself and ignores `Req`. All 18 known `CmdNo`
values are reads:

| CmdNo | command | CmdNo | command | CmdNo | command |
|---|---|---|---|---|---|
| `eo8w` | `HSTS` | `V4W3` | `HTEMP` | `SUCV` | `QPRTL` |
| `WdRR` | `HGRID` | `COST` | `HGEN` | `hR6Y` | `HIMSG1` |
| `2l0E` | `HOP` | `noeP` | `HPVB` | `MzuA` | `HBMS2` |
| `2ONL` | `HBAT` | `93VQ` | `HEEP1` | `dbXf` | `HBMS3` |
| `Mpod` | `HPV` | `Yavb` | `HBMS1` | `CDPU` | `HEEP3` |
| `eJ0c` | `HSTS2` | `dHrK` | `HEEP2` | `4rfA` | `HCTMSG1` |

There is no `CmdNo` for a write: the table above is read-only by construction.

For a named command the bridge only needs `CmdNo`: the requests that carry one travel with
`"Req": "0D"`, i.e. a bare CR, and the bridge substitutes the frame itself.

**b) Raw tunnel by unused `CmdNo`.** Any code the bridge does not know (the integration uses `ABCD`)
makes it forward `PL.Req` **verbatim** to the inverter UART. That is the only way to reach the
configuration blocks and every write command:

```
Req = hex("HEEP1\r")  ->  CmdNo "ABCD"  ->  the HEEP1 block
```

Measured on this logger, using a command's real `CmdNo` is more dependable than the placeholder
(`HEEP2` with `dHrK` answered 3 times out of 8, the placeholder none), so reads that exist in the
table pass theirs and only writes use the placeholder.

## 3. Serial framing

Reads are the command plus `0x0D` and **no checksum**:

```
HOP\r        ->  48 4F 50 0D
```

Writes carry **CRC-16/XMODEM** (poly `0x1021`, init `0x0000`, no reflection, xorout `0x0000`) over
`<CMD><VALUE>`, big-endian, then `0x0D`:

```
PSDV42.2  ->  50 53 44 56 34 32 2E 32 + 33 52 + 0D
```

Replies are `(` + ASCII payload + `0x0D`:

```
(ACK9 \r      accepted
(NAKss\r      refused
(<fields>\r   data block, space separated
```

Data replies end at the `CR` with **no checksum** — only `ACK`/`NAK` carry one. A reader that
blindly trims "the last two bytes" therefore corrupts a data frame and keeps a refusal intact.

**`NAKss` is `NAK` plus its checksum.** CRC-16/XMODEM of `(NAK` is `0x73 0x73`, and both bytes happen
to be printable — the reply renders as `(NAKss`. Refusals must therefore be recognised by their
prefix, never by shape, or `NAKss` ends up stored as a value.

### The `^S` family is refused

EASUN hybrids are often described with PI17/PI18 framing, where `^Snnn` prefixes a write and `nnn` is
a three-digit **payload length**. This unit refuses every `^S` frame. The decisive test uses a command
that works:

```
PCVV29.1<CRC><CR>       -> ACK
^S011PCVV29.1<CRC><CR>  -> NAKss
```

Same command, same value, same checksum — only the prefix differs.

What the three digits mean, for anyone who meets this framing elsewhere: `nnn` counts **everything
that follows it** — the command, its parameters, the two checksum bytes and the trailing `CR`. So a
13-character command like `ACCT2200-0259` is `^S016` with a checksum (`13 + 2 + 1`) and `^S014` on the
PI17 variant that omits the checksum, and the checksum itself covers the whole string including
`^S016`. A wrong count is answered `NAKss`, which is indistinguishable from "no such command" — that
is why the length has to be right before a command can be judged unsupported.

Consequences here:

* the literal `???` in vendor-generated frames is a **length placeholder**, not an address;
* window commands (`ACCT`, `PLST`, `DALT`, `DAT`) and `^S???RS` are unreachable here;
* bare ASCII + checksum + `CR` is the whole protocol this inverter speaks.

## 4. Replies captured on this unit

```
HSTS   (00 L010000000000 01011001010L1120 1300                    4 fields
HOP    (229.7 50.0 00459 00375 012 420 03600 000.7 00018          9
HGRID  (233.5 50.0 264 090 65 45 +00421 0 03600 10+00000         10
HBAT   (02 027.2 100 000 00000 410 101002200000 00000000          9
HPV    (000.0 00.0 00000 00000.0 00000 0 000.0 015 05000           9
HTEMP  (030 038 032 001 038 050 050 00000000000000000000
HGEN   (261206 03:01 00.000 0000.0 0000.0 000000000.0 000000000000
HBMS1  (00 0000000000000000 021.4 028.4 010.0 100 0000.0 0000.0 02981 000000
HEEP1  (0 050 090 14200100230 011 1 1 0 0 0 010 020 095 050 029.1 027.2 020.2 010 000
HEEP2  (1 022.0 020 022.0 022.5 027.0 0 029.2 060 120 030 0000 0000 05 0000 26.0 95000
HEEP3  (2048 2048 2048 0150 026.5 03600 150 1028 001 01520 2066 0000 000 03600 0000000
```

## 5. Configuration blocks

Field numbers below are indices into the space-separated reply. The **write command** for each is in
§6; this section only maps meaning to position.

### Telemetry blocks (polled)

| command | positions used |
|---|---|
| `HSTS` | `[0]` status code, `[1]` packed: first letter `L` mains / `B` battery, rest are status bits, `[2]` fault bits |
| `HGRID` | `[0]` grid voltage, `[1]` grid frequency, `[6]` mains power (negative = export), `[7]` flow direction code |
| `HOP` | `[0]` output voltage, `[1]` frequency, `[2]` apparent power, `[3]` active power, `[4]` load percent |
| `HBAT` | `[0]` battery type code, `[1]` voltage, `[2]` SOC, `[3]` charge current, `[4]` discharge current, `[5]` bus voltage |
| `HPV` | `[0]` PV voltage, `[1]` current, `[2]` power |
| `HTEMP` | `[0]` PV temperature, `[1]` inverter, `[2]` boost, `[3]` transformer, `[4]` max, `[5]`–`[6]` fan speeds — see below |
| `HGEN` | `[0]`–`[1]` date and time, `[2]`–`[5]` daily, monthly, yearly, total kWh |

The remaining positions of these blocks are not decoded; they are stable between polls but nothing
uses them yet.

### `HTEMP` — the order is not the obvious one

```
014 039 019 001 039 050 050 00000000000000000000
 pv  inv boost tr  max f1  f2  flags
```

Read from `[0]` as "inverter", every value shifts by one: the inverter shows as the PV temperature,
the boost as the inverter, and the first fan speed as a temperature. This is not hypothetical — it
shipped in 0.3.6 and was caught by comparing against the portal, which reported pv 13, inverter 25,
boost 14, transformer 1, max 25, fans 75/75 for the frame above.

Two things make that comparison harder than it looks:

- **The portal's snapshot lags.** `state/latest/v1` returns a `data.time` that can be minutes behind,
  because the cloud polls the logger on its own schedule. Temperatures move fast — this unit went
  27 → 39 °C in four minutes while charging — so the same field can differ by ten degrees and both
  readings be right. Compare slow-moving values, or fetch both within the same minute.
- **`HTEMP[3]` is a dead sensor on this unit.** It sits at a flat 1 °C and the vendor's own attribute
  grouping never renders it, so no screen shows it. The integration publishes it as a diagnostic
  entity, disabled by default.

### `HEEP1` — main configuration (19 fields)

| # | meaning | our value |
|---|---|---|
| 0 | output source priority | `0` |
| 1 | max total charging current | `050` A |
| 2 | max mains charging current | `090` A |
| 3 | packed: `[0]` grid range, `[1]` grid protocol, `[2]` battery type, `[3]` PV feeding priority, `[4]` overload auto-restart, `[5]` input source prompt, `[6]` overtemperature auto-restart, `[8..10]` rated voltage | `14200100230` |
| 4 | packed: `[0]` rated frequency flag, `[1]` display returns home, `[2]` charger priority | `011` |
| 5 | buzzer | `1` |
| 6 | backlight — see the conflict in §11 | `1` |
| 7 | overload to bypass | `0` |
| 8 | output mode (single / parallel / phase) | `0` |
| 9 | BMS function enable | `0` |
| 10 | BMS low-power SOC | `010` % |
| 11 | BMS return-to-mains SOC | `020` % |
| 12 | BMS return-to-battery SOC | `095` % |
| 13 | BMS auto-start SOC | `050` % |
| 14 | constant charging voltage | `029.1` V |
| 15 | float charging voltage | `027.2` V |
| 16 | low DC cut-off | `020.2` V |
| 17 | restart delay | `010` |
| 18 | packed: `[0]` grid connection function | `000` |

### `HEEP2` — battery and second output (17 fields)

| # | meaning | our value |
|---|---|---|
| 0 | dual output mode | `1` |
| 1 | second output shutdown voltage | `022.0` V |
| 2 | second output off SOC | `020` % |
| 3 | low battery alarm voltage | `022.0` V |
| 4 | return-to-mains voltage | `022.5` V |
| 5 | return-to-battery voltage | `027.0` V |
| 6 | equalization mode | `0` |
| 7 | equalization voltage | `029.2` V |
| 8 | equalization time | `060` min |
| 9 | equalization timeout | `120` min |
| 10 | equalization interval | `030` days |
| 11 | AC charging window, two hours, two digits each | `0000` |
| 12 | output schedule | `0000` |
| 13 | second output restore delay | `05` min |
| 14 | output open/stop window | `0000` |
| 15 | second output restore voltage | `26.0` V |
| 16 | second output capacity + discharge time, unresolved | `95000` |

### `HEEP3` — CT and grid feed (15 fields)

| # | meaning | our value |
|---|---|---|
| 3 | CT zero power, 0.0001 kW units (`0150` = 0.15 kW) | `0150` |
| 5 | grid-connected power limit | `03600` W |
| 6 | discharge current limit | `150` A |

Fields 0–2 (`2048`), 4, 7–14 are unidentified.

### `HBMS1` — BMS limits (10 fields)

Read as raw fields `[2]` to `[5]`: discharge voltage limit, charge voltage limit, charge current
limit, state of charge — `021.4 028.4 010.0 100` on this pack. The BMS reports them itself, so they
are the authority when the inverter's own thresholds disagree. `HBMS2` and `HBMS3` answer but their
fields are not identified; nothing uses them.

## 6. Write commands

Frames are `<CMD><VALUE>` + CRC + `0x0D` (§3). The `written` column means *this unit accepted the
frame and the field was read back*; `no` means the command is known and its range is enforced, but no
write has been made yet — a `dry_run` only validates.

### 6.1 Numeric settings

| setting | command | field | range | written |
|---|---|---|---|---|
| `charge_current_total` | `MNCHGC{:03d}` | `HEEP1[1]` | 1–90, step 10 | yes |
| `charge_current_mains` | `MUCHGC{:03d}` | `HEEP1[2]` | 2–90, step 2 | yes |
| `voltage_cv` | `PCVV{:.1f}` | `HEEP1[14]` | 27.2–29.4 | no |
| `voltage_float` | `PBFT{:.1f}` | `HEEP1[15]` | 26.8–27.8 | no |
| `voltage_low_cutoff` | `PSDV{:.1f}` | `HEEP1[16]` | 20.0–26.0 | no |
| `voltage_alarm` | `PSLV{:.1f}` | `HEEP2[3]` | 20.0–26.5 | no |
| `voltage_return_to_mains` | `PBCV{:.1f}` | `HEEP2[4]` | 21.0–27.0 | no |
| `voltage_return_to_battery` | `PBDV{:.1f}` | `HEEP2[5]` | 24.0–28.0 | no |
| `equalization_voltage` | `PBEQV{:.2f}` | `HEEP2[7]` | 27.0–30.0 | yes |
| `equalization_time` | `PBEQT{:03d}` | `HEEP2[8]` | 5–900 min | yes |
| `equalization_timeout` | `PBEQOT{:03d}` | `HEEP2[9]` | 5–900 min | yes |
| `equalization_interval` | `PBEQP{:03d}` | `HEEP2[10]` | 1–90 days | yes |
| `second_output_shutdown_voltage` | `PDSDV{:.1f}` | `HEEP2[1]` | 20.0–26.0 | yes |
| `second_output_off_soc` | `PDSDS{:03d}` | `HEEP2[2]` | 5–95 % | yes |
| `second_output_restore_delay` | `PDDLYT{:03d}` | `HEEP2[13]` | 0–60 min | yes |
| `second_output_voltage` | `PDSRV{:.1f}` | `HEEP2[15]` | 24.0–28.0 | yes |
| `grid_connected_power_limit` | `PGFP{:05d}` | `HEEP3[5]` | 0–5000 W, step 10 | yes |
| `discharge_current_limit` | `DISCC{:03d}` | `HEEP3[6]` | 20–200 A, step 10 | no |
| `bms_low_power_soc` | `BMSSDC{:03d}` | `HEEP1[10]` | 5–95 % | yes |
| `bms_return_to_mains_soc` | `BMSB2UC{:03d}` | `HEEP1[11]` | 5–95 % | yes |
| `bms_return_to_battery_soc` | `BMSU2BC{:03d}` | `HEEP1[12]` | 5–100 % | yes |
| `bms_auto_start_soc` | `BMSSRC{:03d}` | `HEEP1[13]` | 5–95 % | yes |

Widths are not uniform and a wrong width is answered `NAKss`, indistinguishable from "no such
command": `PGFP` takes **five** digits, `PBEQV` takes **two decimals** while every other voltage takes
one, and the enum commands take **two** digits.

### 6.2 Enum settings

| setting | command | field | values |
|---|---|---|---|
| `battery_type` | `PBT{:02d}` | `HEEP1[3]` pos 2 | 0 AGM, 1 FLD, 2 USE, 3 LIA, 4 PYL, 5 TQF, 6 GRO, 7 LIB, 8 LIC, 9 FEL |
| `grid_working_range` | `PGR{:02d}` | `HEEP1[3]` pos 0 | 0 APL, 1 UPS |
| `pv_energy_feeding_priority` | `PVENGUSE{:02d}` | `HEEP1[3]` pos 3 | 0 BLU, 1 LBU |
| `charger_priority` | `PCP{:02d}` | `HEEP1[4]` pos 2 | 0 CSO, 1 SNU, 2 OSO, 3 SOR |
| `output_source_priority` | `POP{:02d}` | `HEEP1[0]` | 0 SUB, 1 SBU, 2 SUF, 3 PEC |
| `output_mode` | `POPM{:02d}` | `HEEP1[8]` | 0 Single, 1 Parallel, 2–4 L1–L3 of 3 phases |
| `equalization_mode` | `PBEQE{:d}` | `HEEP2[6]` | 0 Off, 1 On |
| `grid_connection_function` | `GRIDFEED{:02d}` | `HEEP1[18]` pos 0 | 0 Disable, 1 Enable |

The value lists and their labels were read from the vendor's own parser by feeding it doctored blocks
— not from a datasheet. `battery_type` in particular has ten entries, not the four the usual notes
mention.

### 6.3 Flag settings

The whole frame body is a literal: `PD<letter>` off, `PE<letter>` on. `PDj`/`PEj` (ECO) has no
readable field, so it is not exposed.

| setting | frames | field |
|---|---|---|
| `buzzer` | `PDa` / `PEa` | `HEEP1[5]` |
| `backlight` | `PDx` / `PEx` | `HEEP1[6]` |
| `overload_to_bypass` | `PDb` / `PEb` | `HEEP1[7]` |
| `display_returns_home` | `PDk` / `PEk` | `HEEP1[4]` pos 1 |
| `overload_auto_restart` | `PDu` / `PEu` | `HEEP1[3]` pos 4 |
| `input_source_prompt` | `PDy` / `PEy` | `HEEP1[3]` pos 5 |
| `overtemperature_auto_restart` | `PDv` / `PEv` | `HEEP1[3]` pos 6 |
| `bms_enable` | `BMSC00` / `BMSC01` | `HEEP1[9]` |
| `dual_output_mode` | `PDAULC00` / `PDAULC01` | `HEEP2[0]` |

## 7. Deliberately unreachable

These answer `ACK` when given the current value, and no service call can send them — each is one frame
away from changing the machine's rating, wiping its configuration or cutting it off remotely:

`V%03d` (rated AC voltage), `F%d` (rated frequency), `^S???RS%02d` (grid protocol),
`^S???CLx` (clear generation), `FAULT*` (clear faults), `PF` (restore defaults), `MAINREMOTESW*`,
`DAULREMOTESW*` (remote on/off), `PDz` (fault storage), `^S???DAT*` (clock).

`V` and `F` are also readable, but only as **sensors that ship disabled**: the integration has no
allow-list entry for them at all, so `confirm` or an "extended settings" flag cannot unlock a write.

Two settings could not be mapped to any block field, so they are not exposed at all:
`dualOutputModeEnable` and `remoteOnOff` (different from the `dual_output_mode` flag in §6.3, which is
`PDAULC`). No field in `HEEP1`/`HEEP2`/`HEEP3` responds to an edit for them, which suggests they are
not stored on the inverter.

## 8. Schedule windows: readable, not writable

`HEEP2[11]` holds the AC charging window as two **hours**, two digits each: `0001` = 00:00–01:00,
`1122` = 11:00–22:00. `HEEP2[12]` and `HEEP2[14]` are the other two schedule fields.

The block mirrors whatever the vendor app last wrote — `0001` after the app set 00:00–01:00, `0000`
after the window was cleared from the same app — so the integration publishes it faithfully.

Writing is a different matter. More than twenty spellings were tried and every one is `NAKss`: the packed
four-digit form with and without checksum, `^Snnn` variants with the placeholder and with real
addresses, the hyphenated range, the tilde form, the comma-separated form, and the bare command with
both checksum scopes.

The reason is structural rather than a syntax puzzle, but it is **specific to this hardware
combination**, meaning both the inverter and the logger firmware. On this unit — EASUN SMT-4KW-24V
with an RWB1 logger on `V1.44.5_SolarV63` / gather protocol 36 — the schedule is held by the logger: the app writes it, `HEEP2[11]` changes, and the logger is what acts on
it. Our bytes travel the BLE→UART bridge straight to the inverter, which has no such command, so
`DAT` is refused while `PCVV` is accepted.

Another firmware may implement the windows in the inverter itself; nothing measured here rules that
out, and the serial notes published for the 48 V SMT-III describe a window field on the inverter side.
Do not carry the "the logger owns the schedule" conclusion over to a different model — on a unit that
does implement `ACCT`, the same command would answer `ACK`.

## 9. What was tried and refused

Every frame below was sent with the value the unit already held, so a supported command would have
answered `ACK` and changed nothing. A `NAKss` here therefore means *not implemented in this firmware*,
not *wrong value* — and a wrong width or checksum produces the same answer, which is the trap.

| frame | answer | conclusion |
|---|---|---|
| `PBT2`, `PGR1`, `PCP1` | `NAKss` | enum commands take **two** digits |
| `PBT02`, `PGR01`, `PCP01` | `ACK` | …and are writable once the width is right |
| `PBEQ29.2`, `PBEQ0` | `NAKss` | equalization is `PBEQV` / `PBEQE`, never `PBEQ` |
| `PSBV26.0` | `NAKss` | second-output voltage is `PDSRV` |
| `PRLV26.5` | `NAKss` | the restart-after-low-power threshold has no command |
| `PEja.` | `NAKss` | the ECO toggle is `PEj`; longer spellings do not exist |
| `ZZZZ`, `QQQQ` | `NAKss` | confirms `NAKss` is the unknown-command answer |
| `QACCT` | `NAKss` | there is no *read* command for the charging window either |
| `DAT…` | `NAKss` | the clock command is absent, so no schedule can be gated on it |
| `^S???RS02` | `NAKss` | grid protocol setting belongs to the refused `^S` family |
| `PDSRS095`, `PDDCGT0000` | `ACK` | accepted, but both write inside `HEEP2[16]` — unverifiable, not exposed |
| `V230`, `F50` | `ACK` | rated voltage and frequency really are writable; §7 keeps them unreachable |

Widths that differ from the obvious guess, each costing a `NAKss` when missed: `PGFP` takes **five**
digits, `PDSRS` and `PDDLYT` three, `PDDCGT` four, `EZCTP` four (in 0.0001 kW units).

A real change proved the packed-character settings write exactly one character each: `PGR00` turned
`HEEP1[3]` from `14200100230` into `04200100230`, and `PGR01` turned it back.

## 10. Identity

| command | answer on this unit |
|---|---|
| `HIMSG1` | `0020.05 20260126 11` — software version, software date, hardware variant |
| `HSTS2` | extended status; the embedded letter tracks the operating mode |
| `HCTMSG1` | CT/meter message, all zeros here |
| `HPVB` | secondary PV input, unused on this model |
| `QPRTL` | `HPVINV08` — device type code, the same string the vendor app shows |
| `QID`, `QSID`, `QPI`, `QPIRI`, `QMN`, `HSID`, `HMN`, `HINFO`, `HVER`, `HQRY` | `NAKss` |

The inverter exposes **no model string and no serial number**. What the app shows as a serial
(`270348793-1`) is the first nine digits of the logger's DTU ID plus a port index: it identifies the
logger, not the inverter.

The third field of `HIMSG1` correlates with the battery family (`11` on this 24 V unit, `12` on the
48 V SMT-III), but that is two data points; the integration derives the family from `HEEP1[14]` and
uses `HIMSG1` only to corroborate it.

## 11. Write procedure and safety rules

A wrong value can disconnect the house from the grid or damage the pack, so every write follows the
same path:

1. snapshot `HSTS`, `HEEP1`, `HEEP2`, `HEEP3`; refuse if any block is unreadable or the wrong shape;
2. validate the requested value against the range for **this** 24 V unit, the allowed step, the
   maximum delta for a single write, and the ordering invariants
   (`constant charge > float > low cut-off`, `alarm ≥ cut-off`, `equalization > float`);
3. require `confirm: true` for settings that change charging behaviour;
4. send the frame and require `ACK`;
5. re-read **all four blocks** and diff every field;
6. if anything other than the target field moved, send the old value back and raise;
7. only then report success, with the field that was confirmed.

Guard rails around that:

* strict allow-list — a setting that is not in the table of §6 cannot be written, and `send_raw`
  exists only as a diagnostic;
* six settings sit behind an `allow_extended` flag (or the equivalent option) because they change how
  the machine sources power: output source priority, output mode, PV feeding priority, grid connection
  function, charger priority, battery type;
* one write at a time, at least 10 s apart, with a 60 s cooldown per setting and a cap of six device
  calls per minute;
* a write that cannot be verified is not exposed at all — which is why `PDSRS`/`PDDCGT` (writing inside
  `HEEP2[16]`) and the windows stay out.

The inverter also answers `NAK` to a second write issued within about five seconds: the EEPROM cycle
has to finish. Restores and retries need that spacing.

## 12. Quirks

**One BLE connection at a time.** Back-to-back service calls make the logger refuse the second
connection, which surfaces as a transport error rather than a protocol answer. Device work runs
through a queue: one session at a time, at least 10 s apart, depth 12. Callers wait instead of failing.

**The dongle sometimes answers the previous question.** A read issued right after another frame can
come back with the earlier command's payload (`HEEP1` returning `HGEN` data) or a queued `NAKss`. Any
reader must validate the *shape* of the reply — field count per command — and retry; clearing the
response queues twice around a short pause before sending reduces it.

This is common enough to plan for, not a rare glitch: measured on 2026-12-07, about **one frame in
five** came back stale while the inverter was charging. Parsed as `HBAT`, a `HEEP1` block produced
50 V, a 14 200 100 230 A charging current and 710 GW of battery power, held for thirteen seconds —
long enough for long-term statistics to record it and for the 27 V automations to read a false value.
Field count is the discriminator: configuration blocks carry 19, 17 and 15 fields, telemetry at most
12, so neither can pass for the other.

**Twelve frames per poll is too many.** One poll is seven telemetry commands plus identity, type
code, BMS limits and two configuration blocks. At a ten-second interval the logger fell behind and
the stale answers above became frequent; at 30 s, with the five raw configuration frames read only
every sixth cycle, it keeps up. Treat the interval as a floor rather than a default to tune down.

**`CmdType` is ignored.** Envelopes with `gatherDevProps`, `setDevProps` and friends all return the
cached `HSTS` frame. Property-based writes do not exist over BLE; the raw tunnel is the only path.

**`ACK` loses its parenthesis** once the decoder has stripped it: check for `ACK`, not `(ACK`,
otherwise a successful write looks failed while the inverter stays changed.

**The BLE link drops about every five minutes** (measured 306–310 s) with `GATT error 133` or a plain
timeout. The logger's WiFi link stays up and the ESP32 does not reboot; reconnect once and retry.

**`HOP` and `HEEP1` need more than six seconds** — a short read timeout makes big blocks look broken.

**`HEEP1[6]` is claimed twice.** The flag table says backlight (`PDx`/`PEx`), while the vendor parser
reports the equalization enable setting from the same character. One of the two is wrong; until it is
settled, the integration writes equalization through `PBEQE` (verified against `HEEP2[6]`) and treats
the `HEEP1[6]` reading as unconfirmed.

**`HEEP2[16] = 95000` is unresolved** — apparently capacity in the first two digits and discharge
time in the last three. `PDSRS` and `PDDCGT` answer `ACK` but write inside it, so they cannot be
verified and stay out of the allow-list.

## 13. Cross-checking against the portal

The vendor's own app is the best oracle for a parser, and it is reachable with the account the cloud
integration already stores:

```
GET /apis/deviceState/simple/state/latest/v1?deviceId=<id>&dataSource=1
    headers: IOT-DTUID
    -> data.time, data.fields{<key>: {value, unit, valueDisplay, nameDisplay}}
```

172 fields for this device, each with the label the app uses. Fifteen of them matched our blocks to
the digit on 2026-12-07 (voltages, SOC, both currents, fans, output voltage and frequency, PV, mains
frequency, grid import, daily PV).

What the portal cannot tell you:

- **Some fields are genuinely null upstream.** `batterySOC`, `batteryPower`, `acOutputActivePower`,
  `gridPower` and `pvInputPower` all come back empty for this device, which is why the cloud
  integration shows `unknown` for them — the gap is above it, not in its parsing.
- **A field can be present and still never be displayed.** `transformerTemperature` arrives in
  `state/latest` but is absent from `/apis/device/query/attribute/group` (the call that decides what
  the screens render, `category=1`, any `renderIn`), so the app has nothing to draw.

## 14. Credits

The serial protocol, the command names and most field tables were published by others first — see
[`CREDITS.md`](CREDITS.md) for sources and their MIT notices. Everything this document states as
verified was re-checked on the unit described at the top.
