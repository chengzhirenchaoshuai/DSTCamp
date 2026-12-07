"""好友直连玩家侧：主窗口菜单条的「加入房间」。

- PlayerSession：在后台线程跑 engine.PlayerBridge，状态经 post_to_ui 交回界面线程；
  窗口关掉连接照常保持，点「断开」或退出 DSTCamp 时才停。
- JoinRoomDialog：粘贴房间码 → 连接 → 显示直连/中继与延迟 → 复制 c_connect 命令。非模态，
  玩家可以开着它继续用主窗口。不依赖存档、专服，没装专服也能用。

本机监听地址固定用 127.0.0.2：玩家自己开着专服时世界端口已被占（专服绑 0.0.0.0、没有独占绑定，
桥接绑 127.0.0.1 时未必报错，却可能抢走发给本机专服的包）；127.0.0.2 与专服共存、进服和下洞穴已实测可行。
"""

import os
import threading
import time
from collections import deque

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QHBoxLayout, QLineEdit, QPushButton

from dstools.features.local_service.dedicated_server import CLIENT_APP_ID
from dstools.features.netbridge import path_state, room_code
from dstools.features.netbridge.engine import PlayerBridge
from dstools.i18n import t
from dstools.qt import dialogs
from dstools.qt.theme import theme
from dstools.qt.threads import post_to_ui
from dstools.shared.frpc_log import append_player_bridge_log

LISTEN_IP = "127.0.0.2"
# 这么久还没收到房主的 ACK，就提示可能的原因（引擎仍在重试）
_UNREACHABLE_AFTER = 10.0
_LOG_LINES = 300


def connect_command(code: room_code.RoomCode, listen_ip: str = LISTEN_IP, hide_password: bool = False) -> str:
    """游戏控制台里粘贴的命令：连本机桥接监听的主世界端口（房间码里主世界端口在前）。"""
    port = code.world_ports[0]
    if code.password:
        # 按 Lua 字符串转义，密码里有引号或反斜杠时命令也不会断
        password = "***" if hide_password else code.password.replace("\\", "\\\\").replace('"', '\\"')
        return f'c_connect("{listen_ip}", {port}, "{password}")'
    return f'c_connect("{listen_ip}", {port})'


class PlayerSession(QObject):
    """一次加入房间的连接。changed 在界面线程发出（开始、停止、每秒状态快照）。"""

    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.code: room_code.RoomCode | None = None
        self.status: dict | None = None
        self.started_at = 0.0
        self._bridge: PlayerBridge | None = None
        self._thread: threading.Thread | None = None
        self._generation = 0                       # 停止后迟到的状态快照按代号丢弃
        self._log: deque[str] = deque(maxlen=_LOG_LINES)
        self._log_lock = threading.Lock()
        app = QGuiApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)

    @property
    def running(self) -> bool:
        return self._bridge is not None

    def start(self, code: room_code.RoomCode) -> None:
        self.stop()
        self._generation += 1
        generation = self._generation
        self.code, self.status, self.started_at = code, None, time.monotonic()
        self._note(f"join relay port {code.relay_port}, worlds {list(code.world_ports)}, listen {LISTEN_IP}")
        bridge = PlayerBridge(code.key, code.relay_host, code.relay_port, listen_ip=LISTEN_IP,
                              log=self._note,
                              on_status=lambda st: post_to_ui(lambda s: self._on_status(generation, s), st))
        self._bridge = bridge
        self._thread = threading.Thread(target=self._run, args=(bridge, generation), name="netbridge-player", daemon=True)
        self._thread.start()
        self.changed.emit()

    def stop(self) -> None:
        """停桥接（工作线程退出时会给房主发 BYE），不在界面线程等它结束。"""
        if self._bridge is None:
            return
        self._bridge.stop()
        self._note("disconnect requested")
        self._bridge, self._thread, self.status = None, None, None
        self._generation += 1
        self.changed.emit()

    def shutdown(self) -> None:
        """退出 DSTCamp：停桥接并稍等一下，让 BYE 发出去，房主那边立即清掉这个玩家。"""
        thread = self._thread
        self.stop()
        if thread is not None:
            thread.join(1.0)

    def log_text(self) -> str:
        with self._log_lock:
            return "\n".join(self._log)

    def _run(self, bridge: PlayerBridge, generation: int) -> None:
        try:
            bridge.run()
        except Exception as e:                     # 引擎意外出错：记日志，界面回到"未连接"
            self._note(f"bridge crashed: {e!r}")
        post_to_ui(self._ended, generation)

    def _ended(self, generation: int) -> None:
        if generation == self._generation and self._bridge is not None:
            self._bridge, self._thread, self.status = None, None, None
            self.changed.emit()

    def _note(self, text: str) -> None:
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}"
        with self._log_lock:
            self._log.append(line)
        append_player_bridge_log(line)            # 落盘一份，日志包收录（引擎日志里 IPv6 已打码）

    def _on_status(self, generation: int, status: dict) -> None:
        if generation != self._generation:
            return
        self.status = status
        self.changed.emit()


_DECODE_ERRORS = {"format": "netjoin.err_format", "checksum": "netjoin.err_checksum", "version": "netjoin.err_version"}


class JoinRoomDialog(dialogs.Dialog):
    """加入房间弹窗（非模态）。只负责显示和操作 PlayerSession，关掉窗口不断开连接。"""

    def __init__(self, parent, session: PlayerSession, is_steam=lambda: True):
        super().__init__(parent, t("netjoin.title"), "md")
        self.setModal(False)
        self.session = session
        self._is_steam = is_steam
        self.body.addWidget(self.text_label(t("netjoin.intro")))

        code_row = QHBoxLayout()
        self.code_edit = QLineEdit()
        self.code_edit.setPlaceholderText(room_code.PREFIX + "…")
        self.code_edit.returnPressed.connect(self._on_connect)
        self.connect_button = QPushButton(t("netjoin.connect_btn"))
        self.connect_button.clicked.connect(self._on_connect)
        code_row.addWidget(self.code_edit, 1)
        code_row.addWidget(self.connect_button)
        self.body.addLayout(code_row)
        self.error = self.error_label()
        self.error.hide()
        self.body.addWidget(self.error)

        self.status_label = self.text_label("")
        self.body.addWidget(self.status_label)
        command_row = QHBoxLayout()
        self.command_label = self.text_label("", wrap=False)
        self.command_label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self.copy_button = dialogs.style_button(QPushButton(t("netjoin.copy_btn")), "secondary")
        self.copy_button.clicked.connect(self._copy_command)
        # WeGame 版不能经协议启动（只能由 WeGame 客户端拉起），只在 Steam 平台显示
        self.launch_button = dialogs.style_button(QPushButton(t("netjoin.launch_btn")), "secondary")
        self.launch_button.clicked.connect(self._launch_game)
        command_row.addWidget(self.command_label, 1)
        command_row.addWidget(self.copy_button)
        command_row.addWidget(self.launch_button)
        self.body.addLayout(command_row)
        self.body.addWidget(self.text_label(t("netjoin.keep_hint"), muted=True))

        copy_log = dialogs.style_button(QPushButton(t("netjoin.copy_log_btn")), "secondary")
        copy_log.setAutoDefault(False)
        copy_log.clicked.connect(self._copy_log)
        self.add_footer([self.back_button(), copy_log])

        session.changed.connect(self._refresh)
        theme.changed.connect(self._refresh)
        self._refresh()

    # ---- 操作 ----
    def _on_connect(self) -> None:
        if self.session.running:
            if self._joined() and not dialogs.ask_yes_no(self, t("netjoin.title"), t("netjoin.disconnect_confirm")):
                return
            self.session.stop()
            return
        text = self.code_edit.text().strip()
        if not text:
            self._show_error(t("netjoin.err_empty"))
            return
        try:
            code = room_code.decode(text)
        except room_code.RoomCodeError as e:
            self._show_error(t(_DECODE_ERRORS.get(e.reason, "netjoin.err_format")))
            return
        self._show_error("")
        try:
            self.session.start(code)
        except OSError as e:
            self._show_error(str(e))

    def _copy_command(self) -> None:
        if self.session.code is None:
            return
        QGuiApplication.clipboard().setText(connect_command(self.session.code))
        dialogs.show_toast(self, t("netjoin.copied"), near=self.copy_button)

    def _launch_game(self) -> None:
        # 游戏已在运行时 Steam 只会把它切到前台，不会再开一个
        try:
            os.startfile(f"steam://rungameid/{CLIENT_APP_ID}")
        except OSError as e:
            self._show_error(t("netjoin.launch_failed", detail=e.strerror or e))
            return
        self._show_error("")
        dialogs.show_toast(self, t("netjoin.launch_sent"), near=self.launch_button)

    def showEvent(self, event) -> None:
        self.launch_button.setVisible(bool(self._is_steam()))
        super().showEvent(event)

    def _copy_log(self) -> None:
        QGuiApplication.clipboard().setText(self.session.log_text())
        dialogs.show_toast(self, t("netjoin.log_copied"))

    # ---- 显示 ----
    def _joined(self) -> bool:
        return bool(self.session.status and self.session.status.get("joined"))

    def _show_error(self, text: str) -> None:
        self.error.setText(text)
        self.error.setVisible(bool(text))

    def _set_status(self, text: str, color_key: str | None) -> None:
        self.status_label.setText(text)
        self.status_label.setStyleSheet(f"color: {theme.hex(color_key)};" if color_key else "")

    def _refresh(self) -> None:
        session, status = self.session, self.session.status
        running = session.running
        self.connect_button.setText(t("netjoin.disconnect_btn" if running else "netjoin.connect_btn"))
        self.code_edit.setReadOnly(running)
        joined = self._joined()
        self.copy_button.setEnabled(running and joined)
        self.command_label.setText(connect_command(session.code, hide_password=True) if running else "")
        if not running:
            self._set_status(t("netjoin.status_idle"), None)
        elif not joined:
            late = time.monotonic() - session.started_at >= _UNREACHABLE_AFTER
            self._set_status(t("netjoin.status_unreachable" if late else "netjoin.status_connecting"),
                             "ERROR" if late else None)
        elif status.get("listen_errors"):
            errors = status["listen_errors"]
            self._set_status(t("netjoin.port_busy", ports="/".join(str(p) for p in sorted(errors)),
                               detail=next(iter(errors.values()))), "ERROR")
        else:
            direct = status.get("path") == path_state.DIRECT
            rtt = status.get("direct_rtt_ms" if direct else "relay_rtt_ms")
            text = t("netjoin.status_direct" if direct else "netjoin.status_relay",
                     rtt=f"{rtt} ms" if rtt is not None else "--")
            if not direct and not status.get("direct_ready"):
                text += t("netjoin.relay_only")
            self._set_status(text, "SUCCESS")
