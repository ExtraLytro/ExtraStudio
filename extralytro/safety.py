"""Guard against monitor commands that can brick the camera or wipe storage.

The first-gen Lytro has no known recovery path that does not need JTAG, so a
mistaken `format` or `nanderase` can be unrecoverable. Any command whose first
token is in BLOCKED is refused unless the caller passes allow_dangerous=True.
A few commands are safe or not depending on their arguments (_inject_rule,
_argument_rule). Only the command line itself is checked: inline Lua (rfilua3)
can still reach any command through rfi.monitor.
"""
from __future__ import annotations

import re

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
    "repeat": "runs another command, bypassing this filter",
    "rfisfc": "calls an arbitrary function",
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
    # raw media access through the flash controller, under the mounted volumes.
    # `sdread 0 1` (2026-12-07) timed out the FCU ("FCU failed: timed out!")
    # and reset the USB link; no damage, but it is the live eMMC's controller.
    "sdread": "raw sector read through the flash controller (stalled it on hardware)",
    "cfread": "raw sector read through the flash controller",
    "ideread": "raw sector read through the flash controller",
    "ataread": "raw sector read through the flash controller",
    "msread": "raw sector read through the flash controller",
    "msreadp": "raw sector read through the flash controller",
    "ssfdcread": "raw sector read through the flash controller",
    "ssfdcreadp": "raw sector read through the flash controller",
    "nandread": "raw sector read through the flash controller",
    "nandreadp": "raw sector read through the flash controller",
    "nandnsread": "raw sector read through the flash controller",
    "nandnsreadp": "raw sector read through the flash controller",
    "noraread": "raw sector read through the flash controller",
    "noriread": "raw sector read through the flash controller",
    "norreadp": "raw sector read through the flash controller",
    "mdirect": "direct media access (can write a byte pattern)",
    "mspeedtest": "media speed test (has a write mode)",
    "set_media": "switches the current media under the filesystem",
    "smed": "switches the current media under the filesystem",
    "mount": "mounts a media",
    "mountx": "mounts a media",
    "mountdram": "creates and mounts a DRAM media",
    "burstmode": "switches the media read mode",
    "mretry": "changes the media retry mechanism",
    "msextra": "writes a file",
    "nandextra": "writes a file",
    "ssfdcextra": "writes a file",
    # ROADMAP "Never use from Studio", added 2026-12-26
    "rfilenslambda": "runs the lens calibration routine (overwrites this camera's calibration)",
    "rfilensconv": "converts the lens calibration file (overwrites this camera's calibration)",
    "rfifsck": "checks/repairs the camera's filesystem (can change it)",
    "rfiresetsetting": "resets a camera setting to its default",
    "rfimcutest": "runs the MCU's Spy-Bi-Wire (programming link) test",
    "rfimcudump": "reads the MCU's memory",
    "rfimcutestalive": "tests the MCU",
    "rfimcutestpin": "tests the MCU's pins",
}

# The only settings-DB writes allowed: (command, type) -> keys. They are the ones
# shooting.py sends, each with the setter that was verified on hardware.
# ExposureCompensation is missing on purpose: it is set with `rfievcomp`.
SETTINGS_WRITES = {
    ("rfisetsetting", "bool"): {"EnableManualControls", "NDFilterManualOverrideEnabled",
                                "NDFilterManualEngaged"},
    ("rfisetsettingex", "float"): {"ExposureManualValue", "SensorGainManualValue"},
}
_SETTING_VALUE = {"bool": re.compile(r"[01]"), "float": re.compile(r"-?\d+(\.\d+)?")}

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


def _inject_rule(cmd: str):
    """`rfiinject` is safe or not depending on its event (fw 1.0a208, RE'd
    2026-12-07 from cmd_rfiinject @0x80138ea4). Returns (kind, reason) or None.

    Usage: rfiinject ["verbose"] <event> [args]. Events: touch-down/touch-up
    <x> <y>, slider-down/slider-up <x 0..100>, button-down/button-up <id 0|1>,
    usb <a> <b>. Button 0 is the shutter (rficapture presses it); button 1 is
    power, whose press runs the long-hold power-off handling. A fake USB event
    changes what the camera thinks the cable is doing, and the USB-connected
    screen's only command enters firmware-update mode, so it is never sent."""
    toks = cmd.strip().lower().split()
    if not toks or toks[0] != "rfiinject":
        return None
    args = toks[1:]
    if args and args[0] == "verbose":
        args = args[1:]
    event = args[0] if args else ""
    if event in ("touch-down", "touch-up", "slider-down", "slider-up"):
        return None
    if event in ("button-down", "button-up"):
        if args[1:2] == ["0"]:
            return None
        return ("risky", "presses the power button (can switch the camera off)")
    return ("blocked", f"injects an unknown or USB event ({event or 'none'})")


def _argument_rule(cmd: str):
    """Commands whose arguments decide. Returns (kind, reason) or None.

    Anything not known to be safe is blocked, not just the known-bad forms."""
    toks = cmd.split()
    tok, args = first_token(cmd).lower(), toks[1:]
    if tok == "rfibat" and args:
        return "blocked", "with arguments it can write the battery gas gauge"
    if tok == "rfiwifimode" and args and [a.lower() for a in args] not in (["share"], ["sync"]):
        return "blocked", "turns Wi-Fi off (drops the link) or sets an unknown mode"
    if tok in ("rfisetsetting", "rfisetsettingex"):
        if len(args) == 3:
            kind, key, value = args
            if (key in SETTINGS_WRITES.get((tok, kind), ())
                    and _SETTING_VALUE[kind].fullmatch(value)):
                return None
        return "blocked", ("writes the settings DB, which is saved to flash (only the "
                           "exposure and ND filter settings may be written)")
    return None


def _rule(cmd: str):
    """(kind, reason) for a command; kind is 'blocked', 'risky' or 'ok'."""
    rule = _inject_rule(cmd) or _argument_rule(cmd)
    if rule:
        return rule
    tok = first_token(cmd).lower()
    if tok in BLOCKED:
        return "blocked", BLOCKED[tok]
    if tok in RISKY:
        return "risky", RISKY[tok]
    return "ok", ""


def classify(cmd: str) -> str:
    """Return 'blocked', 'risky', or 'ok'."""
    return _rule(cmd)[0]


def check(cmd: str, allow_dangerous: bool = False) -> str:
    """Raise BlockedCommand for a blocked command unless explicitly allowed.

    Returns the classification so the caller can log risky commands.
    """
    kind, reason = _rule(cmd)
    if kind == "blocked" and not allow_dangerous:
        tok = first_token(cmd)
        raise BlockedCommand(
            f"'{tok}' is blocked: {reason}. "
            f"Pass allow_dangerous=True only if you are certain."
        )
    return kind


# Studio's Console is typed by hand, so it gets an allowlist rather than BLOCKED:
# Lua (rfilua*, where rfi.monitor runs any command), `repeat`, function calls and
# memory writes would all get around a list of bad first words.
CONSOLE_NO_ARGS = {"ver", "rfiver", "rfibat", "rfigettimestamp", "txt", "cpu", "rfipcbver"}
CONSOLE_ARGS = {"help", "dir", "cd", "rfisettings", "rfigetsetting", "rfigetsettingex", "md5file"}
CONSOLE_HELP = ("ver, rfiver, rfibat, rfigettimestamp, rfipcbver, txt, cpu, rfitamron ?, "
                "help <name>, dir <path>, cd <path>, md5file <path>, "
                "rfisettings <text>, rfigetsetting x <key>")
_CONSOLE_TEXT = re.compile(r"[A-Za-z0-9_ .:\\/?*~-]+")


def check_console(cmd: str) -> str:
    """The command to send, or raise BlockedCommand unless it only reads."""
    cmd = cmd.strip()
    toks = cmd.split()
    ok = bool(_CONSOLE_TEXT.fullmatch(cmd)) and (
        toks[0] in CONSOLE_ARGS
        or (len(toks) == 1 and toks[0] in CONSOLE_NO_ARGS)
        or toks == ["rfitamron", "?"])
    if not ok:
        raise BlockedCommand("the Console only runs commands that read from the camera: "
                             + CONSOLE_HELP)
    check(cmd)
    return cmd
