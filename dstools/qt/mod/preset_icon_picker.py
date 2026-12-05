"""Mod 配置集的「图标」选择行，供「保存为配置集」与「编辑配置集」窗口共用；第 0 项为"无图标"。"""

from PySide6.QtGui import QIcon

from dstools.features.mod.preset_icons import PRESET_ICON_IDS, get_preset_icon_path
from dstools.i18n import t
from dstools.qt.icon_picker import IconPicker


def preset_list_icon(icon_id: str) -> QIcon | None:
    """「载入配置集」列表项用的图标；没设或认不出时返回 None。"""
    path = get_preset_icon_path(icon_id)
    return QIcon(str(path)) if path else None


class PresetIconPicker(IconPicker):
    """chosen() 为选中的图标 id，无图标时为 None。"""

    def __init__(self, chosen: str = "", parent=None):
        choices = [(icon_id, t(f"preset.icon_{icon_id}"), get_preset_icon_path(icon_id)) for icon_id in PRESET_ICON_IDS]
        super().__init__(t("preset.icon_label"), t("preset.icon_tip"), choices, (t("preset.icon_none"), None),
                         chosen or None, parent)
