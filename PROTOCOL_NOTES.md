# Captured BLE protocol notes (secrets removed)

Observed on 2026-08-10 with Solar of Things 3.1.11 and an RWB1 logger.

- GATT service: `0000fee7-0000-1000-8000-00805f9b34fb`
- Command characteristic: `0000fed5-0000-1000-8000-00805f9b34fb`
- Response characteristic: `0000fed6-0000-1000-8000-00805f9b34fb`
- UART tunnel: 2400 baud, 8 data bits, no parity, 1 stop bit
- Request CID: 30024
- Response CID: 30025
- AES: 128-bit CBC
- IV: same 16 bytes as AES key
- Padding: zero bytes to a 16-byte boundary
- Encoding after encryption: Base64 ASCII
- Fragment header: byte 0 = 1-based index, byte 1 = total fragments, byte 2 = payload length
- Observed app payload chunk: 18 bytes before MTU negotiation; 192 bytes after negotiation
- Negotiated ATT MTU in the Android capture: 247

Read command metadata observed for gather protocol version code 44:

- HSTS -> eo8w
- HGRID -> WdRR
- HOP -> 2l0E
- HBAT -> 2ONL
- HPV -> Mpod
- HTEMP -> V4W3
- HGEN -> COST

No device/account token, DTU secret, station ID, or BLE AES key is stored in this package.

## Second capture: gather protocol 36 (`V1.44.5_SolarV63`)

Observed 2026-12-06 on an EASUN SMT-4KW-24V-WIFI with the same RWB1 logger model, firmware
`V1.44.5_SolarV63`, gather protocol 36 (`MH2081759`).

- The application key is derived from the DTU ID and is computed locally by `protocol.py`; the
  vendor app neither transmits nor displays it. Keep real DTU IDs out of published captures.
- `PL.Req` must be a bare `0D`. Sending `<COMMAND>\r` returns `{"CID": 30025, "RC": 1}` with no `PL`.
- The command is selected by `CmdNo` — the same table as protocol 44 (`HSTS`→`eo8w`, `HGRID`→`WdRR`,
  `HOP`→`2l0E`, `HBAT`→`2ONL`, `HPV`→`Mpod`, `HTEMP`→`V4W3`, `HGEN`→`COST`). An unknown `CmdNo` also
  returns `RC=1`, so `RC=1` means "the bridge rejected the request", never "the inverter is busy".
- Every command answers in well under a second; one BLE connection carries all seven.

Captured responses (leading `(` and trailing CR stripped):

| Command | Response |
|---|---|
| `HSTS` | `00 L010000000000 01011001010L1120 1300` |
| `HGRID` | `233.5 50.0 264 090 65 45 +00421 0 03600 10+00000` |
| `HOP` | `232.8 50.0 00465 00521 014 420 03600 000.7 00018` |
| `HBAT` | `02 027.2 100 000 00000 410 101002200000 00000000` |
| `HPV` | `000.0 00.0 00000 00000.0 00000 0 000.0 015 05000` |
| `HTEMP` | `030 038 032 001 038 050 050` |
| `HGEN` | `261206 03:01 00.000 0000.0 0000.0 000000000.0 000000000000` |

(`HBAT`: battery type 02, 27.2 V, 100 % SOC, 0 A charge, 0 A discharge, 41.0 V bus. `HGEN`: date
`YYMMDD`, time, then daily/monthly/yearly/total kWh.)
