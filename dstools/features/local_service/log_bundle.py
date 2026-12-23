"""收集并压缩当前存档的诊断日志：不包含令牌、管理员列表等敏感文件，备份日志只取最新几份。"""

from __future__ import annotations

import datetime as _dt
from collections import deque
import re
import zipfile
from pathlib import Path

from dstools.features.local_service.dedicated_server import get_documents_dir

_ERROR_MARKERS = (
    "LUA ERROR",
    "stack traceback",
    "server failed to start",
    "unhandled exception",
    "error loading",
    "failed msimulation",
    "socket_port_already_in_use",
)
# 按字节块整块转小写后逐个查找标记，比逐行转小写快得多；忽略大小写的多选正则没有字面量预筛，反而更慢
_ERROR_MARKERS_LOWER = tuple(m.lower().encode("ascii") for m in _ERROR_MARKERS)
_ERROR_SCAN_CHUNK = 1024 * 1024
_MAX_LOG_BYTES = 32 * 1024 * 1024
# 服务器日志超过这个大小时折叠连续重复行再打包。11-26 用户的主世界日志 22 MB，其中 17.6 万行是棱镜
# Mod 同一行 Stale Component Reference 连续刷屏，折叠后约 1.1 MB；群机器人插件拒收 20 MB 以上的文件
_SERVER_LOG_COLLAPSE_BYTES = 8 * 1024 * 1024
# 折叠后仍超过上限（大量不重复的输出）时保留开头（启动、Mod 加载、令牌）和末尾（出错时刻）
_SERVER_LOG_PACKED_BYTES = 16 * 1024 * 1024
_SERVER_LOG_HEAD_BYTES = 2 * 1024 * 1024
_MAX_BACKUP_FILES_PER_SHARD = 10
# 只在最新这么多份备份里找报错日志。12-06 用户每个世界 100 份备份、四个世界共 1.6 GB，几乎都不含报错，
# 原先为凑满 10 份报错日志全部逐行扫完，开发机 31 秒、用户电脑三四分钟（整个打包）
_MAX_BACKUP_SCAN_PER_SHARD = 30
_MOD_LINE_RE = re.compile(
    r"(?:inserting\s+modname,|Loading\s+mod:|Mod:)\s*"
    r"(workshop-\d+)(?:\s*\(([^)]*)\))?",
    re.IGNORECASE,
)
# SteamCMD 通道附带的日志：只按名字取这几份，config.vdf（登录凭据）等绝不收；每份只留末尾一段
_STEAMCMD_LOGS = ("console_log.txt", "content_log.txt", "workshop_log.txt")
_STEAMCMD_LOG_TAIL_BYTES = 256 * 1024
# 实测日志里账号信息只以这两种形式出现：Logging in user '<用户名>'、[U:1:<SteamID>]
_STEAMCMD_USER_RE = re.compile(r"(Logging in user ')[^']*(')")
_STEAMCMD_STEAMID_RE = re.compile(r"\[U:1:[1-9]\d*\]")
_FRPC_LOG_TAIL_BYTES = 512 * 1024
# 无人值守日志（崩溃/更新重启、开机恢复开服）只追加不轮换，只收末尾一段
_AUTO_RESTART_LOG_TAIL_BYTES = 256 * 1024
_NAT_LABELS = {"sakura": "樱花", "lolia": "Lolia", "selfhost": "自建 frp"}
# 本机客户端日志：当前一份加最新几份备份，只收与服务器日志同一时段的，每份只留末尾一段
_CLIENT_LOG_TAIL_BYTES = 512 * 1024
_MAX_CLIENT_BACKUPS = 2
# 日志开头的开服时间，如 "Current time: Mon Oct 26 16:24:46 2026"；月份是固定英文缩写，不依赖 locale
_CURRENT_TIME_RE = re.compile(r"Current time: \w{3} (\w{3}) +(\d{1,2}) (\d{1,2}):(\d{2}):(\d{2}) (\d{4})")
# 每行开头的运行时长，如 "[02:23:26]: "
_ELAPSED_RE = re.compile(r"^\[(\d+):(\d{2}):(\d{2})\]:", re.MULTILINE)
_MONTHS = ("Jan","Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
# frpc.log 的行（见 shared/frpc_log.py）：frpc 输出为「[来源] 时间 ...」，DSTCamp 的标记行为「时间 ==== [来源] 说明」；
# 樱花的时间是 2026/12/22 20:51:01，原版 frp 是 2026-12-22 20:51:01.000
_FRPC_LINE_RE = re.compile(r"^\[(?P<src>[^\]]+)\] (?P<ts>\d{4}[-/]\d{2}[-/]\d{2} \d{2}:\d{2}:\d{2})")
_FRPC_MARK_RE = re.compile(r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) ==== \[(?P<src>[^\]]+)\] (?P<msg>.*)$")
_FRPC_SUMMARY_DAYS = 3
_FRPC_SUMMARY_RECENT = 5  # 最近几次重连列出时刻


def default_log_output_dir() -> Path:
    """用户可直接找到的默认输出目录。"""
    return get_documents_dir() / "DSTCamp" / "日志"


def _looks_like_error(path: Path) -> bool:
    overlap = max(len(m) for m in _ERROR_MARKERS) - 1  # 标记可能跨两个块
    tail = b""
    try:
        with path.open("rb") as stream:
            while chunk := stream.read(_ERROR_SCAN_CHUNK):
                lowered = tail + chunk.lower()
                if any(marker in lowered for marker in _ERROR_MARKERS_LOWER):
                    return True
                tail = lowered[-overlap:]
    except OSError:
        return False
    return False


def _add_file(files: list[tuple[Path, str]], source: Path, arcname: str,
              limit: int | None = _MAX_LOG_BYTES) -> None:
    """limit 为 None 时不限大小（服务器日志，打包时按需折叠）。"""
    try:
        if source.is_file() and (limit is None or source.stat().st_size <= limit):
            files.append((source, arcname))
    except OSError:
        pass


def _is_server_log(arcname: str) -> bool:
    return arcname.endswith(".txt") and "server_log" in arcname


def _collapse_server_log(path: Path) -> str:
    """折叠连续重复的行（去掉行首运行时长后相同即算重复），只留第一行并注明重复次数与最后一次的时间；
    折叠后仍超过 _SERVER_LOG_PACKED_BYTES 时只留开头与末尾。逐行流式处理，内存只占结果大小。"""
    head: list[str] = []
    head_bytes = 0
    tail: deque[str] = deque()
    tail_bytes = 0
    dropped = 0
    tail_limit = _SERVER_LOG_PACKED_BYTES - _SERVER_LOG_HEAD_BYTES

    def emit(line: str) -> None:
        nonlocal head_bytes, tail_bytes, dropped
        size = len(line.encode("utf-8"))
        if head_bytes + size <= _SERVER_LOG_HEAD_BYTES and not tail:
            head.append(line)
            head_bytes += size
            return
        tail.append(line)
        tail_bytes += size
        while tail_bytes > tail_limit and tail:
            removed = tail.popleft()
            tail_bytes -= len(removed.encode("utf-8"))
            dropped += len(removed.encode("utf-8"))

    def flush(repeats: int, last_stamp: str) -> None:
        if repeats:
            emit(f"[DSTCamp] 上一行又连续重复 {repeats} 次（最后一次 {last_stamp or '时间未知'}），打包时已折叠\n")

    previous_body = None
    repeats = 0
    last_stamp = ""
    with path.open("r", encoding="utf-8", errors="replace", newline="") as stream:
        for line in stream:
            match = _ELAPSED_RE.match(line)
            body = line[match.end():] if match else line
            if body == previous_body:
                repeats += 1
                last_stamp = match.group(0)[:-1] if match else ""
                continue
            flush(repeats, last_stamp)
            repeats = 0
            previous_body = body
            emit(line)
    flush(repeats, last_stamp)
    text = "".join(head)
    if dropped:
        text += f"\n[DSTCamp] ……中间省略约 {dropped} 字节，以下是日志末尾……\n"
    return text + "".join(tail)


def _files_for_shard(shard_path: Path, shard_name: str) -> list[tuple[Path, str]]:
    files: list[tuple[Path, str]] = []
    _add_file(files, shard_path / "server_log.txt", f"{shard_name}/server_log.txt", limit=None)
    # 运行中报错通常会滚动到 backup/server_log；优先带错误日志，再补最新日志。
    backup_dir = shard_path / "backup" / "server_log"
    try:
        backups = sorted(
            (p for p in backup_dir.glob("server_log_*.txt") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        backups = []
    selected: list[Path] = []
    for candidate in backups[:_MAX_BACKUP_SCAN_PER_SHARD]:
        if _looks_like_error(candidate):
            selected.append(candidate)
        if len(selected) >= _MAX_BACKUP_FILES_PER_SHARD:
            break
    if len(selected) < _MAX_BACKUP_FILES_PER_SHARD:
        for candidate in backups:
            if candidate not in selected:
                selected.append(candidate)
            if len(selected) >= _MAX_BACKUP_FILES_PER_SHARD:
                break
    for candidate in selected:
        _add_file(files, candidate, f"{shard_name}/backup/server_log/{candidate.name}", limit=None)

    # 这些配置有助于定位 Mod/世界配置问题，但不包含 cluster_token.txt。
    for filename in ("server.ini", "modoverrides.lua", "leveldataoverride.lua"):
        _add_file(files, shard_path / filename, f"{shard_name}/{filename}")

    # 控制台独有的输出（LuaJIT 注入器等），本次和上一次运行各一份
    from dstools.features.local_service.console_log import console_log_paths

    current, previous = console_log_paths(shard_path.parent, shard_name)
    _add_file(files, current, f"{shard_name}/dstcamp_console.txt")
    _add_file(files, previous, f"{shard_name}/dstcamp_console_prev.txt")
    return files


def _collect_mods(text: str, mods: dict[str, str]) -> None:
    """从一份打包进去的服务器日志文本（大日志为折叠后的，不重读原文）收集出现过的 Mod ID 和名称。"""
    for match in _MOD_LINE_RE.finditer(text):
        mod_id = match.group(1).lower()
        name = (match.group(2) or "").strip()
        if mod_id not in mods or (name and not mods[mod_id]):
            mods[mod_id] = name


def _format_mod_list(mods: dict[str, str]) -> str:
    lines = ["DSTCamp Mod 列表", "", "格式：Mod ID（名称）", ""]
    if not mods:
        lines.append("未从当前日志中识别到创意工坊 Mod。")
    else:
        for mod_id, name in mods.items():
            lines.append(f"{mod_id}" + (f"（{name}）" if name else ""))
    return "\n".join(lines) + "\n"


def _redact_steamcmd_log(text: str, account: str = "") -> str:
    text = _STEAMCMD_USER_RE.sub(r"\1<账号>\2", text)
    text = _STEAMCMD_STEAMID_RE.sub("[U:1:<SteamID>]", text)
    if len(account) >= 3:  # 太短的名字全文替换会误伤正常内容
        text = re.sub(re.escape(account), "<账号>", text, flags=re.IGNORECASE)
    return text


def _steamcmd_log_entries() -> list[tuple[str, str]]:
    """SteamCMD 通道下附带它自己的日志末尾（去掉账号与 SteamID），返回 [(包内路径, 内容)]。
    只算路径，不为此释放内置 SteamCMD。"""
    from dstools.features.local_service import steamcmd_updater
    from dstools.features.local_service.steam_backend import SteamBackend, get_backend
    from dstools.shared.app_settings import get_steamcmd_account

    if get_backend() is not SteamBackend.STEAMCMD:
        return []
    root = steamcmd_updater.custom_steamcmd_path() or steamcmd_updater.bundled_steamcmd_path()
    account = get_steamcmd_account()
    entries = []
    for name in _STEAMCMD_LOGS:
        text = _read_tail(root.parent / "logs" / name, _STEAMCMD_LOG_TAIL_BYTES)
        if text is not None:
            entries.append((f"SteamCMD/{name}", _redact_steamcmd_log(text, account)))
    return entries


def _read_tail(path: Path, limit: int) -> str | None:
    """读文件末尾至多 limit 字节，读不到返回 None。"""
    try:
        with path.open("rb") as file:
            size = file.seek(0, 2)
            file.seek(max(0, size - limit))
            data = file.read()
    except OSError:
        return None
    text = data.decode("utf-8", errors="replace")
    if size > limit:
        text = text.split("\n", 1)[-1]  # 截断处的半行丢掉
    return text


def _log_span(path: Path) -> tuple[float, float] | None:
    """日志覆盖的时段（本地时间戳）：开头记录的启动时间，加上最后一行的运行时长。读不出返回 None。
    备份日志的修改时间是下次启动轮换时才写的，晚于真正结束，所以不用修改时间当结束。"""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as stream:
            head = stream.read(16 * 1024)
    except OSError:
        return None
    match = _CURRENT_TIME_RE.search(head)
    if not match or match.group(1) not in _MONTHS:
        return None
    month = _MONTHS.index(match.group(1)) + 1
    day, hour, minute, second, year = (int(g) for g in match.groups()[1:])
    try:
        start = _dt.datetime(year, month, day, hour, minute, second).timestamp()
    except ValueError:
        return None
    elapsed = _ELAPSED_RE.findall(_read_tail(path, 64 * 1024) or "")
    if not elapsed:
        return start, start
    h, m, s = (int(g) for g in elapsed[-1])
    return start, start + h * 3600 + m * 60 + s


def _client_log_entries(cluster_path: Path, files: list[tuple[Path, str]]) -> list[tuple[str, str]]:
    """本机客户端日志末尾，返回 [(包内路径, 内容)]。

    客户端日志在 Klei 根目录（Steam 版 DoNotStarveTogether、WeGame 版 DoNotStarveTogetherRail），
    存档在根目录下或其中的用户 ID 目录下；历次游戏在下次启动时轮换到 backup/client_log。
    只收与某一份已收服务器日志时段重叠的（当前一份加最新几份备份），开服机上没人玩或玩的是别的时段就不收。"""
    root = next((d for d in (cluster_path.parent, cluster_path.parent.parent)
                 if (d / "client_log.txt").is_file()), None)
    if root is None:
        return []
    server_spans = [span for source, arcname in files if "server_log" in arcname
                    if (span := _log_span(source)) is not None]

    def overlaps(path: Path) -> bool:
        span = _log_span(path)
        if span is None:
            return False
        return any(span[0] <= end and start <= span[1] for start, end in server_spans)

    try:
        backups = sorted((p for p in (root / "backup" / "client_log").glob("client_log_*.txt") if p.is_file()),
                         key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        backups = []
    candidates = [(root / "client_log.txt", "Client/client_log.txt")] if overlaps(root / "client_log.txt") else []
    candidates += [(p, f"Client/backup/{p.name}") for p in backups if overlaps(p)][:_MAX_CLIENT_BACKUPS]
    entries = []
    for path, arcname in candidates:
        text = _read_tail(path, _CLIENT_LOG_TAIL_BYTES)
        if text is not None:
            entries.append((arcname, text))
    return entries


def _nat_summary(shard_names, nat_owners) -> list[str]:
    """穿透方式与大厅加速开关，写进 manifest。nat_owners 为 {世界名: 映射归属}，由界面按实际映射算好。"""
    from dstools.shared.app_settings import get_lobby_accel_enabled

    if nat_owners is None:
        nat = "未知"
    else:
        parts = [f"{name}={_NAT_LABELS.get(nat_owners.get(name), '未映射')}" for name in shard_names]
        nat = "、".join(parts) or "未知"
    return [f"内网穿透：{nat}", f"大厅加速：{'已开启' if get_lobby_accel_enabled() else '未开启'}"]


def _frpc_reconnect_summary(text: str | None, now: _dt.datetime) -> list[str]:
    """manifest 开头的 frpc 运行情况：近几天各 frpc 与节点断开重连几次、其中几次有玩家同时掉线、最近几次的时刻，
    以及意外退出后自动重启的次数。重连的认法同 shared/tunnel_drops.py（登录成功过之后再出现重试才算）。"""
    from dstools.shared.tunnel_drops import CONNECTED_MARKERS, RECONNECT_MARKERS

    if text is None:
        return []
    since = now - _dt.timedelta(days=_FRPC_SUMMARY_DAYS)
    connected: dict[str, bool] = {}
    reconnects: list[tuple[_dt.datetime, str]] = []
    dropped = crashed = 0

    def parse(ts: str) -> _dt.datetime | None:
        try:
            return _dt.datetime.strptime(ts.replace("/", "-"), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None

    for line in text.splitlines():
        if m := _FRPC_MARK_RE.match(line):
            src, msg, at = m.group("src"), m.group("msg"), parse(m.group("ts"))
            if msg.startswith("frpc 已启动"):
                connected[src] = False  # 新进程从头认，首次登录不算重连
            elif at is not None and at >= since:
                if "同时" in msg and "掉线" in msg:  # frpc_watch.settle_drops 记的
                    dropped += 1
                elif msg.startswith("frpc 意外退出") and "（第 1 次）" in msg:  # 一轮故障只算一次
                    crashed += 1
            continue
        m = _FRPC_LINE_RE.match(line)
        if m is None:
            continue
        src = m.group("src")
        if any(marker in line for marker in CONNECTED_MARKERS):
            connected[src] = True
        elif connected.get(src) and any(marker in line for marker in RECONNECT_MARKERS):
            connected[src] = False
            at = parse(m.group("ts"))
            if at is not None and at >= since:
                reconnects.append((at, src))
    head = f"frpc 运行中与节点断开重连（近 {_FRPC_SUMMARY_DAYS} 天）："
    if not reconnects:
        lines = [head + "0 次"]
    else:
        counts: dict[str, int] = {}
        for _at, src in reconnects:
            counts[src] = counts.get(src, 0) + 1
        detail = "、".join(f"{src} {count} 次" for src, count in counts.items())
        recent = "、".join(f"{at:%m-%d %H:%M:%S} {src}" for at, src in reconnects[-_FRPC_SUMMARY_RECENT:])
        lines = [f"{head}{detail}；最近：{recent}",
                 f"  其中经穿透的玩家同时掉线：{dropped} 次（专服日志 Connection lost to 127.0.0.1；旧版 DSTCamp 不记录）"]
    if crashed:
        lines.append(f"frpc 意外退出（近 {_FRPC_SUMMARY_DAYS} 天）：{crashed} 次，已自动重启，详见 frpc.log")
    return lines


def _autostart_summary() -> str:
    """开机自动恢复开服的开关与启动项状态：用户说"开机后存档没起来"时先看这一行。"""
    from dstools.features.local_service.autostart import startup_problem
    from dstools.shared.app_settings import get_autostart_enabled

    enabled = get_autostart_enabled()
    if not enabled:
        return "开机自动启动：关闭"
    detail = {"disabled": "但启动项在任务管理器「启动」页被禁用，开机不会运行",
              "missing": "但注册表里没有启动项（可能被安全软件删除）"}.get(startup_problem(enabled), "启动项正常")
    return f"开机自动启动：开启，{detail}"


def _luajit_summary() -> str:
    """LuaJIT 补丁是否装在当前开服程序上及其版本；读不出来不影响打包。"""
    from dstools.features.local_service import luajit_injector, server_runtime

    try:
        runtime = server_runtime.current_runtime()
        return luajit_injector.log_bundle_line(runtime.install_dir if runtime else None)
    except Exception as exc:  # noqa: BLE001 打包是排查用的，单项信息失败不能让整个日志包生成失败
        return f"LuaJIT 补丁：读取失败（{type(exc).__name__}）"


def _workshop_registry(cluster_path: Path, shard_names) -> tuple[str, str | None]:
    """存档启用的工坊 Mod 在 Steam 清单里的登记状态：返回 (manifest 摘要一行, mod_registry.txt 全文)。"""
    try:
        from dstools.features.local_service import server_runtime
        from dstools.features.local_service.steam_backend import SteamBackend, get_backend
        from dstools.features.mod.manager import load_mod_overrides
        from dstools.features.mod.parser import find_shared_ugc_directory
        from dstools.features.mod.registry_report import build_report
        from dstools.shared.steam_discovery import find_all_steam_libraries

        enabled: dict[str, list[str]] = {}
        for shard in shard_names:
            for entry in load_mod_overrides(cluster_path / str(shard) / "modoverrides.lua").mods.values():
                wid = entry.workshop_id.replace("workshop-", "")
                if entry.enabled and wid.isdigit():
                    enabled.setdefault(wid, []).append(str(shard))
        ugc_directory = find_shared_ugc_directory()
        others = []
        for library in find_all_steam_libraries():
            workshop = library / "steamapps" / "workshop"
            if (workshop / "content" / "322330").is_dir() and (ugc_directory is None or workshop != Path(ugc_directory)):
                others.append(workshop)
        runtime = server_runtime.current_runtime()
        return build_report(enabled, Path(ugc_directory) if ugc_directory else None,
                            runtime.mods_dir if runtime else None,
                            steamcmd=get_backend() is SteamBackend.STEAMCMD, other_libraries=others)
    except Exception as exc:  # noqa: BLE001 打包是排查用的，单项信息失败不能让整个日志包生成失败
        return f"Steam 工坊登记：读取失败（{type(exc).__name__}: {exc}）", None


def _latest_client_log_root() -> tuple[Path, str] | None:
    """本机游戏客户端日志所在的 Klei 根目录与平台名：Steam、WeGame 都有时取最近玩过的（client_log.txt 修改时间新的）。
    客户端只认默认位置，手动改过的服务器存档目录不影响。"""
    from dstools.shared.discovery import auto_klei_root, find_wegame_klei_root

    found = []
    for root, platform in ((auto_klei_root(), "Steam"), (find_wegame_klei_root(), "WeGame")):
        try:
            if root is not None and (root / "client_log.txt").is_file():
                found.append(((root / "client_log.txt").stat().st_mtime, root, platform))
        except OSError:
            continue
    if not found:
        return None
    _mtime, root, platform = max(found, key=lambda item: item[0])
    return root, platform


def create_client_log_bundle(status_lines: list[str] | None = None, mode_text: str = "",
                             output_dir: Path | None = None) -> Path:
    """玩家侧（加入好友房间、客户端模式）的日志包：本机游戏客户端日志末尾（当前一份加最新几份备份，
    断线后重开过游戏的那一次在备份里）、好友直连玩家侧日志、DSTCamp 崩溃记录。不需要服务器存档。

    status_lines 是界面上加入房间的状态（不含房间码和密码），原样写进 manifest。
    文件名沿用 DSTCamp_日志_ 开头，群机器人按这个前缀认日志包、按 manifest 第一行区分是客户端日志包。"""
    tails: list[tuple[str, str]] = []
    located = _latest_client_log_root()
    if located is not None:
        root, platform = located
        try:
            backups = sorted((p for p in (root / "backup" / "client_log").glob("client_log_*.txt") if p.is_file()),
                             key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            backups = []
        candidates = [(root / "client_log.txt", "Client/client_log.txt")]
        candidates += [(p, f"Client/backup/{p.name}") for p in backups[:_MAX_CLIENT_BACKUPS]]
        for path, arcname in candidates:
            text = _read_tail(path, _CLIENT_LOG_TAIL_BYTES)
            if text is not None:
                tails.append((arcname, text))
        client_line = f"游戏客户端：{platform}（{root}）"
    else:
        client_line = "游戏客户端：没找到 client_log.txt（没装游戏、没启动过，或不在默认的文档目录）"
    from dstools.shared.frpc_log import player_bridge_log_path

    files: list[tuple[Path, str]] = []
    _add_file(files, player_bridge_log_path(), "DSTCamp/netbridge_player.log")
    from dstools.shared.crash_log import log_files

    for path in log_files():
        _add_file(files, path, f"DSTCamp/crash_log/{path.name}")

    output_dir = Path(output_dir) if output_dir else default_log_output_dir()
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    zip_path = output_dir / f"DSTCamp_日志_客户端_{stamp}.zip"
    suffix = 2
    while zip_path.exists():
        zip_path = output_dir / f"DSTCamp_日志_客户端_{stamp}_{suffix}.zip"
        suffix += 1
    from dstools import __version__

    manifest = [
        "DSTCamp 客户端日志包",
        f"DSTCamp 版本：{__version__}",
        f"生成时间：{_dt.datetime.now().isoformat(timespec='seconds')}",
        *([f"使用模式：{mode_text}"] if mode_text else []),
        client_line,
        *(status_lines or []),
        "说明：这是加入别人房间的玩家电脑上的日志，不含服务器日志；好友直连日志里 IPv6 地址已打码，"
        "不含房间码和服务器密码；客户端日志不含聊天记录。",
        "",
    ]
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for source, arcname in files:
            archive.write(source, arcname)
            manifest.append(f"{arcname} ({source.stat().st_size} bytes)")
        for arcname, text in tails:
            archive.writestr(arcname, text)
            manifest.append(f"{arcname}（末尾 {len(text.encode('utf-8'))} bytes）")
        if not any(arcname == "DSTCamp/netbridge_player.log" for _source, arcname in files):
            manifest.append("DSTCamp/netbridge_player.log：没有记录（这台电脑没用好友直连加入过房间）")
        manifest += [
            "",
            "断线后先别重开游戏：重开会把当前 client_log.txt 轮换进 backup\\client_log（包里也收了最新 "
            f"{_MAX_CLIENT_BACKUPS} 份备份）。房主那边的服务器日志要房主在 DSTCamp「本地服务器」页另外打包。",
        ]
        archive.writestr("manifest.txt", "\n".join(manifest) + "\n")
    return zip_path


def create_log_bundle(cluster_path: Path, shard_names=None, output_dir: Path | None = None,
                      nat_owners: dict[str, str | None] | None = None,
                      status_lines: list[str] | None = None) -> Path:
    """打包一个服务器存档的当前日志、近期错误日志、frpc 输出和安全配置文件。
    status_lines 是界面上的状态（世界运行状态、连接代码），原样写进 manifest。"""
    cluster_path = Path(cluster_path)
    if not cluster_path.is_dir():
        raise FileNotFoundError(f"服务器存档不存在：{cluster_path}")
    if shard_names is None:
        shard_names = sorted(
            p.name for p in cluster_path.iterdir()
            if p.is_dir() and (p / "server_log.txt").exists()
        )
    shard_names = list(shard_names)
    files: list[tuple[Path, str]] = []
    for shard_name in shard_names:
        files.extend(_files_for_shard(cluster_path / str(shard_name), str(shard_name)))
    if not files:
        raise FileNotFoundError("当前存档没有可收集的服务器日志")
    # V1 Mod 目录多余文件的清理记录，用来追查这些文件从哪来
    from dstools.features.mod.legacy_v1 import legacy_extras_log_path

    _add_file(files, legacy_extras_log_path(), "DSTCamp/v1_extras.log")
    # 未登记 Mod 的修复记录：用户说"修了还是不行"时看修没修过、修完清单里有没有
    from dstools.features.mod.resubscribe_log import resubscribe_log_path

    _add_file(files, resubscribe_log_path(), "DSTCamp/resubscribe.log")
    # 好友直连玩家侧（「加入房间」）的桥接日志：房主自己也常去别人房间，一并收录
    from dstools.shared.frpc_log import player_bridge_log_path

    _add_file(files, player_bridge_log_path(), "DSTCamp/netbridge_player.log")
    # DSTCamp 自身的崩溃记录
    from dstools.shared.crash_log import log_files

    for path in log_files():
        _add_file(files, path, f"DSTCamp/crash_log/{path.name}")
    # Mod 图标转换工具的诊断记录：图标全空时看缓存目录能不能用、ktech 为什么失败
    from dstools.shared.tex_convert import icon_tool_log_path

    _add_file(files, icon_tool_log_path(), "DSTCamp/icon_tool.log")
    # 最近一次网络体检（本地服务器页「网络体检」），太旧的不收
    from dstools.features.local_service.network_check import recent_report_path

    network_report = recent_report_path()
    if network_report is not None:
        _add_file(files, network_report, "DSTCamp/network_check.txt")

    output_dir = Path(output_dir) if output_dir else default_log_output_dir()
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    zip_path = output_dir / f"DSTCamp_日志_{cluster_path.name}_{stamp}.zip"
    suffix = 2
    while zip_path.exists():
        zip_path = output_dir / f"DSTCamp_日志_{cluster_path.name}_{stamp}_{suffix}.zip"
        suffix += 1
    from dstools import __version__
    from dstools.features.mod.sound_limit import client_sound_lines

    # 客户端日志先读出来：音效相关判断要写进 manifest 开头（群机器人只读开头这一段）
    client_tails = _client_log_entries(cluster_path, files)
    registry_line, registry_text = _workshop_registry(cluster_path, shard_names)
    from dstools.shared.frpc_log import frpc_log_path

    frpc_text = _read_tail(frpc_log_path(cluster_path), _FRPC_LOG_TAIL_BYTES)
    manifest = [
        "DSTCamp 本地服务器日志包",
        f"DSTCamp 版本：{__version__}",
        f"生成时间：{_dt.datetime.now().isoformat(timespec='seconds')}",
        f"存档目录：{cluster_path}",
        f"世界：{'、'.join(shard_names) or '未识别'}",
        *_nat_summary(shard_names, nat_owners),
        *_frpc_reconnect_summary(frpc_text, _dt.datetime.now()),
        _luajit_summary(),
        _autostart_summary(),
        *(status_lines or []),
        *client_sound_lines(client_tails),
        registry_line,
        "说明：已跳过 cluster_token、管理员列表等敏感文件；SteamCMD 日志已去掉账号与 SteamID，不含登录凭据；"
        "frpc 日志已去掉樱花 Token；客户端日志不含聊天记录。",
        "",
    ]
    tails = _steamcmd_log_entries()
    if frpc_text is not None:
        tails.append(("DSTCamp/frpc.log", frpc_text))
    # 用户说"开机后软件起来了、存档没起来"或自动重启没生效时，看这里记的原因
    from dstools.features.local_service.auto_restart import auto_restart_log_path

    auto_restart_text = _read_tail(auto_restart_log_path(), _AUTO_RESTART_LOG_TAIL_BYTES)
    if auto_restart_text is not None:
        tails.append(("DSTCamp/auto_restart.log", auto_restart_text))
    tails.extend(client_tails)
    mods: dict[str, str] = {}
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for source, arcname in files:
            size = source.stat().st_size
            if _is_server_log(arcname) and size > _SERVER_LOG_COLLAPSE_BYTES:
                text = _collapse_server_log(source)
                archive.writestr(arcname, text)
                _collect_mods(text, mods)
                manifest.append(f"{arcname}（原 {size} bytes，已折叠连续重复行为 {len(text.encode('utf-8'))} bytes）")
                continue
            archive.write(source, arcname)
            if _is_server_log(arcname):
                try:
                    _collect_mods(source.read_text(encoding="utf-8", errors="replace"), mods)
                except OSError:
                    pass
            manifest.append(f"{arcname} ({size} bytes)")
        for arcname, text in tails:
            archive.writestr(arcname, text)
            manifest.append(f"{arcname}（末尾 {len(text.encode('utf-8'))} bytes）")
        if frpc_text is None:
            # 接管上次运行遗留的 frpc 时没有输出管道，这种情况也没有记录
            manifest.append("DSTCamp/frpc.log：没有记录（本存档没由 DSTCamp 启动过 frpc，或只接管过遗留的 frpc 进程）")
        if network_report is None:
            manifest.append("DSTCamp/network_check.txt：最近 3 天没做过网络体检")
        if auto_restart_text is None:
            manifest.append("DSTCamp/auto_restart.log：没有记录（没发生过自动重启、更新重启或开机恢复开服）")
        if not any(arcname == "DSTCamp/resubscribe.log" for _source, arcname in files):
            manifest.append("DSTCamp/resubscribe.log：没有记录（没在 DSTCamp 里修复过未登记的 Mod）")
        if not client_tails:
            manifest.append("Client/：本机没有与服务器日志同一时段的客户端日志")
        manifest += [
            "",
            "Client/ 只有开服这台电脑的客户端日志（不含聊天记录）。其他玩家的客户端日志在他们自己电脑的"
            "「文档\\Klei\\DoNotStarveTogether\\client_log.txt」（WeGame 版为 DoNotStarveTogetherRail），"
            "需要单独发送；断线后先别重开游戏，重开会把它轮换到 backup\\client_log。",
        ]
        archive.writestr("manifest.txt", "\n".join(manifest) + "\n")
        archive.writestr("mod_list.txt", _format_mod_list(mods))
        if registry_text is not None:
            archive.writestr("mod_registry.txt", registry_text)
    return zip_path
