"""好友直连「连接日志」：内存日志缓冲和实时查看窗口（房主侧、玩家侧共用）。

- LogBuffer：线程安全的定长日志，引擎线程写、界面线程按"已看过几行"增量取。每行可带标记
  （直连 / 中继 / 断开），连上、切换路径、断开时写一行醒目的标记行，窗口里按标记上色加粗。
- ConnectionLogDialog：非模态窗口，最上面一行大字是当前连接（直连绿色、中继琥珀色），下面是详细状态
  （延迟、切换次数、流量等），再下面是实时追加的日志；每 0.5 秒刷新。可复制（状态加日志一起，方便发群）。
  关掉窗口不影响连接。
"""

import threading
import time
from collections import deque
from html import escape

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QPlainTextEdit, QPushButton

from dstools.features.netbridge import path_state
from dstools.i18n import t
from dstools.qt import dialogs
from dstools.qt.theme import theme

_REFRESH_MS = 500

# 标记行的标记 -> 颜色键；直连是成功色，中继是横幅文字色（提醒但不算错误），断开是错误色
TAG_DIRECT, TAG_RELAY, TAG_DOWN = "direct", "relay", "down"
_TAG_COLORS = {TAG_DIRECT: "SUCCESS", TAG_RELAY: "BANNER_TEXT", TAG_DOWN: "ERROR"}


def fmt_ms(value) -> str:
    """延迟显示：没有测到时为 --。"""
    return f"{value} ms" if value is not None else "--"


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


class ConnectionLogDialog(dialogs.Dialog):
    """连接日志窗口。buffer() 返回当前要看的 LogBuffer（房主侧随存档切换，可能为 None），
    headline() 返回 (当前连接一行文字, 标记或 None)，status() 返回详细状态的若干行；每 0.5 秒取一次。"""

    def __init__(self, parent, title: str, buffer, headline, status, copied_text: str):
        super().__init__(parent, title, "lg")
        self.setModal(False)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._buffer_func, self._headline_func, self._status_func = buffer, headline, status
        self._copied_text = copied_text
        self._buffer = None
        self._seen = 0

        self.headline_label = self.text_label("", size_key="FONT_SIZE_MD")
        self.headline_label.setFont(theme.font("FONT_SIZE_MD", bold=True))
        self.body.addWidget(self.headline_label)
        self.status_label = self.text_label("")
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.body.addWidget(self.status_label)
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.view.setFont(theme.font("FONT_SIZE_SM"))
        self.view.setPlaceholderText(t("netlog.empty"))
        self.view.setMinimumHeight(260)
        self.body.addWidget(self.view, 1)
        self.copy_button = dialogs.style_button(QPushButton(t("netlog.copy_btn")), "secondary")
        self.copy_button.setAutoDefault(False)
        self.copy_button.clicked.connect(self._copy)
        close = QPushButton(t("dlg.close_btn"))
        close.clicked.connect(self.close)
        self.add_footer([self.copy_button], [close])
        dialogs.fit_to_screen(self, dialogs.DIALOG_WIDTHS["lg"], 560)

        self._timer = QTimer(self)
        self._timer.setInterval(_REFRESH_MS)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh()

    def refresh(self) -> None:
        text, tag = self._headline_func()
        self.headline_label.setText(text)
        color = _TAG_COLORS.get(tag)
        self.headline_label.setStyleSheet(f"color: {theme.hex(color)};" if color else "")
        self.status_label.setText("\n".join(self._status_func()))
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
        bar = self.view.verticalScrollBar()
        at_bottom = bar.value() >= bar.maximum() - 4  # 用户往上翻着看时不把视图拽回底部
        if reset:
            self.view.clear()
        for line, line_tag in lines:
            self._append(line, line_tag)
        if at_bottom or reset:
            bar.setValue(bar.maximum())

    def _append(self, line: str, tag: str | None) -> None:
        color = _TAG_COLORS.get(tag)
        if color is None:
            self.view.appendPlainText(line)
        else:                                     # 标记行加粗上色；appendHtml 每次是新的一段，不影响后面的行
            self.view.appendHtml(f'<b style="color:{theme.hex(color)}">{escape(line)}</b>')

    def _copy(self) -> None:
        text = "\n".join([self._headline_func()[0], *self._status_func()])
        if self._buffer is not None:
            text += "\n\n" + self._buffer.text()
        QGuiApplication.clipboard().setText(text)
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
