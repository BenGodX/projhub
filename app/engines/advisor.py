from datetime import UTC, datetime

MB = 1024**2


def project_rules(p, thresholds, archive_label="外置归档盘"):
    rows = []

    def suggest(code, level, category, title, why, action="review", size=0):
        rows.append(
            dict(
                rule_code=code,
                severity=level,
                category=category,
                title=title,
                reason=why,
                action_type=action,
                est_reclaim_bytes=size,
            )
        )

    modified = p.get("last_modified_at")
    days = (datetime.now(UTC) - datetime.fromisoformat(modified).astimezone(UTC)).days if modified else 0
    size = p["total_bytes"]
    git = p["git_dir_bytes"]
    clean = p["cleanable_bytes"]
    code = p["project_type"] not in {"unknown", "blender", "media", "data"}
    remote = p.get("git_remote_url")
    changed = p["git_dirty_count"] + p["git_untracked_count"]
    if p.get("errors"):
        suggest(
            "SCAN_INCOMPLETE",
            "high",
            "review",
            "部分内容无法读取",
            "请核对权限和扫描详情，处理前重新扫描。",
        )
    if clean >= thresholds["clean_mb"] * MB:
        suggest(
            "CLEAN_BUILD_ARTIFACTS",
            "medium",
            "clean",
            "核对可清理产物",
            "可再生缓存和构建结果可能占用较多空间。请先确认成品与渲染帧是否需要保留。",
            "clean",
            clean,
        )
    if not p["has_git"] and code:
        suggest(
            "INIT_GIT_REPO",
            "medium",
            "git_init",
            "建立本地版本记录",
            "未检测到 Git 仓库，建议先预览忽略规则和初次提交内容。",
            "git/init",
        )
    if p["has_git"] and changed and days > 3:
        suggest(
            "COMMIT_DIRTY_CHANGES",
            "high",
            "git_commit",
            "检查未提交变更",
            f"共 {changed} 个变更或未跟踪项，已 {days} 天没有修改。",
            "git/commit",
        )
    if p["secret_risk_count"]:
        suggest(
            "SECRET_RISK",
            "critical",
            "review",
            "检查敏感文件",
            f"发现 {p['secret_risk_count']} 个可能包含凭证的文件，请在同步前核查。",
        )
    if (
        p["has_git"]
        and code
        and (not remote or (p.get("git_ahead") or 0) > 0)
        and p["source_est_bytes"] < 100 * MB
        and git < 100 * MB
        and not p["large_file_count"]
        and not p.get("history_large_files")
        and not p["secret_risk_count"]
        and not p.get("errors")
        and not p["is_nested_git"]
        and (not remote or p.get("github_repo_full_name"))
    ):
        suggest(
            "PUSH_TO_GITHUB_PRIVATE",
            "medium",
            "github_sync",
            "同步到 GitHub 私有库",
            "本地有待推送的提交。" if remote else "尚未配置 origin，建议为源码建立私有远端。",
            "github/push" if remote else "github/publish",
        )
    if (p["large_file_count"] or p.get("artifact_bytes", 0) > 50 * MB or not code) and not p.get(
        "last_backup_at"
    ):
        suggest(
            "BACKUP_TO_EXTERNAL_ONLY",
            "high" if p["over_github_limit_count"] else "medium",
            "external_backup",
            f"备份至 {archive_label}",
            "项目含有大文件、成品或非代码资产，建议单独备份。",
            "backup",
        )
    if git > thresholds["git_mb"] * MB or (size and git > size / 2):
        suggest(
            "FIX_GIT_BLOAT",
            "high" if git > 100 * MB else "low",
            "git_bloat",
            "检查 Git 历史占用",
            f".git 占用 {git / MB:.1f} MiB，建议先做完整备份，再检查历史大对象。",
            "backup",
        )
    if (
        days > thresholds["idle_days"]
        and size > thresholds["cold_mb"] * MB
        and p.get("lifecycle_status") != "archived_external"
    ):
        suggest(
            "COLD_ARCHIVE_CANDIDATE",
            "medium",
            "cold_archive",
            "评估冷归档",
            f"已有 {days} 天未修改，建议完整归档并校验。",
            "backup",
        )
    if p["is_nested_git"]:
        suggest(
            "NESTED_GIT_WARNING",
            "high",
            "review",
            "检查嵌套仓库",
            "请确认父仓库忽略规则或子模块设置，避免误提交。",
        )
    return rows


def tool_rules(rows, thresholds):
    large = [t["name"] for t in rows if t["bytes"] > thresholds["toolchain_mb"] * MB]
    if large:
        return [
            dict(
                rule_code="DUPLICATE_TOOLCHAIN",
                severity="medium",
                category="toolchain",
                title="核查大体积工具链与重复 SDK",
                reason="、".join(large) + " 占用较多。核实依赖后再合并或迁移。",
                action_type="toolchain",
                est_reclaim_bytes=0,
            )
        ]
    return []
