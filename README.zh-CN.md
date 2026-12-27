# ProjHub

[English](README.md) · [更新日志](CHANGELOG.md) · [MIT 许可证](LICENSE)

ProjHub 是一个在本机运行的项目巡检与空间管理面板。把分散在多个目录的项目放在一起查看，找出占空间的构建产物，检查尚未提交的改动，再决定哪些文件可以清理、哪些项目需要备份。**网页和首次设置向导均使用简体中文。**

- **总览** 区分需要优先处理的告警和日常建议。可以查看项目体积、Git 状态、工具链占用趋势和可选的 Docker 统计。
- **回收站** 按批次保留已清理的内容，可预览还原或再次确认后永久删除。
- **备份与同步** 支持外置卷身份核验、增量备份与完整性检查。相同的文件可以跨版本复用。
- **项目与 Git** 支持初始化仓库、添加忽略规则和本地提交。按需启用 GitHub 体检和私有仓库操作。

## 界面预览

总览页面使用虚构项目数据。

![总览中的磁盘使用情况和分级建议](docs/screenshots/overview.png)

项目与 Git 页面

![项目列表中的占用、Git 状态和详情入口](docs/screenshots/projects.png)

## 首次运行

准备 Python 3.12 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。需要使用 Git 功能时，请确保终端能运行 `git --version`。Docker 为可选工具。无需安装 Node.js、GitHub CLI，也可以在没有 GitHub 账号和外置硬盘时启动。

### macOS

解压源码，在「终端」进入包含 `pyproject.toml` 的目录，以当前用户运行。

```sh
uv sync --frozen
uv run projhub init
uv run projhub serve --open
```

### Windows 10/11

解压源码，在包含 `pyproject.toml` 的目录打开 PowerShell。需要 Git 功能时先安装 Git for Windows，重新打开终端并确认能找到 Git。

```powershell
uv sync --frozen
uv run projhub init
uv run projhub serve --open
```

在向导中选择实际存在的项目父目录，例如 `~/Projects` 或 `D:/Development`。向导会检测常见工具链目录和可选的归档卷。可以先跳过归档盘设置，访问 [127.0.0.1:8788](http://127.0.0.1:8788/)，打开「项目与 Git」查看巡检结果。首次启动缺少配置时，页面会显示设置指引。

如需独立命令，在源码目录中执行 `uv tool install .` 或 `pipx install .`，再运行 `projhub init` 和 `projhub serve --open`。下文示例使用独立命令，源码运行时请在 `projhub` 前加 `uv run`。

## 配置与数据

源码运行默认使用项目目录，工具安装默认使用 `~/.projhub`。可设置环境变量 `PROJHUB_HOME`，也可以在子命令前加 `--home`。初始化、启动和安装自启服务时需指定同一个目录。例如在 PowerShell 中使用单独的配置目录。

```powershell
projhub --home "$HOME/ProjHubData" init
projhub --home "$HOME/ProjHubData" serve --open
```

升级或切换安装方式前，请保留 `config.yaml`、`.env` 和整个 `data/`，其中 `data/projhub.db` 包含本地记录和备份校验信息。不要将这些文件提交到仓库。

可参考 [配置模板](config.example.yaml) 修改本地 `config.yaml`。以下为仅配置一个项目父目录的示例。

```yaml
roots:
  Projects: ~/Projects
archive: null
```

| 配置项 | 用途 |
| --- | --- |
| `roots` | 分组名与项目父目录的映射。使用专门的开发目录，避开系统保护目录、盘符根和用户主目录本身。Windows 可写成 `'D:/Development'`。 |
| `max_depth`、`ignore_dirs` | 限制发现项目的目录深度，跳过指定名称的目录。 |
| `toolchains` | 可选的 SDK 或缓存目录，用于记录体积趋势。 |
| `thresholds` | 调整空间占用和闲置时间建议的触发阈值。 |
| `archive` | 可以省略或设为 `null`。启用后，`mount` 指定挂载点，`uuid` 记录卷标识，`label` 是界面名称，`base` 是卷内相对目录。建议用向导检测。 |
| `secret_ignore_paths` | 人工核实后的文件名误报例外。仅精确匹配项目相对路径或绝对路径，路径分隔符用 `/`。 |

可选设置见 [环境变量模板](.env.example)。默认端口为 8788，可用 `PROJHUB_PORT` 调整。配置扫描根后，新库首次启动立即巡检，已有快照的库重启后等待下一周期，默认每 6 小时一次，可用 `PROJHUB_INTERVAL_HOURS` 调整。定时巡检更新本地数据和日志，清理、备份、提交、推送均由用户主动发起。

## 登录自启

先按 Ctrl+C 停止前台进程，避免端口冲突。再安装并查看自启服务。

```sh
projhub service install
projhub service status
```

- macOS 通过 `~/Library/LaunchAgents/com.projhub.service.plist` 在当前用户登录后启动，日志位于 `~/Library/Logs/projhub/`。安装时可迁移同一目录下识别出的旧版服务。
- Windows 通过 `schtasks` 注册当前用户的登录任务 `com.projhub.service`，可在「任务计划程序」查看。后台运行需要 `pythonw.exe`。请保留安装时使用的解释器和项目目录。
- 如需停用并卸载，执行 `projhub service uninstall`。配置、数据库和日志会保留。
- 修改配置后重新启动前台服务或重新安装自启服务。需要手动巡检时，可运行 `projhub serve --host 127.0.0.1 --port 8790 --no-schedule --open`。使用该端口访问 `/api/health`，正常状态包含 `"status": "ok"`。

## 清理、还原与永久删除

1. 在「项目与 Git」打开详情，勾选文件或目录。请核实构建产物、虚拟环境、安装包和渲染帧能否重建。Git 已跟踪的文件、嵌套仓库或其他挂载卷可能导致清理被拒绝。
2. 预览路径、大小与去向，核对后再确认。项目预览凭据有效期为 10 分钟且只能使用一次。文件清单变化时需要重新预览。在「任务日志」查看操作结果和审计记录。
3. 清理仅将文件移至同卷合法扫描根下的 `.projhub-trash/<批次>/`。**此时文件仍占用磁盘空间。** 在「回收站」查看来源、原路径、时间和占用，按批次预览还原。原位置有同名内容时，系统拒绝覆盖，请先自行核对冲突。
4. 确认不再需要文件后，在「回收站」选择对应批次，预览永久清空范围并再次确认。**永久删除无法撤销。** 服务不会定时清空回收站。

## 可选的外置盘备份

在「备份与同步」核对目标盘和目录。归档位置应位于扫描根之外。

- **核对磁盘**　macOS 使用 `diskutil` 检查挂载点、卷 UUID 和所在磁盘，拒绝内置盘与启动盘。Windows 检查非系统盘盘符及卷序列号，也支持用 `volume_label` 匹配卷标。Windows 可能列出固定磁盘，请确认实际选择的是预期设备。
- **选择范围**　精简备份跳过常见可重建内容。全量备份和冷归档可能包含嵌套项目、未跟踪文件、忽略文件与密钥，请妥善保护归档盘。也可只备份识别出的成品。
- **复制与校验**　纯 Python 引擎分块复制文件，尝试通过硬链接复用上一个已校验版本中的未变文件。若目标文件系统不支持硬链接，例如 exFAT，会记录日志并回退到普通复制。系统核对条目数、逻辑字节和 SHA-256 树摘要。请保留 `backup_manifest.json` 和本机数据库中的 `backup_seals` 记录。
- **恢复副本**　把目标版本的 `files/` 复制到新目录后再编辑。原地修改硬链接文件可能同时影响多个版本。macOS 保存符号链接文本，不复制外部目标。Windows 拒绝符号链接与目录联接。校验范围不含 ACL、扩展属性或资源叉。
- **冷归档后移出本地项目**　此步骤需要单独确认，并再次校验归档和本地内容。移出后原位置保留指针，本地副本进入回收站。请保留归档并根据还原预览处理路径冲突。

## Git 与 GitHub 个人访问令牌

本地操作预览会显示文件路径和有限的脱敏差异摘要。请另行核对完整改动。提交时可填写作者姓名和邮箱，或检查预览中的仓库本地身份。

使用 GitHub 功能时，建议创建限定仓库范围的细粒度个人访问令牌（PAT），仅授予需要的权限。

| 操作 | 权限与影响 |
| --- | --- |
| 账号测试、远端体检 | 目标仓库 Metadata 和 [Contents 读取权限](https://docs.github.com/en/rest/commits/commits#compare-two-commits)。默认手动联网。 |
| 关联私有库 | 读取并验证私有仓库，在本地添加 `origin`，不上传文件。 |
| 推送已提交历史 | Contents 读写权限。仅推送已确认分支的提交历史，不强推。 |
| 创建并发布私有库 | 另需[建库所需的 Administration 写权限](https://docs.github.com/en/rest/repos/repos#create-a-repository-for-the-authenticated-user)。此操作会建库、关联并推送。若令牌仅允许访问指定旧仓库，可能没有新仓库权限。 |

在执行过 `uv sync --frozen` 的源码目录运行以下命令，根据密码提示输入令牌。

```sh
uv run python -m keyring set projhub-github-pat github
```

macOS 使用钥匙串，Windows 使用凭据管理器。服务名为 `projhub-github-pat`，账户名为 `github`。在「备份与同步」测试账号。

备选方式是在 ProjHub 数据目录的 `.env` 中设置 `GITHUB_TOKEN`。请使用独立的常规文件，避免软链接、硬链接和重解析点。macOS 要求文件归当前用户所有且权限为 `0600`，可以运行 `chmod 600 .env`。Windows 请限制文件访问权限并优先使用凭据管理器。

- 设置 `PROJHUB_GITHUB_CHECK=1` 可随巡检进行只读远端检查。本地上游记录可能滞后于远端实际状态。
- 写操作只支持私有库。推送使用临时密码提示程序，令牌不会写入 `.git/config`。发布中途失败时，已创建的私有仓库和本地关联可能保留，请先查看日志再重试。
- 文件名含 `Token` 的普通源码，例如 `AuthToken.ts`，仍接受内容检查。`secret_ignore_paths` 只豁免配置文件名等软规则。例如 `['tests/fixtures/token-example.json']` 适用于所有项目的相同相对路径。可用绝对路径将例外限定在一个项目。真实 `.env`、密钥文件及疑似明文凭据内容不能通过例外放行。自动检测有遗漏风险，推送前请自行核查全部可达历史。

## 常见问题

**清理后剩余空间为什么没有明显增加？** 移入回收站仍占空间。面板按文件逻辑字节估算占用，永久清空后，硬链接、压缩、文件系统快照和仍被占用的文件都可能影响可用空间。

**为什么 Git 操作被拒绝？** 先检查暂存区、链接工作树、嵌套仓库、非标准 Git 配置、敏感文件与大文件。本地提交拒绝达到 95 MiB 的文件。推送要求已提交 `.gitignore` 且历史完整，历史对象超过 95 MiB 也会被拦截。从当前文件删除凭据后，旧提交中仍可能保留原内容。

**能否把面板共享给其他设备？** 请仅在本机 IPv4 回环地址使用。浏览器写请求需匹配 Host、Origin 和当次启动的页面令牌。这些检查无法隔离同一用户下的其他进程，请勿通过反向代理暴露服务。

## 开发与测试

依次运行 `uv sync --frozen`、`uv run ruff check` 和 `uv run pytest -q`。[CI 工作流](.github/workflows/ci.yml) 配置了 macOS 和 Windows 双平台 Python 3.12 检查。测试使用临时项目、模拟卷身份和模拟 GitHub 请求。
