"""好友直连「连接日志」：内存日志缓冲和实时查看控件（房主侧、玩家侧共用）。

- LogBuffer：线程安全的定长日志，引擎线程写、界面线程按"已看过几行"增量取。每行可带标记
  （直连 / 中继 / 断开），连上、切换路径、断开时写一行醒目的标记行，窗口里按标记上色加粗；
  标记为「明细」（frpc 的普通输出、引擎的英文调试行）的行默认折叠，勾选「显示详细日志」才显示。
- ConnectionLogView：标题行（可选标题、调用方的按钮、「显示详细日志」），当前连接大字（可省略），
  一行概要小标签（路径、延迟、流量等），勾选「显示详细日志」时再列出完整状态行，下面是实时追加的日志；
  显示时每 0.5 秒刷新。客户端模式页面、「好友直连」页直接嵌入。
"""

import re
import threading
import time
from collections import deque
from html import escape

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QFont, QTextBlockFormat, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QPlainTextEdit, QVBoxLayout, QWidget

from dstools.features.netbridge import path_state
from dstools.i18n import t
from dstools.qt import dialogs
from dstools.qt.theme import theme

_REFRESH_MS = 500

# 标记行的标记 -> 颜色键；直连是成功色，中继是横幅文字色（提醒但不算错误），断开是错误色
TAG_DIRECT, TAG_RELAY, TAG_DOWN = "direct", "relay", "down"
TAG_DETAIL = "detail"      # 明细行（frpc 普通输出、引擎调试）：默认折叠
_TAG_COLORS = {TAG_DIRECT: "SUCCESS", TAG_RELAY: "BANNER_TEXT", TAG_DOWN: "ERROR"}

# 普通日志行按内容上色：错误红、警告琥珀、成功绿；行首的「frpc |」和时间戳淡色
_PREFIX_RE = re.compile(r"(?:frpc \| )?(?:\d{4}[-/]\d{2}[-/]\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)? )?")
_ERROR_RE = re.compile(r"\[E\]|失败|出错|不可用|意外退出|已退出（退出码|crashed|\bfailed\b", re.IGNORECASE)
_SUCCESS_RE = re.compile(r"已连上|成功|已就绪|可以进房间|可以进游戏|start proxy success|login to server success")


def line_color(line: str, tag: str | None) -> str | None:
    """日志行正文的颜色键：标记行按标记；frpc 的 [W] 是警告（里面常带 error 字样，先判）；其余按关键字。"""
    if tag in _TAG_COLORS:
        return _TAG_COLORS[tag]
    if "[W]" in line:
        return "BANNER_TEXT"
    if _ERROR_RE.search(line):
        return "ERROR"
    if _SUCCESS_RE.search(line):
        return "SUCCESS"
    return None


def fmt_ms(value) -> str:
    """延迟显示：没有测到时为 --。"""
    return f"{value} ms" if value is not None else "--"


def fmt_bytes(value: int) -> str:
    """流量显示：KB / MB / GB（1024 进制，与樱花、Lolia 控制台一致）。"""
    kb = value / 1024
    if kb < 1024:
        return f"{kb:.0f} KB"
    mb = kb / 1024
    return f"{mb:.0f} MB" if mb < 1024 else f"{mb / 1024:.2f} GB"


# 走中继、仍在尝试直连时，在这些时刻（秒）往日志里写一行提示，之后每 10 分钟一次（不刷屏，又看得出没放弃）
_TRYING_NOTICES = (60, 120, 300, 600)
_TRYING_NOTICE_EVERY = 600


def trying_notice_due(trying_s, step: int) -> bool:
    """已尝试直连 trying_s 秒、已提示过 step 次：现在该不该再提示一次。"""
    if trying_s is None:
        return False
    if step < len(_TRYING_NOTICES):
        due = _TRYING_NOTICES[step]
    else:
        due = _TRYING_NOTICES[-1] + (step - len(_TRYING_NOTICES) + 1) * _TRYING_NOTICE_EVERY
    return trying_s >= due


def trying_text(trying_s: int) -> str:
    """日志里「已尝试多久」（中文，与日志其它行一致）。"""
    minutes = trying_s // 60
    return f"{minutes} 分钟" if minutes else f"{trying_s} 秒"


def path_tag(path) -> str:
    return TAG_DIRECT if path == path_state.DIRECT else TAG_RELAY


def path_key(status: dict) -> str:
    """界面上路径名的文案键：引擎 _path_status() 快照（含好友行）里的 path 与 direct_v4。"""
    if status.get("path") != path_state.DIRECT:
        return "netbridge.path_relay"
    return "netbridge.path_direct_v4" if status.get("direct_v4") else "netbridge.path_direct"


def log_path_name(path, v4: bool = False) -> str:
    """写进日志标记行的路径名（日志统一中文，与日志文件、日志包一致，不随界面语言变）。
    v4：直连走的是房主公网 IPv4。"""
    if path != path_state.DIRECT:
        return "中继"
    return "公网 IPv4 直连" if v4 else "IPv6 直连"


def timestamp() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


class LogBuffer:
    """定长日志行缓冲。total 是累计写入的行数（含已被挤掉的），读取方据此判断要追加哪些行。"""

    def __init__(self, maxlen: int = 500):
        self._lines: deque[tuple[str, str | None]] = deque(maxlen=maxlen)
        self._total = 0
        self._lock = threading.Lock()

    def append(self, line: str, tag: str | None = None) -> None:
        with self._lock:
            self._lines.append((line, tag))
            self._total += 1

    def mark(self, text: str, tag: str) -> str:
        """醒目的状态标记行：连上、切换路径、断开。返回写入的行，调用方据此一并落盘。"""
        line = f"{timestamp()} ==== {text} ===="
        self.append(line, tag)
        return line

    def text(self) -> str:
        with self._lock:
            return "\n".join(line for line, _tag in self._lines)

    def since(self, seen: int) -> tuple[int, list[tuple[str, str | None]], bool]:
        """返回 (累计行数, [(行, 标记)], 是否整体重填)：看过的行已被挤掉时给出全部现存行并要求重填，否则只给新行。"""
        with self._lock:
            total, lines = self._total, list(self._lines)
        missing = total - seen
        if missing < 0 or missing > len(lines):
            return total, lines, True
        return total, lines[len(lines) - missing:] if missing else [], False


def chip(label: str, value: str, color_key: str | None = None) -> tuple[str, str, str | None]:
    """概要小标签：（名称, 值, 值的颜色键或 None）。"""
    return label, value, color_key


class _Chip(QLabel):
    """概要小标签：淡底圆角，名称淡色、值加粗（可上色）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFont(theme.font("FONT_SIZE_SM"))
        self.setTextFormat(Qt.TextFormat.RichText)
        self._spec = None

    def set_spec(self, spec) -> None:
        if spec == self._spec:
            return
        self._spec = spec
        label, value, color_key = spec
        muted, text = theme.hex("TEXT_MUTED"), theme.hex("TEXT")
        value_color = theme.hex(color_key) if color_key else text
        self.setText(f"<span style='color:{muted}'>{escape(label)}</span>&nbsp;"
                     f"<b style='color:{value_color}'>{escape(value)}</b>")
        base = theme.color(color_key or "PRIMARY")
        self.setStyleSheet(f"background: rgba({base.red()}, {base.green()}, {base.blue()}, 26);"
                           f" border-radius: 9px; padding: 2px 9px;")

    def restyle(self) -> None:
        spec, self._spec = self._spec, None
        if spec is not None:
            self.set_spec(spec)


class _LogEdit(QPlainTextEdit):
    """日志框：首选高度就是最小高度，多出的空间靠布局伸缩分给它。

    坑（离屏实测）：页面里有自动换行的文字时，VScrollArea（QScrollArea）按 heightForWidth 也就是各控件的
    首选高度排版内容；QPlainTextEdit 默认首选高度约 192，比设的最小高度大，内容被撑得比可视区域高，
    窗口不高时日志框底边就被截在滚动区外面。"""

    def sizeHint(self) -> QSize:
        return QSize(super().sizeHint().width(), self.minimumHeight())


class ConnectionLogView(QWidget):
    """连接日志内容：标题行、当前连接大字（可省略）、概要小标签、详细状态（勾选时）、实时日志。
    只在显示时刷新（每 0.5 秒），切走页签、最小化到托盘时不空转。
    「好友直连」页（房主、加入好友房间两个子页签）和客户端模式页面都用它。

    日志同开服控制台一样优先显示末尾：在底部时跟随新行，往上翻看时不动，翻回底部恢复跟随；
    内容或布局变化（首次显示、窗口拉高）时只要在跟随就贴到最后一行，每次重新显示都回到末尾。

    buffer() 返回当前要看的 LogBuffer（房主侧随存档切换，可能为 None），headline() 返回
    (当前连接一行文字, 标记或 None)，为 None 时不显示这一行（页面上已有状态行），
    status() 返回 (概要小标签列表（chip() 的结果）, 详细状态行列表)：概要一直显示，详细状态只在勾选
    「显示详细日志」时显示（好友多时一人一行，平时不占地方）。
    title：标题行左侧的标题（None 时不显示）；actions：标题行右侧调用方的按钮（如「重试直连」）。"""

    def __init__(self, buffer, headline, status, min_log_height: int = 260, title: str | None = None,
                 actions=(), parent=None):
        super().__init__(parent)
        self._buffer_func, self._headline_func, self._status_func = buffer, headline, status
        self._buffer = None
        self._seen = 0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(dialogs.DIALOG_SPACING)
        # 标题行：标题 | 伸缩 | 调用方按钮 |「显示详细日志」（frpc、引擎的英文明细和完整状态默认折叠，出问题时再展开）
        header = QHBoxLayout()
        header.setSpacing(10)
        # 先挂到控件下再设可见：没有父控件时 setVisible(True) 会先当独立小窗口闪一下
        self.title_label = QLabel(title or "", self)
        self.title_label.setProperty("heading", True)
        self.title_label.setFont(theme.font("FONT_SIZE_BASE", bold=True))
        self.title_label.setVisible(title is not None)
        header.addWidget(self.title_label)
        header.addStretch(1)
        self.detail_check = QCheckBox(t("netlog.show_detail"), self)
        self.detail_check.setFont(theme.font("FONT_SIZE_SM"))
        self.detail_check.toggled.connect(self._on_detail_toggled)
        header.addWidget(self.detail_check)
        for button in actions:
            header.addWidget(button)
        layout.addLayout(header)
        self.headline_label = QLabel(self)
        self.headline_label.setWordWrap(True)
        self.headline_label.setFont(theme.font("FONT_SIZE_MD", bold=True))
        self.headline_label.setVisible(headline is not None)
        layout.addWidget(self.headline_label)
        # 概要小标签一行（个数随状态变，只在个数变化时增删）
        self.chips_box = QWidget(self)
        self._chips_row = QHBoxLayout(self.chips_box)
        self._chips_row.setContentsMargins(0, 0, 0, 0)
        self._chips_row.setSpacing(6)
        self._chips_row.addStretch(1)
        self._chips: list[_Chip] = []
        layout.addWidget(self.chips_box)
        self.status_label = QLabel(self)
        self.status_label.setWordWrap(True)
        self.status_label.setFont(theme.font("FONT_SIZE_SM"))
        self.status_label.setProperty("muted", True)
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status_label.hide()
        layout.addWidget(self.status_label)
        theme.changed.connect(self._restyle_chips)
        self.view = _LogEdit()
        self.view.setReadOnly(True)
        # 长行（frpc 配置路径等）按宽度换行，不出横向滚动条
        self.view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.view.setFont(theme.font("FONT_SIZE_SM"))
        self.view.setPlaceholderText(t("netlog.empty"))
        self.view.setMinimumHeight(min_log_height)
        layout.addWidget(self.view, 1)
        self._follow = True
        bar = self.view.verticalScrollBar()
        bar.valueChanged.connect(self._on_scrolled)
        bar.rangeChanged.connect(self._on_range_changed)

        self._timer = QTimer(self)
        self._timer.setInterval(_REFRESH_MS)
        self._timer.timeout.connect(self.refresh)

    def showEvent(self, event) -> None:
        self._follow = True
        self._timer.start()
        self.refresh()
        self._scroll_to_end()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def _on_detail_toggled(self, _checked: bool) -> None:
        self._buffer = None                      # 下次刷新整体重填
        self._follow = True
        self.refresh()

    def _scroll_to_end(self) -> None:
        bar = self.view.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _on_scrolled(self, value: int) -> None:
        self._follow = value >= self.view.verticalScrollBar().maximum() - 4

    def _on_range_changed(self, _minimum: int, maximum: int) -> None:
        if self._follow:
            self.view.verticalScrollBar().setValue(maximum)

    def refresh(self) -> None:
        if self._headline_func is not None:
            text, tag = self._headline_func()
            self.headline_label.setText(text)
            color = _TAG_COLORS.get(tag)
            self.headline_label.setStyleSheet(f"color: {theme.hex(color)};" if color else "")
        chips, details = self._status_func()
        self._show_chips(chips)
        show_details = self.detail_check.isChecked() and bool(details)
        if show_details:
            self.status_label.setText("\n".join(details))
        self.status_label.setVisible(show_details)
        buffer = self._buffer_func()
        if buffer is not self._buffer:            # 房主侧切了存档：换成那个存档的日志
            self._buffer, self._seen = buffer, 0
            self.view.clear()
        if buffer is None:
            return
        total, lines, reset = buffer.since(self._seen)
        self._seen = total
        if not lines and not reset:
            return
        if reset:                                 # 重填（换存档、行被挤掉）后回到末尾
            self.view.clear()
            self._follow = True
        detail = self.detail_check.isChecked()
        for line, line_tag in lines:
            if line_tag != TAG_DETAIL or detail:
                self._append(line, line_tag)
        if self._follow:
            self._scroll_to_end()

    def _show_chips(self, chips: list) -> None:
        while len(self._chips) < len(chips):       # 插在末尾伸缩项之前，靠左排
            label = _Chip(self.chips_box)
            self._chips_row.insertWidget(len(self._chips), label)
            self._chips.append(label)
        while len(self._chips) > len(chips):
            label = self._chips.pop()
            self._chips_row.removeWidget(label)
            label.deleteLater()
        for label, spec in zip(self._chips, chips):
            label.set_spec(spec)
        self.chips_box.setVisible(bool(chips))

    def _restyle_chips(self) -> None:
        for label in self._chips:
            label.restyle()

    def _append(self, line: str, tag: str | None) -> None:
        """追加一行：时间戳和「frpc |」前缀淡色，正文按 line_color() 上色；标记行加粗。
        坑：appendPlainText / appendHtml 新起的段落会沿用上一段的字符格式，标记行之后的普通行全被染色加粗；
        所以每一段都用显式的字符格式插入。"""
        color = line_color(line, tag)
        body = QTextCharFormat()
        if color is not None:
            body.setForeground(theme.color(color))
        if tag in _TAG_COLORS:
            body.setFontWeight(QFont.Weight.Bold)
        prefix = QTextCharFormat()
        prefix.setForeground(theme.color("TEXT_MUTED"))
        match = _PREFIX_RE.match(line)
        cursor = QTextCursor(self.view.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        if not self.view.document().isEmpty():
            cursor.insertBlock(QTextBlockFormat(), body)
        if match and match.end():
            cursor.insertText(line[:match.end()], prefix)
            line = line[match.end():]
        cursor.insertText(line, body)
