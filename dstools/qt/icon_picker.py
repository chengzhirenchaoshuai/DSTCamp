"""带图标的下拉选择行：大图标预览 + 标签 + 下拉框。世界预设的「预设图标」与 Mod 配置集的「图标」共用。

下拉第 0 项是特殊项（世界预设为"跟随世界设置"，配置集为"无图标"），选中时 chosen() 为 None；
其后为各可选图标。
"""

from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QFontMetrics, QIcon, QPixmap
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QWidget

from dstools.qt.theme import theme

PREVIEW_ICON = 44  # 预览图标的逻辑尺寸
_COMBO_ICON = 24  # 下拉项里图标的逻辑尺寸

# 带图标的列表（世界预设、Mod 配置集）：与主题 QListWidget::item 的 padding（4px 6px）一致；_ITEM_EXTRA 为样式
# 自带的边框/焦点框余量（本机实测正常行高比字高加内边距多 3px）
_ITEM_PAD_Y = 4
_ITEM_PAD_X = 6
_ITEM_EXTRA = 3
_ITEM_ICON = 40  # 列表里图标的逻辑尺寸
_ITEM_ROW_EXTRA = 6  # 带图标的行再额外加高一些，图标上下不顶边


def setup_icon_list(widget: QListWidget) -> int:
    """给列表设好图标尺寸，返回显式行高（同时容纳文字与图标）。行高显式给出：用户真机上偶尔按不含样式表
    上下内边距的高度排版、却按含内边距的位置画字，字底被切掉、下一行压上来，本机复现不出。"""
    widget.setIconSize(QSize(_ITEM_ICON, _ITEM_ICON))
    metrics = QFontMetrics(widget.font())
    return max(metrics.height(), _ITEM_ICON) + 2 * _ITEM_PAD_Y + _ITEM_EXTRA + _ITEM_ROW_EXTRA


def add_icon_item(widget: QListWidget, text: str, icon: QIcon | None, row_height: int,
                  tooltip: str = "") -> QListWidgetItem:
    item = QListWidgetItem(text)
    width = QFontMetrics(widget.font()).horizontalAdvance(text) + 2 * _ITEM_PAD_X + _ITEM_EXTRA
    if icon is not None:
        item.setIcon(icon)
        width += _ITEM_ICON + _ITEM_PAD_X
    item.setToolTip(tooltip)
    item.setSizeHint(QSize(width, row_height))
    widget.addItem(item)
    return item


def selected_row(widget: QListWidget) -> int:
    """列表里选中的行，没有选中时为 -1。不用 currentRow：列表获得焦点时 Qt 会把第一行设为当前行但不选中，
    看起来没选却会被当成选了。"""
    items = widget.selectedItems()
    return widget.row(items[0]) if items else -1


def scaled_pixmap(path: Path | None, size: int, device_ratio: float) -> QPixmap | None:
    """按屏幕缩放比缩到物理像素的图标；没有图标时返回 None。"""
    if path is None:
        return None
    physical = max(1, round(size * device_ratio))
    pixmap = QPixmap(str(path)).scaled(physical, physical, Qt.AspectRatioMode.KeepAspectRatio,
                                       Qt.TransformationMode.SmoothTransformation)
    pixmap.setDevicePixelRatio(device_ratio)
    return pixmap


def _icon(path: Path | None) -> QIcon:
    return QIcon(str(path)) if path else QIcon()


class IconPicker(QWidget):
    """choices 为 [(id, 显示名, 图标路径)]；first 为第 0 项的 (显示名, 图标路径)。chosen 为初始选中的 id，
    不在 choices 里时选第 0 项。changed 在下拉选择变化时发出。"""

    changed = Signal()

    def __init__(self, label: str, tooltip: str, choices: list[tuple[str, str, Path | None]],
                 first: tuple[str, Path | None], chosen: str | None = None, parent=None):
        super().__init__(parent)
        self._paths = {choice_id: path for choice_id, _name, path in choices}
        self._first_path = first[1]
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._preview = QLabel()
        self._preview.setFixedSize(PREVIEW_ICON, PREVIEW_ICON)
        text = QLabel(label)
        text.setFont(theme.font("FONT_SIZE_BASE"))
        self._combo = QComboBox()
        self._combo.setObjectName("opaquePopup")
        self._combo.setIconSize(QSize(_COMBO_ICON, _COMBO_ICON))
        self._combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self._combo.setToolTip(tooltip)
        self._combo.addItem(_icon(first[1]), first[0], None)
        for choice_id, name, path in choices:
            self._combo.addItem(_icon(path), name, choice_id)
        index = self._combo.findData(chosen) if chosen in self._paths else 0
        self._combo.setCurrentIndex(max(0, index))
        self.initial_index = self._combo.currentIndex()
        self._combo.currentIndexChanged.connect(self._on_changed)
        layout.addWidget(self._preview)
        layout.addSpacing(6)
        layout.addWidget(text)
        layout.addWidget(self._combo)
        layout.addStretch()
        self._refresh()

    def set_first(self, name: str, path: Path | None) -> None:
        """更新第 0 项的显示名与图标（如世界设置变了，"跟随世界设置"对应的风格随之变）。"""
        self._first_path = path
        self._combo.setItemText(0, name)
        self._combo.setItemIcon(0, _icon(path))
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
        chosen = self.chosen()
        path = self._paths.get(chosen) if chosen else self._first_path
        pixmap = scaled_pixmap(path, PREVIEW_ICON, self.devicePixelRatioF())
        self._preview.setPixmap(pixmap if pixmap is not None else QPixmap())
