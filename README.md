# Standard Notes server

This independently maintained fork of the Standard Notes server monorepo adds a headless Home Server deployment for Apple Silicon Macs. [Upstream repository](https://github.com/standardnotes/server)

[Run Home Server headless on macOS with Tailscale](packages/home-server/deploy/README.md)

## Mac build and dependency updates

Upstream declares Node `>=18.0.0 <21.0.0`. The macOS guide uses Homebrew `node@24`, tested at `24.20.0` on Apple Silicon. The root manifest lists `yarn@4.1.0`. The Mac build invokes the checked-in Yarn `4.0.2` directly. [Package manifest](package.json) · [Yarn configuration](.yarnrc.yml)

The build script verifies the native SQLite binding against a pinned SHA-256. It runs Yarn offline under Seatbelt as the separate `sn-build` user, with an immutable lockfile and dependency install hooks disabled. [Build script](packages/home-server/deploy/test-build-account.sh)

GitHub screens the lockfile and package archives without running pull request code. Routine Dependabot npm patch and minor updates can merge automatically once newly resolved versions are at least seven days old and checks pass. Major upgrades, changes to install hooks or their dependencies, and native binary changes require review. [Dependency review and exceptions](packages/home-server/deploy/README.md#review-dependency-updates-on-github)

## Licensing

The root license contains the GPLv3 text. The Home Server package declares `AGPL-3.0-or-later`. Both permit self-hosting and modification. If you run a modified Home Server for others, prominently offer its network users the corresponding source for that version. [Repository license](LICENSE) · [Home Server manifest](packages/home-server/package.json)
