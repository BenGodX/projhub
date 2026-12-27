# Changelog

## v1.0.0

First open-source release for macOS and Windows 10/11. The dashboard and interactive setup use Simplified Chinese.

### Added

- A cross-platform CLI for setup, local serving and per-user login services. A new installation opens with setup guidance and can run without an archive drive.
- A trash view with batch sizes, original locations, conflict checks, recovery and separately confirmed permanent deletion. Both actions appear in the job log.
- Native credential storage through macOS Keychain and Windows Credential Manager, with a restricted local file fallback.
- Detection of Rust build output, tox and Ruff caches, and macOS and Windows installers. Installers require individual review.
- English and Chinese setup guides, a portable configuration template and a Python 3.12 CI matrix for macOS and Windows.

### Changed

- Backup versions use chunked Python copies and can share unchanged files through hard links. Filesystems without hard links fall back to copying. Verification checks entry counts, logical bytes and SHA-256 tree digests against a manifest and a local record.
- Archive checks use the selected volume identity. Filesystem checks account for protected system paths, symbolic links, Windows junctions and drive letters.
- Toolchain totals use Python directory scans. Docker statistics use the local Docker CLI when available.
- The overview separates urgent findings from routine suggestions. Jobs show project names, local times and readable sizes. Project actions remain visible on narrow screens.

### Fixed

- Source filenames such as `PauseToken.cs` no longer trigger credential warnings on their own. Content checks still apply. Exact path exceptions can suppress selected configuration-name warnings.
- Git discovery and temporary password prompts now work across both target platforms. A missing executable produces an actionable message.

### Upgrade notes

Keep the existing `config.yaml`, `.env` and `data/` together. Select that directory with `--home` when changing installation methods. Stop the previous foreground process or login service before starting a second instance. Review the [setup guide](README.md) before enabling backups or GitHub access.
