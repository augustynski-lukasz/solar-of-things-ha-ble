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

## 7a. Cross-check against the vendor cloud (2026-12-07)

The cloud's device-properties payload for this unit lists the same values the EEPROM blocks hold,
which confirms the index semantics above instead of leaving them as notes from another machine.
Cloud labels are quoted so entities and dashboards can use familiar wording.

| block[idx] | our value | cloud field (`nameDisplay`) |
|---|---|---|
| HEEP1[0] | `0` | `workingMode` SUB |
| HEEP1[1] | `050` | `maximumTotalChargingCurrent` |
| HEEP1[2] | `090` | `maxUtilityChargeCurrent` |
| HEEP1[3] | `14200100230` | `mainsInputRange` UPS, `pvGridConnectionAgreement` mode4, `batteryType` USE, `overloadRestartFunction`, `inputSourcePromptFunction`, `overTemperatureRestartFunction`, `outputSetVoltage` 230 |
| HEEP1[4] | `011` | `outputSetFrequency`, `automaticReturnToTheFirstPageFunction`, `chargingPriorityOrder` SNU |
| HEEP1[5] | `1` | `buzzerFunction` |
| HEEP1[6] | `1` | `lcdBackLighting` |
| HEEP1[7] | `0` | `overloadToBypassFunction` |
| HEEP1[9] | `0` | `bmsCommunicationControlFunction` |
| HEEP1[10] | `010` | `bmsLowPowerSOC` |
| HEEP1[11] | `020` | `bmsReturnsToMainsModeSOC` |
| HEEP1[12] | `095` | `bmsReturnsToBatteryModeSOC` |
| HEEP1[13] | `050` | `bmsAutomaticallyStartsSOCAfterLow` |
| HEEP1[14] | `029.1` | `strongChargingVoltage` |
| HEEP1[15] | `027.2` | `floatChargingVoltage` |
| HEEP1[16] | `020.2` | `lowElectricLockVoltage` |
| HEEP2[0] | `1` | `dualOutputMode`, `parallelMode` |
| HEEP2[1] | `022.0` | `parallelModeTurnOffVoltage` |
| HEEP2[2] | `020` | `parallelModeTurnOffSOC` |
| HEEP2[3] | `022.0` | `batteryOvervoltageShutdownVoltage` — the cloud label looks wrong for this value |
| HEEP2[4] | `022.5` | `returnToMainsModeVoltage` |
| HEEP2[5] | `027.0` | `returnToBatteryModeVoltage` |
| HEEP2[6] | `0` | `batteryEqualizationMode` |
| HEEP2[7] | `029.2` | `batteryEqualizationVoltage` |
| HEEP2[8] | `060` | `equalizationTime` |
| HEEP2[9] | `120` | `equalizationOvertime` |
| HEEP2[10] | `030` | `equalizationInterval` |
| HEEP2[13] | `05` | `secondDelayTime` |
| HEEP2[15] | `26.0` | `secondOutputBatteryVoltage` |
| HEEP2[16] | `95000` | `secondOutputBatteryCapacity` 95 % |
| HEEP3[4] | `026.5` | `restartVoltageAfterLowPower` |
| HEEP3[5] | `03600` | `gridConnectedPowers` 3.6 kW |
| HEEP3[6] | `150` | `batDisCurrLimit` |

Two consequences worth keeping in mind: the cloud **does** carry settings our allow-list refuses to
write (battery type, charger priority, grid range, AC input range, time windows), and the values we
do write are exactly the ones the vendor exposes, so both paths agree on meaning and scale.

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
The cloud record is built from the dongle (model `RWB1`, `softwareVersion V1.44.5_SolarV63`,
`gatherProtocolNumber MH2081759`) and from what the installer typed at registration (station
name), not from an inverter-reported serial.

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

## Write commands (derived from the vendor's frame generator)

The cloud app never builds a serial frame itself. It asks the server to generate one, because the
frames are owned by the gather protocol (`MH2081759`, verCode 36) rather than by the app. That
generator can be queried, which yields the exact command and value format for every writable
attribute — and it also settles the earlier NAKs: `PBEQV` wants **two** decimals (`PBEQV29.20`),
`PDDLYT` wants **three** digits, and `PBEQ29.2` never existed.

Method: `POST /apis/near/dtu/gen/device/config/write?protocolNo=MH2081759&verCode=36` with header
`IOT-DTUID: <dtu serial>` and body `{"key": "<config attribute>", "value": "<value>"}`. The generator
only *builds* the frame; nothing is sent to the inverter. Our CRC-16/XMODEM matched the server's on
all 58 attributes, which is what makes local generation possible.

| config attribute | command | value in the probe frame |
|---|---|---|
| `acChargingTime` | `^S???ACCT` | `1` |
| `backlightOn` | `PDx` | `` |
| `batteryConstantChargingVoltageSetting` | `PCVV` | `1.0` |
| `batteryCutOffVoltageSetting` | `PSDV` | `1.0` |
| `batteryEnergyGridFeedingTime` | `^S???PLST` | `1` |
| `batteryEqualizationIntervalSetting` | `PBEQP` | `001` |
| `batteryEqualizationModeEnableSetting` | `PBEQE` | `0` |
| `batteryEqualizationTimeSetting` | `PBEQT` | `001` |
| `batteryEqualizationTimeoutSetting` | `PBEQOT` | `001` |
| `batteryEqualizationVoltageSetting` | `PBEQV` | `1.00` |
| `batteryFloatChargingVoltageSetting` | `PBFT` | `1.0` |
| `batteryRechargeVoltageSetting` | `PBCV` | `1.0` |
| `batteryRedischargeVoltageSetting` | `PBDV` | `1.0` |
| `batteryTypeSetting` | `PBT` | `00` |
| `bmsFunctionEnableSetting` | `BMSC` | `00` |
| `bmsLockMachineBatteryCapacity` | `BMSSDC` | `001` |
| `buzzerOn` | `PDa` | `` |
| `chargerPrioritySetting` | `PCP` | `00` |
| `clearFaultInformation` | `FAULTC` | `` |
| `clearPowerGeneration` | `^S???CLE` | `` |
| `controlParametersToDefaultValue` | `PF` | `` |
| `ctZeroPower` | `EZCTP` | `1000` |
| `dischargeCurrentLimit` | `DISCC` | `001` |
| `displayAutomaticallyReturnsToHomepage` | `PDk` | `` |
| `dualOutputModeEnableSetting` | `PDAULC` | `00` |
| `ecoMode` | `PDj` | `` |
| `faultInformationStorage` | `PDz` | `` |
| `gridConnectedCurrentSetting` | `PGFP` | `00001` |
| `gridConnectionFunctionEnableSetting` | `GRIDFEED` | `00` |
| `gridConnectionProtocolTypeSetting` | `^S???RS` | `00` |
| `gridWorkingRangeSetting` | `PGR` | `00` |
| `inputSourceDetectionPromptSound` | `PDy` | `` |
| `invDualOutputTime` | `^S???DALT        ` | `1` |
| `inverterStartupBatteryCapacity` | `BMSSRC` | `001` |
| `inverterSystemClock` | `^S???DAT` | `1` |
| `lowBatteryAlarmVoltageSetting` | `PSLV` | `1.0` |
| `maximumChargingCurrentSetting` | `MNCHGC` | `001` |
| `maximumMainsChargingCurrentSetting` | `MUCHGC` | `001` |
| `outputModeSetting` | `POPM` | `00` |
| `outputSourcePrioritySetting` | `POP` | `00` |
| `overTemperatureAutomaticRestart` | `PDv` | `` |
| `overloadAutomaticRestart` | `PDu` | `` |
| `overloadToBypassOperation` | `PDb` | `` |
| `parallelModeSetting` | `PDAULC` | `00` |
| `parallelShutdownBatterySOCSetting` | `PDSDS` | `001` |
| `parallelShutdownBatteryVoltageSetting` | `PDSDV` | `1.0` |
| `pvEnergyFeedingPrioritySetting` | `PVENGUSE` | `00` |
| `ratedFrequencySetting` | `F` | `50` |
| `ratedVoltageSetting` | `V` | `220` |
| `remoteActivationOfTheSecondOutput` | `DAULREMOTESW` | `0` |
| `remoteOnOffSetting` | `MAINREMOTESW` | `1` |
| `restoreBatteryDischargingBatteryCapacity` | `BMSU` | `2BC001` |
| `restoreMainsChargingBatteryCapacity` | `BMSB` | `2UC001` |
| `restoreSecondOutputBatCapacitySetting` | `PDSRS` | `001` |
| `restoreSecondOutputBatteryVoltageSetting` | `PDSRV` | `1.0` |
| `restoreSecondOutputDelayTimeSetting` | `PDDLYT` | `001` |
| `secondOutputDischargeTimeSetting` | `PDDCGT` | `0001` |
| `setSystemTime` | `^S???DAT ` | `10101000000` |

Not exposed, by design: `ratedVoltageSetting` (`V220`), `ratedFrequencySetting` (`F50`),
`outputSourcePrioritySetting`, `outputModeSetting`, `pvEnergyFeedingPrioritySetting`,
`gridConnectionProtocolTypeSetting`, `gridConnectionFunctionEnableSetting`,
`controlParametersToDefaultValue`, `clearFaultInformation`, `clearPowerGeneration`,
`remoteOnOffSetting`, `remoteActivationOfTheSecondOutput`, `setSystemTime`, `inverterSystemClock`,
`faultInformationStorage` and the `PDx/PDy/PDz` flag commands. Several of them are one frame away
from changing the machine's rated output or wiping its configuration.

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
still answer `NAKss`, so the cloud writes those by some route this firmware does not expose under the command names documented upstream — most likely a
different envelope `CmdType` that carries property names instead of serial frames. That is the next
thing to test, and it is why those settings stay read-only in the integration for now.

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
replies with its last status. So the vendor cloud does not write settings through BLE: the dongle
holds its own outbound link to the server, receives the property names there (`batteryType`,
`maximumTotalChargingCurrent`, the equalisation group, `systemTime` — the app groups them as Battery /
Grid Connection / System / Time synchronization) and translates them into serial commands internally.
Those translations are the only remaining unknown, and they can only be observed by tapping the
dongle's UART while the cloud changes a setting.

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
