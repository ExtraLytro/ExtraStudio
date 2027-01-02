# Security

## Reporting a vulnerability

Please don't open a public issue. Use
[Report a vulnerability](https://github.com/ExtraLytro/ExtraStudio/security/advisories/new),
which only the maintainers can see. Say what you found, how to reproduce it and the version
(Help → About). You'll get a first reply within 14 days, and credit in the release notes if
you'd like it.

A way to get a dangerous command past `extralytro/safety.py` counts too: the camera can't
be recovered if its firmware is damaged.

## Supported versions

Only the latest release gets fixes.

## Good to know

- ExtraStudio unlocks the camera with a code made from its serial number (SHA-1). That's the
  camera's own scheme, not something ExtraStudio relies on to protect you. Keep your serial
  number private.
- The AI parts and models are downloaded over HTTPS and checked against known SHA-256
  checksums. Models are checked again each time, before they're opened.
- v0.1.0-alpha.1 used older versions of torch (2.4.1) and transformers (4.49.0) that have
  published vulnerabilities. Later versions use newer ones that had none when they were
  chosen (December 2026). If you added AI to that release, open **Settings → AI features…**
  after updating and install the newer set.
- Photos leave your network only through [external AI](docs/USER_GUIDE.md#external-ai), which is off by default. Sending
  to the internet needs your consent for that one service or server, and goes over HTTPS only. Your key or sign-in
  goes to that service or server and nowhere else. To a server on your own network, photos and sign-in may travel
  unencrypted (`http://`).
- Keys and sign-ins are encrypted for your Windows account (DPAPI). Other programs running as you could still read them.
  On Linux and macOS they aren't stored.
- If you choose a program as external AI, it runs with your user's rights, and ExtraStudio can't tell what it does
  with your photos.
- The downloads aren't signed yet. Only get them from the
  [Releases page](https://github.com/ExtraLytro/ExtraStudio/releases), which shows each
  file's SHA-256. Releases after v0.1.0-alpha.1 also carry a build attestation. To check that a
  download was built from this repository, use the [GitHub CLI](https://cli.github.com):
  `gh attestation verify <file> --repo ExtraLytro/ExtraStudio`.
