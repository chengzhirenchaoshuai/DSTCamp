"""自定义世界预设的「预设图标」选择行：大图标预览 + 下拉框，供「保存为预设」与「编辑预设」窗口共用。

下拉第 0 项为"跟随世界设置"（按世界设置算出的风格，与游戏保存预设时一致），其后按 PLAYSTYLE_DEFS 顺序
列出各风格供手选。手选的风格写进 .wsp 的 playstyle，游戏读取时原样使用、不重算。
"""

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QWidget

from dstools.features.world import builtin_presets, user_presets
from dstools.features.world.icons import get_playstyle_icon_path
from dstools.i18n import t
from dstools.qt.theme import theme

PREVIEW_ICON = 44  # 预览用游戏风格图标的逻辑尺寸
_COMBO_ICON = 24  # 下拉项里游戏风格图标的逻辑尺寸


def playstyle_pixmap(playstyle_id: str, size: int, device_ratio: float) -> QPixmap | None:
    """按屏幕缩放比缩到物理像素的游戏风格图标；没有图标时返回 None。"""
    path = get_playstyle_icon_path(playstyle_id)
    if path is None:
        return None
    physical = max(1, round(size * device_ratio))
    pixmap = QPixmap(str(path)).scaled(physical, physical, Qt.AspectRatioMode.KeepAspectRatio,
                                       Qt.TransformationMode.SmoothTransformation)
    pixmap.setDevicePixelRatio(device_ratio)
    return pixmap


def _icon(playstyle_id: str) -> QIcon:
    path = get_playstyle_icon_path(playstyle_id)
    return QIcon(str(path)) if path else QIcon()


class PlaystylePicker(QWidget):
    """changed 在下拉选择变化时发出。chosen() 为手选的风格，跟随世界设置时为 None。"""

    changed = Signal()

    def __init__(self, auto_playstyle: str, chosen: str | None = None, parent=None):
        super().__init__(parent)
        self._auto = auto_playstyle
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._preview = QLabel()
        self._preview.setFixedSize(PREVIEW_ICON, PREVIEW_ICON)
        label = QLabel(t("world.playstyle_icon_label"))
        label.setFont(theme.font("FONT_SIZE_BASE"))
        self._combo = QComboBox()
        self._combo.setObjectName("opaquePopup")
        self._combo.setIconSize(QSize(_COMBO_ICON, _COMBO_ICON))
        self._combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self._combo.setToolTip(t("world.playstyle_icon_tip"))
        self._combo.addItem("", None)
        for playstyle_id in user_presets.PLAYSTYLE_IDS:
            self._combo.addItem(_icon(playstyle_id), builtin_presets.playstyle_name(playstyle_id), playstyle_id)
        index = self._combo.findData(chosen) if chosen in user_presets.PLAYSTYLE_IDS else 0
        self._combo.setCurrentIndex(max(0, index))
        self.initial_index = self._combo.currentIndex()
        self._combo.currentIndexChanged.connect(self._on_changed)
        layout.addWidget(self._preview)
        layout.addSpacing(6)
        layout.addWidget(label)
        layout.addWidget(self._combo)
        layout.addStretch()
        self._refresh()

    def set_auto(self, playstyle_id: str) -> None:
        """世界设置变了，更新"跟随世界设置"项显示的风格。"""
        self._auto = playstyle_id
        self._refresh()

    def chosen(self) -> str | None:
        return self._combo.currentData()

    def is_modified(self) -> bool:
        return self._combo.currentIndex() != self.initial_index

    def showEvent(self, event) -> None:
        # 构造时可能还不知道在哪块屏幕上，显示时按实际缩放比重画预览
        super().showEvent(event)
        self._refresh()

    def _on_changed(self, _index: int) -> None:
        self._refresh()
        self.changed.emit()

    def _refresh(self) -> None:
        self._combo.setItemText(0, t("world.playstyle_auto", name=builtin_presets.playstyle_name(self._auto)))
        self._combo.setItemIcon(0, _icon(self._auto))
        pixmap = playstyle_pixmap(self.chosen() or self._auto, PREVIEW_ICON, self.devicePixelRatioF())
        self._preview.setPixmap(pixmap if pixmap is not None else QPixmap())
