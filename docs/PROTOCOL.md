# RWB1 protocol notes (BLE + serial)

Everything below was verified on an **EASUN SMT-4KW-24V-WIFI** with an **RWB1** data logger
(firmware `V1.44.5_SolarV63`, gather protocol 36), talking to Home Assistant through an ESPHome
`bluetooth_proxy`. Where a statement comes from another project rather than from our own capture, it
is marked as such and the source is listed in [`CREDITS.md`](CREDITS.md).

Read this together with `PROTOCOL_NOTES.md` (the original 2026-08 capture this fork is based on).

---

## 1. Transport: BLE

| | |
|---|---|
| Service | `0000fee7-0000-1000-8000-00805f9b34fb` |
| Write characteristic | `0000fed5-0000-1000-8000-00805f9b34fb` |
| Notify characteristic | `0000fed6-0000-1000-8000-00805f9b34fb` |
| Cipher | AES-128-CBC, IV = key, zero padding, then Base64 |
| Fragment header | `[index, total, length]` — 1-based index |
| Request / response CID | `30024` / `30025` |
| UART parameters | 2400 baud, 8 data bits, no parity, 1 stop bit |

The AES key is derived from the logger's **DTU ID** (the 20-digit device name in the vendor app).
The derivation is implemented in `protocol.py` (`derive_key`) and is deliberately not spelled out in
the documentation. The portal's `DTU Secret` and `BLE Password` values are not key material.

Request envelope:

```json
{
  "CID": 30024,
  "PL": {
    "Req": "<hex of the serial payload>",
    "Uart": {"BaudRate": 2400, "DataBit": 8, "ParityBit": "NONE", "StopBit": 1},
    "CmdType": "gatherSingleDevProps",
    "CmdNo": "<4 characters>"
  }
}
```

Response envelope: `{"CID": 30025, "RC": 0, "PL": {"Rsp": "<hex of the serial reply>"}}`.
`RC != 0` means the bridge rejected the request and carries no data.

## 2. Two ways to reach the inverter

**a) Named commands by `CmdNo`.** The bridge runs the command itself and ignores `Req`.

| Command | `CmdNo` | Command | `CmdNo` |
|---|---|---|---|
| `HSTS` | `eo8w` | `HPV` | `Mpod` |
| `HGRID` | `WdRR` | `HTEMP` | `V4W3` |
| `HOP` | `2l0E` | `HGEN` | `COST` |
| `HBAT` | `2ONL` | | |

**b) Raw tunnel by unused `CmdNo`.** Any code the bridge does not know (we use `ABCD`) makes it
forward `PL.Req` **verbatim** to the inverter UART and return whatever comes back. This is how the
configuration blocks and the write commands are reachable over BLE:

```
Req = hex("HEEP1\r")  ->  CmdNo "ABCD"  ->  the HEEP1 configuration block
```

Verified with `HSTS`, `HEEP1`, `HEEP2`, `HEEP3`, `HBMS1`; a frame carrying a checksum on a read
command is answered `(NAKss`, which proves the bytes reach the inverter unchanged.

## 3. Serial frame format

Reads are the command name plus `0x0D`:

```
HOP\r        ->  48 4F 50 0D
```

Writes are the command, its value, a two-byte checksum and `0x0D`. The checksum is
**CRC-16/XMODEM** (poly `0x1021`, init `0x0000`, no reflection, xorout `0x0000`) over
`<CMD><VALUE>`, transmitted big-endian:

```
PSDV42.2  ->  "PSDV42.2"  + CRC 0x3352  + 0D  ->  50 53 44 56 34 32 2E 32 33 52 0D
```

Replies:

```
(ACK9 \r        accepted         28 41 43 4B 39 20 0D
(NAKss\r        refused          28 4E 41 4B 73 73 0D
(<fields>\r     data block, ASCII, space separated
```

The integration's decoder strips the leading `(` — code that compares replies must accept both
`(ACK…` and `ACK…`.

## 4. Data blocks (captured on our unit, 2026-12-06)

```
HSTS   (00 L010000000000 01011001010L1120 1300                    4 fields
HOP    (229.7 50.0 00459 00375 012 420 03600 000.7 00018          9 fields
HGRID  (233.5 50.0 264 090 65 45 +00421 0 03600 10+00000         10 fields
HBAT   (02 027.2 100 000 00000 410 101002200000 00000000          9 fields
HPV    (000.0 00.0 00000 00000.0 00000 0 000.0 015 05000           9 fields
HTEMP  (030 038 032 001 038 050 050 00000000000000000000
HGEN   (261206 03:01 00.000 0000.0 0000.0 000000000.0 000000000000
HEEP1  (0 050 090 14200100230 011 1 1 0 0 0 010 020 095 050 029.1 027.2 020.2 010 000
HEEP2  (1 022.0 020 022.0 022.5 027.0 0 029.2 060 120 030 0000 0000 05 0000 26.0 95000
HEEP3  (2048 2048 2048 0150 026.5 03600 150 1028 001 01520 2066 0000 000 03600 0000000
HBMS1  (00 0000000000000000 021.4 028.4 010.0 100 0000.0 0000.0 02981 000000
```

## 5. `HEEP1` — main configuration (19 fields)

| # | meaning | our value | write command |
|---|---|---|---|
| 0 | output source priority (0=grid first, 1=solar first, 2=solar+battery) | `0` | `POP%02d` — **not accepted on this unit** |
| 1 | max total charging current | `050` A | `MNCHGC%03d` |
| 2 | max mains charging current | `090` A | `MUCHGC%03d` |
| 3 | packed: grid range, protocol, battery type, auto-restart flags, rated voltage | `14200100230` | **never write** |
| 4 | packed: rated frequency, display, charger priority | `011` | **never write** |
| 5 | buzzer on | `1` | vendor-only |
| 6 | backlight on | `1` | vendor-only |
| 7 | overload to bypass | `0` | — |
| 8 | unknown | `0` | — |
| 9 | BMS function enable | `0` | `BMSC0%d` (changes several fields) |
| 10 | BMS low-power / lock SOC | `010` % | `BMSSDC%03d` |
| 11 | restore mains charging SOC | `020` % | `BMSB2UC%03d` |
| 12 | restore battery discharging SOC | `095` % | `BMSU2BC%03d` |
| 13 | inverter startup battery capacity | `050` % | `BMSSRC%03d` |
| 14 | battery constant charging voltage (CV) | `029.1` V | `PCVV%0.1f` |
| 15 | battery float charging voltage | `027.2` V | `PBFT%0.1f` |
| 16 | low DC cut-off (program 29) | `020.2` V | `PSDV%0.1f` |
| 17 | restart delay / recovery | `010` | — |
| 18 | unknown | `000` | — |

## 6. `HEEP2` — battery and schedule configuration (17 fields)

| # | meaning | our value | write command |
|---|---|---|---|
| 0 | dual remote switch / parallel mode | `1` | — |
| 1 | second shutdown voltage | `022.0` V | — |
| 2 | second output off SOC | `020` % | — |
| 3 | low battery alarm voltage | `022.0` V | `PSLV%0.1f` |
| 4 | battery recharge / return-to-mains voltage | `022.5` V | `PBCV%0.1f` |
| 5 | return-to-battery voltage | `027.0` V | `PBDV%0.1f` |
| 6 | equalization enable | `0` | `PBEQE%d` |
| 7 | equalization voltage | `029.2` V | `PBEQV%0.1f` |
| 8 | equalization time | `060` min | `PBEQT%03d` |
| 9 | equalization timeout | `120` min | `PBEQOT%03d` |
| 10 | equalization interval | `030` days | `PBEQP%03d` |
| 11 | AC charging time window | `0000` | `^S???ACCT%02d00-%02d00x` |
| 12 | AC output schedule | `0000` | — |
| 13 | restore second output delay | `05` min | — |
| 14 | output open/stop window (`1122` = 11:00–22:00) | `0000` | `^S???DALT%02d00-%02d00` |
| 15 | restore second output battery voltage | `26.0` V | — |
| 16 | restore second output capacity / discharge time | `95000` | `PDSRS%03d` / `PDDCGT%03d` |

## 7. `HEEP3` — CT and grid-feed configuration (15 fields)

| # | meaning | our value | write command |
|---|---|---|---|
| 3 | CT zero-power | `0150` | `EZCTP0%04d` |
| 5 | grid-connected power limit | `03600` W | `PGFP%04d` — **not accepted on this unit** |
| 6 | discharge current limit | `150` A | `DISCC%03d` |

Fields 0–2 (`2048`), 4, 7–14 are not identified.

## 8. Write safety rules

Writing an inverter setting is a one-way door: there is no undo, and a wrong value can disconnect
the house from the grid or damage the battery. The integration therefore refuses, by design:

* **Any command outside the allow-list.** A generic "send this string" service exists only as a
  diagnostic (`send_raw`) and must never be called by an automation.
* **Rated/model settings, always**: `V%03d` (rated AC voltage), `F%d` (rated frequency), `PBT0%d`
  (battery type), `PCP0%d` (charger priority), `PGR0%d`, `^S???RS%02d`, `DAULREMOTESW%d`,
  `EZCTP0%04d`, and the packed fields `HEEP1[3]` / `HEEP1[4]`. Turning 240 V into 120 V, or a 24 V
  battery into a 48 V one, is a single frame away — nothing in this integration is allowed to send
  those.
* **Out-of-range values.** Each allow-listed setting carries a range derived from *this* 24 V unit,
  not from the 48 V unit the upstream notes were written on, and a maximum delta per single write.
* **Unverified writes.** A write is only reported as successful after reading the field back.

### Verified on this unit

Accepted and confirmed by read-back (value changed, then restored):

| setting | command | field |
|---|---|---|
| max total charging current | `MNCHGC%03d` | `HEEP1[1]` |
| max mains charging current | `MUCHGC%03d` | `HEEP1[2]` |
| constant charging voltage | `PCVV<vv.v>` | `HEEP1[14]` |
| float charging voltage | `PBFT<vv.v>` | `HEEP1[15]` |
| low DC cut-off (program 29) | `PSDV<vv.v>` | `HEEP1[16]` |
| low battery alarm voltage | `PSLV<vv.v>` | `HEEP2[3]` |
| return-to-mains voltage | `PBCV<vv.v>` | `HEEP2[4]` |
| return-to-battery voltage | `PBDV<vv.v>` | `HEEP2[5]` |
| discharge current limit | `DISCC%03d` | `HEEP3[6]` |

Documented upstream but **not** accepted here, therefore not writable through the integration:
`POP%02d` (output source priority) and `PGFP%04d` (grid-connected power). Both were answered with a
data frame or `NAK` instead of an acknowledgement, so this firmware wants a different encoding for
them — untested territory, not exposed.

### Identity and diagnostics commands

`NAKss` is the "unknown command" answer — confirmed by sending `ZZZZ` and `QQQQ`, which
return exactly that. Silence (no reply at all) is a different failure: the tunnel did not get
an answer back, which is what a call made during an HA restart looks like.

| command | this unit (SMT-4KW-24V) | notes |
|---|---|---|
| `HIMSG1` | `0020.05 20260126 11` | software version, software date, hardware variant (`0020.04 20260108 12` on the SMT-III) |
| `HSTS2` | `00 L0110010 10201000000 00000000000000` | extended status; the letter differs from the SMT-III capture (`B`) and tracks the operating mode |
| `HCTMSG1` | `00.3 00.0 ... 000` | CT/meter message, all zeros here |
| `HPVB` | `000.0 00.0 00000 0 ...` | secondary PV input, unused on this model |
| `QID`, `QSID`, `QPI`, `QPIRI`, `QMN`, `HSID`, `HMN`, `HINFO`, `HVER`, `HQRY` | `NAKss` | PI30-style identity commands are **not** implemented by this firmware |

What the app presents as the serial number (`270348793-1`) is the first nine digits of the DTU ID
(`27034879346564435651`) plus the port index. It identifies the **logger**, not the inverter, and the
integration derives it the same way so the device card matches the app.

Consequence: the inverter exposes **no model string and no serial number** over this protocol.
The inverter therefore reports no model string and no serial number over this protocol. The value the
mobile app presents as a serial (`270348793-1`) is the first nine digits of the logger's DTU ID plus a
port index, and the model name shown next to it is chosen when the device is registered.

The third field of `HIMSG1` correlates with the battery family — `11` on this 24 V unit, `12` on
the 48 V SMT-III — but that is two data points, so the integration only uses it to corroborate
the family detected from `HEEP1[14]`.

### Value formatting: command vs block

The configuration blocks zero-pad their fields for display; the **commands take the bare number**:

```
block: HEEP1[14] = 029.1     command: PCVV29.1      (PCVV029.1 -> NAK)
block: HEEP2[4]  = 022.5     command: PBCV22.5
block: HEEP3[5]  = 03600     command: PGFP3600
```

Any comparison between a block field and a command value must be numeric, never textual — otherwise
every write looks unconfirmed.

## Write commands

Frames are `<CMD><VALUE>` + CRC-16/XMODEM (2 bytes, big endian) + `0x0D` at 2400 8N1, and the inverter
answers `ACK` or `NAK`. Value formatting is not uniform — each command below was confirmed by writing
the value the unit already held and reading the field back.

| command | format | sets | verified by |
|---|---|---|---|
| `MNCHGC{:03d}` | 3 digits | maximum total charging current | `HEEP1[1]` |
| `MUCHGC{:03d}` | 3 digits | maximum mains charging current | `HEEP1[2]` |
| `PCVV{:0.1f}` | 1 decimal | constant charging voltage | `HEEP1[14]` |
| `PBFT{:0.1f}` | 1 decimal | float charging voltage | `HEEP1[15]` |
| `PSDV{:0.1f}` | 1 decimal | low DC cut-off (program 29) | `HEEP1[16]` |
| `PSLV{:0.1f}` | 1 decimal | low battery alarm voltage | `HEEP2[3]` |
| `PBCV{:0.1f}` | 1 decimal | return-to-mains voltage | `HEEP2[4]` |
| `PBDV{:0.1f}` | 1 decimal | return-to-battery voltage | `HEEP2[5]` |
| `DISCC{:03d}` | 3 digits | discharge current limit | `HEEP3[6]` |
| `PBT{:02d}` | 2 digits | battery type (0 AGM, 1 flooded, 2 user, 3 lithium) | `HEEP1[3]` pos 2 |
| `PGR{:02d}` | 2 digits | grid working range (0 appliance, 1 UPS) | `HEEP1[3]` pos 0 |
| `PCP{:02d}` | 2 digits | charger priority (0 utility … 3 solar only) | `HEEP1[4]` pos 2 |
| `PBEQE{:d}` | 1 digit | equalization mode | `HEEP2[6]` |
| `PBEQV{:0.2f}` | **2 decimals** | equalization voltage | `HEEP2[7]` |
| `PBEQT{:03d}` | 3 digits | equalization time (min) | `HEEP2[8]` |
| `PBEQOT{:03d}` | 3 digits | equalization timeout (min) | `HEEP2[9]` |
| `PBEQP{:03d}` | 3 digits | equalization interval (days) | `HEEP2[10]` |
| `PDSDS{:03d}` | 3 digits | second output off SOC | `HEEP2[2]` |
| `PDSRV{:0.1f}` | 1 decimal | second output restore voltage | `HEEP2[15]` |
| `PDSDV{:0.1f}` | 1 decimal | second output shutdown voltage | `HEEP2[1]` |
| `PGFP{:05d}` | **5 digits** | grid-connected power limit (W) | `HEEP3[5]` |
| `PDDLYT{:03d}` | 3 digits | second output restore delay (min) | `HEEP2[13]` |
| `BMSSDC{:03d}` | 3 digits | BMS low power SOC | `HEEP1[10]` |
| `BMSB2UC{:03d}` | 3 digits | BMS returns to mains SOC | `HEEP1[11]` |
| `BMSU2BC{:03d}` | 3 digits | BMS returns to battery SOC | `HEEP1[12]` |
| `BMSSRC{:03d}` | 3 digits | BMS auto start SOC | `HEEP1[13]` |

Two formatting traps cost real round trips: the enum commands take **two** digits (`PBT02`, not `PBT2`),
and `PBEQV` takes **two** decimals (`PBEQV29.20`) while every other voltage takes one. A frame with the
wrong width is answered `NAKss`, which looks exactly like "command does not exist".

### Flag commands

Flags are not a prefix plus a number: the whole frame body is a literal, `PD<letter>` for off and
`PE<letter>` for on. The three-character form matters — `PDjR*`/`PEja.` from the upstream notes are
answered `NAKss`, while `PDj`/`PEj` are correct.

| off | on | sets | verified by |
|---|---|---|---|
| `PDa` | `PEa` | buzzer | `HEEP1[5]` |
| `PDx` | `PEx` | LCD backlight | `HEEP1[6]` |
| `PDb` | `PEb` | overload to bypass | `HEEP1[7]` |
| `PDu` | `PEu` | overload automatic restart | `HEEP1[3]` pos 4 |
| `PDy` | `PEy` | input source prompt | `HEEP1[3]` pos 5 |
| `PDv` | `PEv` | overtemperature automatic restart | `HEEP1[3]` pos 6 |
| `PDk` | `PEk` | display returns to home | `HEEP1[4]` pos 1 |
| `BMSC00` | `BMSC01` | BMS function enable | `HEEP1[9]` |
| `PDAULC00` | `PDAULC01` | dual output / parallel mode | `HEEP2[0]` |
| `PDj` | `PEj` | ECO mode | no readable field yet, so not exposed |

`EZCTP` takes four digits in units of 0.0001 kW, which is why `HEEP3[3] = 0150` means 0.15 kW.

### Commands the firmware accepts but the integration never sends

Confirmed to answer `ACK` when given the current value, and deliberately unreachable from any service
call, because each is one frame away from changing the machine's rating or wiping its configuration:

`V%03u` (rated output voltage), `F%u` (rated frequency), `POP%02d` and `POPM%02d` (output source and
mode), `PVENGUSE%02d` (PV feeding priority), `GRIDFEED%02d`, `^S???RS%02d` (grid connection protocol),
`^S???CLx` (clear power generation), `FAULT*` (clear faults), `PF` (restore defaults),
`MAINREMOTESW*`, `DAULREMOTESW*` (remote on/off), `PDz` (fault storage), `^S???DAT*` (system clock).

### Commands known by name, format not yet verified on hardware

`EZCTP` (CT zero power), `^S???ACCT`, `^S???PLST`, `^S???DALT` and `^S???DAT` (charge, feed-in and
output windows, system clock).

`PDSRS` and `PDDCGT` answer `ACK` with the current values (`PDSRS095`, `PDDCGT0000`) but both appear to
write inside `HEEP2[16] = 95000`, which looks like the second output's capacity in the first two digits
and the discharge time in the last three. Until that is bisected they stay out of the allow-list, since
a write that cannot be verified must not be exposed.

### Where the schedule actually lives

The windows behave differently from every other setting because they are **not** an inverter setting.
On WiFi kits the logger keeps the schedule in its own flash, syncs time from the server, and at the
appointed hour sends ordinary commands to the inverter (`PCPxx`); `^SnnnACCT` / `^SnnnDAT` are part of
the cloud/logger dialect, not of the inverter's command table.

That explains the measurements without appealing to a firmware quirk: our bytes travel the BLE→UART
bridge straight to the inverter, so an `^S` frame never reaches the logger's own parser. The inverter
answers `NAKss` because it has no such command — which is also why `DAT` is refused while `PCVV`,
`PCP01`, `MUCHGC050` and `MNCHGC050` are accepted. Writes to the window are therefore possible only
through the vendor's link, and the integration keeps them read-only.

There is a second path worth knowing about, because it looks like a raw tunnel and is not:
`POST /apis/remote/device/passthrough?deviceId=…` with `{"base64Input": "<frame>", "noOutput": false}`
returns the answer base64-encoded. It answers `NAKss` to `HEEP2` — a command that works perfectly over
BLE — and likewise to `QACCT` and to every `^SnnnACCT` variant. So it reaches the **logger's own parser**,
not the inverter's UART, and that parser does not implement the schedule commands either. The window is
written only by the vendor's configuration API (`/remote/device/config/write`, key/value), which is the
one path this integration deliberately does not use.

A prediction worth checking: when the window fires, the inverter should show a **charger-priority
change** (`HEEP1[4]`), not a schedule write. If that is what appears at 00:00, the model above is
confirmed on hardware.

### Framing: this unit speaks bare ASCII, not PI17/PI18

EASUN's hybrid family is often described with the `^Snnn` framing, where `nnn` is a three-digit
**payload length** (`^S011ACCT0001<CRC><CR>`, the count covering the command, the CRC and the CR).
That is not what this machine accepts. The decisive test is a command that works: bare

```
PCVV29.1<CRC><CR>      -> ACK
^S011PCVV29.1<CRC><CR> -> NAKss
```

Same command, same value, same CRC — only the prefix differs, and the prefix alone turns an `ACK`
into a `NAKss`. So every `^S` frame, well-formed or not, is refused here; the logger reads and writes
bare commands terminated by `CR` with a CRC-16/XMODEM over the payload. This also means the literal
`???` in the protocol definition is a **length placeholder**, not an address — a mistake worth knowing
before spending an evening on address substitution.

The charge window lives in `HEEP2[11]` as two **hours**, two digits each, with no minutes:
`0001` = 00:00–01:00, `1122` = 11:00–22:00. It is readable and it can be changed from the vendor app,
which moved the block from `0000` to `0001` — but **no frame we can build is accepted over BLE**. Every
one of these is answered `NAKss`:

`^S???ACCT0001` · `^S???ACCT0001` without CRC · `^S651ACCT0001` · `^S001ACCT0001` · `^S934ACCT0001`
· `ACCT0001` · `ACCT0001` without CRC · `ACCT0` · `ACCT0000` · `ACCT00000` · `^S???ACCT0000`
· `^S???ACCT0000-0100` (with and without CRC) · `^S???ACCT00:00~01:00` · `PLST0` · `^S001PLST0`
· `^S???PLST0001` · `^S???PLST0000-0100`

So the packed four-digit form is the right shape, but the logger only accepts it from its own server
link; the UART tunnel does not carry it. The feed-in window (`PLST`) behaves the same way.

The windows are still **readable**, and the integration surfaces them as sensors: `HEEP2[11]` was
confirmed by changing the charge window from the app (`0000` → `0001`), while `HEEP2[12]` and
`HEEP2[14]` are the other two schedule fields from the index table and are labelled accordingly until a
change on the vendor side shows which one the feed-in window uses.

### Commands known by name, format not yet verified on hardware

`EZCTP` (CT zero power), `^S???ACCT`, `^S???PLST`, `^S???DALT` and `^S???DAT` (charge, feed-in and
output windows, system clock).

`PDSRS` and `PDDCGT` answer `ACK` with the current values (`PDSRS095`, `PDDCGT0000`) but both appear to
write inside `HEEP2[16] = 95000`, which looks like the second output's capacity in the first two digits
and the discharge time in the last three. Until that is bisected they stay out of the allow-list, since
a write that cannot be verified must not be exposed.

The charge window is **readable but not writable over BLE**. It lives in `HEEP2[11]` as start and end
hour, two digits each (`0001` = 00:00–01:00, `1122` = 11:00–22:00). Setting it from the vendor app works
— the block changed from `0000` to `0001` — but every frame tried here is answered `NAKss`:

`^S???ACCT0001`, `^S651ACCT0001`, `^S001ACCT0001`, `^S???ACCT0`, `ACCT0`, `ACCT0001`, `ACCT0000`,
`ACCT00000`, `^S001ACCT0`, `^S???ACCT0000`, `PLST0`, `^S001PLST0`, `^S???PLST0001`.

Replacing the `???` placeholder with the serial's last three digits or with `000` changes nothing, and the
packed form the protocol definition implies (`ACCT` + four digits) is refused as well. The same applies
to the feed-in window (`PLST`). Whatever the logger sends for these when the cloud asks, it is not a
frame this firmware accepts from the UART side — so the integration can display the window but cannot
change it.

### Commands known by name, format not yet verified on hardware

`EZCTP` (CT zero power), `^S???ACCT`, `^S???PLST`, `^S???DALT` and `^S???DAT` (charge, feed-in and
output windows, system clock).

`PDSRS` and `PDDCGT` answer `ACK` with the current values (`PDSRS095`, `PDDCGT0000`) but both appear to
write inside `HEEP2[16] = 95000`, which looks like the second output's capacity in the first two digits
and the discharge time in the last three. Until that is bisected they stay out of the allow-list, since
a write that cannot be verified must not be exposed.

The charge and feed-in windows were tried in seven forms — `^S???ACCT0`, `ACCT0`, `ACCT00`,
`ACCT0000`, `ACCT000000`, `^S001ACCT0`, `PLST0`, `^S001PLST0` — and every one is answered `NAKss`
(repeating `ACCT0` three times gave the same answer, so the single silence seen first was a timeout).
Filling the `???` with the serial's last three digits (`^S651ACCT0`, `^S000ACCT0`) is answered `NAKss`
as well, so the address is not the problem: this firmware simply does not implement the window commands,
even though the protocol definition carries them. A command appearing in the protocol table is a
statement about the protocol family, not about the unit in front of you — it has to be proven by a
same-value write before anything is built on it.

Widths that differ from the obvious guess and cost a `NAKss` when missed: `PGFP` takes **five** digits
(`PGFP03600`), `PDSRS` and `PDDLYT` take three, `PDDCGT` four.

### Command support mapped without writing anything (2026-12-07)

Each candidate command was sent with the value the inverter already holds, so a supported command
returns `ACK` while changing nothing; the three blocks were diffed after every step and stayed
byte-identical throughout.

| command | result | meaning |
|---|---|---|
| `V230` | `ACK` | output set voltage is writable — deliberately **not** exposed |
| `F50` | `ACK` | output set frequency is writable — deliberately **not** exposed |
| `PBT2`, `PGR1`, `PCP1` | `NAKss` | **wrong width** — these commands want two digits |
| `PBT02`, `PGR01`, `PCP01` | `ACK` | enum settings are writable after all |
| `PBEQ29.2`, `PBEQ0` | `NAKss` | equalisation settings have no command here |
| `PSBV26.0` | `NAKss` | second output voltage has no command here |
| `PRLV26.5` | `NAKss` | restart-after-low-power has no command here |
| `PEja.` | `NAKss` | ECO toggle has no command here |

A real change proved it: `PGR00` turned `HEEP1[3]` from `14200100230` into `04200100230`, and
`PGR01` turned it back, so the packed-character settings write exactly one character each.

The equalisation group, the second-output voltages, the restart-after-low-power threshold and ECO
still answer `NAKss`, so their commands are not the ones documented upstream. Until each one is proven
by a same-value write, they stay read-only in the integration.

`V` and `F` answering `ACK` is exactly the case the write safety rules guard against: a rated-output
voltage or frequency change is one frame away, so both stay unreachable from every service call.

### Pace writes

The inverter answers `NAK` to a second write issued within about five seconds of the previous one: the
EEPROM cycle has to finish. Restores and verification retries need ≥5 s spacing; a 60 s cooldown
between changes is applied by the integration on top of that.

Ordered procedure for every write: snapshot `HSTS`/`HEEP1`/`HEEP2`/`HEEP3` → refuse if any block is
unreadable → refuse if the snapshot differs from the expected baseline → send the frame → require
`ACK` → re-read and diff **all** fields of **all** blocks → if anything other than the target field
changed, restore the old value and raise.

## 9. Quirks worth knowing

**`CmdType` is ignored, and there is no property-based write over BLE.** Envelopes with
`gatherDevProps`, `getDtuInfo`, `setDevProps`, `setSingleDevProps` and friends all came back with the
same payload — the cached `HSTS` frame — because the dongle only acts on `PL.Req` and otherwise
replies with its last status. Property-based writes therefore do not work over BLE: the only write path
is the raw UART tunnel with the serial commands in the table above.

**One BLE connection at a time — serialise, do not refuse.** Firing service calls back to back makes the
logger refuse the second connection, which surfaces as a transport error rather than a protocol answer.
The integration therefore runs device work through a queue: one session at a time, at least 10 s apart,
depth 12. Callers wait instead of failing, so a write that lands during a poll just runs a few seconds
later; the daily EEPROM budget is enforced separately by the automation.

**The dongle sometimes answers the previous question.** A read issued right after another frame can
come back with the earlier command's payload (a `HEEP1` request returning `HGEN` data) or with a
queued `NAKss`; it arrives in bursts and clears after a few seconds. Anything reading through this
tunnel must therefore validate the *shape* of the reply (field count per command) and retry, and
should clear the response queues twice around a short pause before sending. Reading the same block
twice in a row is a cheap sanity check when a value looks surprising.


* **A timed-out command can return a stale frame from the previous one.** `HEEP3` timing out came
  back as the `HPV` block (9 fields instead of 15). Always validate the field count of a block
  before using or diffing it.
* **ACK arrives without its parenthesis** after the integration's decoder: `ACK9 `, not `(ACK9 `.
  A check for `"(ACK"` rejects a write that already succeeded — and the inverter stays changed.
* **The BLE link drops about every five minutes** (measured intervals 306–310 s) with
  `GATT error 133` on handle 22 or a plain read timeout. The logger's WiFi/cloud link stays up, so
  this is BLE-side only: reconnect once and retry; the ESP32 does not reboot (uptime unchanged).
* **`HOP` and `HEEP1` need more than 6 s** — the default read timeout must be raised, otherwise big
  blocks look like failures.
* Reads are polled every 10 s in this integration; every command answers in well under a second when
  the link is healthy.

## 10. Credits

The serial protocol, the command names and most of the field tables were published by others first —
see [`CREDITS.md`](CREDITS.md) for the exact sources and their MIT notices.
