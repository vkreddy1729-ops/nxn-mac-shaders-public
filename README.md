# Mac shader runner

A GitHub Actions workflow that compiles a game's tvOS Metal shader sources into metallibs and an offline pipeline archive on a
GitHub-hosted Apple Silicon runner. Inputs and outputs travel as draft releases (visible only to the repository's owner).

`runtime/` holds the few files the workflow runs, taken from [seedds/nxnative](https://github.com/seedds/nxnative) (MIT, `runtime/LICENSE`).
