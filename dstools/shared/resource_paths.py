"""统一解析只读发布资源与可写运行时目录。

固定资源（随 EXE 打包、只读，每次启动直接读取）：
    icons/  app、ui、world、avatars、recommended、ornaments
    tools/  fonts、ktools、hdiffpatch/hpatchz.exe、steamcmd（各附许可证）
    按需下载的工具（frpc、frps、樱花 frpc、VC++ 2013）不打包，见 tool_store.py

%APPDATA%/DSTCamp/（运行时可写）：
    settings.json   全部用户设置
    cache/          可随时清空、按需重建（可在设置中改位置，须为纯 ASCII 路径）
        mod_full_resolve、modinfo_static、mod_versions、mod_chs_translation  Mod 解析结果
        mod_icons/<平台>、world_mod_icons、character_icons                  转换好的图标
        mod_sounds                                                          开服后读到的各存档 Mod 音效登记清单
        controller_glyphs                                                   游戏字体里的手柄按键字形
        legacy_v1_read                                                      V1 Mod 包临时解压
        connection_log                                                      专服日志连接记录
        frpc_log                                                            frpc 输出、好友直连玩家桥接日志（日志包会收录）
        console_log                                                         专服控制台独有输出（日志包会收录）
        lobby_accel_mihomo                                                  Mihomo 运行文件
        runtime/{ktools,ktech_jobs}                                         ktech 的 ASCII 运行副本与任务目录
        steamcmd                                                            内置 SteamCMD（清空后需重新登录）
        vcredist                                                            LuaJIT 所需 VC++ x64 安装包
    data/           需要保留的用户数据
        background、player_registry、port_backups、auto_restart、updates
        runtime_tools       长驻工具的解压副本
        tools               按需下载或从工具包导入的工具
        frpc_config、frp_selfhost_config、lolia_frpc_config                 三种穿透的 frpc 配置
        mod_config_memory   Mod 配置记忆与覆盖前的游戏配置备份
        mod_repair          V1 Mod 目录多余文件的清理记录、未登记 Mod 的修复记录（日志包会收录）
        crash_log           DSTCamp 自身的未捕获异常与进程崩溃记录（日志包会收录）
        network_check       最近一次网络体检结果（日志包会收录）
        diagnostics         Mod 图标转换工具的诊断记录（日志包会收录）
    security/       凭据与主机信任
        frp_selfhost（SSH 密钥/known_hosts）、lobby_accel_wireguard、lobby_accel_mihomo、lolia（OAuth 令牌）
"""

import hashlib
import logging
import lzma
import os
import secrets
import sys
import shutil
from pathlib import Path

from dstools.shared.app_settings import get_settings_dir


def bundled_resource_dir() -> Path:
    """返回只读素材根目录；onefile 运行时位于 ``sys._MEIPASS``。"""
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS)
    return Path(__file__).parent.parent.parent


_bundle_damage_logged = False


def bundled_runtime_damaged() -> bool:
    """onefile 运行中，解压目录（_MEI）里的 base_library.zip 被清理软件或存储感知删掉时返回 True。

    主进程早已加载完、不受影响；但用 sys.executable 重启自身的 Worker 复用这个目录，Python 初始化必失败，
    窗口版启动器还会弹出 "Failed to start embedded python interpreter!" 错误框（已用正式版复现）。
    运行中 DLL/pyd 被占用删不掉，这个 zip 没被占用。只有重启 DSTCamp 才会重新解压。
    """
    global _bundle_damage_logged
    if not getattr(sys, "frozen", False) or (Path(sys._MEIPASS) / "base_library.zip").is_file():
        return False
    if not _bundle_damage_logged:
        _bundle_damage_logged = True
        logging.getLogger(__name__).warning("临时解压目录已被清理（缺 base_library.zip），停止启动 Worker 子进程：%s",
                                            sys._MEIPASS)
    return True


def exe_dir() -> Path:
    """返回可执行文件目录；源码运行时返回仓库根目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).parent.parent.parent


def tool_binary_dir() -> Path:
    """返回随包第三方工具目录：冻结版在 onefile 临时展开目录里，源码运行时在仓库根目录。

    不读 EXE 同级的 tools/：EXE 可能放在盘符根目录等公共位置，同级的 tools 是别的程序的。"""
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "tools"
    return Path(__file__).parent.parent.parent / "tools"


# runtime_tool_path 的进程内结果：(工具相对路径, 落地目录) → (压缩源, 源签名, 落地文件, 落地签名)。
# 解压加两次 SHA-256 每次约 0.2 秒，开服时每个世界都要取一次 frpc 路径，卡在界面线程上
_runtime_tool_memo: dict[tuple[str, str], tuple[Path, tuple[int, int], Path, tuple[int, int]]] = {}


def _file_signature(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_size, stat.st_mtime_ns


def _remembered_runtime_tool(key: tuple[str, str]) -> Path | None:
    """上次校验过的落地文件：压缩源和落地文件的大小、修改时间都没变时直接沿用，否则作废重新解压校验。
    落地文件被杀软隔离或删除时取不到签名，同样作废。"""
    entry = _runtime_tool_memo.get(key)
    if entry is None:
        return None
    packed, packed_sig, target, target_sig = entry
    if _file_signature(packed) == packed_sig and _file_signature(target) == target_sig:
        return target
    _runtime_tool_memo.pop(key, None)
    return None


def _remember_runtime_tool(key: tuple[str, str], packed: Path, target: Path) -> None:
    packed_sig, target_sig = _file_signature(packed), _file_signature(target)
    if packed_sig is not None and target_sig is not None:
        _runtime_tool_memo[key] = (packed, packed_sig, target, target_sig)


def runtime_tool_path(relative: str | Path) -> Path:
    """返回长驻子进程可用的工具路径。

    tools/ 中的可执行文件以 ``.xz`` 打包（比 gzip 小约 25%）：onefile 每次启动都会把 tools/ 解压到新的
    _MEI 临时目录，裸 exe（尤其 frp 被杀软归为 HackTool）每次启动都会被隔离。所以优先读 ``.xz`` 现场解压，
    按内容哈希落地到 data/runtime_tools（_MEI 目录随主程序退出回收，长驻进程不能用）；没有 ``.xz`` 才读裸文件。
    源码/ZIP 版的裸文件存在时直接使用（仓库只提交了 .xz，源码模式同样要解压）。
    不打进 EXE 的工具（登记在 tool_store.TOOLS）再找 data/tools 里已下载或导入的副本。
    """
    relative = Path(relative)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"工具路径必须相对 tools 目录：{relative}")
    source = tool_binary_dir() / relative
    xz_source = source.with_name(source.name + ".xz")
    bundled_root = Path(getattr(sys, "_MEIPASS", "")) / "tools"
    is_onefile_bundle = (
        getattr(sys, "frozen", False) and source.parent == bundled_root / relative.parent
    )
    if source.is_file() and not is_onefile_bundle:
        return source

    runtime_root = data_dir("runtime_tools")
    memo_key = (relative.as_posix(), str(runtime_root))
    remembered = _remembered_runtime_tool(memo_key)
    if remembered is not None:
        return remembered

    if xz_source.is_file():
        packed = xz_source
        data = lzma.decompress(xz_source.read_bytes())
    elif source.is_file():
        packed = source
        data = source.read_bytes()
    else:
        # 不打进 EXE 的工具：用已下载或导入的副本，都没有时返回不存在的路径，由调用方提示下载
        from dstools.shared.tool_store import find_stored, store_tool

        stored = find_stored(relative.as_posix() + ".xz") or find_stored(relative.as_posix())
        if stored is None:
            # 旧版随包时解压过的副本（落地规则同下）还在就沿用，升级后不必为它重新下载
            tool = store_tool(relative.as_posix() + ".xz")
            if tool is not None and tool.unpacked_sha256:
                previous = runtime_root / tool.unpacked_sha256[:16] / relative
                if previous.is_file() and hashlib.sha256(previous.read_bytes()).hexdigest() == tool.unpacked_sha256:
                    return previous
            return source
        packed = stored
        data = lzma.decompress(stored.read_bytes()) if stored.suffix == ".xz" else stored.read_bytes()

    source_digest = hashlib.sha256(data).hexdigest()
    target = runtime_root / source_digest[:16] / relative
    if (
        target.is_file()
        and hashlib.sha256(target.read_bytes()).hexdigest() == source_digest
    ):
        _remember_runtime_tool(memo_key, packed, target)
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    temporary.write_bytes(data)
    try:
        os.replace(temporary, target)
    except OSError:
        temporary.unlink(missing_ok=True)
        if not target.is_file():
            raise
    _remember_runtime_tool(memo_key, packed, target)
    return target


def default_cache_root_dir() -> Path:
    """返回不含用户覆盖值的默认缓存目录。"""
    return get_settings_dir() / "cache"


def _legacy_cache_root_dir() -> Path:
    """不含用户自定义位置的缓存根目录（默认位置，或旧版“缓存跟随 EXE”的 EXE 同级 cache）。"""
    from dstools.shared.app_settings import get_cache_use_exe_dir

    return exe_dir() / "cache" if get_cache_use_exe_dir() else default_cache_root_dir()


def cache_root_dir() -> Path:
    """返回缓存根目录，并兼容旧版“缓存跟随 EXE”设置。"""
    from dstools.shared.app_settings import get_cache_dir_override

    override = get_cache_dir_override()
    return override if override is not None else _legacy_cache_root_dir()


def path_is_ascii(path: str | Path) -> bool:
    """路径传给旧版 ktech 前必须能完整编码成 ASCII。"""
    try:
        str(path).encode("ascii")
    except UnicodeEncodeError:
        return False
    return True


def validate_cache_root(path: str | Path) -> str | None:
    """验证缓存目录能否存放并运行 ktools，通过返回 None，否则返回错误码（用 Python 宽字符 API 测试，不交给 ktech）。"""
    candidate = Path(path)
    if not candidate.is_absolute():
        return "not_absolute"
    if not path_is_ascii(candidate):
        return "non_ascii"
    probe = candidate / f".dstcamp-write-test-{secrets.token_hex(6)}"
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        probe.write_bytes(b"dstcamp")
        probe.unlink()
    except OSError:
        try:
            probe.unlink(missing_ok=True)
        except OSError:
            pass
        return "not_writable"
    return None


# 缓存根目录下本程序使用的全部子目录。缓存根目录可由用户改到任意位置（甚至盘符根目录），
# 「清理缓存目录」只删这里登记的子目录；新增缓存子目录须先登记，否则 cache_dir() 报错。
CACHE_SUBDIRS = frozenset({
    "character_icons", "connection_log", "console_log", "controller_glyphs", "frpc_log",
    "legacy_v1_read", "lobby_accel_mihomo", "mod_chs_translation", "mod_full_resolve",
    "mod_icons", "mod_sounds", "mod_versions", "modinfo_static", "runtime", "steamcmd", "vcredist",
    "world_mod_icons",
})

# 「清理缓存目录」跳过的子目录：steamcmd 里有 SteamCMD 通道专服实际使用的工坊 Mod（可达数 GB）
# 和登录状态，删了要重新下载、重新登录；它的 Mod 另由「SteamCMD Mod 清理」按条目删除。
CACHE_CLEAR_SKIPPED = frozenset({"steamcmd"})


def cache_dir(name: str) -> Path:
    """返回具名缓存子目录，但不主动创建；名字须已登记在 CACHE_SUBDIRS。"""
    if name not in CACHE_SUBDIRS:
        raise ValueError(f"未登记的缓存子目录：{name}")
    return cache_root_dir() / name


def _persistent_dir(kind: str, name: str, legacy_cache_name: str | None) -> Path:
    target = get_settings_dir() / kind / name
    if not legacy_cache_name or target.exists():
        return target
    # 只从 1.1.0 之前的旧缓存位置迁移：自定义缓存目录是之后才有的功能，那里同名的文件夹不是本程序的
    legacy = _legacy_cache_root_dir() / legacy_cache_name
    if not legacy.exists():
        return target
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(legacy), str(target))
    except OSError:
        # 迁移失败时保留旧目录，调用方仍可创建新位置。
        pass
    return target


def data_dir(name: str, *, legacy_cache_name: str | None = None) -> Path:
    """返回不可随缓存清理的应用数据目录，并迁移旧缓存位置。"""
    return _persistent_dir("data", name, legacy_cache_name)


def security_dir(name: str, *, legacy_cache_name: str | None = None) -> Path:
    """返回凭据与主机信任目录，并迁移旧缓存位置。"""
    return _persistent_dir("security", name, legacy_cache_name)
