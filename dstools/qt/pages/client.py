"""客户端模式的唯一页面：只有「加入好友房间」（粘贴房间码、连接、启动游戏、复制日志）。

连接本身在 ctx.netbridge_player，与完整模式「好友直连」页签下半部分是同一个面板。
"""

from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from dstools.i18n import t
from dstools.models import Platform
from dstools.qt.pages.base import Page
from dstools.qt.theme import theme
from dstools.qt.tunnel.netbridge_join import JoinRoomPanel
from dstools.qt.widgets import Card, VScrollArea, section_card


class ClientPage(Page):
    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 12, 24, 12)
        # 外框与其它主页签一致：外层边框内部全透明，内容卡片自带底色
        frame = Card(radius=15, alpha=0, border=True)
        outer.addWidget(frame)
        frame_layout = QVBoxLayout(frame)
        frame_layout.setContentsMargins(22, 14, 22, 14)
        inner = QWidget()
        frame_layout.addWidget(VScrollArea(inner))   # 窗口矮时出现滚动条，不把文字压扁
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        join_card, join_layout = section_card(t("netjoin.title"))
        self._join_heading = join_layout.itemAt(0).widget()
        self.join = JoinRoomPanel(ctx.netbridge_player, lambda: ctx.platform == Platform.STEAM)
        join_layout.addWidget(self.join)
        layout.addWidget(join_card)

        # 告诉用户为什么只有这一块、要开服去哪里切换
        self.mode_hint = QLabel()
        self.mode_hint.setWordWrap(True)
        self.mode_hint.setFont(theme.font("FONT_SIZE_SM"))
        self.mode_hint.setProperty("muted", True)
        layout.addWidget(self.mode_hint)
        layout.addStretch()
        self.retranslate()

    def retranslate(self) -> None:
        self._join_heading.setText(t("netjoin.title"))
        self.mode_hint.setText(t("client.mode_hint"))
        self.join.retranslate()
