# Contributing

- **Bugs and ideas:** [open an issue](https://github.com/ExtraLytro/ExtraStudio/issues). Remove
  your camera's serial number and your user name from any log first.
- **Security problems:** see [SECURITY.md](SECURITY.md), not a public issue.
- **Code:** open a pull request against `main`. [docs/DEVELOPING.md](docs/DEVELOPING.md)
  covers the setup, code layout and how to run the tests.

Everyone taking part is expected to follow the [code of conduct](CODE_OF_CONDUCT.md).

## What a pull request needs

- **Tests.** New features and bug fixes come with automated tests in `tests/`. They use a
  fake camera, so you don't need a real one. All tests must pass on Windows and Linux.
- **No linter warnings.** `ruff check .` must be clean; CI checks it.
- **Honesty about hardware.** Say whether you tried it on a real camera, and with which
  firmware. If not, mark it untested in the user guide.
- **Camera safety.** Don't loosen `extralytro/safety.py` or send new commands to the
  camera without explaining why they're safe.
- **Nothing goes online unasked.** Code that sends photos or other personal data over the internet needs the user's
  consent first, and a warning where it is used.
- **Compatible licences.** ExtraStudio is GPL-3.0-or-later, and so is what you contribute.
  Anything it depends on must be compatible.
