"""首次启动时选使用模式：开服 / 管理存档（完整模式），或只加入朋友的房间（客户端模式）。

在主窗口建好之前弹出（窗口按模式装配），没有"取消"：关掉窗口（含按 Esc）按当前选中的一项处理。
"""

from PySide6.QtWidgets import QPushButton

from dstools.i18n import t
from dstools.qt.option_cards import OptionCard, OptionCardsDialog
from dstools.shared.app_settings import APP_MODE_CLIENT, APP_MODE_FULL


class AppModeDialog(OptionCardsDialog):
    _MODES = (
        (APP_MODE_FULL, "app_mode.full", "app_mode.full_points"),
        (APP_MODE_CLIENT, "app_mode.client", "app_mode.client_points"),
    )

    def __init__(self, parent=None, current: str = APP_MODE_FULL):
        super().__init__(parent, t("app_mode.title"), "lg", confirm_text=t("dlg.confirm_btn"))
        self.result_mode = current
        self.body.addWidget(self.heading_label(t("app_mode.heading")))
        # 两种模式都不标"推荐"：下载 DSTCamp 的多半是来开服的，标了容易让开服的人选错
        self._add_cards([(mode, OptionCard(t(title_key), t(points_key), recommended=False))
                         for mode, title_key, points_key in self._MODES], current)
        self.body.addWidget(self.text_label(t("app_mode.note"), muted=True))
        confirm = QPushButton(self._confirm_text)
        confirm.clicked.connect(self.accept_if_valid)
        confirm.setDefault(True)
        self.add_footer([], [confirm])

    def accept_if_valid(self) -> None:
        self.result_mode = self._selected()
        self.accept()

    def reject(self) -> None:
        self.accept_if_valid()
