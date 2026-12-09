"""「好友直连」页签：顶部子页签切换「我开房间」和「加入好友房间」，两边互不影响（可以同时开房间、去朋友房间玩）。

- 我开房间：房间卡片（跟着当前存档：房间名、开启/关闭房间、复制房间码、房间成员、房间设置），
  下面「连接日志」卡片（服务器存档才显示，占满剩余空间：好友概要、桥接和 frpc 实时日志）。
- 加入好友房间：与客户端模式页面同一套 JoinRoomView（面板卡片 + 连接日志），右下角「生成日志包」。
  子页签上带出连接状态（连接中 / 已连接），切到「我开房间」也看得出还连着朋友的房间。

运行逻辑不在页面里：房主侧由 ctx.netbridge_host 随开服拉起，玩家侧连接在 ctx.netbridge_player，
页面第一次切过来才创建；切子页签、切走页签后连接照常保持。
"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QStackedWidget, QVBoxLayout, QWidget

from dstools.i18n import t
from dstools.models import Platform, SaveSource
from dstools.qt.pages.base import Page
from dstools.qt.theme import theme
from dstools.qt.tunnel.netbridge_host_panel import HostPanel
from dstools.qt.tunnel.netbridge_join import JoinRoomView
from dstools.qt.tunnel.netbridge_log import ConnectionLogView
from dstools.qt.widgets import Card, PillTabBar, VScrollArea, section_card

_TAB_HOST, _TAB_JOIN = 0, 1


class NetbridgePage(Page):
    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 12, 24, 12)
        # 外层边框内部全透明，跟其它主页签统一；内容卡片自带底色
        frame = Card(radius=15, alpha=0, border=True)
        outer.addWidget(frame)
        frame_layout = QVBoxLayout(frame)
        frame_layout.setContentsMargins(22, 10, 22, 14)
        frame_layout.setSpacing(8)

        # 子页签行：左边「我开房间 | 加入好友房间」，右边一句说明（参数同「服务器配置」页的子页签）
        tab_row = QHBoxLayout()
        tab_row.setSpacing(12)
        self.tabs = PillTabBar(["", ""], height=36, pill_height=28, font_size_key="FONT_SIZE_BASE", margin=0)
        self.tabs.current_changed.connect(self._on_tab_changed)
        self._tab_labels: list[str] = []
        self.tabs_hint = QLabel()
        self.tabs_hint.setFont(theme.font("FONT_SIZE_SM"))
        self.tabs_hint.setProperty("muted", True)
        tab_row.addWidget(self.tabs)
        tab_row.addStretch(1)
        tab_row.addWidget(self.tabs_hint, 0, Qt.AlignmentFlag.AlignVCenter)
        frame_layout.addLayout(tab_row)
        self.stack = QStackedWidget()
        frame_layout.addWidget(self.stack, 1)

        # ---- 我开房间 ----
        host_page = QWidget()
        layout = QVBoxLayout(host_page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        host_card, host_layout = section_card()          # 标题在 HostPanel 的标题行里（与状态、按钮同一行）
        self.host = HostPanel(ctx)
        host_layout.addWidget(self.host)
        layout.addWidget(host_card)
        # 房主侧连接日志直接放在页面上：当前连接已在上面的状态行，这里只放概要小标签和日志（每个好友的详情
        # 勾选「显示详细日志」才列出，好友多了也不挤占日志）。标题行右边是房间卡片的「重试直连」
        # （有好友走中继时才显示；按钮和逻辑仍归 HostPanel）
        self.log_card, log_layout = section_card()
        self.log_view = ConnectionLogView(lambda: ctx.netbridge_host.log_buffer(self.host._cluster), None,
                                          self.host.log_status, min_log_height=140, title=t("netlog.card_title"),
                                          actions=[self.host.retry_button])
        log_layout.addWidget(self.log_view, 1)
        layout.addWidget(self.log_card, 1)             # 占满剩余空间；本地存档隐藏时由末尾的伸缩项占位
        layout.addStretch()
        self.stack.addWidget(VScrollArea(host_page))   # 窗口矮时出现滚动条，而不是把各行文字压扁

        # ---- 加入好友房间 ----
        join_page = QWidget()
        join_layout = QVBoxLayout(join_page)
        join_layout.setContentsMargins(0, 0, 0, 0)
        join_layout.setSpacing(8)
        self.join_view = JoinRoomView(ctx.netbridge_player, lambda: self.ctx.platform == Platform.STEAM)
        join_layout.addWidget(VScrollArea(self.join_view), 1)
        # 「生成日志包」放在滚动区外的右下角：内容比窗口高时也一直看得到
        bundle_row = QHBoxLayout()
        bundle_row.addStretch(1)
        bundle_row.addWidget(self.join_view.panel.bundle_button)
        join_layout.addLayout(bundle_row)
        self.stack.addWidget(join_page)

        # 已经连着朋友的房间（页面第一次切过来时）：直接显示「加入好友房间」
        start = _TAB_JOIN if ctx.netbridge_player.running else _TAB_HOST
        self.tabs.set_current_index(start)
        self.stack.setCurrentIndex(start)
        ctx.netbridge_player.changed.connect(self._update_tab_labels)
        self.retranslate()

    def _on_tab_changed(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        if index == _TAB_JOIN:                     # 刚复制了朋友的房间码再切过来：自动填上
            self.join_view.panel.fill_from_clipboard()

    def _update_tab_labels(self) -> None:
        """「加入好友房间」子页签带出连接状态：切到「我开房间」也看得出还连着朋友的房间。"""
        session = self.ctx.netbridge_player
        key = "netbridge.tab_join_joined" if session.joined else \
            "netbridge.tab_join_connecting" if session.running else "netbridge.tab_join"
        labels = [t("netbridge.tab_host"), t(key)]
        if labels != self._tab_labels:             # 每秒都有状态快照，文字变了才重排
            self._tab_labels = labels
            self.tabs.set_labels(labels)

    def on_cluster_changed(self, cluster) -> None:
        self.host.set_cluster(cluster)
        # 只有服务器存档能开房；本地存档没有日志可看
        self.log_card.setVisible(cluster is not None and cluster.source == SaveSource.SERVER)

    def retranslate(self) -> None:
        self.host.retranslate()
        self.log_view.title_label.setText(t("netlog.card_title"))
        self.join_view.retranslate()
        self.tabs_hint.setText(t("netbridge.tabs_hint"))
        self._update_tab_labels()
