"""好友直连的「房间成员」列表：房主一行，每个连进来的好友一行（头像圆点、名字、ID、直连/中继标签、到房主的延迟）。
房主侧（「好友直连」页）房主那一行带「改名」；玩家侧（加入好友房间）按房主发来的名单显示，自己那一行标「（我）」。

只按好友 ID 增删行，名字、路径、延迟原地更新：页面每 2 秒刷新一次，整列表重建会闪。
"""

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from dstools.features.netbridge import path_state
from dstools.i18n import t
from dstools.qt import dialogs
from dstools.qt.theme import theme
from dstools.qt.tunnel.netbridge_log import fmt_ms, path_key
from dstools.qt.widgets import Card


def _pill_style(color_key: str) -> str:
    """小标签：主题色文字，同色淡底，圆角。"""
    color = theme.color(color_key)
    return (f"color: {theme.hex(color_key)}; background: rgba({color.red()}, {color.green()}, {color.blue()}, 38);"
            f" border-radius: 9px; padding: 1px 9px;")


class _Avatar(QWidget):
    """名字首字的圆形头像（房主用主题主色，好友用强调色）。"""

    def __init__(self, color_key: str, parent=None):
        super().__init__(parent)
        self._text = ""
        self._color_key = color_key
        size = self.fontMetrics().height() * 2 + 4
        self.setFixedSize(size, size)

    def set_text(self, name: str) -> None:
        text = (name.strip()[:1] or "?").upper()
        if text != self._text:
            self._text = text
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.color(self._color_key))
        painter.drawEllipse(QRectF(self.rect()).adjusted(1, 1, -1, -1))
        painter.setPen(theme.color("CARD_BG"))
        painter.setFont(theme.font("FONT_SIZE_MD", bold=True))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._text)


class _MemberRow(QWidget):
    """一个成员：头像 | 名字 + 说明 | 标签 | 延迟（或按钮）。"""

    def __init__(self, color_key: str, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 3, 4, 3)
        layout.setSpacing(10)
        self.avatar = _Avatar(color_key, self)
        text_box = QVBoxLayout()
        text_box.setSpacing(0)
        self.name_label = QLabel(self)
        self.name_label.setFont(theme.font("FONT_SIZE_BASE", bold=True))
        self.sub_label = QLabel(self)
        self.sub_label.setFont(theme.font("FONT_SIZE_XS"))
        self.sub_label.setProperty("muted", True)
        text_box.addWidget(self.name_label)
        text_box.addWidget(self.sub_label)
        self.pill = QLabel(self)
        self.pill.setFont(theme.font("FONT_SIZE_SM"))
        self.pill.setAlignment(Qt.AlignmentFlag.AlignCenter)   # 好友各行标签等宽（见 set_members），文字居中
        self.rtt_label = QLabel(self)
        self.rtt_label.setFont(theme.font("FONT_SIZE_SM"))
        self.rtt_label.setMinimumWidth(self.rtt_label.fontMetrics().horizontalAdvance("9999 ms") + 6)
        self.rtt_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.avatar)
        layout.addLayout(text_box)
        layout.addStretch(1)
        layout.addWidget(self.pill, 0, Qt.AlignmentFlag.AlignVCenter)   # 标签按文字高度，不被行高拉高
        layout.addWidget(self.rtt_label)

    def set_pill(self, text: str, color_key: str) -> None:
        if self.pill.text() != text or self.pill.property("color_key") != color_key:
            self.pill.setText(text)
            self.pill.setProperty("color_key", color_key)
            self.pill.setStyleSheet(_pill_style(color_key))


class RoomMembersView(Card):
    """房间成员列表（淡底圆角卡片）。rename_requested：房主那一行点了「改名」（rename 为 False 时没有这个按钮）；
    kick_requested(好友 ID, 名字)：好友那一行点了「移出」（kick 为 True 时才有，房主侧用）。"""

    rename_requested = Signal()
    kick_requested = Signal(str, str)

    def __init__(self, parent=None, rename: bool = True, kick: bool = False):
        super().__init__(parent, radius=12, alpha=120, fill_key="CARD_BG")
        self._kick = kick
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(2)
        self.title = QLabel(self)
        self.title.setFont(theme.font("FONT_SIZE_SM", bold=True))
        self.title.setProperty("muted", True)
        layout.addWidget(self.title)
        self.host_row = _MemberRow("PRIMARY", self)
        self.rename_button = dialogs.style_button(QPushButton(self), "secondary")
        self.rename_button.clicked.connect(self.rename_requested)
        self.host_row.layout().addWidget(self.rename_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.rename_button.setVisible(rename)
        self.host_row.rtt_label.hide()
        layout.addWidget(self.host_row)
        self._rows_box = QVBoxLayout()
        self._rows_box.setSpacing(2)
        layout.addLayout(self._rows_box)
        self.empty_label = QLabel(self)
        self.empty_label.setWordWrap(True)
        self.empty_label.setFont(theme.font("FONT_SIZE_SM"))
        self.empty_label.setProperty("muted", True)
        self.empty_label.setContentsMargins(6, 2, 0, 2)
        layout.addWidget(self.empty_label)
        self._rows: dict[str, _MemberRow] = {}
        theme.changed.connect(self._restyle)

    def _restyle(self) -> None:
        for row in [self.host_row, *self._rows.values()]:
            key = row.pill.property("color_key")
            if key:
                row.pill.setStyleSheet(_pill_style(key))
            row.avatar.update()

    def set_members(self, host_name: str, host_sub: str, players: list[dict], empty_text: str,
                    me: str | None = None, total: int | None = None) -> None:
        """players：好友列表，每项有 id、name、path，延迟是 rtt（玩家侧名单）或 direct_rtt_ms/relay_rtt_ms（房主侧快照）。
        host_sub：房主那一行的小字（名字来源、专服状态）。empty_text：没有好友时的提示。
        me：自己的 ID（玩家侧，那一行标「（我）」）。total：名单只列了前面一部分时的总人数。"""
        total = len(players) if total is None else max(total, len(players))
        self.title.setText(t("netroom.members", n=total + 1))
        self.rename_button.setText(t("netjoin.rename_me_btn"))
        self.host_row.avatar.set_text(host_name or "?")
        self.host_row.name_label.setText(host_name or t("netroom.unnamed_host"))
        self.host_row.sub_label.setText(host_sub)
        self.host_row.set_pill(t("netroom.host_tag"), "PRIMARY")

        ids = [p.get("id", "?") for p in players]
        for pid in list(self._rows):
            if pid not in ids:
                row = self._rows.pop(pid)
                self._rows_box.removeWidget(row)
                row.deleteLater()
        for player in players:
            pid = player.get("id", "?")
            row = self._rows.get(pid)
            if row is None:
                row = self._rows[pid] = _MemberRow("ACCENT", self)   # 创建时挂父控件，免得先闪独立小窗口
                if self._kick:
                    row.kick_button = dialogs.style_button(QPushButton(t("netroom.kick_btn"), row), "secondary")
                    row.kick_button.clicked.connect(
                        lambda _checked=False, r=row, i=pid: self.kick_requested.emit(i, r.name_label.text()))
                    row.layout().addWidget(row.kick_button, 0, Qt.AlignmentFlag.AlignVCenter)
                self._rows_box.addWidget(row)
            name = player.get("name") or t("netroom.unnamed")
            row.avatar.set_text(name)
            row.name_label.setText(t("netroom.me", name=name) if pid == me else name)
            # 只有房主侧快照带 peer_ipv6；明确为 False 才标出好友没有 IPv6（只能走中继）
            no_ipv6 = player.get("peer_ipv6") is False
            row.sub_label.setText(t("netroom.player_sub_no_ipv6" if no_ipv6 else "netroom.player_sub", id=pid))
            direct = player.get("path") == path_state.DIRECT
            # 房主侧快照带 direct_up：走直连却往返不通（仅 IPv6 没有中继可退）标「直连中断」；刚连上还没测过往返不算
            down = direct and player.get("direct_up") is False and player.get("direct_rtt_ms") is not None
            if down:
                row.set_pill(t("netbridge.path_down"), "ERROR")
            else:
                row.set_pill(t(path_key(player)),
                             "SUCCESS" if direct else "BANNER_TEXT")
            rtt = player["rtt"] if "rtt" in player else player.get("direct_rtt_ms" if direct else "relay_rtt_ms")
            row.rtt_label.setText(fmt_ms(rtt))
        # 好友各行的连接方式标签等宽（按最宽一个的 sizeHint，不按字宽），右边延迟一列对齐、左边缘不参差
        pills = [row.pill for row in self._rows.values()]
        width = max((pill.sizeHint().width() for pill in pills), default=0)
        for pill in pills:
            if pill.minimumWidth() != width:
                pill.setMinimumWidth(width)
        more = total - len(players)
        text = t("netroom.more", n=more) if more > 0 else empty_text if not players else ""
        self.empty_label.setText(text)
        self.empty_label.setVisible(bool(text))
