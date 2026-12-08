"""好友直连「连接日志」：内存日志缓冲和实时查看窗口（房主侧、玩家侧共用）。

- LogBuffer：线程安全的定长日志，引擎线程写、界面线程按"已看过几行"增量取。
- ConnectionLogDialog：非模态窗口，上面是每秒刷新的详细状态（路径、延迟、切换次数、流量等），
  下面是实时追加的日志；可复制（状态加日志一起，方便发群）。关掉窗口不影响连接。
"""

import threading
from collections import deque

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QPlainTextEdit, QPushButton

from dstools.i18n import t
from dstools.qt import dialogs
from dstools.qt.theme import theme

_REFRESH_MS = 1000


def fmt_ms(value) -> str:
    """延迟显示：没有测到时为 --。"""
    return f"{value} ms" if value is not None else "--"


class LogBuffer:
    """定长日志行缓冲。total 是累计写入的行数（含已被挤掉的），读取方据此判断要追加哪些行。"""

    def __init__(self, maxlen: int = 500):
        self._lines: deque[str] = deque(maxlen=maxlen)
        self._total = 0
        self._lock = threading.Lock()

    def append(self, line: str) -> None:
        with self._lock:
            self._lines.append(line)
            self._total += 1

    def text(self) -> str:
        with self._lock:
            return "\n".join(self._lines)

    def since(self, seen: int) -> tuple[int, list[str], bool]:
        """返回 (累计行数, 行列表, 是否整体重填)：看过的行已被挤掉时给出全部现存行并要求重填，否则只给新行。"""
        with self._lock:
            total, lines = self._total, list(self._lines)
        missing = total - seen
        if missing < 0 or missing > len(lines):
            return total, lines, True
        return total, lines[len(lines) - missing:] if missing else [], False


class ConnectionLogDialog(dialogs.Dialog):
    """连接日志窗口。buffer() 返回当前要看的 LogBuffer（房主侧随存档切换，可能为 None），
    status() 返回详细状态的若干行；两者每秒取一次。"""

    def __init__(self, parent, title: str, buffer, status, copied_text: str):
        super().__init__(parent, title, "lg")
        self.setModal(False)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._buffer_func, self._status_func = buffer, status
        self._copied_text = copied_text
        self._buffer = None
        self._seen = 0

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
            self.view.setPlainText("\n".join(lines))
        else:
            for line in lines:
                self.view.appendPlainText(line)
        if at_bottom or reset:
            bar.setValue(bar.maximum())

    def _copy(self) -> None:
        text = "\n".join(self._status_func())
        if self._buffer is not None:
            text += "\n\n" + self._buffer.text()
        QGuiApplication.clipboard().setText(text)
        dialogs.show_toast(self, self._copied_text, near=self.copy_button)


def open_log_dialog(owner, attr: str, title: str, buffer, status, copied_text: str) -> None:
    """打开（已开着时切到前台）owner 上记在 attr 的日志窗口。"""
    dialog = getattr(owner, attr, None)
    try:
        if dialog is not None and dialog.isVisible():
            dialog.raise_()
            dialog.activateWindow()
            return
    except RuntimeError:                          # 窗口关闭后 C++ 对象已删除
        pass
    dialog = ConnectionLogDialog(owner.window(), title, buffer, status, copied_text)
    setattr(owner, attr, dialog)
    dialog.show()
