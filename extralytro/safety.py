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
