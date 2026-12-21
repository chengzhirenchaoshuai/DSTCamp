"""不启动服务器重置世界：删掉各世界 save/session/ 下的会话，下次启动时游戏自动生成新世界。

依据游戏脚本：官方 c_regenerateworld() → WorldResetFromSim() → ShardIndex:Delete(cb, true) 只用
TheNet:DeleteSession() 删当前会话目录，保留 shardindex 里的世界选项、服务器信息和启用的 Mod；
开服时 LoadSlot() 发现 CheckWorldFile() 找不到会话文件就走 DoGenerateWorld()。
所以这里只删会话目录，shardindex（本地存档的世界设置与 Mod 都以它为准）和各配置文件一律不动。
会话目录里同时存着玩家存档，重置后玩家要重新选角色，这与官方重置一致。
默认所有世界一起删，与官方重置连带重新生成其它世界一致。
也可以只删某个从世界（如洞穴），效果同官方在该世界执行 c_regenerateshard()：已实测下次开服
这个世界重新生成、主世界原样，洞口与楼梯重新绑定。只开放从世界，单独重置主世界没有实测过。
保留地图时把留存的初始快照放回原会话（见 initial_map.py），开服直接载入，不重新生成。
调用方须确认这个存档的所有世界都已停止。
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterable
from pathlib import Path

from dstools.features.save_browser import initial_map
from dstools.shared.discovery import list_shards
from dstools.shared.shard_roles import find_master_dir


def _session_dir(shard_dir: Path) -> Path:
    return shard_dir / "save" / "session"


def shards_with_sessions(cluster_path: Path) -> list[str]:
    """有会话（已生成过世界）的世界目录名；为空说明没有可重置的世界。"""
    names = []
    for shard_dir in list_shards(Path(cluster_path)):
        session_dir = _session_dir(shard_dir)
        if session_dir.is_dir() and any(session_dir.iterdir()):
            names.append(shard_dir.name)
    return names


def shards_without_initial_map(cluster_path: Path) -> list[str]:
    """已生成过世界、但初始快照没留下来的世界目录名，重置时保留不了地图。"""
    with_sessions = set(shards_with_sessions(cluster_path))
    return [d.name for d in list_shards(Path(cluster_path))
            if d.name in with_sessions and not initial_map.has_initial_map(d)]


def master_shard_dir_name(cluster_path: Path) -> str:
    """主世界目录名（判定规则见 shared/shard_roles.py）；判定不出返回空字符串。"""
    master = find_master_dir(list_shards(Path(cluster_path)))
    return master.name if master is not None else ""


def reset_worlds(cluster_path: Path, only: Iterable[str] | None = None,
                 keep_map: bool = False) -> list[str]:
    """删除世界 save/session/ 下的全部会话，返回被重置的世界目录名。

    only 为 None 时重置所有世界，否则只重置其中列出的世界目录。
    keep_map 为 True 时放回各世界的初始快照；有一个世界取不到就报错，什么都不删。
    遇到目录联接（junction）直接报错不删，免得删到联接目标里的内容。"""
    wanted = None if only is None else set(only)
    maps = {}
    if keep_map:
        for name in shards_with_sessions(cluster_path):
            if wanted is None or name in wanted:
                maps[name] = initial_map.load(Path(cluster_path) / name)
        missing = [name for name, saved in maps.items() if saved is None]
        if missing:
            raise FileNotFoundError(f"没有初始快照，无法保留地图：{'、'.join(missing)}")
    reset = []
    for shard_dir in list_shards(Path(cluster_path)):
        if wanted is not None and shard_dir.name not in wanted:
            continue
        session_dir = _session_dir(shard_dir)
        if not session_dir.is_dir():
            continue
        entries = list(session_dir.iterdir())
        if not entries:
            continue
        for entry in entries:
            if os.path.isjunction(entry) or entry.is_symlink():
                raise OSError(f"会话目录里有链接，未删除：{entry}")
        for entry in entries:
            if entry.is_dir():
                shutil.rmtree(entry)
            else:
                entry.unlink()
        if shard_dir.name in maps:
            initial_map.put_back(shard_dir, *maps[shard_dir.name])
        reset.append(shard_dir.name)
    return reset
