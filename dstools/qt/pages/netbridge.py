"""「好友直连」页签：房间卡片（跟着当前存档：房间名、开启/关闭房间、复制房间码、房间成员、房间设置），
下面「连接日志」卡片（服务器存档才显示，占满剩余空间：每个好友的路径与延迟、桥接和 frpc 实时日志），
最下面一行「加入好友房间…」入口：打开非模态窗口加入朋友的房间，不用切换到客户端模式。

运行逻辑不在页面里：房主侧由 ctx.netbridge_host 随开服拉起，玩家侧连接在 ctx.netbridge_player，
页面第一次切过来才创建；加入房间窗口关掉、切走页签后连接照常保持。
"""

from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from dstools.i18n import t
from dstools.models import Platform, SaveSource
from dstools.qt import dialogs
from dstools.qt.pages.base import Page
from dstools.qt.theme import theme
from dstools.qt.tunnel.netbridge_host_panel import HostPanel
from dstools.qt.tunnel.netbridge_join import JoinRoomDialog
from dstools.qt.tunnel.netbridge_log import ConnectionLogView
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

        host_card, host_layout = section_card()          # 标题在 HostPanel 的标题行里（与状态、按钮同一行）
        self.host = HostPanel(ctx)
        host_layout.addWidget(self.host)
        layout.addWidget(host_card)

        # 房主侧连接日志直接放在页面上：当前连接已在上面的状态行，这里只放详细状态和日志
        self.log_card, log_layout = section_card()
        log_header = QHBoxLayout()                    # 标题和复制按钮同一行，省出一行给日志
        self._log_heading = QLabel()
        self._log_heading.setProperty("heading", True)
        self._log_heading.setFont(theme.font("FONT_SIZE_BASE", bold=True))
        self.copy_log_button = dialogs.style_button(QPushButton(), "secondary")
        self.copy_log_button.clicked.connect(self._copy_log)
        log_header.addWidget(self._log_heading)
        log_header.addStretch(1)
        log_header.addWidget(self.copy_log_button)
        log_layout.addLayout(log_header)
        self.log_view = ConnectionLogView(lambda: ctx.netbridge_host.log_buffer(self.host._cluster), None,
                                          self.host.log_status_lines, min_log_height=140)
        log_layout.addWidget(self.log_view, 1)
        layout.addWidget(self.log_card, 1)             # 占满剩余空间；本地存档隐藏时由末尾的伸缩项占位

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
        self._log_heading.setText(t("netlog.card_title"))
        self.copy_log_button.setText(t("netlog.copy_btn"))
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

    def _copy_log(self) -> None:
        # 当前连接一行放最前面，发到群里一眼能看出直连还是中继
        text = "\n".join(self.host.log_copy_header()) + "\n" + self.log_view.copy_text()
        QGuiApplication.clipboard().setText(text)
        dialogs.show_toast(self.window(), t("netlog.copied"), near=self.copy_log_button)

    def on_cluster_changed(self, cluster) -> None:
        self.host.set_cluster(cluster)
        # 只有服务器存档能开房；本地存档没有日志可看
        self.log_card.setVisible(cluster is not None and cluster.source == SaveSource.SERVER)

    def retranslate(self) -> None:
        self.host.retranslate()
        self._log_heading.setText(t("netlog.card_title"))
        self.copy_log_button.setText(t("netlog.copy_btn"))
        self.join_hint.setText(t("netjoin.entry_hint"))
        self._update_join_button()
        if self._join_dialog is not None:
            self._join_dialog.retranslate()
