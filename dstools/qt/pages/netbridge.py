"""「好友直连」页签：「我开房」（跟着当前存档，开启/关闭、复制房间码、已连接的好友、连接日志），
下面一行「加入好友房间…」入口：打开非模态窗口加入朋友的房间，不用切换到客户端模式。

运行逻辑不在页面里：房主侧由 ctx.netbridge_host 随开服拉起，玩家侧连接在 ctx.netbridge_player，
页面第一次切过来才创建；加入房间窗口关掉、切走页签后连接照常保持。
"""

from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from dstools.i18n import t
from dstools.models import Platform
from dstools.qt import dialogs
from dstools.qt.pages.base import Page
from dstools.qt.theme import theme
from dstools.qt.tunnel.netbridge_host_panel import HostPanel
from dstools.qt.tunnel.netbridge_join import JoinRoomDialog
from dstools.qt.widgets import Card, VScrollArea, section_card


class NetbridgePage(Page):
    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 12, 24, 12)
        # 外层边框内部全透明，跟其它主页签统一；内容卡片自带底色
        frame = Card(radius=15, alpha=0, border=True)
        outer.addWidget(frame)
        frame_layout = QVBoxLayout(frame)
        frame_layout.setContentsMargins(22, 14, 22, 14)
        # 窗口矮时出现滚动条，而不是把各行文字压扁
        inner = QWidget()
        frame_layout.addWidget(VScrollArea(inner))
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        host_card, host_layout = section_card(t("netbridge.host_title"))
        self._host_heading = host_layout.itemAt(0).widget()
        self.host = HostPanel(ctx)
        host_layout.addWidget(self.host)
        layout.addWidget(host_card)

        # 自己开服的人也会去朋友房间玩：留一个入口，不用为此切到客户端模式（要重启）
        join_row = QHBoxLayout()
        self.join_hint = QLabel(t("netjoin.entry_hint"))
        self.join_hint.setWordWrap(True)
        self.join_hint.setFont(theme.font("FONT_SIZE_SM"))
        self.join_hint.setProperty("muted", True)
        self.join_button = dialogs.style_button(QPushButton(), "secondary")
        self.join_button.clicked.connect(self._open_join)
        join_row.addWidget(self.join_hint, 1)
        join_row.addWidget(self.join_button)
        layout.addLayout(join_row)
        layout.addStretch()
        self._join_dialog: JoinRoomDialog | None = None
        ctx.netbridge_player.changed.connect(self._update_join_button)
        self._update_join_button()

    def _open_join(self) -> None:
        if self._join_dialog is None:              # 只建一次，关闭只是隐藏，输入的房间码也还在
            self._join_dialog = JoinRoomDialog(self.window(), self.ctx.netbridge_player,
                                               lambda: self.ctx.platform == Platform.STEAM)
        self._join_dialog.show()
        self._join_dialog.raise_()
        self._join_dialog.activateWindow()

    def _update_join_button(self) -> None:
        """按钮上带出连接状态：窗口关掉后也看得出还连着朋友的房间。"""
        session = self.ctx.netbridge_player
        key = "netjoin.entry_btn_joined" if session.joined else \
            "netjoin.entry_btn_connecting" if session.running else "netjoin.entry_btn"
        self.join_button.setText(t(key))

    def on_cluster_changed(self, cluster) -> None:
        self.host.set_cluster(cluster)

    def retranslate(self) -> None:
        self._host_heading.setText(t("netbridge.host_title"))
        self.host.retranslate()
        self.join_hint.setText(t("netjoin.entry_hint"))
        self._update_join_button()
        if self._join_dialog is not None:
            self._join_dialog.retranslate()
