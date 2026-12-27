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
from collections import deque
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
    _LUAJIT_RESTART_RE,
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
# 实时诊断用的日志窗口，与开服控制台一致
RECENT_LINES = 700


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
            if name == "token":
                continue  # 客户端向 Klei 申请的临时令牌，用不上也不留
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


class ShardLogScanner:
    """逐行消费一个世界一次运行的日志，规则同开服控制台（``ServerProcess._read_loop``）；离线扫描和实时监视共用。"""

    def __init__(self, shard_name: str, log_path: Path, is_master: bool):
        self.run = ShardRun(shard_name, Path(log_path), found=True)
        self.is_master = is_master
        self.recent: deque[str] = deque(maxlen=RECENT_LINES)  # 实时诊断用的最近一段日志
        self.luajit_restarts = 0
        self.last_line = ""
        self._lines_seen = 0
        self._collector = ModErrorCollector(self.run.mods_enabled)
        self._real_start_seen = False
        self._mod_context = None

    def feed(self, line: str) -> bool:
        """消费一行，返回这一行是否让世界刚刚完成启动。"""
        run = self.run
        self.recent.append(line)
        self._lines_seen += 1
        if line.strip():
            self.last_line = line
        if _LUAJIT_RESTART_RE.search(line):
            self.luajit_restarts += 1
        if self._lines_seen <= 80 and not run.launch_args and _COMMAND_LINE_MARKER in line:
            run.launch_args = parse_launch_args((line,))
        if not run.started_at and (m := _CURRENT_TIME_RE.search(line)):
            run.started_at = m.group(1)
        if run.world_ready:
            return False
        self._collector.feed(line)
        if (m := _MOD_ENABLING_RE.search(line)):
            run.mods_enabled.add(m.group(1))
        elif (m := _MOD_LOADING_RE.search(line)):
            run.mods_loaded.add(mod_name_from_infoname(m.group(1), run.mods_enabled))
            named = parse_mod_loading_name(line)
            if named:
                run.mod_names[named[1]] = named[0]
        elif (m := _MOD_REGISTER_RE.search(line)):
            run.mods_loaded.add(m.group(1))
        if (context := _MOD_CONTEXT_RE.search(line)):
            self._mod_context = mod_name_from_infoname(context.group(1), run.mods_enabled)
        if "error loading mod!" in line.lower() and self._mod_context:
            run.mods_failed.add(self._mod_context)
        if (disabled := _MOD_DISABLED_RE.search(line)):
            run.mods_failed.add(mod_name_from_infoname(disabled.group(1), run.mods_enabled))
        self._real_start_seen, ready_now = advance_world_ready_marker(line, self.is_master, self._real_start_seen)
        if ready_now:
            run.world_ready = True
            self._collector.finish()
            run.mod_errors = dict(self._collector.errors)
            run.failed_mods = analyze_mod_loading(
                enabled_mods=run.mods_enabled, loaded_mods=run.mods_loaded, failed_mods=run.mods_failed,
            ).failed_mods
        return ready_now

    @property
    def ended_normally(self) -> bool:
        return _SHUTDOWN_MARKER in self.last_line.lower()

    def diagnose(self, lines=None) -> ShardRun:
        """按目前读到的内容给出诊断，写进并返回 ``run``；``lines`` 不传时用最近一段日志。"""
        run = self.run
        if not run.world_ready:
            self._collector.finish()
            run.mod_errors = dict(self._collector.errors)
        run.ended_normally = self.ended_normally
        report = diagnose_server_failure(
            shard_name=run.shard_name, exit_code=None, world_ready=run.world_ready,
            log_lines=self.recent if lines is None else lines,
            enabled_mods=run.mods_enabled, loaded_mods=run.mods_loaded, ignore_token_conflict=True,
            luajit_restarts=self.luajit_restarts,
        )
        run.report = None if report is None or report.category in _SKIPPED_CATEGORIES else report
        return run


def scan_shard_log(shard_name: str, log_path: Path, lines: list[str], is_master: bool) -> ShardRun:
    """扫描一个世界的整份日志并给出诊断。"""
    scanner = ShardLogScanner(shard_name, log_path, is_master)
    for line in lines:
        scanner.feed(line)
    return scanner.diagnose(lines)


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


# ── 实时监视：游戏客户端正在开的本地存档 ─────────────────────────────
# 客户端开存档时拉起的专服是它的子进程（命令行带 -monitor_parent_process <客户端 PID>，客户端退出它也退出）。
# 进程快照里"有专服子进程的客户端"就是正在开服的客户端，再按日志开头记录的这个 PID 认出是哪个存档、哪个世界。
# 读不到别的进程的命令行也不要紧：日志里已经有了。
_CLIENT_IMAGES = frozenset({"dontstarve_steam.exe", "dontstarve_steam_x64.exe"})
_SERVER_IMAGES = frozenset({"dontstarve_dedicated_server_nullrenderer.exe",
                            "dontstarve_dedicated_server_nullrenderer_x64.exe"})
_HEAD_BYTES = 16384  # 命令行在日志第 27 行左右（约 2 KB）
# 比对是否重写用的开头长度：开头是启动时的内存统计，每次运行都不同
_IDENTITY_BYTES = 512
_MAX_READ = 4 * 1024 * 1024  # 单次最多读这么多；世界生成时一次能刷几 MB，余下的下一轮再读
# 发现日志时它在看到客户端开服之前就停止写入了：可能是这个客户端之前开过的存档，也可能是 DSTCamp 启动前
# 就在跑、暂时没写日志的世界。两种都不报已有内容里的旧问题，只看之后新写的
_STALE_SECONDS = 5


def hosting_clients(processes) -> set[int]:
    """进程快照 [(PID, 父 PID, 小写映像名)] 里有专服子进程的游戏客户端 PID。"""
    clients = {pid for pid, _parent, image in processes if image in _CLIENT_IMAGES}
    return {parent for _pid, parent, image in processes if image in _SERVER_IMAGES and parent in clients}


def _read_head_args(path: Path) -> dict[str, str]:
    try:
        with path.open("rb") as stream:
            head = stream.read(_HEAD_BYTES)
    except OSError:
        return {}
    return parse_launch_args(head.decode("utf-8", "replace").splitlines())


@dataclass
class LiveEvent:
    """``attached``：开始监视一个世界，``lines`` 是日志最后一段（供只读日志页先显示）；
    ``lines``：新写入的日志行；
    ``started``：世界开始运行（界面据此清掉这个世界上次的提醒），``restart`` 表示是监视中重新开服（日志被重写）；
    ``finding``：发现问题，``run`` 带诊断结果或没加载上的 Mod；
    ``detached``：世界停止（客户端退出或回到主菜单），不再监视。"""

    kind: str
    cluster: object
    run: ShardRun
    lines: tuple[str, ...] = ()
    restart: bool = False

    @property
    def log_key(self) -> str:
        return str(self.run.log_path)


@dataclass
class _Watched:
    cluster: object
    path: Path
    client_pid: int
    scanner: ShardLogScanner
    pos: int = 0
    head: bytes = b""            # 文件开头一段，变了说明被重写（新日志可能在两次轮询之间就长过旧位置）
    active: bool = True          # 这次运行是发现之后才开始或有新内容（否则结束时不按旧内容补报）
    reported: bool = False       # 已报过诊断（每次运行只报一次，与控制台一致）
    mods_reported: bool = False  # 已报过没加载上的 Mod
    done: bool = False           # 这次运行已结束；文件被截断重写（再次开服）时重新开始


class LocalSaveWatcher:
    """实时诊断游戏客户端正在开的本地存档。``step()`` 会读盘，须在后台线程调用，且不能并发调用。"""

    def __init__(self) -> None:
        self._watched: dict[str, _Watched] = {}
        self._hosting_since: dict[int, float] = {}
        # 没被监视的日志：路径 -> (修改时间, 大小, 开头记录的客户端 PID)；没变就不再读开头
        self._heads: dict[str, tuple[int, int, int | None]] = {}

    @property
    def watching(self) -> bool:
        return bool(self._watched)

    def step(self, clusters, processes, skip_paths=(), now: float | None = None,
             discover: bool = True) -> list[LiveEvent]:
        """``clusters`` 为本地存档，``processes`` 为进程快照，``skip_paths`` 为 DSTCamp 自己正在开的存档路径；
        ``discover`` 为假时只读已在监视的日志（发现新开的存档不用那么勤）。"""
        import time

        now = time.time() if now is None else now
        hosting = hosting_clients(processes)
        self._hosting_since = {pid: self._hosting_since.get(pid, now) for pid in hosting}
        if not hosting and not self._watched:
            return []
        events: list[LiveEvent] = []
        if hosting and discover:
            self._discover(clusters, hosting, set(map(str, skip_paths)), now, events)
        for key, item in list(self._watched.items()):
            self._read(item, events)
            if item.client_pid not in hosting:
                # 客户端退出或已没有专服子进程：这次运行结束，读完剩下的再收尾
                self._finish(item, events)
                del self._watched[key]
                events.append(LiveEvent("detached", item.cluster, item.scanner.run))
        return events

    def _head_client_pid(self, path: Path) -> int | None:
        """日志开头记录的客户端 PID（不是客户端开的服返回 None）；文件没变时用上次的结果。"""
        try:
            st = path.stat()
        except OSError:
            self._heads.pop(str(path), None)
            return None
        cached = self._heads.get(str(path))
        if cached is not None and cached[:2] == (st.st_mtime_ns, st.st_size):
            return cached[2]
        try:
            client_pid = int(_read_head_args(path).get("monitor_parent_process", ""))
        except ValueError:
            client_pid = None
        self._heads[str(path)] = (st.st_mtime_ns, st.st_size, client_pid)
        return client_pid

    def _discover(self, clusters, hosting, skip_paths, now, events) -> None:
        from dstools.shared.shard_roles import master_shard

        for cluster in clusters:
            if str(cluster.path) in skip_paths:
                continue
            master = master_shard(cluster)
            for shard in cluster.shards:
                path = Path(shard.path) / LOG_NAME
                if str(path) in self._watched:
                    continue
                client_pid = self._head_client_pid(path)
                if client_pid not in hosting:
                    continue
                self._heads.pop(str(path), None)
                try:
                    stale = path.stat().st_mtime < self._hosting_since[client_pid] - _STALE_SECONDS
                except OSError:
                    continue
                item = _Watched(cluster, path, client_pid, ShardLogScanner(shard.name, path, shard is master),
                                active=not stale)
                self._watched[str(path)] = item
                while self._read(item, events, announce=False):
                    pass  # 已有内容一次读完，免得下一轮被当成新内容检查
                if stale and item.scanner.ended_normally:
                    # 这个客户端之前开过、已经正常关掉的存档：不监视，文件变了（再次开服）时再按新的发现
                    del self._watched[str(path)]
                    try:
                        st = path.stat()
                        # 记成"不是正在开的服"，否则下一轮又会按同一个 PID 认出来、整份重读
                        self._heads[str(path)] = (st.st_mtime_ns, st.st_size, None)
                    except OSError:
                        pass
                    continue
                events.append(LiveEvent("attached", cluster, item.scanner.run, tuple(item.scanner.recent)))
                if not stale:
                    events.append(LiveEvent("started", cluster, item.scanner.run))
                    self._check(item, item.scanner.recent, events, check_all=True)

    def _read(self, item: _Watched, events, announce: bool = True) -> bool:
        """读新写入的完整行，返回是否还有没读完的（单次读取有上限）。"""
        try:
            size = item.path.stat().st_size
            with item.path.open("rb") as stream:
                head = stream.read(_IDENTITY_BYTES)
        except OSError:
            return False
        rewritten = size < item.pos or not head.startswith(item.head)
        item.head = head
        if rewritten:
            # 原地截断重写：同一个世界重新开服了（回主菜单后再开、重新生成世界）
            self._finish(item, events)
            shard = item.scanner.run.shard_name
            item.scanner = ShardLogScanner(shard, item.path, item.scanner.is_master)
            item.pos, item.active, item.reported, item.mods_reported, item.done = 0, True, False, False, False
            if announce:
                events.append(LiveEvent("started", item.cluster, item.scanner.run, restart=True))
        if size == item.pos:
            return False
        try:
            with item.path.open("rb") as stream:
                stream.seek(item.pos)
                data = stream.read(min(size - item.pos, _MAX_READ))
        except OSError:
            return False
        cut = data.rfind(b"\n")
        if cut < 0:
            return False  # 最后一行还没写完
        more = size - item.pos > _MAX_READ
        item.pos += cut + 1
        lines = data[:cut].decode("utf-8", "replace").splitlines()
        became_ready = False
        for line in lines:
            became_ready = item.scanner.feed(line) or became_ready
        if announce:
            item.active = True
            if lines:
                events.append(LiveEvent("lines", item.cluster, item.scanner.run, tuple(lines)))
            if not item.done:
                self._check(item, lines, events, became_ready=became_ready)
        return more

    def _check(self, item: _Watched, lines, events, became_ready=False, check_all=False) -> None:
        """与开服控制台相同的触发条件：启动失败、就绪后的 Lua 错误、LuaJIT 反复重载；世界就绪时报没加载上的 Mod。"""
        from dstools.features.local_service.server_diagnostics import (
            LUAJIT_RELOAD_LOOP_THRESHOLD, contains_runtime_lua_error, contains_startup_failure,
        )

        scanner = item.scanner
        run = scanner.run
        if (became_ready or check_all) and run.world_ready and run.failed_mods and not item.mods_reported:
            item.mods_reported = True
            events.append(LiveEvent("finding", item.cluster, _snapshot(run, with_report=False)))
        if item.reported:
            return
        triggered = (scanner.luajit_restarts >= LUAJIT_RELOAD_LOOP_THRESHOLD
                     or (run.world_ready and contains_runtime_lua_error(lines))
                     or (not run.world_ready and contains_startup_failure(lines)))
        if scanner.ended_normally:
            triggered = True  # 正常关闭：收尾诊断一次（世界生成放弃等问题不在上面的触发条件里）
        if triggered:
            self._report(item, events)
        if scanner.ended_normally:
            item.done = True

    def _report(self, item: _Watched, events) -> None:
        run = item.scanner.diagnose()
        if run.report is not None:
            item.reported = True
            events.append(LiveEvent("finding", item.cluster, _snapshot(run)))

    def _finish(self, item: _Watched, events) -> None:
        """一次运行结束（正常关闭、进程没了、被重开）：还没报过时按最后一段日志收尾诊断一次。"""
        if item.active and not item.done and not item.reported:
            self._report(item, events)
        item.done = True


def _snapshot(run: ShardRun, with_report: bool = True) -> ShardRun:
    """交给界面的副本（扫描器还会继续改原对象），顺带解析 Mod 显示名；``with_report`` 为假时只带没加载上的 Mod。"""
    from copy import deepcopy

    copy = deepcopy(run)
    if not with_report:
        copy.report = None
    _resolve_display_names(copy)
    return copy
