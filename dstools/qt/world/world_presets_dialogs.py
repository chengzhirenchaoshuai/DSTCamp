"""世界设置页的"保存为预设"与"套用预设"弹窗：读写游戏自己的自定义世界预设（features/world/user_presets.py）；
以及套用游戏自带选项预设的弹窗（features/world/builtin_presets.py）。"""

from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QFontMetrics, QIcon
from PySide6.QtWidgets import QLineEdit, QListWidget, QListWidgetItem, QPushButton

from dstools.features.world import builtin_presets, user_presets
from dstools.features.world.icons import get_playstyle_icon_path
from dstools.i18n import t
from dstools.qt import dialogs
from dstools.qt.theme import theme
from dstools.qt.world.playstyle_picker import PlaystylePicker

# 与主题 QListWidget::item 的 padding（4px 6px）一致；_ITEM_EXTRA 为样式自带的边框/焦点框余量（本机实测正常行高
# 比字高加内边距多 3px）
_ITEM_PAD_Y = 4
_ITEM_PAD_X = 6
_ITEM_EXTRA = 3
_ITEM_ICON = 40  # 列表里游戏风格图标的逻辑尺寸
_ITEM_ROW_EXTRA = 6  # 带图标的行再额外加高一些，图标上下不顶边
_BUILTIN_VISIBLE_ROWS = 7  # 「内置选项预设」列表默认显示的行数（森林的选项预设共 7 个）


def _playstyle_icon(playstyle_id: str | None) -> QIcon | None:
    """列表项用的游戏风格图标；QIcon 按屏幕缩放比自行取物理像素。没有风格或图标时返回 None。"""
    path = get_playstyle_icon_path(playstyle_id or "")
    return QIcon(str(path)) if path else None


def _setup_icon_list(widget: QListWidget) -> int:
    """给列表设好图标尺寸，返回显式行高（同时容纳文字与图标，原因见 ApplyWorldPresetDialog._reload）。"""
    widget.setIconSize(QSize(_ITEM_ICON, _ITEM_ICON))
    metrics = QFontMetrics(widget.font())
    return max(metrics.height(), _ITEM_ICON) + 2 * _ITEM_PAD_Y + _ITEM_EXTRA + _ITEM_ROW_EXTRA


def _add_item(widget: QListWidget, text: str, icon: QIcon | None, row_height: int, tooltip: str = "") -> None:
    item = QListWidgetItem(text)
    width = QFontMetrics(widget.font()).horizontalAdvance(text) + 2 * _ITEM_PAD_X + _ITEM_EXTRA
    if icon is not None:
        item.setIcon(icon)
        width += _ITEM_ICON + _ITEM_PAD_X
    item.setToolTip(tooltip)
    item.setSizeHint(QSize(width, row_height))
    widget.addItem(item)


def _detail_text(playstyle_id: str | None, description: str) -> str:
    """选中项下方的说明：有游戏风格时先写一行风格名。"""
    lines = [t("world.playstyle_label", name=builtin_presets.playstyle_name(playstyle_id))] if playstyle_id else []
    return "\n".join(lines + [description])


class SaveWorldPresetDialog(dialogs.Dialog):
    """填预设名称、说明并选预设图标；同名（不分大小写）时先确认覆盖。确认后 name/description 为填写结果，
    playstyle 为手选的图标（跟随世界设置时为 None）。settings 为要保存的世界设置取值，用来算"跟随"的风格。"""

    def __init__(self, parent, user_dir: Path, settings: dict):
        super().__init__(parent, t("world.preset_save_btn"), "md")
        self._user_dir = user_dir
        self.name = ""
        self.description = ""
        self.playstyle: str | None = None
        self.body.addWidget(self.text_label(t("world.preset_save_intro"), muted=True))
        self._name_edit = self._field(t("world.preset_name_label"))
        self._desc_edit = self._field(t("world.preset_desc_label"))
        self.body.addSpacing(4)
        self._style_picker = PlaystylePicker(builtin_presets.calc_playstyle(settings))
        self.body.addWidget(self._style_picker)
        self._error = self.error_label()
        self.body.addWidget(self._error)
        self.add_buttons()
        self._name_edit.setFocus()

    def _field(self, label: str) -> QLineEdit:
        self.body.addWidget(self.text_label(label))
        edit = QLineEdit()
        edit.setFont(theme.font("FONT_SIZE_BASE"))
        self.body.addWidget(edit)
        return edit

    def accept_if_valid(self) -> None:
        try:
            name = user_presets.validate_name(self._name_edit.text())
        except ValueError as exc:
            self._error.setText(str(exc))
            return
        preset_id = user_presets.preset_id_for_name(name)
        presets, _errors = user_presets.list_presets(self._user_dir)
        if any(p.preset_id.upper() == preset_id.upper() for p in presets) and not dialogs.ask_yes_no(
                self, t("world.preset_save_btn"), t("world.preset_exists", name=name)):
            return
        self.name, self.description = name, self._desc_edit.text().strip()
        self.playstyle = self._style_picker.chosen()
        self.accept()


class ApplyWorldPresetDialog(dialogs.Dialog):
    """列出与当前世界类型相同的自定义预设（带游戏风格图标），下方完整显示选中项的风格与说明，可编辑、删除；
    确认后 selected 为选中的预设。"""

    def __init__(self, parent, ctx, user_dir: Path, location: str, location_label: str):
        super().__init__(parent, t("world.preset_apply_btn"), "md", confirm_text=t("world.preset_apply_confirm"))
        self._ctx = ctx
        self._user_dir = user_dir
        self._location = location
        self.selected: user_presets.UserPreset | None = None
        self._presets: list[user_presets.UserPreset] = []
        self.body.addWidget(self.text_label(t("world.preset_apply_hint", location=location_label)))
        self._list = QListWidget()
        self._list.setMinimumHeight(280)
        self.body.addWidget(self._list, 1)
        # 说明可能很长，列表里只放名称，选中项的完整说明在这里自动换行显示
        self._desc = self.text_label("", muted=True)
        self._desc.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.body.addWidget(self._desc)
        self._list.currentRowChanged.connect(self._show_description)
        self._list.itemDoubleClicked.connect(lambda _item: self.accept_if_valid())
        self._empty = self.text_label(t("world.preset_none", location=location_label), muted=True)
        self.body.addWidget(self._empty)
        self._errors = self.error_label()
        self.body.addWidget(self._errors)
        # 底部只留一行：返回、删除、编辑靠左，套用靠右（与 Mod 页载入配置集一致）
        self._delete_btn = dialogs.style_button(QPushButton(t("world.preset_delete_btn")), "danger")
        self._delete_btn.setAutoDefault(False)
        self._delete_btn.clicked.connect(self._delete)
        self._edit_btn = dialogs.style_button(QPushButton(t("world.preset_editor_btn")), "secondary")
        self._edit_btn.setAutoDefault(False)
        self._edit_btn.clicked.connect(self._edit)
        self._confirm = QPushButton(t("world.preset_apply_confirm"))
        self._confirm.setDefault(True)
        self._confirm.clicked.connect(self.accept_if_valid)
        self.add_footer([self.back_button(), self._delete_btn, self._edit_btn], [self._confirm])
        self._reload()

    def _reload(self, select_id: str = "") -> None:
        presets, errors = user_presets.list_presets(self._user_dir)
        self._presets = [p for p in presets if p.location == self._location]
        self._list.clear()
        # 显式给行高：用户真机上偶尔按不含样式表上下内边距（4px×2）的高度排版、却按含内边距的位置画字，
        # 字底被切掉、下一行压上来，本机复现不出；行高不交给样式表计算就不受时机影响
        row_height = _setup_icon_list(self._list)
        for preset in self._presets:
            _add_item(self._list, preset.name, _playstyle_icon(self._playstyle(preset)), row_height,
                      preset.description)
        if self._presets:
            ids = [p.preset_id.upper() for p in self._presets]
            self._list.setCurrentRow(ids.index(select_id.upper()) if select_id.upper() in ids else 0)
        has_items = bool(self._presets)
        self._list.setVisible(has_items)
        self._desc.setVisible(has_items)
        self._empty.setVisible(not has_items)
        self._delete_btn.setEnabled(has_items)
        self._edit_btn.setEnabled(has_items)
        self._confirm.setEnabled(has_items)
        self._errors.setText(t("world.preset_read_errors", errors="\n".join(errors)) if errors else "")
        self._errors.setVisible(bool(errors))

    @staticmethod
    def _playstyle(preset: user_presets.UserPreset) -> str | None:
        """预设文件里存的游戏风格；本程序旧版保存的预设没写，按世界设置算（游戏保存时也是这样算的）。"""
        if not preset.settings_base:
            return None
        return preset.playstyle or builtin_presets.calc_playstyle(preset.settings)

    def _show_description(self, row: int) -> None:
        if 0 <= row < len(self._presets):
            preset = self._presets[row]
            self._desc.setText(_detail_text(self._playstyle(preset),
                                            preset.description or t("world.preset_no_description")))

    def _edit(self) -> None:
        preset = self._current()
        if preset is None:
            return
        from dstools.qt.world.world_preset_editor import WorldPresetEditorDialog

        dialog = WorldPresetEditorDialog(self, self._ctx, self._user_dir, preset)
        if dialog.exec():
            self._reload(dialog.new_id)

    def _current(self) -> user_presets.UserPreset | None:
        row = self._list.currentRow()
        return self._presets[row] if 0 <= row < len(self._presets) else None

    def _delete(self) -> None:
        preset = self._current()
        if preset is None or not dialogs.ask_yes_no(
                self, t("world.preset_delete_btn"), t("world.preset_delete_confirm", name=preset.name), danger=True):
            return
        try:
            user_presets.delete_preset(self._user_dir, preset.preset_id)
        except user_presets.UserPresetError as exc:
            dialogs.show_error(self, t("world.preset_delete_btn"), str(exc))
        self._reload()

    def accept_if_valid(self) -> None:
        self.selected = self._current()
        if self.selected is not None:
            self.accept()


class BuiltinSettingsPresetDialog(dialogs.Dialog):
    """列出当前世界类型的游戏自带选项预设，下方显示选中项的说明；确认后 selected 为选中的预设。"""

    def __init__(self, parent, location: str, location_label: str):
        super().__init__(parent, t("world.builtin_preset_btn"), "md", confirm_text=t("world.preset_apply_confirm"))
        self.selected: builtin_presets.BuiltinSettingsPreset | None = None
        self._presets = builtin_presets.presets_for_location(location)
        self.body.addWidget(self.text_label(t("world.builtin_preset_hint", location=location_label)))
        self._list = QListWidget()
        self.body.addWidget(self._list, 1)
        self._desc = self.text_label("", muted=True)
        self.body.addWidget(self._desc)
        if not self._presets:
            self._desc.setText(t("world.builtin_preset_none", location=location_label))
        # 行高显式给出，原因见 ApplyWorldPresetDialog._reload；图标与游戏「选项预设」列表一致（洞穴预设没有风格）
        row_height = _setup_icon_list(self._list)
        # 默认高度刚好放下森林的全部选项预设，不用滚动
        self._list.ensurePolished()
        self._list.setMinimumHeight(_BUILTIN_VISIBLE_ROWS * row_height + 2 * self._list.frameWidth() + 2)
        for preset in self._presets:
            _add_item(self._list, preset.name, _playstyle_icon(preset.playstyle), row_height,
                      builtin_presets.playstyle_name(preset.playstyle) if preset.playstyle else "")
        self._list.setVisible(bool(self._presets))
        self._list.currentRowChanged.connect(self._show_description)
        self._list.itemDoubleClicked.connect(lambda _item: self.accept_if_valid())
        self.add_buttons()
        if self._presets:
            self._list.setCurrentRow(0)

    def _show_description(self, row: int) -> None:
        if 0 <= row < len(self._presets):
            preset = self._presets[row]
            self._desc.setText(_detail_text(preset.playstyle, preset.description))

    def accept_if_valid(self) -> None:
        row = self._list.currentRow()
        if 0 <= row < len(self._presets):
            self.selected = self._presets[row]
            self.accept()
