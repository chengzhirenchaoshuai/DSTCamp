"""好友直连「连接日志」：内存日志缓冲和实时查看窗口（房主侧、玩家侧共用）。

- LogBuffer：线程安全的定长日志，引擎线程写、界面线程按"已看过几行"增量取。每行可带标记
  （直连 / 中继 / 断开），连上、切换路径、断开时写一行醒目的标记行，窗口里按标记上色加粗；
  标记为「明细」（frpc 的普通输出、引擎的英文调试行）的行默认折叠，勾选「显示详细日志」才显示，复制时都带上。
- ConnectionLogView：最上面一行大字是当前连接（直连绿色、中继琥珀色），下面是详细状态
  （延迟、切换次数、流量等），再下面是实时追加的日志；显示时每 0.5 秒刷新。客户端模式页面直接嵌入。
- ConnectionLogDialog：装着 ConnectionLogView 的非模态窗口，可复制（状态加日志一起，方便发群），
  关掉窗口不影响连接。
"""

import threading
import time
from collections import deque

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont, QGuiApplication, QTextBlockFormat, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from dstools.features.netbridge import path_state
from dstools.i18n import t
from dstools.qt import dialogs
from dstools.qt.theme import theme

_REFRESH_MS = 500

# 标记行的标记 -> 颜色键；直连是成功色，中继是横幅文字色（提醒但不算错误），断开是错误色
TAG_DIRECT, TAG_RELAY, TAG_DOWN = "direct", "relay", "down"
TAG_DETAIL = "detail"      # 明细行（frpc 普通输出、引擎调试）：默认折叠
_TAG_COLORS = {TAG_DIRECT: "SUCCESS", TAG_RELAY: "BANNER_TEXT", TAG_DOWN: "ERROR"}


def fmt_ms(value) -> str:
    """延迟显示：没有测到时为 --。"""
    return f"{value} ms" if value is not None else "--"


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


def log_path_name(path) -> str:
    """写进日志标记行的路径名（日志统一中文，与日志文件、日志包一致，不随界面语言变）。"""
    return "IPv6 直连" if path == path_state.DIRECT else "中继"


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


class ConnectionLogView(QWidget):
    """连接日志内容：当前连接大字（可省略）、详细状态、实时日志。只在显示时刷新（每 0.5 秒），
    切走页签、最小化到托盘时不空转。窗口（ConnectionLogDialog）和「好友直连」页、客户端模式页面都用它。

    日志同开服控制台一样优先显示末尾：在底部时跟随新行，往上翻看时不动，翻回底部恢复跟随；
    内容或布局变化（首次显示、窗口拉高）时只要在跟随就贴到最后一行，每次重新显示都回到末尾。

    buffer() 返回当前要看的 LogBuffer（房主侧随存档切换，可能为 None），headline() 返回
    (当前连接一行文字, 标记或 None)，为 None 时不显示这一行（页面上已有状态行），status() 返回详细状态的若干行。"""

    def __init__(self, buffer, headline, status, min_log_height: int = 260, parent=None):
        super().__init__(parent)
        self._buffer_func, self._headline_func, self._status_func = buffer, headline, status
        self._buffer = None
        self._seen = 0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(dialogs.DIALOG_SPACING)
        # 先挂到控件下再设可见：没有父控件时 setVisible(True) 会先当独立小窗口闪一下
        self.headline_label = QLabel(self)
        self.headline_label.setWordWrap(True)
        self.headline_label.setFont(theme.font("FONT_SIZE_MD", bold=True))
        self.headline_label.setVisible(headline is not None)
        layout.addWidget(self.headline_label)
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self.status_label.setFont(theme.font("FONT_SIZE_SM"))
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        # 详细状态右下角：「显示详细日志」（frpc、引擎的英文明细默认折叠，出问题时再展开）
        status_row = QHBoxLayout()
        status_row.addWidget(self.status_label, 1)
        self.detail_check = QCheckBox(t("netlog.show_detail"), self)
        self.detail_check.setFont(theme.font("FONT_SIZE_SM"))
        self.detail_check.setToolTip(t("netlog.show_detail_tip"))
        self.detail_check.toggled.connect(self._on_detail_toggled)
        status_row.addWidget(self.detail_check, 0, Qt.AlignmentFlag.AlignBottom)
        layout.addLayout(status_row)
        self.view = QPlainTextEdit()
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
        status = self._status_func()
        self.status_label.setText("\n".join(status))
        self.status_label.setVisible(bool(status))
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

    def _append(self, line: str, tag: str | None) -> None:
        """追加一行：标记行加粗上色，普通行用默认格式。
        坑：appendPlainText / appendHtml 新起的段落会沿用上一段的字符格式，标记行之后的普通行全被染色加粗；
        所以每一行都用显式的字符格式插入。"""
        fmt = QTextCharFormat()
        color = _TAG_COLORS.get(tag)
        if color is not None:
            fmt.setForeground(theme.color(color))
            fmt.setFontWeight(QFont.Weight.Bold)
        cursor = QTextCursor(self.view.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        if not self.view.document().isEmpty():
            cursor.insertBlock(QTextBlockFormat(), fmt)
        cursor.insertText(line, fmt)

    def copy_text(self) -> str:
        """「复制状态和日志」的内容：当前连接、详细状态、全部日志（不只是已显示的）。"""
        head = [self._headline_func()[0]] if self._headline_func is not None else []
        text = "\n".join(head + self._status_func())
        buffer = self._buffer_func()
        if buffer is not None:
            text += "\n\n" + buffer.text()
        return text.strip()


class ConnectionLogDialog(dialogs.Dialog):
    """连接日志窗口：非模态，关掉即销毁，不影响连接。"""

    def __init__(self, parent, title: str, buffer, headline, status, copied_text: str):
        super().__init__(parent, title, "lg")
        self.setModal(False)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._copied_text = copied_text
        self.log_view = ConnectionLogView(buffer, headline, status)
        self.body.addWidget(self.log_view, 1)
        self.copy_button = dialogs.style_button(QPushButton(t("netlog.copy_btn")), "secondary")
        self.copy_button.setAutoDefault(False)
        self.copy_button.clicked.connect(self._copy)
        close = QPushButton(t("dlg.close_btn"))
        close.clicked.connect(self.close)
        self.add_footer([self.copy_button], [close])
        dialogs.fit_to_screen(self, dialogs.DIALOG_WIDTHS["lg"], 560)

    def _copy(self) -> None:
        QGuiApplication.clipboard().setText(self.log_view.copy_text())
        dialogs.show_toast(self, self._copied_text, near=self.copy_button)


def open_log_dialog(owner, attr: str, title: str, buffer, headline, status, copied_text: str) -> None:
    """打开（已开着时切到前台）owner 上记在 attr 的日志窗口。"""
    dialog = getattr(owner, attr, None)
    try:
        if dialog is not None and dialog.isVisible():
            dialog.raise_()
            dialog.activateWindow()
            return
    except RuntimeError:                          # 窗口关闭后 C++ 对象已删除
        pass
    dialog = ConnectionLogDialog(owner.window(), title, buffer, headline, status, copied_text)
    setattr(owner, attr, dialog)
    dialog.show()
