"""Mod 配置集可选的图标：取自游戏制作栏分类图标（images/crafting_menu_icons 图集的 filter_*.tex），
缩到 128px 放在 ``icons/ui/mod_preset_<id>.png``。显示名在 i18n 的 ``preset.icon_<id>``。

配置集是 DSTCamp 自己的数据，图标只在「载入配置集」列表里显示，游戏不读。
"""

from pathlib import Path

from dstools.shared.resource_paths import bundled_resource_dir

# 下拉里的顺序；id 存进配置集，改名会让旧配置集丢图标，只增不改
PRESET_ICON_IDS = (
    "modded", "favorites", "tool", "weapon", "health", "cooking", "gardening",
    "structure", "containers", "science", "sailing", "skull", "events", "cosmetic",
)

_ICON_DIR = bundled_resource_dir() / "icons" / "ui"


def get_preset_icon_path(icon_id: str) -> Path | None:
    """没登记的 id（如更新版本写的新图标）或文件缺失时返回 None。"""
    if icon_id not in PRESET_ICON_IDS:
        return None
    path = _ICON_DIR / f"mod_preset_{icon_id}.png"
    return path if path.exists() else None
