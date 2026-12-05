"""自定义世界预设的「预设图标」选择行，供「保存为预设」与「编辑预设」窗口共用。

下拉第 0 项为"跟随世界设置"（按世界设置算出的风格，与游戏保存预设时一致），其后按 PLAYSTYLE_DEFS 顺序
列出各风格供手选。手选的风格写进 .wsp 的 playstyle，游戏读取时原样使用、不重算。
"""

from dstools.features.world import builtin_presets, user_presets
from dstools.features.world.icons import get_playstyle_icon_path
from dstools.i18n import t
from dstools.qt.icon_picker import IconPicker


def _auto_item(playstyle_id: str) -> tuple[str, object]:
    return (t("world.playstyle_auto", name=builtin_presets.playstyle_name(playstyle_id)),
            get_playstyle_icon_path(playstyle_id))


class PlaystylePicker(IconPicker):
    """chosen() 为手选的风格，跟随世界设置时为 None。"""

    def __init__(self, auto_playstyle: str, chosen: str | None = None, parent=None):
        choices = [(playstyle_id, builtin_presets.playstyle_name(playstyle_id), get_playstyle_icon_path(playstyle_id))
                   for playstyle_id in user_presets.PLAYSTYLE_IDS]
        super().__init__(t("world.playstyle_icon_label"), t("world.playstyle_icon_tip"), choices,
                         _auto_item(auto_playstyle), chosen, parent)

    def set_auto(self, playstyle_id: str) -> None:
        """世界设置变了，更新"跟随世界设置"项显示的风格。"""
        self.set_first(*_auto_item(playstyle_id))
