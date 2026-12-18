"""已核对的 Mod 世界类型及其创建界面行为。

官方创建界面只有 ``Master/forest`` 与 ``Caves/cave`` 两个槽位，Mod 可注册新 location 或在
``modservercreationmain.lua`` 中改写候选与默认值。只登记已从真实 Mod 源码核对过的行为，不执行 Mod Lua。
"""

import copy
from dataclasses import dataclass

from dstools.i18n import t


FOREST_LOCATION = "forest"
CAVE_LOCATION = "cave"
PORKLAND_LOCATION = "porkland"
SHIPWRECKED_LOCATION = "shipwrecked"
VOLCANO_LOCATION = "volcanoworld"

CHERRY_FOREST_MOD_ID = "1289779251"
PORKLAND_MOD_ID = "3322803908"
IA_CORE_MOD_ID = "3435352667"
IA_SHIPWRECKED_MOD_ID = "1467214795"
PORKLAND_PATCH_MOD_ID = "3330056551"
# 三界同行 · 四模组独立补丁：四个原 Mod 分别启用，补丁只做兼容与扩展，不注册世界设置
THREE_WORLDS_PATCH_MOD_ID = "3826855460"
# Mod -> 已核对的硬依赖（取自各自 modinfo.lua 的 mod_dependencies）。游戏只在建房界面的模组页
# 自动勾选依赖，专服只按 modoverrides 加载，所以写配置时必须一并启用。
# 依赖列表写全（含间接依赖），补丁排在前面，界面补依赖时只问一次
MOD_HARD_DEPENDENCIES: dict[str, tuple[str, ...]] = {
    THREE_WORLDS_PATCH_MOD_ID: (IA_CORE_MOD_ID, IA_SHIPWRECKED_MOD_ID, PORKLAND_MOD_ID, PORKLAND_PATCH_MOD_ID),
    IA_SHIPWRECKED_MOD_ID: (IA_CORE_MOD_ID,),
}
# 依赖提示里显示的 Mod 名称
DEPENDENCY_MOD_NAMES = {
    IA_CORE_MOD_ID: "岛屿冒险 - 核心",
    IA_SHIPWRECKED_MOD_ID: "岛屿冒险 - 海难",
    PORKLAND_MOD_ID: "云霄国度",
    PORKLAND_PATCH_MOD_ID: "云霄国度补丁",
    THREE_WORLDS_PATCH_MOD_ID: "三界同行 · 四模组独立补丁",
}
ALL_MOD_LOCATIONS = (
    FOREST_LOCATION, CAVE_LOCATION, SHIPWRECKED_LOCATION, VOLCANO_LOCATION, PORKLAND_LOCATION,
)
# 三界同行补丁的专服五分片：(目录名, location, 分片 ID, 额外 overrides)。
# 分片 ID 固定，"世界分组暂停"按它配对（森林+洞穴、海难+火山、猪镇；见补丁 twpatch/groups.lua）；Master 无 ID。
# 海难的 volcanoisland：IA postinit/map/levels/shipwrecked.lua 判断 ``~= "none"`` 才加火山岛，
# 缺 key 也会生成。海难的默认取值已是 "none"，这里仍显式写上：有独立火山分片时火山岛必须禁用，
# 不随默认值变化。
THREE_WORLDS_SHARD_LAYOUT = (
    ("Master", FOREST_LOCATION, None, {}),
    ("Shipwrecked", SHIPWRECKED_LOCATION, 2, {"volcanoisland": "none"}),
    ("Porkland", PORKLAND_LOCATION, 3, {}),
    ("Caves", CAVE_LOCATION, 4, {}),
    ("Volcano", VOLCANO_LOCATION, 5, {}),
)

MASTER_SHARD = "Master"
CAVES_SHARD = "Caves"


@dataclass(frozen=True)
class WorldLocationDefinition:
    """一个可写入 ``leveldataoverride.lua`` 的世界 location。"""

    location: str
    name_zh: str
    name_en: str
    description_zh: str
    description_en: str
    default_preset_id: str
    required_mod_ids: frozenset[str] = frozenset()

    def name(self, language: str = "zh") -> str:
        return self.name_en if language == "en" else self.name_zh

    def description(self, language: str = "zh") -> str:
        return self.description_en if language == "en" else self.description_zh


LOCATION_DEFINITIONS: dict[str, WorldLocationDefinition] = {
    FOREST_LOCATION: WorldLocationDefinition(
        FOREST_LOCATION,
        "森林",
        "Forest",
        "一个荒凉的森林。\n（推荐搭配洞穴或海难！）",
        "A desolate forest.\n(Recommended with Caves or Shipwrecked.)",
        "SURVIVAL_TOGETHER",
    ),
    CAVE_LOCATION: WorldLocationDefinition(
        CAVE_LOCATION,
        "洞穴",
        "Caves",
        "一个庞大的洞穴。\n（推荐搭配森林！）",
        "A vast cave.\n(Recommended with Forest.)",
        "DST_CAVE",
    ),
    SHIPWRECKED_LOCATION: WorldLocationDefinition(
        SHIPWRECKED_LOCATION,
        "海难",
        "Shipwrecked",
        "一个热带天堂？\n（推荐与火山或森林搭配！）",
        "A tropical paradise?\n(Recommended with Volcano or Forest.)",
        "SURVIVAL_SHIPWRECKED_CLASSIC",
        frozenset({IA_CORE_MOD_ID, IA_SHIPWRECKED_MOD_ID}),
    ),
    VOLCANO_LOCATION: WorldLocationDefinition(
        VOLCANO_LOCATION,
        "火山",
        "Volcano",
        "热带火山的内部。\n（推荐与海难搭配！）",
        "Inside a tropical volcano.\n(Recommended with Shipwrecked.)",
        "SURVIVAL_VOLCANO_CLASSIC",
        frozenset({IA_CORE_MOD_ID, IA_SHIPWRECKED_MOD_ID}),
    ),
    PORKLAND_LOCATION: WorldLocationDefinition(
        PORKLAND_LOCATION,
        "猪镇",
        "Porkland",
        "一片极其危险的丛林？",
        "An extremely dangerous jungle?",
        "PORKLAND_DEFAULT",
        frozenset({PORKLAND_MOD_ID}),
    ),
}


# 原版森林/洞穴：本体 map/levels.lua 的 GetDataForLevelID = MergeMapsDeep(map/locations.lua 的 AddLocation,
# map/levels/forest.lua、caves.lua 的 AddLevel)，再经 map/level.lua 的 Level() 补齐 hideminimap 等默认字段。
# 没找到游戏生成的森林+洞穴存档时用作兜底；关卡预设的 overrides 为空，其余选项缺省时游戏按 customize.lua 默认值处理。
_SURVIVAL_TOGETHER_RANDOM_SET_PIECES = [
    "Sculptures_2", "Sculptures_3", "Sculptures_4", "Sculptures_5",
    "Chessy_1", "Chessy_2", "Chessy_3", "Chessy_4", "Chessy_5", "Chessy_6",
    "Maxwell1", "Maxwell2", "Maxwell3", "Maxwell4", "Maxwell6", "Maxwell7",
    "Warzone_1", "Warzone_2", "Warzone_3",
]

# 取自 Island Adventures 1467214795 源码（sw_locations.lua、levels/shipwrecked.lua、levels/volcano.lua）。
# 官方创建界面会把 AddLocation 默认值合并进 AddWorldGenLevel 再写 leveldataoverride.lua，不能只写空 overrides
_CREATION_LEVEL_DATA: dict[str, dict[str, object]] = {
    FOREST_LOCATION: {
        "version": 4,
        "hideminimap": False,
        "min_playlist_position": 0,
        "max_playlist_position": 999,
        "override_level_string": False,
        "substitutes": {},
        "required_setpieces": ["Sculptures_1", "Maxwell5"],
        "numrandom_set_pieces": 4,
        "random_set_pieces": _SURVIVAL_TOGETHER_RANDOM_SET_PIECES,
        "required_prefabs": ["multiplayer_portal"],
        "overrides": {
            "start_location": "default",
            "season_start": "default",
            "world_size": "default",
            "task_set": "default",
            "layout_mode": "LinkNodesByKeys",
            "wormhole_prefab": "wormhole",
            "roads": "default",
            "keep_disconnected_tiles": True,
            "no_wormholes_to_disconnected_tiles": True,
            "no_joining_islands": True,
            "has_ocean": True,
        },
    },
    CAVE_LOCATION: {
        "version": 4,
        "hideminimap": False,
        "min_playlist_position": 0,
        "max_playlist_position": 999,
        "override_level_string": False,
        "substitutes": {},
        "numrandom_set_pieces": 0,
        "background_node_range": [0, 1],
        "required_prefabs": ["multiplayer_portal"],
        "overrides": {
            "task_set": "cave_default",
            "start_location": "caves",
            "season_start": "default",
            "world_size": "default",
            "layout_mode": "RestrictNodesByKey",
            "wormhole_prefab": "tentacle_pillar",
            "roads": "never",
        },
    },
    SHIPWRECKED_LOCATION: {
        "version": 4,
        "hideminimap": False,
        "min_playlist_position": 0,
        "max_playlist_position": 999,
        "override_level_string": False,
        "numrandom_set_pieces": 0,
        "random_set_pieces": [],
        "background_node_range": [0, 2],
        "required_prefabs": ["multiplayer_portal"],
        "overrides": {
            "start_location": "shipwrecked_default",
            "season_start": "default",
            "world_size": "default",
            "task_set": "shipwrecked",
            "layout_mode": "LinkNodesByKeys",
            "keep_disconnected_tiles": True,
            "has_ocean": True,
            "clocktype": "tropical",
            "poi": "never",
            "dst_boats": "none",
            "ia_boats": "always",
            "ia_drowning": "always",
            # 游戏建服把所有选项连同默认值写进 leveldataoverride，火山岛选项默认 "none"；缺这个 key
            # 时 IA 会生成火山岛（只判断 ~= "none"），所以要显式写上，与游戏新建的世界一致
            "volcanoisland": "none",
        },
    },
    VOLCANO_LOCATION: {
        "version": 4,
        "hideminimap": False,
        "min_playlist_position": 0,
        "max_playlist_position": 999,
        "override_level_string": False,
        "numrandom_set_pieces": 0,
        "random_set_pieces": [],
        "background_node_range": [0, 0],
        "required_prefabs": ["multiplayer_portal"],
        "overrides": {
            "start_location": "volcano_default",
            "season_start": "default",
            "world_size": "small",
            "task_set": "volcano",
            "layout_mode": "LinkNodesByKeys",
            "keep_disconnected_tiles": True,
            "has_ocean": False,
            "clocktype": "tropical",
            "boons": "never",
            "poi": "never",
            "traps": "never",
            "prefabswaps_start": "classic",
            "grassgekkos": "never",
            "dst_boats": "none",
            "ia_boats": "always",
            "ia_drowning": "always",
        },
    },
    # 取自 Above the Clouds 3322803908 源码：
    # 本体 levels.lua 的 GetDataForLevelID = MergeMapsDeep(locations/porkland.lua 的 AddLocation,
    # levels/porkland.lua 的 AddLevel)，关卡预设覆盖地点默认值（如 no_joining_islands=false）。
    # 只写 id 不写 overrides 时游戏不会按预设补全，世界生成报 "Must specify the task set for a level!"（实测）。
    PORKLAND_LOCATION: {
        "version": 4,
        "hideminimap": False,
        "min_playlist_position": 0,
        "max_playlist_position": 999,
        "override_level_string": False,
        "numrandom_set_pieces": 0,
        "random_set_pieces": [],
        "background_node_range": [0, 1],
        "required_prefabs": ["multiplayer_portal"],
        "overrides": {
            "start_location": "PorkLandStart",
            "task_set": "porkland",
            "season_start": "default",
            "world_size": "default",
            "layout_mode": "RestrictNodesByKey",
            "wormhole_prefab": "wormhole",
            "roads": "never",
            "keep_disconnected_tiles": True,
            "no_wormholes_to_disconnected_tiles": True,
            "no_joining_islands": False,
            "has_ocean": True,
            "prefabswaps_start": "classic",
            "spawnmode": "fixed",
            "specialevent": "none",
            "grassgekkos": "never",
            "branching": "least",
            "frograin": "never",
            "wildfires": "never",
            "deerclops": "never",
            "bearger": "never",
            "deciduousmonster": "never",
            "perd": "never",
            "penguins": "never",
            "hunt": "never",
            "pl_clocktype": "plateau",
        },
    },
}


def get_verified_creation_level_data(location: str) -> dict[str, object]:
    """返回已从游戏本体或真实 Mod 源码核对过的创建数据副本。"""
    return copy.deepcopy(_CREATION_LEVEL_DATA.get(location, {}))


@dataclass(frozen=True)
class WorldLocationProfile:
    """一组已启用 Mod 对两个官方分片槽位产生的最终约束。"""

    enabled_mod_ids: frozenset[str]
    effective_mod_ids: frozenset[str]
    master_locations: tuple[str, ...]
    caves_locations: tuple[str, ...]
    default_master: str
    default_caves: str
    warnings: tuple[str, ...] = ()

    def available_locations(self, shard: str) -> tuple[str, ...]:
        if shard == MASTER_SHARD:
            return self.master_locations
        if shard == CAVES_SHARD:
            return self.caves_locations
        raise ValueError(f"未知世界分片: {shard}")

    def default_location(self, shard: str) -> str:
        if shard == MASTER_SHARD:
            return self.default_master
        if shard == CAVES_SHARD:
            return self.default_caves
        raise ValueError(f"未知世界分片: {shard}")


def normalize_mod_ids(mod_ids) -> frozenset[str]:
    """统一 workshop id，兼容 ``workshop-123`` 与 ``123`` 两种形式。"""
    return frozenset(str(value).removeprefix("workshop-") for value in mod_ids)


def find_mod_key(mod_ids, mod_id: str) -> str | None:
    """在映射或 ID 集合中找到指定 Mod 的实际键名（``workshop-<id>`` 或纯数字），依赖联动须保留调用方的真实键名。"""
    target = str(mod_id).removeprefix("workshop-")
    return next(
        (str(value) for value in mod_ids
         if str(value).removeprefix("workshop-") == target),
        None,
    )


def with_required_dependencies(mod_ids) -> frozenset[str]:
    """返回加入已验证硬依赖后的 Mod 集合，不修改调用方容器。"""
    normalized = set(normalize_mod_ids(mod_ids))
    for mod_id in tuple(normalized):
        normalized.update(MOD_HARD_DEPENDENCIES.get(mod_id, ()))
    return frozenset(normalized)


def dependent_mod_ids(mod_id: str) -> tuple[str, ...]:
    """硬依赖 ``mod_id`` 的 Mod，关闭它时这些 Mod 也要一起关闭。"""
    target = str(mod_id).removeprefix("workshop-")
    return tuple(child for child, deps in MOD_HARD_DEPENDENCIES.items() if target in deps)


def dependency_label(mod_ids, with_id: bool = True) -> str:
    """依赖提示里的 Mod 列表，如 ``岛屿冒险 - 核心 (3435352667)、云霄国度 (3322803908)``。"""
    names = []
    for mod_id in mod_ids:
        mod_id = str(mod_id).removeprefix("workshop-")
        name = DEPENDENCY_MOD_NAMES.get(mod_id, mod_id)
        names.append(f"{name} ({mod_id})" if with_id and name != mod_id else name)
    return "、".join(names)


def three_worlds_layout_available(mod_ids) -> bool:
    """启用了三界同行补丁时，创建向导提供专服五分片布局。"""
    return THREE_WORLDS_PATCH_MOD_ID in normalize_mod_ids(mod_ids)




def resolve_world_location_profile(enabled_mod_ids) -> WorldLocationProfile:
    """按真实前端源码解析两个分片的候选 location 和新建默认值。"""
    selected = normalize_mod_ids(enabled_mod_ids)
    effective = with_required_dependencies(selected)
    warnings: list[str] = []

    if THREE_WORLDS_PATCH_MOD_ID in effective:
        # 新补丁接管岛屿冒险与云霄国度的兼容，并打开云霄国度的世界类型切换，两个槽位放开全部世界
        return WorldLocationProfile(
            selected,
            effective,
            ALL_MOD_LOCATIONS,
            ALL_MOD_LOCATIONS,
            FOREST_LOCATION,
            CAVE_LOCATION,
        )

    if PORKLAND_MOD_ID in effective and IA_CORE_MOD_ID in effective:
        # 两者都改选择世界界面，不装补丁同时启用的结果未经真机验证；创建时据此拦下（creation.CreationBlocked）
        warnings.append(t("world.combo_needs_three_worlds_patch",
                          patch=dependency_label((THREE_WORLDS_PATCH_MOD_ID,))))

    if IA_SHIPWRECKED_MOD_ID in effective:
        island_locations = (
            FOREST_LOCATION,
            CAVE_LOCATION,
            SHIPWRECKED_LOCATION,
            VOLCANO_LOCATION,
        )
        return WorldLocationProfile(
            selected,
            effective,
            island_locations,
            island_locations,
            SHIPWRECKED_LOCATION,
            VOLCANO_LOCATION,
            tuple(warnings),
        )

    if IA_CORE_MOD_ID in effective:
        core_locations = (FOREST_LOCATION, CAVE_LOCATION)
        return WorldLocationProfile(
            selected,
            effective,
            core_locations,
            core_locations,
            FOREST_LOCATION,
            CAVE_LOCATION,
            tuple(warnings),
        )

    if PORKLAND_MOD_ID in effective:
        return WorldLocationProfile(
            selected,
            effective,
            (PORKLAND_LOCATION,),
            (CAVE_LOCATION,),
            PORKLAND_LOCATION,
            CAVE_LOCATION,
        )

    return WorldLocationProfile(
        selected,
        effective,
        (FOREST_LOCATION,),
        (CAVE_LOCATION,),
        FOREST_LOCATION,
        CAVE_LOCATION,
    )


def get_location_definition(location: str) -> WorldLocationDefinition:
    try:
        return LOCATION_DEFINITIONS[location]
    except KeyError as exc:
        raise ValueError(f"不支持的世界类型: {location}") from exc


def location_requirements_met(location: str, enabled_mod_ids) -> bool:
    definition = get_location_definition(location)
    return definition.required_mod_ids.issubset(normalize_mod_ids(enabled_mod_ids))
