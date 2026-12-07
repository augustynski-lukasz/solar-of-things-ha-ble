"""Constants for Solar of Things BLE."""

DOMAIN = "solar_of_things_ble"
CONF_ADDRESS = "address"
CONF_AES_KEY = "aes_key"
CONF_DTU_ID = "dtu_id"
CONF_MODEL = "model"
CONF_EXTENDED = "extended_settings"

# 30 s is a deliberate floor, not a default to tune downwards: one poll is twelve
# frames on a 2400 baud UART behind the logger, and at 10 s the logger started
# answering requests with the frame of a previous one (see frame_matches()).
DEFAULT_POLL_INTERVAL = 30

SERVICE_UUID = "0000fee7-0000-1000-8000-00805f9b34fb"
WRITE_UUID = "0000fed5-0000-1000-8000-00805f9b34fb"
NOTIFY_UUID = "0000fed6-0000-1000-8000-00805f9b34fb"

# Read-only request captured from the user's RWB1 while Solar of Things 3.1.11
# was performing local/proximal monitoring. Keeping the already-encrypted
# payload lets the integration verify real application-level communication with
# that logger even before the AES credential is recovered. It cannot be used
# to decode responses or change inverter settings.
CAPTURED_READ_PROBE_B64 = (
    "ix0+sJUFTmKKXhdFi2gMNhGMqzLyF0IufvVctPlNIuVi1aNAv9FZVxexwY87IPMnmK0seSQ3"
    "Fi8d6ppJOp853QO5DRG3sPyAobyKDbqdWSPSxYYfg528dMbzqgb/2yCBx0lwgPq1f0+7wL6V"
    "58QqkOFufg3TBn+DbpgtfWcLvunBP7RAUpbss5TWHcEdQ7shh1oYRuCMAinQ208pv3zbkA=="
)

# Protocol 44 command numbers captured from Solar of Things 3.1.11.
# They are metadata used by the RWB1 BLE bridge around the inverter's serial
# commands. All commands below are read-only.
READ_COMMANDS: tuple[tuple[str, str], ...] = (
    ("HSTS", "eo8w"),
    ("HGRID", "WdRR"),
    ("HOP", "2l0E"),
    ("HBAT", "2ONL"),
    ("HPV", "Mpod"),
    ("HTEMP", "V4W3"),
    ("HGEN", "COST"),
)

# Labels come from the vendor parser fed doctored blocks (see docs/PROTOCOL.md),
# so they describe this firmware rather than a datasheet.
ENUM_LABELS: dict[str, dict[str, str]] = {
    "output_source_priority": {"0": "SUB", "1": "SBU", "2": "SUF", "3": "PEC"},
    # Ten entries, not four: the vendor enum list carries the full set.
    "battery_type": {
        "0": "AGM", "1": "FLD", "2": "USE", "3": "LIA", "4": "PYL",
        "5": "TQF", "6": "GRO", "7": "LIB", "8": "LIC", "9": "FEL",
    },
    "charger_priority": {"0": "CSO", "1": "SNU", "2": "OSO", "3": "SOR"},
    "grid_working_range": {"0": "APL", "1": "UPS"},
    "pv_energy_feeding_priority": {"0": "BLU", "1": "LBU"},
    "grid_connection_function": {"0": "Disable", "1": "Enable"},
    "output_mode": {
        "0": "Single", "1": "Parallel", "2": "L1 of 3 Phase",
        "3": "L2 of 3 Phase", "4": "L3 of 3 Phase",
    },
}
