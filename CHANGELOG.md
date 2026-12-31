# Changelog
All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]
### Added
- Inspect response headers alongside the body and stream a full download to a chosen file.

### Changed
- Send requests from a single method and address bar. Each tab keeps its draft, progress and response. Large response previews use bounded storage under OS temp.
- README explains how to run from a git clone with only the standard library

## [0.2.0] - 2026-07-03
### Added
- Wired `do_i_need_to_upgrade` into `urllib_gui` startup and shutdown so update notices appear in the terminal
- Added integrated `urllib_gui upgrade` and `urllib_gui check-updates` subcommands
- Moved `do_i_need_to_upgrade` support behind the optional `urllib_gui[all]` extra so the base install stays dependency-light
- Made update integration quietly no-op when the extra is not installed

## [0.1.0] - 2026-05-03
### Added
- Initial release with urllib GUI functionality
- Request panel
- Bookmarks support
- Plugins support
- Background worker thread

[0.1.0]: https://github.com/matthewdeanmartin/urllib_gui/releases/tag/v0.1.0
