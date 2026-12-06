"""Guard against monitor commands that can brick the camera or wipe storage.

The first-gen Lytro has no known recovery path that does not need JTAG, so a
mistaken `format` or `nanderase` can be unrecoverable. Any command whose first
token is in BLOCKED is refused unless the caller passes allow_dangerous=True.
"""
from __future__ import annotations

# First token of a monitor command -> why it is dangerous.
BLOCKED = {
    "nanderase": "erases the whole NAND",
    "format": "formats a media volume",
    "nandimg": "burns a raw image to NAND",
    "nandwritep": "writes physical NAND sectors",
    "nandnsrflush": "writes NAND sectors",
    "ssfdcwritep": "writes physical sectors",
    "sdwrite": "writes raw SD sectors",
    "cfwrite": "writes raw sectors",
    "atawrite": "writes raw sectors",
    "rfimcuflash": "reflashes the MCU",
    "rfibatwf": "writes the battery gas-gauge flash",
    "rfibatwritedfi": "writes the battery gas-gauge data-flash image",
    "rfiprotect": "drives the flash write-protect line",
    "rfifwup": "triggers an on-camera firmware update (brick risk)",
    "del": "deletes a file/directory",
    "delall": "deletes everything",
    "ren": "renames a file/directory",
    "nandflush": "writes contents into NAND",
    "cfflush": "writes contents into a CF file",
    "msflush": "writes contents into a file",
    "msflushp": "writes physical contents into a file",
    # found in the firmware's command tables (re/MONITOR_COMMANDS.md), 2026-12-06
    "rfical": "re-runs the per-unit calibration (overwrites this camera's calibration)",
    "rfimcusetserno": "rewrites the camera serial number (the Wi-Fi unlock is derived from it)",
    "rfideldcf": "deletes all DCF images",
    "rfiemergencypower": "overrides battery emergency-power limits",
    "rficharger": "reads/writes charger IC registers",
    "rfireboottolowbat": "reboots into low-battery mode",
    "delete": "deletes a media object",
    "merase": "erases media sectors",
    "cferase": "erases CF sectors",
    "norerase": "erases the whole NOR media",
    "ssfdcerase": "erases the whole SSFDC media",
    "ssfdcreset": "resets the SSFDC media",
    "mreset": "resets a media device",
    "setfat": "changes the FAT format type",
    "msetibd": "writes dummy IBD data",
    # from the 166-command main debug table @0x807fab20 (missed by the first scan)
    "gpioset": "drives a GPIO pin (power, charger and flash write-protect lines are GPIOs)",
    "shmoo": "re-runs DDR calibration (can hang the memory controller)",
    "shmoom": "re-runs DDR calibration (can hang the memory controller)",
    "ddr3": "DDR3 configuration/test",
    "ddrtest": "DDR test overwrites memory",
    "lsccal": "runs lens-shading calibration (may overwrite per-unit calibration)",
    "lsccshc": "runs LSC/CSH calibration (may overwrite per-unit calibration)",
    "lsccsh": "runs LSC/CSH calibration (may overwrite per-unit calibration)",
    "c2ccalib": "runs C2C calibration (may overwrite per-unit calibration)",
    "cgucfgen": "reconfigures a hardware clock",
    "cgudis": "disables a hardware clock",
    "cguop": "gets/sets hardware clocks",
    "cmdex": "executes a command file on the camera, bypassing this filter",
}

# Commands that write memory / lower protections. Allowed, but logged loudly.
RISKY = {
    "wl": "writes a 32-bit memory address",
    "wv": "writes a variable/array index",
    "hmpoff": "disables hardware memory protection",
    "npoff": "disables null protection",
    "fc": "calls an arbitrary function",
    "reboot": "reboots the camera",
    "rfireboot": "reboots the camera",
    "jtag": "enables JTAG",
    "rfiunbrick": "clears the bricked flag",
    "mf": "fills memory with a value",
    "crash": "forces a system crash (debug console)",
    "npon": "changes null-pointer protection",
    "sdiowr": "writes an SDIO (Wi-Fi chip) register",
    "sdiowm": "writes SDIO (Wi-Fi chip) bytes",
    "sdiowmb": "writes SDIO (Wi-Fi chip) blocks",
    "sdblen": "changes the SD block length",
    "!script": "stores a monitor script (runs later without this filter)",
    "wrs": "writes a hardware register shadow",
    "setp": "sets a firmware parameter",
    "mode": "switches the functional mode",
    "tlb": "toggles the TLB",
    "cmdcr": "creates a command file",
    "wfstest": "writes a test file",
    "dumpf": "writes memory to a file",
    "saveipfilters": "writes filters to a file",
    "loadipfilters": "loads image-pipeline filters from a file",
    "sum": "changes USB mode",
}


class BlockedCommand(Exception):
    pass


def first_token(cmd: str) -> str:
    cmd = cmd.strip()
    return cmd.split()[0] if cmd else ""


def classify(cmd: str) -> str:
    """Return 'blocked', 'risky', or 'ok'."""
    tok = first_token(cmd).lower()
    if tok in BLOCKED:
        return "blocked"
    if tok in RISKY:
        return "risky"
    return "ok"


def check(cmd: str, allow_dangerous: bool = False) -> str:
    """Raise BlockedCommand for a blocked command unless explicitly allowed.

    Returns the classification so the caller can log risky commands.
    """
    kind = classify(cmd)
    if kind == "blocked" and not allow_dangerous:
        tok = first_token(cmd)
        raise BlockedCommand(
            f"'{tok}' is blocked: {BLOCKED[tok]}. "
            f"Pass allow_dangerous=True only if you are certain."
        )
    return kind
