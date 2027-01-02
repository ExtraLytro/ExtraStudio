# Releasing: checklist

1. **Set the version** in `pyproject.toml` and `studio/app.py`, and merge it into `main` with the tests green.
2. **Check for private details** (serial numbers, personal email addresses) in the
   files, commits and pull requests. GitHub keeps pull request commits even after
   a history rewrite.
3. **Check the links.** ExtraCompanion isn't public yet, so don't link to it.
4. **Tag** the merge commit, for example `v0.5.0-alpha.1`. The Build workflow builds all three systems and
   creates a **draft** pre-release, which only maintainers can see.
5. **Test the draft's Windows download** with a camera, on a second PC if you can. Write down what you
   tried in [ROADMAP.md](../ROADMAP.md), and update the table of what's verified in the
   [user guide](USER_GUIDE.md#whats-verified-on-real-hardware).
6. **Write the release notes** and publish the draft.

Releases are immutable: once one is published, its files and tag can't be changed. Check the
draft and its downloads before publishing; to fix a published release, make a new version.
