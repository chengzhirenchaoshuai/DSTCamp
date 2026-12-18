"""Mod 配置集相关弹窗：保存、选择配置集（可打开编辑窗口）、套用报告。"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton

from dstools.features.mod import presets
from dstools.features.mod.shardindex import ShardIndexError
from dstools.i18n import t
from dstools.qt import dialogs
from dstools.qt.icon_picker import add_icon_item, selected_row, setup_icon_list
from dstools.qt.mod.preset_icon_picker import PresetIconPicker, preset_list_icon
from dstools.qt.server import restart_prompt
from dstools.qt.theme import theme


class SavePresetDialog(dialogs.Dialog):
    """"保存为配置集"——填名称、说明、选图标，保存当前已启用的 Mod 及其配置（含未保存改动）；与世界设置的
    "保存为预设"一致不再逐个勾选 Mod，要增减 Mod 保存后在「载入配置集 → 编辑」里改。"""

    def __init__(self, page):
        super().__init__(page.window(), t("preset.save_dialog_title"), "md")
        self.page = page
        self._enabled_ids = {wid for wid, mod in page._mod_data.items() if mod.enabled}
        # "禁用客户端 Mod"开关打开时一并带上（与原先勾选框的默认勾选一致），关闭时配置集不带它
        self._switch = True if page.preset_client_mods_disabled() else None
        self.body.addWidget(self.text_label(t("preset.save_intro", count=len(self._enabled_ids)), muted=True))
        self.body.addWidget(self.text_label(t("preset.save_name_label")))
        self._name_edit = QLineEdit()
        self._name_edit.setFont(theme.font("FONT_SIZE_BASE"))
        self.body.addWidget(self._name_edit)
        self.body.addWidget(self.text_label(t("preset.desc_label")))
        self._desc_edit = QLineEdit()
        self._desc_edit.setFont(theme.font("FONT_SIZE_BASE"))
        self.body.addWidget(self._desc_edit)
        self.body.addSpacing(4)
        self._icon_picker = PresetIconPicker()
        self.body.addWidget(self._icon_picker)
        self._error = self.error_label()
        self.body.addWidget(self._error)
        self.add_buttons()
        self._name_edit.setFocus()

    def accept_if_valid(self) -> None:
        name = self._name_edit.text().strip()
        if not name:
            self._error.setText(t("preset.save_name_empty"))
            return
        if not self._enabled_ids and self._switch is None:
            self._error.setText(t("preset.save_no_enabled"))
            return
        existing = presets.find_preset(name)
        if existing and not dialogs.ask_yes_no(
                self, t("preset.save_dialog_title"), t("preset.save_overwrite_confirm", name=name), danger=True):
            return
        cluster = self.page.get_cluster()
        platform = cluster.platform.value if cluster else ""
        preset = presets.capture_preset(name, self.page._mod_data, self.page._mod_infos, self._enabled_ids, platform,
                                        client_mods_disabled=self._switch)
        # 覆盖已有配置集（常见于更新 Mod 内容）时说明、图标留空就沿用原来的，免得悄悄丢掉；要清空用「编辑」
        preset.description = self._desc_edit.text().strip() or (existing.description if existing else "")
        preset.icon = self._icon_picker.chosen() or (existing.icon if existing else "")
        presets.save_preset(preset, overwrite=True)
        dialogs.show_info(self, t("preset.save_dialog_title"),
                          t("preset.save_done", name=name, count=len(preset.mods)))
        self.accept()


class ApplyReportDialog(dialogs.Dialog):
    """应用配置集前的预览确认——列出正常写入数量，以及分类问题清单。"""

    def __init__(self, parent, plan: "presets.ApplyPlan"):
        super().__init__(parent, t("preset.report_title", name=plan.preset.name), 480,
                         confirm_text=t("preset.report_confirm_btn"))
        self.clear_first = False
        self.body.addWidget(self.text_label(t("preset.report_ok_count", count=len(plan.ok_ids))))
        if plan.preset.client_mods_disabled is not None:
            key = "preset.report_switch_on" if plan.preset.client_mods_disabled else "preset.report_switch_off"
            self.body.addWidget(self.text_label(t(key)))

        def section(title_key: str, items: list[str], color: str) -> None:
            if not items:
                return
            title = QLabel(t(title_key))
            title.setWordWrap(True)
            title.setStyleSheet(f"color: {color};")
            self.body.addWidget(title)
            for text in items:
                label = QLabel(f"· {text}")
                label.setWordWrap(True)
                self.body.addWidget(label)

        missing = [i.display_name for i in plan.issues if i.kind == "missing"]
        stale = [f"{i.display_name}: {i.detail}" for i in plan.issues if i.kind == "stale_option"]
        invalid = [f"{i.display_name}: {i.detail}" for i in plan.issues if i.kind == "invalid_value"]
        section("preset.report_issue_missing_title", missing, theme.hex("ERROR"))
        section("preset.report_issue_stale_title", stale, theme.hex("WARNING"))
        section("preset.report_issue_invalid_title", invalid, theme.hex("WARNING"))
        if plan.needs_configs_extended:
            note = QLabel(t("preset.report_needs_configs_extended"))
            note.setWordWrap(True)
            note.setStyleSheet(f"color: {theme.hex('WARNING')};")
            self.body.addWidget(note)

        self._clear_check = QCheckBox(t("preset.clear_first_label"))
        self.body.addWidget(self._clear_check)
        self.add_buttons()

    def accept_if_valid(self) -> None:
        self.clear_first = self._clear_check.isChecked()
        self.accept()


class PresetPickerDialog(dialogs.Dialog):
    """选择已保存配置集的通用窗口：列表只放名称和 Mod 数，选中项的完整说明在下方自动换行显示；
    底部返回、删除、编辑靠左，主操作靠右。子类实现 accept_if_valid（用 selected_preset() 取选中项）。"""

    def __init__(self, parent, ctx, width, confirm_text: str):
        super().__init__(parent, t("preset.apply_dialog_title"), width)
        self._ctx = ctx
        self._presets = presets.list_presets()
        self.body.addWidget(self.text_label(t("preset.apply_pick_hint")))
        self._list = QListWidget()
        self._list.setMinimumHeight(280)
        self.body.addWidget(self._list, 1)
        self._detail = self.text_label("", muted=True)
        self._detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.body.addWidget(self._detail)
        self._list.itemSelectionChanged.connect(self._on_selection_changed)
        # 双击直接应用（与世界设置的「载入预设」一致）
        self._list.itemDoubleClicked.connect(lambda _item: self.accept_if_valid())
        self._delete_btn = dialogs.style_button(QPushButton(t("preset.delete_btn")), "danger")
        self._delete_btn.setAutoDefault(False)
        self._delete_btn.clicked.connect(self._delete)
        self._edit_btn = dialogs.style_button(QPushButton(t("preset.editor_btn")), "secondary")
        self._edit_btn.setAutoDefault(False)
        self._edit_btn.clicked.connect(self._edit)
        self._apply_btn = QPushButton(confirm_text)
        self._apply_btn.clicked.connect(self.accept_if_valid)
        self._apply_btn.setDefault(True)
        self.add_footer([self.back_button(), self._delete_btn, self._edit_btn], [self._apply_btn])
        self._refill()

    def _refill(self, select_name: str = "") -> None:
        self._list.clear()
        if not self._presets:
            item = QListWidgetItem(t("preset.apply_none"))
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            self._list.addItem(item)
            self._on_selection_changed()
            return
        # 显式行高同时容纳文字与图标（原因见 icon_picker.setup_icon_list）
        row_height = setup_icon_list(self._list)
        for preset in self._presets:
            add_icon_item(self._list, f"{preset.name}  ({len(preset.mods)})", preset_list_icon(preset.icon),
                          row_height, preset.description)
        # 默认不选中任何一行；编辑保存后重新选中刚编辑的那个
        names = [p.name for p in self._presets]
        if select_name in names:
            self._list.setCurrentRow(names.index(select_name))
        self._on_selection_changed()

    def _on_selection_changed(self) -> None:
        """没选中（或还没有配置集）时说明留空，删除、编辑、应用不可点。"""
        preset = self.selected_preset()
        for button in (self._delete_btn, self._edit_btn, self._apply_btn):
            button.setEnabled(preset is not None)
        if preset is None:
            self._detail.setText("")
            return
        description = preset.description or t("preset.no_description")
        self._detail.setText(f"{description}\n{t('preset.detail_count', count=len(preset.mods))}")

    def selected_preset(self):
        row = selected_row(self._list)
        if row < 0 or row >= len(self._presets):
            return None
        return self._presets[row]

    def _delete(self) -> None:
        preset = self.selected_preset()
        if preset is None:
            return
        if not dialogs.ask_yes_no(self, t("preset.delete_btn"), t("preset.delete_confirm", name=preset.name), danger=True):
            return
        presets.delete_preset(preset.name)
        self._presets = presets.list_presets()
        self._refill()

    def _edit(self) -> None:
        preset = self.selected_preset()
        if preset is None:
            return
        from dstools.qt.mod.mod_preset_editor import PresetEditorDialog

        dialog = PresetEditorDialog(self, self._ctx, preset)
        if dialog.exec():
            self._presets = presets.list_presets()
            self._refill(dialog.saved_name)


class ApplyPresetDialog(PresetPickerDialog):
    """"应用配置集"——选一个已保存的配置集，先弹预览报告，确认了才真正写盘。"""

    def __init__(self, page):
        super().__init__(page.window(), page.ctx, 460, t("preset.apply_btn"))
        self.page = page

    def accept_if_valid(self) -> None:
        preset = self.selected_preset()
        if preset is None:
            return
        cluster = self.page.get_cluster()
        if cluster is None:
            dialogs.show_warning(self, t("preset.apply_dialog_title"), t("local.select_cluster_first"))
            return
        plan = presets.plan_apply_preset(preset, self.page._mod_infos)
        report = ApplyReportDialog(self, plan)
        if not report.exec():
            return
        # 本地存档以 shardindex 为准，和「保存修改」一样：运行中拦下，游戏开着先确认
        index_path = self.page._local_shardindex(cluster)
        if index_path is not None and not self._local_save_writable(cluster):
            return
        try:
            count = presets.apply_preset(cluster, plan, clear_first=report.clear_first, shardindex=index_path)
        except (OSError, ShardIndexError) as exc:
            dialogs.show_error(self, t("preset.apply_dialog_title"), str(exc), exc=exc)
            return
        # 配置集直接写盘（不经过"保存修改"按钮）；世界设置页"来自 Mod"的显示依据
        # 的是这份磁盘内容，必须通知它下次打开时重新读取。
        self.page.ctx.cluster_config_saved.emit(cluster)
        self.page._refresh_mods(full=False)
        self.accept()
        # 先关掉配置集窗口再提示，选「立即重启」时不会压着它弹后续窗口
        restart_prompt.show_saved(self.page.window(), self.page.ctx, cluster, t("preset.apply_dialog_title"),
                                  t("preset.applied_done", count=count))

    def _local_save_writable(self, cluster) -> bool:
        """本地存档写盘前检测游戏状态：存档正在运行（或被房主开着）时不能写，游戏开着时先确认。"""
        from dstools.features.mod.shardindex import LOCAL_SAVE_HOSTED, LOCAL_SAVE_OPEN, LOCAL_SAVE_RUNNING

        title = t("preset.apply_dialog_title")
        try:
            state = self.page.ctx.local_save_play_state(cluster)
        except Exception as exc:
            dialogs.show_error(self, title, str(exc), exc=exc)
            return False
        if state in (LOCAL_SAVE_RUNNING, LOCAL_SAVE_HOSTED):
            dialogs.show_warning(self, title, t(
                "local.local_save_hosted_edit" if state == LOCAL_SAVE_HOSTED else "mod.local_save_running"))
            return False
        return state != LOCAL_SAVE_OPEN or dialogs.ask_yes_no(self, title, t("mod.local_save_game_open_confirm"))
