"""保存主世界设置时，把活动设置（specialevent 与各项额外活动）同步到同一存档的其他世界。

游戏的活动选项是 master_controlled：建档界面只在主世界显示，只把 specialevent 复制给其他世界
（customizationtab.lua CollectOptions），运行时各世界只认自己的设置、不互相同步。所以只在主世界打开
万圣夜时，洞穴和其他世界都没有（12-06 用户反馈）。

2026-12-06 离线隔离存档实测：值复制进洞穴后同一会话重开即生效；只把键删掉不会关闭——载入时
文件里的设置逐项合并进世界存档并随存档保存——必须显式写 "default"。所以主世界缺的项按 "default" 同步，
主世界自己缺的也补上，清掉存档里的残留。
"""

from dstools.features.mod.shardindex import ShardIndexError
from dstools.features.world.categories import FOREST_RULES_DICT
from dstools.features.world.local_options import load_local_overrides, save_local_overrides, shard_index_path
from dstools.features.world.reader import update_leveldata_overrides
from dstools.shared.lua_parser import parse_lua_file

EVENT_KEYS = ("specialevent",) + tuple(
    key for key, (category, _names) in FOREST_RULES_DICT.items() if category == "events")


def event_values(overrides: dict) -> dict[str, str]:
    """主世界 overrides 里的活动取值；缺的项按游戏默认 "default"。"""
    return {key: overrides.get(key, "default") for key in EVENT_KEYS}


def sync_events(cluster, master, is_server: bool) -> list[str]:
    """按主世界已保存的活动设置更新存档里的全部世界（含主世界自己缺的项），返回实际改了的世界名。

    服务器存档写各世界 leveldataoverride.lua；本地存档写游戏真正读取的 save/shardindex，
    再同步 leveldataoverride.lua（有的话）。没有设置文件的世界跳过。"""
    if is_server:
        values = event_values(parse_lua_file(master.leveldata_path).get("overrides") or {})
    else:
        values = event_values(load_local_overrides(master.path))
    changed = []
    for shard in cluster.shards:
        try:
            if _sync_shard(shard, values, is_server):
                changed.append(shard.name)
        except (OSError, ValueError, ShardIndexError) as exc:
            # 主世界已经保存好了，标出是哪个世界同步失败
            raise ValueError(f"{shard.name}：{exc}") from exc
    return changed


def _sync_shard(shard, values: dict[str, str], is_server: bool) -> bool:
    changed = False
    if not is_server and shard_index_path(shard.path).is_file():
        overrides = load_local_overrides(shard.path)
        if any(overrides.get(key) != value for key, value in values.items()):
            save_local_overrides(shard.path, {**overrides, **values})
            changed = True
    path = shard.leveldata_path
    if path is not None and path.is_file():
        changed = update_leveldata_overrides(path, values) or changed
    return changed
