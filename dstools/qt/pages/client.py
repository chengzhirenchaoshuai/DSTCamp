"""客户端模式的唯一页面：「加入好友房间」（标题行带状态和我的名字；粘贴房间码、连接，连上后复制命令、启动游戏），
下面直接嵌着「连接日志」（标题行有「显示详细日志」「重试直连」；概要小标签 + 实时日志，占满剩余空间），
最下面一行是模式说明和右下角的「生成日志包」。

连接本身在 ctx.netbridge_player；完整模式在「好友直连」页签点「加入好友房间…」打开同一个面板。
"""

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from dstools.i18n import t
from dstools.qt.pages.base import Page
from dstools.qt.theme import theme
from dstools.qt.tunnel.netbridge_join import JoinRoomPanel
from dstools.qt.tunnel.netbridge_log import ConnectionLogView
from dstools.qt.widgets import Card, VScrollArea, section_card
from dstools.shared.steam_discovery import find_steam_root_from_registry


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

        join_card, join_layout = section_card()         # 标题在面板的标题行里（与状态同一行）
        # 没有存档栏可切平台（新用户默认记的是 Steam）：按本机是否装了 Steam 决定显示「启动游戏」，
        # 只装了 WeGame 的朋友只留「复制命令」
        self.join = JoinRoomPanel(ctx.netbridge_player, lambda: find_steam_root_from_registry() is not None,
                                  embedded=True)
        join_layout.addWidget(self.join)
        layout.addWidget(join_card)

        # 连接日志直接放在页面上：当前连接已在上面的状态行，这里不再重复大字，只放概要小标签和日志；
        # 标题行右边是面板的「重试直连」（走中继时才显示，按钮和逻辑仍在面板）
        log_card, log_layout = section_card()
        self.log_view = ConnectionLogView(lambda: ctx.netbridge_player.log, None, self.join.log_status,
                                          min_log_height=140, title=t("netlog.card_title"),
                                          actions=[self.join.retry_button])
        log_layout.addWidget(self.log_view, 1)
        layout.addWidget(log_card, 1)                  # 占满剩余空间

        # 最下面一行：左边说明为什么只有这一块、要开服去哪里切换，右下角是面板的「生成日志包」。
        # 放在滚动区外面固定在外框底部：内容比窗口高时也一直看得到
        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 8, 0, 0)
        bottom.setSpacing(12)
        self.mode_hint = QLabel()
        self.mode_hint.setWordWrap(True)
        self.mode_hint.setFont(theme.font("FONT_SIZE_SM"))
        self.mode_hint.setProperty("muted", True)
        bottom.addWidget(self.mode_hint, 1)
        bottom.addWidget(self.join.bundle_button, 0, Qt.AlignmentFlag.AlignVCenter)
        frame_layout.addLayout(bottom)
        self.retranslate()
        # 朋友多半是先复制好房间码再打开 DSTCamp，或复制后切回窗口：启动和每次切回时看一眼剪贴板
        QGuiApplication.instance().applicationStateChanged.connect(self._on_app_state)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        QTimer.singleShot(300, self.join.fill_from_clipboard)   # 等窗口显示稳定再弹轻提示

    def _on_app_state(self, state) -> None:
        if state == Qt.ApplicationState.ApplicationActive and self.isVisible():
            self.join.fill_from_clipboard()

    def retranslate(self) -> None:
        self.log_view.title_label.setText(t("netlog.card_title"))
        self.mode_hint.setText(t("client.mode_hint"))
        self.join.retranslate()
