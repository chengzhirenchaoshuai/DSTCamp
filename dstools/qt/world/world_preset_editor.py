"""「编辑预设」窗口：不经任何存档，直接修改游戏的自定义世界预设（名称、说明、世界设置与世界生成取值）。

取值显示与点击切换的规则同创建向导的世界页（build_world_view_model + WorldPanel）；预设里没写的项按
customize.lua 默认值显示，与游戏载入自定义预设时一致。只改用户点过的项，其余取值（含本程序不认识的 key）
原样写回。Mod 设置项按 user_presets.related_mod_ids 推断要显示哪些已适配 Mod。
"""

from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QLineEdit, QStackedWidget

from dstools.features.mod.parser import resolve_wegame_client_mods_dir
from dstools.features.world import builtin_presets, user_presets
from dstools.features.world.icons import get_playstyle_icon_path
from dstools.features.world.location_profiles import CAVE_LOCATION, get_location_definition
from dstools.features.world.mod_settings import filter_mod_world_settings, get_mod_categories, get_mod_world_settings
from dstools.features.world.reader import WorldOverride, WorldPreset
from dstools.features.world.value_sets import get_value_set, typed_override_value
from dstools.features.world.view_model import build_world_view_model
from dstools.i18n import t
from dstools.qt import dialogs
from dstools.qt.threads import run_async
from dstools.qt.widgets import PillTabBar
from dstools.qt.world.world_panel import WorldPanel

FLASH_MS = 200  # 被点的箭头短暂画成"按下"效果，与世界设置页一致
_PLAYSTYLE_ICON = 44  # 预览用游戏风格图标的逻辑尺寸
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


class WorldPresetEditorDialog(dialogs.Dialog):
    """确认后 new_id 为保存后的预设 ID（改名后会变）。"""

    def __init__(self, parent, ctx, user_dir: Path, preset: user_presets.UserPreset):
        super().__init__(parent, t("world.preset_editor_title", name=preset.name), "lg",
                         confirm_text=t("world.preset_editor_save_btn"))
        dialogs.fit_to_screen(self, 1200, 820)
        self._ctx = ctx
        self._user_dir = user_dir
        self._preset = preset
        self.new_id = preset.preset_id
        self._location = preset.location
        self._is_master = preset.location != CAVE_LOCATION
        self._settings = dict(preset.settings)
        self._worldgen = dict(preset.worldgen)
        self._dirty = False
        mod_ids = user_presets.related_mod_ids(preset)
        self._active_mod_ids = frozenset(mod_ids)
        self._mod_settings = filter_mod_world_settings(get_mod_world_settings(mod_ids), self._location,
                                                       self._is_master)
        self._mod_icons: dict = {}

        location_name = get_location_definition(self._location).name_zh
        self.body.addWidget(self.text_label(t("world.preset_editor_hint", location=location_name), muted=True))
        form = QHBoxLayout()
        form.addWidget(self.text_label(t("world.preset_name_label"), wrap=False))
        self._name_edit = QLineEdit(preset.name)
        self._name_edit.setFixedWidth(220)
        form.addWidget(self._name_edit)
        form.addSpacing(12)
        form.addWidget(self.text_label(t("world.preset_desc_label"), wrap=False))
        self._desc_edit = QLineEdit(preset.description)
        form.addWidget(self._desc_edit, 1)
        self.body.addLayout(form)

        # 只有世界设置文件才有游戏风格（游戏同样只在 .wsp 里存）。图标默认跟随世界设置实时更新，也可手选：
        # 第 0 项为"跟随世界设置"，其后按 PLAYSTYLE_DEFS 顺序列出各风格
        style_row = QHBoxLayout()
        self._style_icon = QLabel()
        self._style_icon.setFixedSize(_PLAYSTYLE_ICON, _PLAYSTYLE_ICON)
        self._style_label = self.text_label(t("world.playstyle_icon_label"), wrap=False)
        self._style_combo = QComboBox()
        self._style_combo.setObjectName("opaquePopup")
        self._style_combo.setIconSize(QSize(_COMBO_ICON, _COMBO_ICON))
        self._style_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self._style_combo.setToolTip(t("world.playstyle_icon_tip"))
        self._style_combo.addItem("", None)
        for playstyle_id in user_presets.PLAYSTYLE_IDS:
            path = get_playstyle_icon_path(playstyle_id)
            self._style_combo.addItem(QIcon(str(path)) if path else QIcon(),
                                      builtin_presets.playstyle_name(playstyle_id), playstyle_id)
        # 文件里存的风格与按世界设置算出的不同，说明是手选的（游戏自己保存时总是按设置算）
        stored = preset.playstyle
        manual = stored in user_presets.PLAYSTYLE_IDS and stored != builtin_presets.calc_playstyle(preset.settings)
        self._initial_style_index = self._style_combo.findData(stored) if manual else 0
        self._style_combo.setCurrentIndex(self._initial_style_index)
        self._style_combo.currentIndexChanged.connect(lambda _index: self._update_playstyle())
        style_row.addWidget(self._style_icon)
        style_row.addSpacing(6)
        style_row.addWidget(self._style_label)
        style_row.addWidget(self._style_combo)
        style_row.addStretch()
        self.body.addLayout(style_row)

        # 预设只有一类文件时（游戏允许只存世界设置或只存世界生成）只显示那一类，另一类没处可写
        self._tab_kinds = [kind for kind, has in (("rules", bool(preset.settings_base)),
                                                  ("generation", bool(preset.worldgen_base))) if has]
        self._tabs = PillTabBar([t(f"world.creation_{'rules' if kind == 'rules' else 'generation'}_tab")
                                 for kind in self._tab_kinds],
                                height=32, pill_height=24, font_size_key="FONT_SIZE_SM")
        self._tabs.current_changed.connect(self._on_tab_changed)
        self.body.addWidget(self._tabs)
        self._stack = QStackedWidget()
        self._panels: dict[str, WorldPanel] = {}
        for kind in self._tab_kinds:
            panel = WorldPanel(editable=True, is_rule=kind == "rules")
            panel.value_clicked.connect(lambda key, delta, rule=kind == "rules": self._on_value_clicked(key, delta, rule))
            self._panels[kind] = panel
            self._stack.addWidget(panel)
        self.body.addWidget(self._stack, 1)
        self._flash_timer = QTimer(self, singleShot=True, interval=FLASH_MS)
        self._flash_timer.timeout.connect(lambda: [panel.set_flash(None) for panel in self._panels.values()])

        self._error = self.error_label()
        self.body.addWidget(self._error)
        self.add_buttons()
        self._update_playstyle()
        self._render()
        self._load_mod_icons()

    # ── 显示 ────────────────────────────────────────────────────────────
    def _current_kind(self) -> str:
        index = self._tabs.current_index()
        return self._tab_kinds[index] if 0 <= index < len(self._tab_kinds) else ""

    def _on_tab_changed(self, index: int) -> None:
        self._stack.setCurrentIndex(index)
        self._render()

    def _render(self) -> None:
        kind = self._current_kind()
        if not kind:
            return
        merged = {**self._worldgen, **self._settings}
        preset = WorldPreset(preset_id=self._preset.preset_id, name=self._preset.name,
                             description=self._preset.description, location=self._location,
                             overrides=[WorldOverride(key, value if isinstance(value, str) else str(value))
                                        for key, value in merged.items()])
        view = build_world_view_model(preset, self._mod_settings, get_mod_categories(self._mod_settings),
                                      is_master_world=self._is_master, new_world=True,
                                      active_mod_ids=self._active_mod_ids)
        if kind == "rules":
            self._panels[kind].set_data(view.rule_categories, view.rules_by_category, self._location,
                                        self._mod_settings, self._mod_icons)
        else:
            self._panels[kind].set_data(view.generation_categories, view.generation_by_category, self._location,
                                        self._mod_settings, self._mod_icons)

    def _update_playstyle(self) -> None:
        has_settings = bool(self._preset.settings_base)
        for widget in (self._style_icon, self._style_label, self._style_combo):
            widget.setVisible(has_settings)
        if not has_settings:
            return
        auto = builtin_presets.calc_playstyle(self._settings)
        auto_path = get_playstyle_icon_path(auto)
        self._style_combo.setItemText(0, t("world.playstyle_auto", name=builtin_presets.playstyle_name(auto)))
        self._style_combo.setItemIcon(0, QIcon(str(auto_path)) if auto_path else QIcon())
        playstyle = self._chosen_playstyle() or auto
        pixmap = playstyle_pixmap(playstyle, _PLAYSTYLE_ICON, self.devicePixelRatioF())
        self._style_icon.setPixmap(pixmap if pixmap is not None else QPixmap())

    def _chosen_playstyle(self) -> str | None:
        """手选的游戏风格；跟随世界设置时为 None。"""
        return self._style_combo.currentData()

    def _load_mod_icons(self) -> None:
        """Mod 设置项的图标从 Mod 文件夹里解析，放后台；本机没装那个 Mod 时就没有图标。"""
        if not self._mod_settings:
            return
        from dstools.features.world.mod_icons import resolve_mod_setting_icons

        platform = self._ctx.platform
        client_mods_dir = resolve_wegame_client_mods_dir(platform)
        snapshot = self._ctx.mod_catalog.get(platform, client_mods_dir)
        known = dict(snapshot.paths) if snapshot is not None else None
        settings = dict(self._mod_settings)

        def work():
            try:
                return resolve_mod_setting_icons(settings, platform, client_mods_dir, known_folders=known)
            except Exception:
                return {}

        def done(icons: dict) -> None:
            self._mod_icons = icons
            self._render()

        run_async(work, done, lambda _exc: None)

    # ── 修改 ────────────────────────────────────────────────────────────
    def _on_value_clicked(self, key: str, delta: int, is_rule: bool) -> None:
        values = get_value_set(key, self._mod_settings, location=self._location, is_rule=is_rule)
        if not values:
            return
        # 先写回原来所在的文件；预设里没有的项按它所在的页签归类，从初始值起步（同创建向导）
        if key in self._settings:
            target = self._settings
        elif key in self._worldgen:
            target = self._worldgen
        else:
            target = self._settings if is_rule else self._worldgen
        mod_info = self._mod_settings.get(key)
        raw = target.get(key, mod_info.initial_value if mod_info else builtin_presets.vanilla_option_default(key))
        current = raw if isinstance(raw, str) else str(raw)
        index = values.index(current) if current in values else 0
        target[key] = typed_override_value(values[max(0, min(len(values) - 1, index + delta))], values)
        self._dirty = True
        self._panels["rules" if is_rule else "generation"].set_flash((key, delta))
        self._flash_timer.start()
        self._update_playstyle()
        self._render()

    def _has_changes(self) -> bool:
        return (self._dirty or self._name_edit.text().strip() != self._preset.name
                or self._desc_edit.text().strip() != self._preset.description
                or self._style_combo.currentIndex() != self._initial_style_index)

    def accept_if_valid(self) -> None:
        try:
            self.new_id = user_presets.update_preset(
                self._user_dir, self._preset.preset_id, self._name_edit.text(), self._desc_edit.text().strip(),
                settings=self._settings if self._preset.settings_base else None,
                worldgen=self._worldgen if self._preset.worldgen_base else None,
                playstyle=self._chosen_playstyle() if self._preset.settings_base else None)
        except (ValueError, user_presets.UserPresetError) as exc:
            self._error.setText(str(exc))
            return
        self.accept()

    def reject(self) -> None:
        if self._has_changes() and not dialogs.ask_yes_no(
                self, self.windowTitle(), t("world.preset_editor_discard_confirm"), danger=True):
            return
        super().reject()
