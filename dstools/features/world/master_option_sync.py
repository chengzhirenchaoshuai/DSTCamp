"""保存主世界设置时，把全部主世界选项同步到同一存档的其他世界，与游戏客户端开服时一致。

游戏客户端「创建游戏」开服时，ServerCreationScreen:Create 把世界 1 的全部主世界选项
（Customize.GetMasterOptions：masteroption，含 Mod 的）写进其他世界。按文件配置的专服没有这一步：
DSTCamp 只改主世界文件时，其他世界一直是旧值。其中带 master_sync 的项开服后由主世界下发
（shardnetworking.lua Shard_SyncWorldSettings），季节、昼夜在从世界由主世界驱动，但活动、
皮弗娄牛交配频率、起始物品、出生保护等各世界只看自己的设置：12-06 用户只在主世界打开万圣夜，
洞穴和其他世界都没有。

2026-12-06 离线隔离存档实测（专服存档与本地存档副本）：值写进洞穴后同一会话重开即生效；
只把键删掉不会恢复——载入时文件里的设置逐项合并进世界存档并随存档保存——所以主世界缺的项
按缺项时的实际取值显式写出，主世界自己缺的也补上，清掉存档里的残留。
"""

from dstools.features.mod.shardindex import ShardIndexError
from dstools.features.mod.sync import get_enabled_mod_ids
from dstools.features.world.builtin_presets import vanilla_option_default
from dstools.features.world.catalog_resolver import MASTER_ONLY_VANILLA_KEYS
from dstools.features.world.local_options import load_local_overrides, save_local_overrides, shard_index_path
from dstools.features.world.mod_settings import effective_initial_value, get_mod_world_settings
from dstools.features.world.reader import update_leveldata_overrides
from dstools.features.world.value_sets import typed_override_value
from dstools.shared.lua_parser import parse_lua_file


def master_option_values(overrides: dict, location: str, enabled_mod_ids=()) -> dict:
    """要同步的主世界选项取值：原版全部主世界选项，加已启用 Mod 的主世界专属设置。
    主世界有的原样照抄（保留数字等原类型）；缺的按游戏缺项时的实际取值补上。"""
    values = {key: overrides.get(key, vanilla_option_default(key)) for key in MASTER_ONLY_VANILLA_KEYS}
    for key, info in get_mod_world_settings(enabled_mod_ids, location, is_master_world=True).items():
        if not info.master_controlled or key in values:
            continue
        values[key] = overrides[key] if key in overrides else typed_override_value(
            effective_initial_value(info, location, new_world=False), info.values or [])
    return values


def sync_master_options(cluster, master, is_server: bool) -> list[str]:
    """按主世界已保存的设置更新存档里的全部世界（含主世界自己缺的项），返回实际改了的世界名。

    服务器存档写各世界 leveldataoverride.lua；本地存档写游戏真正读取的 save/shardindex，
    再同步 leveldataoverride.lua（有的话）。没有设置文件的世界跳过。"""
    raw = parse_lua_file(master.leveldata_path)
    overrides = (raw.get("overrides") or {}) if is_server else load_local_overrides(master.path)
    values = master_option_values(overrides, raw.get("location") or "forest", get_enabled_mod_ids(cluster))
    changed = []
    for shard in cluster.shards:
        try:
            if _sync_shard(shard, values, is_server):
                changed.append(shard.name)
        except (OSError, ValueError, ShardIndexError) as exc:
            # 主世界已经保存好了，标出是哪个世界同步失败
            raise ValueError(f"{shard.name}：{exc}") from exc
    return changed


def _sync_shard(shard, values: dict, is_server: bool) -> bool:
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
