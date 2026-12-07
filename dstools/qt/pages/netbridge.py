"""「好友直连」页签：上面「我开房」（跟着当前存档，开启/关闭、复制房间码、已连接的好友），
下面「加入好友房间」（粘贴房间码连接，不依赖存档）。

运行逻辑不在页面里：房主侧由 ctx.netbridge_host 随开服拉起，玩家侧连接在 ctx.netbridge_player，
页面第一次切过来才创建，切走后连接照常保持。
"""

from PySide6.QtWidgets import QVBoxLayout

from dstools.i18n import t
from dstools.models import Platform
from dstools.qt.pages.base import Page
from dstools.qt.tunnel.netbridge_host_panel import HostPanel
from dstools.qt.tunnel.netbridge_join import JoinRoomPanel
from dstools.qt.widgets import Card, section_card


class NetbridgePage(Page):
    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 12, 24, 12)
        # 外层边框内部全透明，跟其它主页签统一；两块内容卡片各自有底色
        frame = Card(radius=15, alpha=0, border=True)
        outer.addWidget(frame)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(22, 14, 22, 14)
        layout.setSpacing(12)

        host_card, host_layout = section_card(t("netbridge.host_title"))
        self._host_heading = host_layout.itemAt(0).widget()
        self.host = HostPanel(ctx)
        host_layout.addWidget(self.host)
        layout.addWidget(host_card)

        join_card, join_layout = section_card(t("netjoin.title"))
        self._join_heading = join_layout.itemAt(0).widget()
        self.join = JoinRoomPanel(ctx.netbridge_player, lambda: ctx.platform == Platform.STEAM)
        join_layout.addWidget(self.join)
        layout.addWidget(join_card)
        layout.addStretch()

    def on_cluster_changed(self, cluster) -> None:
        self.host.set_cluster(cluster)

    def retranslate(self) -> None:
        self._host_heading.setText(t("netbridge.host_title"))
        self._join_heading.setText(t("netjoin.title"))
        self.host.retranslate()
        self.join.retranslate()
