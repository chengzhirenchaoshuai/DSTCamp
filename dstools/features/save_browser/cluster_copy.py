"""本地存档与服务器存档互相复制：整个 cluster 文件夹复制成一份新的，原存档不动。

``-cluster`` 指向的文件夹名可以是任意字符串（已查官方命令行文档与社区工具），不强制
``Cluster_<数字>``；名称校验见 shared/cluster_names.py。

复制为本地存档的依据（游戏脚本 shardsaveindex.lua、servercreationscreen.lua、networking.lua）：
- 本地存档按数字编号管理，文件夹固定叫 ``Cluster_<编号>``，世界固定是 Master 和 Caves。
- 房间设置、世界设置、Mod、角色文件夹是否混淆编码（encode_user_path）都取自 Master 的 shardindex，专服每次启动
  会把这些写进去，格式与客户端相同；开存档时客户端再据此重写 cluster.ini、leveldataoverride.lua、modoverrides.lua。
  所以上次开服之后才改、还没开过服的房间和世界设置带不过去；Mod 在复制时按 modoverrides.lua 写进 shardindex。
"""

import secrets
import shutil
from pathlib import Path

from dstools.features.mod.manager import load_mod_overrides, save_mod_overrides
from dstools.features.local_service.save_integrity import read_session_id
from dstools.features.mod.shardindex import (
    PROXY_MOD_NAMES, load_shardindex_mods, save_shardindex_mods, shardindex_path, unproxy_mods,
)
from dstools.i18n import t
from dstools.shared import app_settings
from dstools.shared.token_manager import is_valid_token, read_token, write_token


def suggest_new_cluster_name(klei_root: Path, preferred: str) -> str:
    """默认名：优先沿用本地存档文件夹名，被占用则取第一个空闲的 Cluster_N（用户可再修改）。"""
    existing = set()
    if klei_root.exists():
        existing = {p.name for p in klei_root.iterdir() if p.is_dir()}
    if preferred and preferred not in existing:
        return preferred
    n = 1
    while f"Cluster_{n}" in existing:
        n += 1
    return f"Cluster_{n}"


def copy_local_cluster_to_server(local_cluster_path: Path, klei_root: Path,
                                  new_name: str, on_log=None) -> Path:
    """把 local_cluster_path 整个复制到 klei_root/new_name，逐个顶层条目复制并输出进度。

    调用前须已校验名称；这里仍再确认目标不存在，防止覆盖。出错不回滚，异常原样抛出。
    """
    def log(line: str) -> None:
        if on_log:
            on_log(line)

    dest = klei_root / new_name
    if dest.exists():
        raise FileExistsError(t("copy.dest_exists", dest=dest))

    dest.mkdir(parents=True)
    log(t("copy.created_dest", dest=dest))
    for entry in sorted(local_cluster_path.iterdir()):
        target = dest / entry.name
        if entry.is_dir():
            log(t("copy.copying_dir", name=entry.name))
            shutil.copytree(entry, target)
        else:
            log(t("copy.copying_file", name=entry.name))
            shutil.copy2(entry, target)

    # 游戏写的 modoverrides.lua 用本体工坊名；旧版 DSTCamp 的 Mod 页曾把 shardindex 里的代理名原样同步进来，
    # 专服不认代理名，会静默跳过这些 Mod，这里换回本体名（见 shardindex.PROXY_MOD_NAMES）
    for overrides_path in sorted(dest.glob("*/modoverrides.lua")):
        overrides = load_mod_overrides(overrides_path)
        if any(key in PROXY_MOD_NAMES for key in overrides.mods):
            overrides.mods = unproxy_mods(overrides.mods)
            save_mod_overrides(overrides)
            log(t("copy.proxy_mods_renamed", name=overrides_path.parent.name))

    # 本地存档通常没有令牌：全局令牌池非空时自动填第一个。按 is_valid_token() 判断而不是文件是否存在
    # （可能有内容为空的 cluster_token.txt）
    token_path = dest / "cluster_token.txt"
    if not is_valid_token(read_token(token_path)):
        pool = app_settings.get_global_tokens()
        if pool:
            write_token(token_path, pool[0])
            log(t("copy.token_assigned"))

    log(t("copy.done"))
    return dest


# 本地存档支持的世界组合（shardsaveindex.lua 的 SHARD_NAMES）
_LOCAL_SHARD_SETS = ({"Master"}, {"Master", "Caves"})
# 只对专服有用的文件：令牌不外传；开本地存档的人自动是管理员，名单里又多是专服上的玩家
_SERVER_ONLY_FILES = {"cluster_token.txt", "adminlist.txt", "blocklist.txt", "whitelist.txt"}

LOCAL_COPY_BAD_SHARDS = "shards"      # 世界文件夹不是 Master / Master + Caves
LOCAL_COPY_NO_WORLD = "no_world"      # 有世界还没生成过（没开过服，或存档索引读不出）


def local_copy_blocker(shard_paths: list[Path]) -> str:
    """服务器存档不能复制为本地存档的原因（LOCAL_COPY_*），可以复制时返回空串。"""
    if {path.name for path in shard_paths} not in _LOCAL_SHARD_SETS:
        return LOCAL_COPY_BAD_SHARDS
    for path in shard_paths:
        session_id = read_session_id(path)
        if not session_id or not (path / "save" / "session" / session_id).is_dir():
            return LOCAL_COPY_NO_WORLD
    return ""


MAX_LOCAL_SLOT = 99999  # 再大是云存档的编号（constants.lua 的 CLOUD_SAVES_SAVE_OFFSET）


def local_cluster_dir(account_dir: Path, slot: int) -> Path:
    return account_dir / f"Cluster_{slot}"


def next_local_slot(account_dir: Path) -> int:
    """账号目录下最小的空闲存档编号（同名文件或目录存在都算占用）。"""
    slot = 1
    while local_cluster_dir(account_dir, slot).exists():
        slot += 1
    return slot


def copy_server_cluster_to_local(server_cluster_path: Path, account_dir: Path, slot: int, on_log=None) -> Path:
    """把服务器存档复制成账号目录下新的 Cluster_<slot>，返回新存档路径；编号已被占用时报错，不覆盖；调用前须确认专服没在运行、local_copy_blocker 为空。

    先复制到临时目录、全部处理好再改名，游戏和本程序都不会看到复制到一半的存档；出错时删掉临时目录，异常原样抛出。"""
    def log(line: str) -> None:
        if on_log:
            on_log(line)

    dest = local_cluster_dir(account_dir, slot)
    if dest.exists():
        raise FileExistsError(t("copy.dest_exists", dest=dest))
    staging = account_dir / f"dstcamp_copying_{secrets.token_hex(4)}"
    staging.mkdir()
    try:
        # cluster.ini 最后复制：没有它的目录不会被当成存档
        entries = sorted(server_cluster_path.iterdir(), key=lambda p: (p.name == "cluster.ini", p.name))
        for entry in entries:
            if entry.is_dir():
                log(t("copy.copying_dir", name=entry.name))
                shutil.copytree(entry, staging / entry.name)
            elif entry.name.lower() not in _SERVER_ONLY_FILES:
                log(t("copy.copying_file", name=entry.name))
                shutil.copy2(entry, staging / entry.name)
        _sync_mods_to_shardindex(staging, log)
        staging.rename(dest)  # Windows 上目标已存在会报错，不会覆盖
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    log(t("copy.local_done", dest=dest))
    return dest


def _sync_mods_to_shardindex(cluster_path: Path, log) -> None:
    """游戏打开本地存档时只认 Master shardindex 里的 Mod：上次开服后改过 modoverrides.lua 的在这里带过去。"""
    overrides_path = cluster_path / "Master" / "modoverrides.lua"
    if not overrides_path.is_file():
        return
    index_path = shardindex_path(cluster_path)
    mods = unproxy_mods(load_mod_overrides(overrides_path).mods)
    if mods != load_shardindex_mods(index_path):
        save_shardindex_mods(index_path, mods)
        log(t("copy.local_mods_synced"))
    if any(entry.enabled for entry in mods.values()):
        log(t("copy.local_mods_hint"))
