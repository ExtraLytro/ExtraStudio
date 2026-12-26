# Going public: checklist

Nothing here has been published. Work down the list when you're ready.

1. **Merge** the release branch into `main` with the tests green.
2. **Publish from a fresh GitHub repository.** Private details were removed from
   the history of `main` on 2026-12-26, but GitHub keeps the original commits
   behind the old pull requests (`refs/pull/*`), and those would become public
   too. So: rename this repository (say, `ExtraStudio-archive`, kept private),
   create a new `ExtraStudio`, and push `main` to it. Alternatively, ask GitHub
   Support to purge the old pull request commits.
3. **Test the download** on a second Windows PC with a camera on USB.
4. **Sibling repos:** the README links to ExtraCompanion and ExtraLytro. Make them
   public too, or remove the links.
5. **Tag** `v0.1.0-alpha.1`. The Build workflow builds all three systems and
   creates a **draft** pre-release, which only maintainers can see.
6. **Make the repository public**, then open the draft release and publish it.
