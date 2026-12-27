# ProjHub

[简体中文](README.zh-CN.md) · [Changelog](CHANGELOG.md) · [MIT license](LICENSE)

ProjHub is a local dashboard for developers with projects scattered across several folders. Find large build outputs, check which repositories have uncommitted work, and review what would change before cleaning up or making a backup. The dashboard and setup wizard use **Simplified Chinese**.

- **Overview** separates urgent findings from suggestions. Inspect project sizes, Git status, toolchain history and optional Docker usage.
- **Cleanup** moves selected items into a per-volume trash area. Review, restore or permanently delete a batch later.
- **Backups** keep verified versions on a drive you choose. Unchanged files can share space across versions.
- **Git** supports local repository setup, ignore rules and commits. GitHub checks and private repository operations are optional.

## Screenshots

Overview with fictional project data

![Overview with disk usage and prioritized findings](docs/screenshots/overview.png)

Projects and Git

![Project inventory with sizes and Git status](docs/screenshots/projects.png)

## Get started

Use Python 3.12 and [uv](https://docs.astral.sh/uv/getting-started/installation/). Install Git on your `PATH` for Git operations. Docker is optional. No Node.js, GitHub CLI, account or external drive is needed to start.

**macOS** — Open Terminal in the unpacked source directory. Run as your regular user.

```sh
uv sync --frozen
uv run projhub init
uv run projhub serve --open
```

**Windows 10/11** — Open PowerShell in the unpacked source directory. For Git operations, install Git for Windows and verify that `git --version` works in a new shell.

```powershell
uv sync --frozen
uv run projhub init
uv run projhub serve --open
```

Choose an existing folder containing projects, such as `~/Projects` or `D:/Development`. The wizard detects common toolchain directories and eligible volumes. Skip drive setup to try the inventory first. Visit [127.0.0.1:8788](http://127.0.0.1:8788/) and open **项目与 Git**. Starting without a configuration shows setup guidance.

For a standalone command, run `uv tool install .` or `pipx install .` from the source directory. Then use `projhub init` and `projhub serve --open`. With a source installation, prefix the commands below with `uv run`.

### Configuration and data

A source checkout uses its project directory. Tool installations use `~/.projhub`. Set `PROJHUB_HOME` or pass `--home` before the subcommand to select a different directory. Use the same home for setup, serving and service installation. Keep `config.yaml`, `.env` and `data/` private. When upgrading, retain the entire directory, including the SQLite database at `data/projhub.db`.

Edit [config.example.yaml](config.example.yaml) as a guide to your local `config.yaml`. A minimal configuration is enough.

```yaml
roots:
  Projects: ~/Projects
archive: null
```

| Setting | Purpose |
| --- | --- |
| `roots` | Group names mapped to project folders. Use dedicated directories outside protected system locations. Quote Windows paths such as `'D:/Development'`. |
| `max_depth`, `ignore_dirs` | Limit discovery depth and skip named directories. |
| `toolchains` | Optional display names mapped to SDK or cache paths for size tracking. |
| `thresholds` | Adjust size and inactivity cutoffs for suggestions. |
| `archive` | Omit or leave null to disable backups. The wizard fills in the mount, identity, display label and relative destination. |
| `secret_ignore_paths` | Exact project-relative paths with forward slashes, or absolute paths, for reviewed filename false positives. |

The [environment template](.env.example) lists optional settings. The default port is 8788. With roots configured, ProjHub scans a new library at startup. Existing libraries wait for the next interval after a restart. The default interval is six hours (`PROJHUB_INTERVAL_HOURS`). Scheduled scans update local records. Cleanup, backups, commits and pushes always require a user action.

### Run at login

Stop any foreground instance with Ctrl+C first. Then enable the service and check its status.

```sh
projhub service install
projhub service status
```

- macOS uses `~/Library/LaunchAgents/com.projhub.service.plist` and writes logs to `~/Library/Logs/projhub/`. Installation can migrate a recognized legacy service from the same directory.
- Windows registers a per-user task named `com.projhub.service` using `schtasks`. It requires `pythonw.exe` for background operation.
- Keep the installed interpreter and project directory in place. After changing the configuration, restart the foreground process or reinstall the service. Run `projhub service uninstall` to stop and remove the service while retaining configuration, data and logs.

For a manual session on another port, use `projhub serve --host 127.0.0.1 --port 8790 --no-schedule --open`. Check `/api/health` on that port for `"status": "ok"`.

## Review and recover changes

**Before confirming** — Review paths, sizes and destination. A project preview expires after ten minutes and can be used once. A changed inventory requires another preview. Open **任务日志** for results and audit entries.

**Cleanup** — In **项目与 Git**, open a project and select individual items. Check that build outputs, virtual environments, installers and rendered frames can be recreated. Tracked files, nested repositories and mount boundaries can block cleanup.

**Trash** — Moving files into `.projhub-trash/<batch>/` under an eligible scan root on the same volume leaves them on disk. Open **回收站** to inspect the batch and preview restoration. Existing paths block restoration to prevent overwrites. To reclaim space, preview permanent deletion and confirm the selected batch again. **Permanent deletion cannot be undone.** There is no scheduled purge.

### Optional drive backups

In **备份与同步**, check the displayed drive and destination before confirming. Keep the archive outside the scan roots.

- macOS checks the mount, UUID and disk identity with `diskutil` and rejects internal and startup disks. Windows checks a non-system drive letter and serial number, or a configured volume label. A fixed drive can appear in the Windows list. Verify which physical drive you selected.
- A compact snapshot skips common rebuildable files. Full and cold backups can include nested projects, ignored files and credentials. Protect the drive accordingly. A separate mode copies recognized release artifacts.
- Python copies files in chunks and tries to hard-link unchanged files from a verified version. If linking fails, for example on exFAT, it logs the fallback and copies the files. Verification compares entry counts, logical bytes and a SHA-256 tree digest. Preserve `backup_manifest.json` and the local database containing `backup_seals`.
- Recover by copying the version's `files/` to a new folder. Editing linked files in place can affect multiple versions. macOS preserves symbolic link text without following the target. Windows rejects symbolic links and junctions. ACLs, extended attributes and resource forks are outside the verification guarantee.
- Moving a local copy out after a cold archive requires separate approval and revalidation. The local copy goes to trash and a pointer stays at the original location. Keep the archive available and read any restore conflict before proceeding.

## Git and GitHub

Local Git previews show paths and a limited, redacted diff. Review the complete changes separately. Supply a commit name and email or check the repository-local identity shown in the preview.

For optional GitHub access, create a fine-grained personal access token scoped to the repositories you need. Allow read access to metadata and [commit contents](https://docs.github.com/en/rest/commits/commits#compare-two-commits) for checks, Contents write for pushes and [Administration write](https://docs.github.com/en/rest/repos/repos#create-a-repository-for-the-authenticated-user) for repository creation. A token restricted to existing repositories may lack access to a new one.

From the synced source directory, enter the token at the password prompt.

```sh
uv run python -m keyring set projhub-github-pat github
```

The native keyring uses macOS Keychain or Windows Credential Manager. The service name is `projhub-github-pat` and the account is `github`. As a fallback, set `GITHUB_TOKEN` in a private, unlinked regular `.env` file in the ProjHub home. On macOS, the file must belong to you and have mode `0600` (`chmod 600 .env`). On Windows, restrict file access to your account. Test the account in **备份与同步**.

- Network checks are manual by default. Set `PROJHUB_GITHUB_CHECK=1` to include read-only remote checks in scheduled scans. Local upstream information can be stale.
- Linking a private repository adds `origin`. Publishing creates a private repository, links it and pushes the reviewed branch. A push sends committed history using a temporary password prompt. ProjHub never force-pushes or saves the token in `.git/config`. If publication fails partway, check for an existing repository and remote before retrying.
- Review all reachable history yourself. Pattern matching can miss secrets. Source names like `AuthToken.ts` are allowed, but content checks still apply. Path exceptions can waive a configuration-name warning, never a private key, a real `.env` name or a matching credential value.

## FAQ

**Why did the disk space barely change?** Trash still occupies space. Sizes are logical estimates. Hard links, compression, filesystem snapshots and open files can affect free space after a purge.

**Why was Git blocked?** Check for staged changes, linked worktrees, unsupported configuration, nested repositories, credentials or large files. Local commits reject files at 95 MiB or larger. Push checks require a committed `.gitignore` and complete history, including checks for objects over 95 MiB. Removing a secret from the current file leaves previous commits intact.

**Can I share the dashboard?** Keep it on IPv4 loopback. Browser writes require matching Host, Origin and a per-start token. These checks do not isolate other processes running as your user. Avoid reverse proxies and shared access.

## Development

Run `uv sync --frozen`, `uv run ruff check` and `uv run pytest -q`. The [CI workflow](.github/workflows/ci.yml) targets macOS and Windows on Python 3.12. GitHub calls use test doubles. Tests use temporary projects and simulated volume identities.
