# Security

## Reporting a vulnerability

Please don't open a public issue. Write to extralytro.pa1e6@passmail.com with what
you found, how to reproduce it and the version (Help → About). You'll get a first reply
within 14 days, and credit in the release notes if you'd like it.

A way to get a dangerous command past `extralytro/safety.py` counts too: the camera can't
be recovered if its firmware is damaged.

## Supported versions

Only the latest release gets fixes.

## Good to know

- ExtraStudio unlocks the camera with a code made from its serial number (SHA-1). That's the
  camera's own scheme, not something ExtraStudio relies on to protect you. Keep your serial
  number private.
- The AI parts are downloaded over HTTPS and checked against known SHA-256 checksums.
- The downloads aren't signed yet. Only get them from the
  [Releases page](https://github.com/ExtraLytro/ExtraStudio/releases), which shows each
  file's SHA-256.
