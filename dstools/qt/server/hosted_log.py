"""游戏客户端开的本地存档（「创建游戏」）的只读日志页：放在本地服务器页的控制台标签栏里，内容来自实时监视读到的新日志行。

专服是游戏客户端拉起的，DSTCamp 拿不到它的命令输入，所以只能看不能发命令；要完整控制台就改由 DSTCamp 开这个存档。
页签接口与 ConsolePane 对齐（``proc.status``、``status_changed``、``request_close``），共用 ConsoleTabWidget。
发现问题时和世界控制台一样在页顶亮横幅（诊断、没加载上的 Mod），点击看详情；自动弹详情由本地服务器页负责。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from dstools.features.local_service.dedicated_server import ServerStatus
from dstools.i18n import t
from dstools.qt import dialogs
from dstools.qt.server.local_console import _CONSOLE_MAX_LINES, LogSearchMixin, report_detail_text
from dstools.qt.theme import theme
from dstools.shared.clipboard import copy_file_to_clipboard


def finding_detail(run) -> tuple[str, str]:
    """一条发现的详情窗（标题, 正文）：有诊断写诊断详情，没加载上的 Mod 逐个列出错误原文第一行。"""
    from dstools.features.local_service.server_diagnostics import summarize_mod_error

    if run.report is not None:
        related = tuple(run.mod_display.get(mod_id, mod_id) for mod_id in run.report.related_mods)
        title, text = run.report.title, report_detail_text(run.report, related)
    else:
        title = t("local.live_diag_mods_failed", count=len(run.failed_mods))
        lines = [t("local.hosted_failed_mods")]
        for mod_id in run.failed_mods:
            name = run.mod_display.get(mod_id, mod_id)
            error = run.mod_errors.get(mod_id)
            lines.append(f"  {name}{t('local.hosted_colon')}{summarize_mod_error(error)}" if error else f"  {name}")
        text = "\n".join(lines)
    return f"{title} - {run.shard_name}", text


class HostedLogPane(LogSearchMixin, QWidget):
    status_changed = Signal(object)

    def __init__(self, cluster_path, shard_name: str, log_path: Path, on_close, on_detail, parent=None):
        super().__init__(parent)
        self.log_path = Path(log_path)
        self._on_close = on_close
        self._on_detail = on_detail  # 点横幅：(ShardRun) -> 打开详情窗
        self._report_run = None
        self._mods_run = None
        # 页签状态圆点读 proc.status（与世界控制台同一套配色：运行中绿、已停止灰）
        self.proc = SimpleNamespace(status=ServerStatus.RUNNING, shard_name=shard_name, cluster_path=cluster_path)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 4, 4, 4)
        outer.setSpacing(4)
        hint = QLabel(t("local.hosted_log_hint"))
        hint.setWordWrap(True)
        hint.setFont(theme.font("FONT_SIZE_SM"))
        hint.setProperty("muted", True)
        outer.addWidget(hint)
        # 与世界控制台同样的两条横幅：没加载上的 Mod、诊断结果
        self._mod_label = self._banner(lambda: self._mods_run)
        self._diag_label = self._banner(lambda: self._report_run)
        outer.addWidget(self._mod_label)
        outer.addWidget(self._diag_label)
        outer.addWidget(self._build_search_bar())
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setMaximumBlockCount(_CONSOLE_MAX_LINES)  # 与世界控制台一样只留最近的，完整日志在文件里
        self.text.setFont(theme.font("FONT_SIZE_SM"))
        outer.addWidget(self.text, 1)
        self._install_search_shortcuts()

        row = QHBoxLayout()
        self.copy_log_btn = dialogs.style_button(
            QPushButton(t("local.console_copy_log_btn", shard=shard_name)), "secondary")
        self.copy_log_btn.setFont(theme.font("FONT_SIZE_SM"))
        self.copy_log_btn.clicked.connect(self._copy_log)
        row.addWidget(self.copy_log_btn)
        row.addStretch()
        outer.addLayout(row)

    def _banner(self, current_run) -> QLabel:
        label = QLabel("")
        label.setFont(theme.font("FONT_SIZE_SM", bold=True))
        label.setContentsMargins(10, 2, 10, 2)
        label.setCursor(Qt.CursorShape.PointingHandCursor)
        label.setVisible(False)

        def clicked(_event) -> None:
            run = current_run()
            if run is not None:
                self._on_detail(run)

        label.mousePressEvent = clicked
        return label

    def _show_banner(self, label: QLabel, text: str) -> None:
        label.setText(text)
        label.setStyleSheet(f"background: {theme.hex('BANNER_BG')}; color: {theme.hex('BANNER_TEXT')};")
        label.setVisible(True)

    def add_finding(self, run) -> None:
        if run.report is not None:
            self._report_run = run
            self._show_banner(self._diag_label, t("local.console_diag_banner", title=run.report.title))
        elif run.failed_mods:
            self._mods_run = run
            shown = ", ".join(run.mod_display.get(mod_id, mod_id) for mod_id in run.failed_mods[:3])
            if len(run.failed_mods) > 3:
                shown += " …"
            self._show_banner(self._mod_label, t("local.mods_check_failed",
                                                 failed_count=len(run.failed_mods), ids=shown))

    def clear_findings(self) -> None:
        self._report_run = self._mods_run = None
        self._diag_label.setVisible(False)
        self._mod_label.setVisible(False)

    def eventFilter(self, watched, event):
        if self._search_key_filter(watched, event):
            return True
        return super().eventFilter(watched, event)

    def append_lines(self, lines) -> None:
        """追加日志行；原来停在底部时保持跟随，往上翻着看时不打扰。"""
        if not lines:
            return
        scrollbar = self.text.verticalScrollBar()
        at_bottom = scrollbar.value() >= scrollbar.maximum() - 2 or not self.isVisible()
        # 一批超过保留行数时前面的反正会被挤掉，不必整批塞进去（世界生成时一轮能读到几万行）
        self.text.appendPlainText("\n".join(lines[-_CONSOLE_MAX_LINES:]))
        if at_bottom:
            scrollbar.setValue(scrollbar.maximum())

    def mark_restarted(self) -> None:
        self.clear_findings()  # 新一次运行，上次的问题不再显示
        self.set_running(True)
        self.append_lines([t("local.hosted_log_restarted")])

    def set_running(self, running: bool) -> None:
        status = ServerStatus.RUNNING if running else ServerStatus.STOPPED
        if self.proc.status == status:
            return
        self.proc.status = status
        self.status_changed.emit(status)
        if not running:
            self.append_lines([t("local.hosted_log_stopped")])

    def request_close(self) -> None:
        self._on_close()

    def _copy_log(self) -> None:
        if not self.log_path.is_file():
            dialogs.show_warning(self.window(), self.copy_log_btn.text(),
                                 t("local.console_log_not_found", path=str(self.log_path)))
            return
        copied = copy_file_to_clipboard(self.log_path)
        if not copied:
            QGuiApplication.clipboard().setText(str(self.log_path))
        dialogs.show_toast(self, t("local.console_log_copied" if copied else "local.console_log_path_copied"))
