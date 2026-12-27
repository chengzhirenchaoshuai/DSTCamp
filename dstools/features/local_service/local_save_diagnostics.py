"""本地存档（游戏客户端「创建游戏」开的世界）最近一次运行的离线日志诊断。

客户端开本地存档时拉起的也是专服进程，日志写在存档各世界目录的 server_log.txt（每次启动原地截断重写，
所以这份文件就是最近一次运行），第一屏有完整命令行（``-cluster``、``-shard``、``-ugc_directory``、
``-monitor_parent_process <客户端 PID>``），2026-12-03 真机日志核对过。

规则复用 ``server_diagnostics``，但这里拿不到退出码，也不是 DSTCamp 发的令牌，所以：
- 令牌冲突/令牌无效不报（客户端开服用的是它向 Klei 临时申请的令牌，用户没法处理）；
- "原因不明"的兜底结论不报：没有退出码时分不出崩溃和正常关闭（回主菜单也会关掉专服进程）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

from dstools.features.local_service.dedicated_server import (
    _MOD_CONTEXT_RE,
    _MOD_DISABLED_RE,
    _MOD_ENABLING_RE,
    _MOD_LOADING_RE,
    _MOD_REGISTER_RE,
    advance_world_ready_marker,
)
from dstools.features.local_service.mod_outdated_watch import parse_mod_loading_name
from dstools.features.local_service.server_diagnostics import (
    DiagnosticReport,
    ModErrorCollector,
    analyze_mod_loading,
    diagnose_server_failure,
    mod_name_from_infoname,
)

LOG_NAME = "server_log.txt"

# 本地存档不适用的结论（见模块说明）
_SKIPPED_CATEGORIES = frozenset({"token_conflict", "token_invalid", "unknown"})
_COMMAND_LINE_MARKER = "Command Line Arguments:"
_CURRENT_TIME_RE = re.compile(r"Current time:\s*(.+?)\s*$")
# 参数以 " -名字" 分段；值里的路径可能带空格，所以不能简单按空白切
_ARG_SPLIT_RE = re.compile(r"\s+(?=-[A-Za-z_]+(?:\s|$))")
# 正常关服的最后一行（本体 C++ 输出）；回主菜单、c_shutdown 都会打印
_SHUTDOWN_MARKER = "shutting down"


def parse_launch_args(lines) -> dict[str, str]:
    """日志里记录的启动参数 {名字: 值}（无值的开关值为空串）；日志里路径的反斜杠是成对写的，还原成单个。"""
    for line in lines:
        index = line.find(_COMMAND_LINE_MARKER)
        if index < 0:
            continue
        text = line[index + len(_COMMAND_LINE_MARKER):].strip()
        args: dict[str, str] = {}
        for part in _ARG_SPLIT_RE.split(text):
            part = part.strip()
            if not part.startswith("-"):
                continue
            name, _, value = part[1:].partition(" ")
            args[name] = value.strip().replace("\\\\", "\\")
        return args
    return {}


@dataclass
class ShardRun:
    """一个世界最近一次运行从日志里读出的状态。"""

    shard_name: str
    log_path: Path
    found: bool = False
    world_ready: bool = False
    ended_normally: bool = False
    started_at: str = ""
    last_write: float | None = None  # 日志最后写入时间（时间戳）
    launch_args: dict[str, str] = field(default_factory=dict)
    mods_enabled: set[str] = field(default_factory=set)
    mods_loaded: set[str] = field(default_factory=set)
    mods_failed: set[str] = field(default_factory=set)
    mod_errors: dict[str, str] = field(default_factory=dict)
    mod_names: dict[str, str] = field(default_factory=dict)  # 工坊数字 ID -> 日志里的显示名
    report: DiagnosticReport | None = None
    failed_mods: tuple[str, ...] = ()  # 世界就绪后仍没加载上的已启用 Mod
    mod_display: dict[str, str] = field(default_factory=dict)  # Mod ID -> 「ID（名称）」


def scan_shard_log(shard_name: str, log_path: Path, lines: list[str], is_master: bool) -> ShardRun:
    """按开服控制台同一套规则（``ServerProcess._read_loop``）扫描整份日志，并给出诊断。"""
    run = ShardRun(shard_name, Path(log_path), found=True)
    run.launch_args = parse_launch_args(lines[:80])
    collector = ModErrorCollector(run.mods_enabled)
    real_start_seen = False
    mod_context = None
    for line in lines:
        if not run.started_at:
            m = _CURRENT_TIME_RE.search(line)
            if m:
                run.started_at = m.group(1)
        if run.world_ready:
            continue
        collector.feed(line)
        m = _MOD_ENABLING_RE.search(line)
        if m:
            run.mods_enabled.add(m.group(1))
        elif (m := _MOD_LOADING_RE.search(line)):
            run.mods_loaded.add(mod_name_from_infoname(m.group(1), run.mods_enabled))
            named = parse_mod_loading_name(line)
            if named:
                run.mod_names[named[1]] = named[0]
        elif (m := _MOD_REGISTER_RE.search(line)):
            run.mods_loaded.add(m.group(1))
        context = _MOD_CONTEXT_RE.search(line)
        if context:
            mod_context = mod_name_from_infoname(context.group(1), run.mods_enabled)
        if "error loading mod!" in line.lower() and mod_context:
            run.mods_failed.add(mod_context)
        disabled = _MOD_DISABLED_RE.search(line)
        if disabled:
            run.mods_failed.add(mod_name_from_infoname(disabled.group(1), run.mods_enabled))
        real_start_seen, ready_now = advance_world_ready_marker(line, is_master, real_start_seen)
        if ready_now:
            run.world_ready = True
    collector.finish()
    run.mod_errors = dict(collector.errors)
    last = next((line for line in reversed(lines) if line.strip()), "")
    run.ended_normally = _SHUTDOWN_MARKER in last.lower()
    if run.world_ready:
        run.failed_mods = analyze_mod_loading(
            enabled_mods=run.mods_enabled, loaded_mods=run.mods_loaded, failed_mods=run.mods_failed,
        ).failed_mods
    report = diagnose_server_failure(
        shard_name=shard_name, exit_code=None, world_ready=run.world_ready, log_lines=lines,
        enabled_mods=run.mods_enabled, loaded_mods=run.mods_loaded, ignore_token_conflict=True,
    )
    run.report = None if report is None or report.category in _SKIPPED_CATEGORIES else report
    return run


def _resolve_display_names(run: ShardRun) -> None:
    """诊断涉及的 Mod 解析成「ID（名称）」：先用日志里的加载行，再按 -ugc_directory 等目录读 modinfo。"""
    from dstools.features.local_service.shard_helpers import mod_display_names
    from dstools.i18n import t

    ids = set(run.failed_mods) | set(run.report.related_mods if run.report else ())
    if not ids:
        return
    unresolved = []
    for mod_id in ids:
        name = run.mod_names.get(mod_id[9:]) if mod_id.lower().startswith("workshop-") else None
        if name:
            run.mod_display[mod_id] = t("local.mod_id_with_name", id=mod_id, name=name)
        else:
            unresolved.append(mod_id)
    if unresolved:
        proc = SimpleNamespace(ugc_directory=run.launch_args.get("ugc_directory") or None, install_dir=None)
        for mod_id, text in zip(unresolved, mod_display_names(proc, tuple(unresolved))):
            run.mod_display[mod_id] = text


def analyze_local_save(cluster) -> list[ShardRun]:
    """读存档各世界的 server_log.txt 做诊断（主世界在前）；会读盘，须在后台线程调用。"""
    from dstools.features.local_service.shard_helpers import ordered_shards
    from dstools.shared.shard_roles import master_shard

    master = master_shard(cluster)
    runs = []
    for shard in ordered_shards(cluster):
        log_path = Path(shard.path) / LOG_NAME
        try:
            last_write = log_path.stat().st_mtime
            text = log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            runs.append(ShardRun(shard.name, log_path))
            continue
        run = scan_shard_log(shard.name, log_path, text.splitlines(), is_master=shard is master)
        run.last_write = last_write
        _resolve_display_names(run)
        runs.append(run)
    return runs
