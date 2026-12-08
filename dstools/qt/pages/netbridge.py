"""「好友直连」页签：「我开房」（跟着当前存档，开启/关闭、复制房间码、已连接的好友、连接日志）。

完整模式不提供「加入好友房间」：加入朋友的房间在客户端模式（pages/client.py）里做。
运行逻辑不在页面里：房主侧由 ctx.netbridge_host 随开服拉起，页面第一次切过来才创建。
"""

from PySide6.QtWidgets import QVBoxLayout, QWidget

from dstools.i18n import t
from dstools.qt.pages.base import Page
from dstools.qt.tunnel.netbridge_host_panel import HostPanel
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
        layout.addStretch()

    def on_cluster_changed(self, cluster) -> None:
        self.host.set_cluster(cluster)

    def retranslate(self) -> None:
        self._host_heading.setText(t("netbridge.host_title"))
        self.host.retranslate()
