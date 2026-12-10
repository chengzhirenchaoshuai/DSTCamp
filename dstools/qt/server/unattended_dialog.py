"""「无人值守设置」窗口：崩溃/更新自动重启的全局选项（按存档的开关在本地服务器页上）。改动即时保存。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QIntValidator
from PySide6.QtWidgets import QHBoxLayout, QLineEdit, QPushButton

from dstools.i18n import t
from dstools.qt.dialogs import Dialog, style_button
from dstools.qt.widgets import section_card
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
        self.body.addWidget(card)

        close = style_button(QPushButton(t("dlg.close_btn")), "secondary")
        close.setAutoDefault(False)
        close.clicked.connect(self.reject)
        self.add_footer([], [close])

    def _on_countdown_edited(self) -> None:
        # 校验器允许中途输入越界的数字，保存时夹到合法范围并回显实际值
        text = self._countdown.text().strip()
        value = app_settings.set_update_countdown_minutes(
            int(text) if text.isdigit() else app_settings.UPDATE_COUNTDOWN_MINUTES_DEFAULT)
        self._countdown.setText(str(value))

    def reject(self) -> None:
        self._on_countdown_edited()  # 直接关窗口时输入框可能还没触发 editingFinished
        super().reject()
