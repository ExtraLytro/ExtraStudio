# Going public: checklist

Nothing here has been published. Work down the list when you're ready.

1. **Merge** the release branch into `main` with the tests green.
2. **Decide on the git history.** The current files no longer name the test
   camera's serial number, but older commits do (the camera's Wi-Fi unlock is
   derived from it), and some carry a personal email address. Either:
   - publish from a fresh repository with one starting commit, keeping this one
     private as the archive (simplest, nothing old leaks), or
   - rewrite the history with `git filter-repo` (`--replace-text`, `--mailmap`)
     and force-push. GitHub may keep old commits reachable through pull requests.
3. **Test the download** on a second Windows PC with a camera on USB.
4. **Sibling repos:** the README links to ExtraCompanion and ExtraLytro. Make them
   public too, or remove the links.
5. **Tag** `v0.1.0-alpha.1`. The Build workflow builds all three systems and
   creates a **draft** pre-release, which only maintainers can see.
6. **Make the repository public**, then open the draft release and publish it.
