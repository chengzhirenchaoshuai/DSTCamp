"""「无人值守设置」窗口：崩溃/更新自动重启的全局选项（按存档的开关在本地服务器页上）。改动即时保存。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QIntValidator
from PySide6.QtWidgets import QHBoxLayout, QLineEdit, QPushButton

from dstools.i18n import t
from dstools.qt.dialogs import Dialog, style_button
from dstools.qt.widgets import ToggleSwitch, section_card
from dstools.shared import app_settings


class UnattendedSettingsDialog(Dialog):
    def __init__(self, parent):
        super().__init__(parent, t("local.unattended_settings_btn"), "md")
        card, layout = section_card(t("unattended.update_section"))
        layout.setSpacing(8)
        row = QHBoxLayout()
        row.addWidget(self.text_label(t("unattended.countdown_label"), size_key="FONT_SIZE_BASE", wrap=False))
        row.addStretch()
        self._countdown = QLineEdit(str(app_settings.get_update_countdown_minutes()))
        self._countdown.setFixedWidth(90)
        self._countdown.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._countdown.setValidator(QIntValidator(*app_settings.UPDATE_COUNTDOWN_MINUTES_RANGE))
        self._countdown.editingFinished.connect(self._on_countdown_edited)
        row.addWidget(self._countdown)
        layout.addLayout(row)
        low, high = app_settings.UPDATE_COUNTDOWN_MINUTES_RANGE
        layout.addWidget(self.text_label(t("unattended.countdown_hint", low=low, high=high),
                                         muted=True, size_key="FONT_SIZE_SM"))

        wait_row = QHBoxLayout()
        wait_row.addWidget(self.text_label(t("unattended.wait_empty_label"), size_key="FONT_SIZE_BASE", wrap=False))
        wait_row.addStretch()
        self._wait_empty = ToggleSwitch(app_settings.get_update_wait_empty())
        self._wait_empty.toggled.connect(self._on_wait_empty_toggled)
        wait_row.addWidget(self._wait_empty)
        layout.addLayout(wait_row)
        minutes_row = QHBoxLayout()
        minutes_row.addWidget(self.text_label(t("unattended.wait_empty_minutes_label"), size_key="FONT_SIZE_BASE",
                                              wrap=False))
        minutes_row.addStretch()
        self._wait_minutes = QLineEdit(str(app_settings.get_update_wait_empty_minutes()))
        self._wait_minutes.setFixedWidth(90)
        self._wait_minutes.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._wait_minutes.setValidator(QIntValidator(*app_settings.UPDATE_WAIT_EMPTY_MINUTES_RANGE))
        self._wait_minutes.editingFinished.connect(self._on_wait_minutes_edited)
        self._wait_minutes.setEnabled(self._wait_empty.isChecked())
        minutes_row.addWidget(self._wait_minutes)
        layout.addLayout(minutes_row)
        low, high = app_settings.UPDATE_WAIT_EMPTY_MINUTES_RANGE
        layout.addWidget(self.text_label(t("unattended.wait_empty_hint", low=low, high=high),
                                         muted=True, size_key="FONT_SIZE_SM"))
        self.body.addWidget(card)

        hang_card, hang = section_card(t("unattended.hang_section"))
        hang.setSpacing(8)
        hang_row = QHBoxLayout()
        hang_row.addWidget(self.text_label(t("unattended.hang_label"), size_key="FONT_SIZE_BASE", wrap=False))
        hang_row.addStretch()
        self._hang = ToggleSwitch(app_settings.get_hang_restart_enabled())
        self._hang.toggled.connect(app_settings.set_hang_restart_enabled)
        hang_row.addWidget(self._hang)
        hang.addLayout(hang_row)
        hang.addWidget(self.text_label(t("unattended.hang_hint"), muted=True, size_key="FONT_SIZE_SM"))
        self.body.addWidget(hang_card)

        boot_card, boot = section_card(t("unattended.boot_section"))
        boot.setSpacing(8)
        self._keep_awake = self._switch_row(boot, t("unattended.keep_awake_label"),
                                            app_settings.get_keep_awake_enabled(),
                                            app_settings.set_keep_awake_enabled)
        boot.addWidget(self.text_label(t("unattended.keep_awake_hint"), muted=True, size_key="FONT_SIZE_SM"))
        self._autostart = self._switch_row(boot, t("unattended.autostart_label"),
                                           app_settings.get_autostart_enabled(), self._on_autostart_toggled)
        boot.addWidget(self.text_label(t("unattended.autostart_hint"), muted=True, size_key="FONT_SIZE_SM"))
        self.body.addWidget(boot_card)
        self.body.addStretch(1)  # 窗口比内容高时多出的空间放在底部，卡片不被拉高

        close = style_button(QPushButton(t("dlg.close_btn")), "secondary")
        close.setAutoDefault(False)
        close.clicked.connect(self.reject)
        self.add_footer([], [close])

    def _switch_row(self, layout, text: str, checked: bool, on_toggled) -> ToggleSwitch:
        row = QHBoxLayout()
        row.addWidget(self.text_label(text, size_key="FONT_SIZE_BASE", wrap=False))
        row.addStretch()
        switch = ToggleSwitch(checked)
        switch.toggled.connect(on_toggled)
        row.addWidget(switch)
        layout.addLayout(row)
        return switch

    def _on_autostart_toggled(self, enabled: bool) -> None:
        from dstools.features.local_service.autostart import set_registered
        if set_registered(enabled):
            app_settings.set_autostart_enabled(enabled)
            return
        self._autostart.setChecked(not enabled)  # 注册表写不进去：开关退回，说明原因
        from dstools.qt import dialogs
        dialogs.show_warning(self, t("unattended.autostart_label"), t("unattended.autostart_failed"))

    def _on_countdown_edited(self) -> None:
        # 校验器允许中途输入越界的数字，保存时夹到合法范围并回显实际值
        text = self._countdown.text().strip()
        value = app_settings.set_update_countdown_minutes(
            int(text) if text.isdigit() else app_settings.UPDATE_COUNTDOWN_MINUTES_DEFAULT)
        self._countdown.setText(str(value))

    def _on_wait_empty_toggled(self, enabled: bool) -> None:
        app_settings.set_update_wait_empty(enabled)
        self._wait_minutes.setEnabled(enabled)

    def _on_wait_minutes_edited(self) -> None:
        text = self._wait_minutes.text().strip()
        value = app_settings.set_update_wait_empty_minutes(
            int(text) if text.isdigit() else app_settings.UPDATE_WAIT_EMPTY_MINUTES_DEFAULT)
        self._wait_minutes.setText(str(value))

    def reject(self) -> None:
        # 直接关窗口时输入框可能还没触发 editingFinished
        self._on_countdown_edited()
        self._on_wait_minutes_edited()
        super().reject()
