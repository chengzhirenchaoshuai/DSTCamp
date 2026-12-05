"""「编辑配置集」窗口：不经任何存档，直接在配置集上开关 Mod、改配置、改名称与说明。

Mod 列表用与创建向导相同的 ModSessionPanel（只在内存里编辑）；配置集里本机没装的 Mod 也列出来，
保存规则见 presets.build_edited_preset。
"""

from PySide6.QtWidgets import QHBoxLayout, QLineEdit

from dstools.features.mod import presets
from dstools.i18n import t
from dstools.qt import dialogs
from dstools.qt.mod.mod_session_panel import ModSessionPanel
from dstools.qt.mod.preset_icon_picker import PresetIconPicker


class PresetEditorDialog(dialogs.Dialog):
    """确认后 saved_name 为保存后的名称（可能改过名）。"""

    def __init__(self, parent, ctx, preset: "presets.ModPreset"):
        super().__init__(parent, t("preset.editor_title", name=preset.name), "lg",
                         confirm_text=t("preset.editor_save_btn"))
        dialogs.fit_to_screen(self, 1200, 800)
        self._preset = preset
        self._dirty = False
        self.saved_name = preset.name
        self.body.addWidget(self.text_label(t("preset.editor_hint"), muted=True))

        form = QHBoxLayout()
        form.addWidget(self.text_label(t("preset.save_name_label"), wrap=False))
        self._name_edit = QLineEdit(preset.name)
        self._name_edit.setFixedWidth(220)
        form.addWidget(self._name_edit)
        form.addSpacing(12)
        form.addWidget(self.text_label(t("preset.desc_label"), wrap=False))
        self._desc_edit = QLineEdit(preset.description)
        form.addWidget(self._desc_edit, 1)
        self.body.addLayout(form)
        self._icon_picker = PresetIconPicker(preset.icon)
        self.body.addWidget(self._icon_picker)

        self._panel = ModSessionPanel(ctx, t("preset.editor_filter_desc_enabled"),
                                      t("preset.editor_filter_desc_all"), keep_missing=True)
        self._panel.changed.connect(self._mark_dirty)
        self._panel.config_changed.connect(self._mark_dirty)
        self._panel.scan_finished.connect(self._show_missing)
        self.body.addWidget(self._panel, 1)
        self._missing_label = self.text_label("", muted=True)
        self._missing_label.setVisible(False)
        self.body.addWidget(self._missing_label)
        self._status = self.text_label("")
        self._panel.status_message.connect(self._status.setText)
        self.body.addWidget(self._status)
        self._error = self.error_label()
        self.body.addWidget(self._error)
        save_btn = self.add_buttons()
        self._panel.scan_running_changed.connect(lambda running: save_btn.setEnabled(not running))
        self._panel.load_state(preset.mods, bool(preset.client_mods_disabled))

    def _mark_dirty(self, *_args) -> None:
        self._dirty = True

    def _show_missing(self) -> None:
        count = len(self._panel.missing_ids)
        self._missing_label.setText(t("preset.editor_missing", count=count) if count else "")
        self._missing_label.setVisible(bool(count))

    def _has_changes(self) -> bool:
        return (self._dirty or self._name_edit.text().strip() != self._preset.name
                or self._desc_edit.text().strip() != self._preset.description
                or self._icon_picker.is_modified())

    def accept_if_valid(self) -> None:
        if self._panel.scan_running:
            return
        name = self._name_edit.text().strip()
        if not name:
            self._error.setText(t("preset.save_name_empty"))
            return
        edited = presets.build_edited_preset(
            self._preset, name, self._desc_edit.text().strip(), self._panel.mod_data, self._panel.mod_infos,
            self._panel.client_mods_disabled, icon=self._icon_picker.chosen() or "")
        if not edited.mods:
            self._error.setText(t("preset.save_none_selected"))
            return
        if not presets.replace_preset(self._preset.name, edited):
            self._error.setText(t("preset.name_taken", name=name))
            return
        self.saved_name = name
        self.accept()

    def reject(self) -> None:
        if self._has_changes() and not dialogs.ask_yes_no(
                self, self.windowTitle(), t("preset.editor_discard_confirm"), danger=True):
            return
        super().reject()
