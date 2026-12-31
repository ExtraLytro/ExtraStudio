# Going public: checklist

Nothing here has been published. Work down the list when you're ready.

1. **Merge** the release branch into `main` with the tests green.
2. **Check for private details** (serial numbers, personal email addresses) in the
   files, commits and pull requests. GitHub keeps pull request commits even after
   a history rewrite.
3. **Test the download** on a second Windows PC with a camera on USB.
4. **Sibling repos:** the README links to ExtraLytro. Make it public too, or remove the
   link. ExtraCompanion isn't public yet, so don't link to it.
5. **Tag** `v0.3.0-alpha.1`. The Build workflow builds all three systems and
   creates a **draft** pre-release, which only maintainers can see.
6. **Make the repository public**, then open the draft release and publish it.

Releases are immutable: once one is published, its files and tag can't be changed. Check the
draft and its downloads before publishing; to fix a published release, make a new version.
