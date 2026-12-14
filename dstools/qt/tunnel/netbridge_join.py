"""好友直连玩家侧：「加入好友房间」。客户端模式是唯一页面；完整模式是「好友直连」页签里的
「加入好友房间」子页签（同一个 JoinRoomView，切走子页签、页签连接照常保持）。

- PlayerSession：在后台线程跑 engine.PlayerBridge，状态经 post_to_ui 交回界面线程；
  切页签、关主窗口到托盘时连接照常保持，点「断开」或退出 DSTCamp 时才停。
- JoinRoomPanel：粘贴房间码 → 连接 → 显示直连/中继与延迟 → 复制 c_connect 命令 / 启动游戏；
  「生成日志包」打包本机客户端日志、好友直连日志和崩溃记录，复制到剪贴板直接发群。
  不依赖存档、专服，没装专服也能用。
- JoinRoomView：面板卡片 + 连接日志卡片（概要小标签 + 实时日志），两处页面共用。

仅 IPv6 房间码（房主不建隧道）：引擎直接连房间码里的房主地址；连了 _REPLY_AFTER 秒还没连上（房主那边拦了连入），
面板显示回码（DSR- 开头）让玩家发给房主，房主粘贴后主动打洞，这边保持连接中即可。没有中继兜底，直连中断、
恢复都写进连接日志。

本机监听地址固定用 127.0.0.2：玩家自己开着专服时世界端口已被占（专服绑 0.0.0.0、没有独占绑定，
桥接绑 127.0.0.1 时未必报错，却可能抢走发给本机专服的包）；127.0.0.2 与专服共存、进服和下洞穴已实测可行。
"""

import os
import string
import threading
import time
from urllib.parse import quote

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

from dstools.features.local_service.dedicated_server import CLIENT_APP_ID
from dstools.features.mod.legacy_v1 import is_dst_client_running
from dstools.features.netbridge import identity, path_state, protocol, recent_rooms, reply_code, room_code
from dstools.features.netbridge.engine import PlayerBridge, mask_ip, mask_ipv6
from dstools.i18n import t
from dstools.qt import dialogs
from dstools.qt.theme import theme
from dstools.qt.threads import post_to_ui, run_async
from dstools.qt.tunnel.netbridge_log import (TAG_DETAIL, TAG_DIRECT, TAG_DOWN, TAG_RELAY, ConnectionLogView,
                                             LogBuffer, chip, fmt_ms, log_path_name, path_key, path_tag,
                                             trying_notice_due, trying_text)
from dstools.qt.tunnel.netbridge_room import RoomMembersView
from dstools.qt.widgets import Card, section_card
from dstools.shared.app_settings import get_netbridge_recent_rooms, set_netbridge_my_name, set_netbridge_recent_rooms
from dstools.shared.frpc_log import append_player_bridge_log

LISTEN_IP = "127.0.0.2"
# 被房主移出时写进连接日志的说明（日志统一中文，不随界面语言变）
_KICK_LOG = {protocol.KICK_REMOVED: "房主把你移出了房间",
             protocol.KICK_RESET: "房主重新生成了房间码，旧房间码已失效，需要向房主要新的房间码"}
# 这么久还没收到房主的 ACK，就提示可能的原因（引擎仍在重试）
_UNREACHABLE_AFTER = 10.0
# 仅 IPv6：连了这么久还没连上，就显示回码（房主那边多半拦了连入；连入能通的话 1 秒内就连上了）
_REPLY_AFTER = 5.0
_LOG_LINES = 300


def connect_command(world_ports, password: str, listen_ip: str = LISTEN_IP, hide_password: bool = False) -> str:
    """游戏控制台里粘贴的命令：连本机桥接监听的主世界端口（房主下发的世界端口里主世界在前）。
    世界端口和服务器密码都由房主连上后经 ACK 下发，房间码里没有。"""
    port = world_ports[0]
    if password:
        # 按 Lua 字符串转义，密码里有引号或反斜杠时命令也不会断
        password = "***" if hide_password else password.replace("\\", "\\\\").replace('"', '\\"')
        return f'c_connect("{listen_ip}", {port}, "{password}")'
    return f'c_connect("{listen_ip}", {port})'


# 能直接放进游戏启动参数的密码字符：参数按空格拆开，以 + 开头的会被当成新参数；只收链接里不用编码的字符，
# 生成的链接与真机验证过的形式一致（只有空格编码成 %20），其它字符经 Steam 链接传递没有核实过，改用复制进服命令
_SAFE_ARG_CHARS = frozenset(string.ascii_letters + string.digits + "_-.~")


def direct_join_url(world_ports, password: str, listen_ip: str = LISTEN_IP) -> str | None:
    """让 Steam 启动游戏并直接进服的链接：游戏认 ``+connect IP:端口 +password 密码`` 启动参数，启动后直连
    （2026-12-09 真机：client_log 里 OnDirectJoinRequested、DirectConnect Ping 到给定地址）。Steam 每次都会弹
    「用自定义参数启动游戏」确认框，点「继续」才启动。密码含不安全字符时返回 None（调用方改用复制命令）。"""
    if password and not set(password) <= _SAFE_ARG_CHARS:
        return None
    args = f"+connect {listen_ip}:{world_ports[0]}" + (f" +password {password}" if password else "")
    return f"steam://run/{CLIENT_APP_ID}//{quote(args, safe='+:')}/"


class PlayerSession(QObject):
    """一次加入房间的连接。changed 在界面线程发出（开始、停止、每秒状态快照）。"""

    changed = Signal()
    renamed = Signal()                     # 改了「我的名字」：房主侧（完整模式）和各处显示跟着更新
    command_changed = Signal()             # 连着房间时房主改了服务器密码或世界端口，进服命令变了（面板弹轻提示）
    notify = Signal(str)                   # 值得托盘通知的事（服务器开了/关了、掉线/重连上、进服命令变了）；主窗口不在前台时才弹

    def __init__(self, parent=None):
        super().__init__(parent)
        self.code: room_code.RoomCode | None = None
        self.status: dict | None = None
        self.started_at = 0.0
        self._bridge: PlayerBridge | None = None
        self._thread: threading.Thread | None = None
        self._generation = 0                       # 停止后迟到的状态快照按代号丢弃
        self.log = LogBuffer(_LOG_LINES)
        self._last_path: str | None = None         # 上一次状态快照里的路径（没连上为 None），变了就写标记行
        self._last_server: str | None = None       # 上一次名单里房主的专服状态，变了就写标记行
        # 这次连接上一次看到的（服务器密码, 世界端口），变了就提醒
        self._last_command: tuple[str, tuple[int, ...]] | None = None
        # 房主改了密码或端口、还没重新点「复制命令」：变了哪些（"password"/"ports"），进服卡片上一直提示
        # （已复制的旧命令进不去）；空集合表示不用提示
        self.command_notice: set[str] = set()
        self._lost_room: str | None = None         # 掉线时的房间名（None：没在掉线中）；重新连上时通知一次
        self.end_reason: str | None = None         # 上次连接为什么结束（被房主移出、房间码重置）；面板显示，重新连接时清掉
        # 用户给正在连的房间自己填的备注（面板按最近房间设置）：显示房间名时优先用它，没有就用房主的房间名
        self.room_alias: str | None = None
        # 报给房主的名字：(名字, 来源)。完整模式由主窗口换成按存档栏当前 Steam 账号取昵称（与房主侧一致）
        self.name_func = identity.my_name
        self._reset_relay_notes()
        self._reply_noted = False                  # 仅 IPv6：「等房主粘贴回码」已写进日志
        self._direct_down = False                  # 仅 IPv6：直连中断中（已写过中断标记）
        app = QGuiApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)

    @property
    def running(self) -> bool:
        return self._bridge is not None

    @property
    def joined(self) -> bool:
        """已连上房主（游戏可能正在里面玩）；正在连接、重试中不算。"""
        return bool(self.status and self.status.get("joined"))

    def start(self, code: room_code.RoomCode) -> None:
        self.stop()
        self._generation += 1
        generation = self._generation
        self.code, self.status, self.started_at = code, None, time.monotonic()
        self._last_path = self._last_server = self._last_command = None
        self.command_notice = set()
        self._lost_room = self.end_reason = self.room_alias = None
        self._reset_relay_notes()
        self._reply_noted = self._direct_down = False
        if code.is_direct:
            v4 = f", public IPv4 {mask_ip(code.direct_v4)}:{code.direct_v4_port}" if code.direct_v4 else ""
            self._note(f"join direct-only room {[mask_ipv6(a) for a in code.direct_addrs]}:{code.direct_port}{v4}, "
                       f"listen {LISTEN_IP}")
        else:
            self._note(f"join relay port {code.relay_port}, listen {LISTEN_IP}")
        bridge = PlayerBridge(code.key, code.relay_host, code.relay_port, listen_ip=LISTEN_IP,
                              relay_ip=code.relay_ip, log=self._note, name=self.name_func()[0],
                              host_addrs=code.direct_addrs, host_port=code.direct_port,
                              host_v4=code.direct_v4, host_v4_port=code.direct_v4_port,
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
        self._lost("已断开连接")
        self._bridge, self._thread, self.status = None, None, None
        self._generation += 1
        self.changed.emit()

    def shutdown(self) -> None:
        """退出 DSTCamp：停桥接并稍等一下，让 BYE 发出去，房主那边立即清掉这个玩家。"""
        thread = self._thread
        self.stop()
        if thread is not None:
            thread.join(1.0)

    def _run(self, bridge: PlayerBridge, generation: int) -> None:
        try:
            bridge.run()
        except Exception as e:                     # 引擎意外出错：记日志，界面回到"未连接"
            self._note(f"bridge crashed: {e!r}", detail=False)   # 意外出错要让人看到
        post_to_ui(self._ended, generation)

    def _ended(self, generation: int) -> None:
        if generation == self._generation and self._bridge is not None:
            kicked = self._bridge.kicked
            if kicked is None:
                self._lost("连接已结束")
            else:                                  # 房主移出了自己、或重新生成了房间码：说明原因，不再重连
                self._last_path = None
                key = "netjoin.kicked_reset" if kicked == protocol.KICK_RESET else "netjoin.kicked_removed"
                self.end_reason = t(key)
                self._mark(_KICK_LOG[kicked], TAG_DOWN)
                self.notify.emit(self.end_reason)
            self._bridge, self._thread, self.status = None, None, None
            self.changed.emit()

    def _note(self, text: str, detail: bool = True) -> None:
        """写一行日志并落盘。引擎的英文调试行默认算明细（界面上折叠），给人看的中文说明传 detail=False。"""
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}"
        self.log.append(line, TAG_DETAIL if detail else None)
        append_player_bridge_log(line)            # 落盘一份，日志包收录（引擎日志里 IPv6 已打码）

    def connect_info(self) -> tuple[tuple[int, ...], str] | None:
        """（界面线程）房主下发的世界端口和服务器密码；还没连上房主时为 None。"""
        ports = tuple((self.status or {}).get("world_ports") or ())
        if self._bridge is None or not self.joined or not ports:
            return None
        return ports, self._bridge.password

    def name_changed(self) -> None:
        """（界面线程）改了名字：连着房间时把新名字报给房主（连接不断），并通知各处刷新。"""
        if self._bridge is not None:
            self._bridge.set_name(self.name_func()[0])
        self.renamed.emit()

    @property
    def roster(self) -> dict | None:
        """房主发来的房间名单（专服状态、成员）；还没连上或还没收到时为 None。"""
        return (self.status or {}).get("roster") if self.joined else None

    @property
    def room_info(self) -> tuple[str, str]:
        """房主下发的 (房间名, 房主名字)；还没连上时为空。"""
        status = self.status or {}
        return (status.get("room") or "", status.get("host_name") or "") if self.joined else ("", "")

    @property
    def direct_only(self) -> bool:
        """正在连的是仅 IPv6（不建隧道）的房间。"""
        return self.code is not None and self.code.is_direct

    def reply_text(self) -> str | None:
        """（仅 IPv6）要发给房主的回码：连了 _REPLY_AFTER 秒还没连上（掉线后重连中也算）才给；
        本机没有 IPv6、还没绑上直连口时为 None（那时回码也没用）。"""
        status = self.status or {}
        if (self._bridge is None or not self.direct_only or self.joined
                or time.monotonic() - self.started_at < _REPLY_AFTER
                or not status.get("direct_ready") or not status.get("local_addrs")):
            return None
        try:
            return reply_code.encode(self.code.key, int(status["me"], 16), status["local_addrs"], status["direct_port"])
        except (KeyError, ValueError):
            return None

    def display_room(self) -> str:
        """界面、托盘通知里显示的房间名：自己填过备注就用备注，否则用房主的房间名。"""
        return self.room_alias or self.room_info[0]

    def retry_direct(self) -> bool:
        """手动重试直连：引擎立即重新检测本机 IPv6、清掉退避并重新打洞（走中继期间本来也在自动重试）。"""
        if self._bridge is None:
            return False
        self._bridge.request_direct_retry()
        self._note("手动重试直连：重新检测本机 IPv6、清掉等待时间，重新打洞", detail=False)
        self._reset_relay_notes()
        return True

    def _reset_relay_notes(self) -> None:
        self._trying_step = 0                     # 「仍在尝试直连」已提示几次
        self._relay_reason_noted = False          # 「只能走中继」的原因已写过

    def _note_relay_progress(self, status: dict) -> None:
        """走中继时让日志看得出在干什么：只能走中继就写一次原因，否则隔一段时间提示仍在尝试直连。"""
        if not status.get("direct_ready") and not status.get("host_v4"):
            if not self._relay_reason_noted:
                self._relay_reason_noted = True
                self._mark("本机没有可用的公网 IPv6，只能走中继（关掉 VPN/加速器或网络恢复后可点「重试直连」）",
                           TAG_RELAY)
        elif not status.get("peer_ipv6") and not status.get("host_v4"):
            if not self._relay_reason_noted:
                self._relay_reason_noted = True
                self._mark("房主没有可用的公网 IPv6，只能走中继", TAG_RELAY)
        elif trying_notice_due(status.get("trying_s"), self._trying_step):
            self._trying_step += 1
            # 房主给了公网 IPv4 时可能在经 IPv4 尝试，不写死 IPv6
            what = "直连" if status.get("host_v4") else "IPv6 直连"
            self._mark(f"仍在尝试{what}（已 {trying_text(status['trying_s'])}），暂走中继", TAG_RELAY)

    def _note_direct_only(self, status: dict, joined: bool) -> None:
        """仅 IPv6 的房间：本机没有 IPv6、要等房主粘贴回码、直连中断与恢复，各写一行（日志统一中文）。"""
        if not joined:
            if not status.get("direct_ready") and not self._relay_reason_noted:
                self._relay_reason_noted = True
                self._mark("本机没有可用的公网 IPv6，连不了仅 IPv6 的房间", TAG_DOWN)
            elif self.reply_text() and not self._reply_noted:
                self._reply_noted = True
                self._mark("房主那边连不进来：回码已显示在面板上，发给房主、等房主粘贴即可（这里保持连接中）", TAG_RELAY)
            return
        self._reply_noted = False                  # 连上后再掉线、还要回码时再写一次
        up = bool(status.get("direct_up"))
        if not up and not self._direct_down and status.get("direct_rtt_ms") is not None:
            self._direct_down = True
            self._mark("直连中断（这个房间没有中继兜底，游戏里会卡顿），正在等待恢复", TAG_DOWN)
        elif up and self._direct_down:
            self._direct_down = False
            self._mark("直连已恢复", TAG_DIRECT)

    def _mark(self, text: str, tag: str) -> None:
        append_player_bridge_log(self.log.mark(text, tag))

    def _lost(self, text: str) -> None:
        """连着时断开（点断开、引擎退出）：写一行断开标记。"""
        if self._last_path is not None:
            self._mark(text, TAG_DOWN)
        self._last_path = None

    def _on_status(self, generation: int, status: dict) -> None:
        if generation != self._generation:
            return
        self.status = status
        path = status.get("path") if status.get("joined") else None
        room = self.room_alias or status.get("room") or self.room_info[0]
        if path != self._last_path:                # 连上、切换路径、掉线：日志里写一行醒目的标记
            if path is None:
                self._mark("与房主的连接中断，正在重连", TAG_DOWN)
                self._lost_room = room or self._lost_room
                self.notify.emit(t("netjoin.tray_lost", room=self._lost_room))
            elif self._last_path is None:
                self._mark(f"已连上房主，当前连接：{log_path_name(path)}", path_tag(path))
                if self._lost_room is not None:     # 掉线后重新连上（第一次连上不通知）
                    self.notify.emit(t("netjoin.tray_back", room=room or self._lost_room))
                    self._lost_room = None
            else:
                self._mark(f"当前连接切换为：{log_path_name(path)}（第 {status.get('switches', 0)} 次切换）",
                           path_tag(path))
            self._last_path = path
            self._trying_step = 0                  # 每次回到中继重新计「仍在尝试」
        if path == path_state.RELAY:
            self._note_relay_progress(status)
        if self.direct_only:
            self._note_direct_only(status, path is not None)
        server = (status.get("roster") or {}).get("server")
        if server and server != self._last_server:
            if server == protocol.SERVER_READY:
                self._mark("房主的服务器已开启，可以进游戏", TAG_DIRECT)
                if self._last_server is not None:   # 连上时服务器本来就开着不通知，等开服的才通知
                    self.notify.emit(t("netjoin.tray_server_ready", room=room))
            elif server == protocol.SERVER_STARTING:
                self._mark("房主正在开服", TAG_RELAY)
            elif self._last_server is not None:
                self._mark("房主的服务器已关闭", TAG_DOWN)
                self.notify.emit(t("netjoin.tray_server_closed", room=room))
            self._last_server = server
        self._check_command(status)
        self.changed.emit()

    def _check_command(self, status: dict) -> None:
        """房主下发的服务器密码或世界端口变了（房主改了配置后补发 ACK，或玩家核对名单里的密码指纹后重新拿到）：
        日志写一行醒目的提醒，进服卡片提示重新复制命令。第一次连上时只记下，不提醒。"""
        if not status.get("joined") or self._bridge is None:
            return
        # 密码是引擎线程整体赋值的字符串，界面线程直接读；端口取自状态快照
        current = (self._bridge.password, tuple(status.get("world_ports") or ()))
        last, self._last_command = self._last_command, current
        if last is None or current == last:
            return
        changed = {kind for kind, old, new in (("password", last[0], current[0]), ("ports", last[1], current[1]))
                   if old != new}
        what = "、".join(name for kind, name in (("password", "服务器密码"), ("ports", "服务器端口")) if kind in changed)
        self._mark(f"房主修改了{what}，进服命令已自动更新；进服前请重新点「复制命令」", TAG_RELAY)
        self.command_notice |= changed
        self.command_changed.emit()
        self.notify.emit(t("netjoin.command_changed_toast", what=self.command_notice_what()))

    def command_notice_what(self) -> str:
        """界面上「房主改了……」里的内容（随界面语言）。"""
        return t("netjoin.what_sep").join(t(f"netjoin.what_{kind}") for kind in ("password", "ports")
                                           if kind in self.command_notice)


def path_lines(status: dict) -> list[str]:
    """玩家侧整条连接的路径详情（引擎 _path_status() 快照加 direct_ready）：路径、延迟、直连通道、流量。"""
    return [t("netlog.path", path=t(path_key(status)),
              switches=status.get("switches", 0), direct=fmt_ms(status.get("direct_rtt_ms")),
              relay=fmt_ms(status.get("relay_rtt_ms"))),
            t("netlog.direct_ready" if status.get("direct_ready") else "netlog.direct_none"),
            t("netlog.traffic", kb=round((status.get("relay_bytes") or 0) / 1024),
              oversize=status.get("oversize", 0), max_wire=status.get("max_wire") or "--")]


_DECODE_ERRORS = {"format": "netjoin.err_format", "checksum": "netjoin.err_checksum", "version": "netjoin.err_version",
                  "old": "netjoin.err_old", "reply": "netjoin.err_reply"}


def _label(muted: bool = False, wrap: bool = True) -> QLabel:
    label = QLabel()
    label.setWordWrap(wrap)
    label.setFont(theme.font("FONT_SIZE_SM"))
    label.setProperty("muted", muted)
    return label


class JoinRoomPanel(QWidget):
    """「加入好友房间」面板（放在 JoinRoomView 里）。只负责显示和操作 PlayerSession，切页签不断开连接。"""

    def __init__(self, session: PlayerSession, is_steam=lambda: True, parent=None):
        """标题「加入好友房间」与状态同一行；「重试直连」（retry_button）和「生成日志包」（bundle_button）
        不放进面板，由 JoinRoomView 放到日志卡片标题行、由页面放到右下角（按钮和逻辑仍归面板管）。"""
        super().__init__(parent)
        self.session = session
        self._is_steam = is_steam
        self._clipboard_filled = ""                # 上次从剪贴板填入的房间码，同一个不重复填
        self._shown_end_reason: str | None = None  # 已显示过的连接结束原因（被房主移出等）
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        # 标题行：「加入好友房间」+ 当前状态，右边是我的名字和「改名」
        header = QHBoxLayout()
        header.setSpacing(10)
        self.heading = QLabel(self)
        self.heading.setProperty("heading", True)
        self.heading.setFont(theme.font("FONT_SIZE_BASE", bold=True))
        self.status_label = _label()
        header.addWidget(self.heading)
        header.addWidget(self.status_label, 1)
        # 我的名字：房主的成员列表里显示（没设时用 Steam 昵称，读不到再用随机名字）
        self.name_title = _label(muted=True, wrap=False)
        self.name_label = _label(wrap=False)
        self.name_label.setFont(theme.font("FONT_SIZE_SM", bold=True))
        self.name_source = _label(muted=True, wrap=False)
        self.name_button = dialogs.style_button(QPushButton(), "secondary")
        self.name_button.clicked.connect(self._rename_me)
        header.addWidget(self.name_title)
        header.addWidget(self.name_label)
        header.addWidget(self.name_source)
        header.addWidget(self.name_button)
        layout.addLayout(header)
        self.intro_label = _label(muted=True)
        layout.addWidget(self.intro_label)

        # 最近房间：连上过的房间按备注列出，选中后点「连接」/「切换」；最后一项是「新房间」（显示房间码输入行）
        self._rooms: list[dict] = recent_rooms.load(get_netbridge_recent_rooms())
        self._pending: tuple[room_code.RoomCode, str, str] | None = None   # 这次连接的（房间码, 原文, 新备注）
        self.room_box = QWidget(self)
        room_row = QHBoxLayout(self.room_box)
        room_row.setContentsMargins(0, 0, 0, 0)
        room_row.setSpacing(8)
        self.room_label = _label(wrap=False)
        self.room_combo = QComboBox()
        self.room_combo.setFont(theme.font("FONT_SIZE_BASE"))
        self.room_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.room_combo.setMinimumContentsLength(26)   # 备注 + 「月-日 时:分」放得下（中文字宽约两个字符）
        self.room_combo.currentIndexChanged.connect(self._on_room_changed)
        self.rename_button = dialogs.style_button(QPushButton(), "secondary")
        self.rename_button.clicked.connect(self._rename_room)
        self.delete_button = dialogs.style_button(QPushButton(), "secondary")
        self.delete_button.clicked.connect(self._delete_room)
        # 下拉框按内容定宽、不拉满整行：房间 [下拉框] [连接/断开] [改备注] [删除]，其余留空
        room_row.addWidget(self.room_label)
        room_row.addWidget(self.room_combo)
        room_row.addWidget(self.rename_button)
        room_row.addWidget(self.delete_button)
        room_row.addStretch(1)
        layout.addWidget(self.room_box)

        # 新房间：粘贴房间码 + 可选备注（连上后存进最近房间，之后在下拉框里按备注选，不再显示长长的房间码）
        self.code_box = QWidget(self)
        code_row = QHBoxLayout(self.code_box)
        code_row.setContentsMargins(0, 0, 0, 0)
        code_row.setSpacing(8)
        self.code_edit = QLineEdit()
        self.code_edit.setPlaceholderText(room_code.PREFIX + "…")
        self.code_edit.returnPressed.connect(self._on_connect)
        self.code_edit.textChanged.connect(lambda _text: self._refresh())
        self.alias_edit = QLineEdit()
        self.alias_edit.setMaxLength(recent_rooms.MAX_ALIAS)
        self.alias_edit.setFixedWidth(160)
        self.alias_edit.returnPressed.connect(self._on_connect)
        # 房间码粘贴进来就行、不用看全，输入框定宽不拉满整行（与上面房间下拉框一样）：
        # [房间码] [备注] [连接]，其余留空
        self.code_edit.setFixedWidth(340)
        code_row.addWidget(self.code_edit)
        code_row.addWidget(self.alias_edit)
        code_row.addStretch(1)
        layout.addWidget(self.code_box)
        self.connect_button = QPushButton()
        self.connect_button.setMinimumWidth(88)
        self.connect_button.clicked.connect(self._on_connect)
        self._room_row, self._code_row = room_row, code_row
        self.error = _label()
        self.error.hide()
        layout.addWidget(self.error)

        # 仅 IPv6 连不上时：说明 + 「复制回码」（回码是给房主的，内容不显示）
        self.reply_box = Card(alpha=110, fill_key="CARD_BG", radius=10)
        reply_row = QHBoxLayout(self.reply_box)
        reply_row.setContentsMargins(14, 10, 10, 10)
        reply_row.setSpacing(8)
        self.reply_label = _label()
        self.reply_copy_button = dialogs.style_button(QPushButton(), "primary")
        self.reply_copy_button.clicked.connect(self._copy_reply)
        reply_row.addWidget(self.reply_label, 1)
        reply_row.addWidget(self.reply_copy_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.reply_box.hide()
        layout.addWidget(self.reply_box)

        # 命令一行只在连接后显示：没连接时按钮点不了，空占一行。命令本身不显示（很长），只说一句已就绪，
        # 悬停看命令（密码打码），点「复制命令」复制完整的
        # 左边两行字（进了哪个房间、房主的专服状态），右边「复制命令」和醒目的「启动游戏」
        self.command_box = Card(alpha=110, fill_key="CARD_BG", radius=10)
        command_row = QHBoxLayout(self.command_box)
        command_row.setContentsMargins(14, 10, 10, 10)
        command_row.setSpacing(8)
        command_text = QVBoxLayout()
        command_text.setSpacing(2)
        self.command_label = _label(wrap=False)
        self.command_label.setFont(theme.font("FONT_SIZE_BASE", bold=True))
        self.command_label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        # 第二行：房主的专服状态（没开服也能先连着等），按状态上色
        self.server_label = _label()
        command_text.addWidget(self.command_label)
        command_text.addWidget(self.server_label)
        # 第三行：房主改了服务器密码或端口、还没重新复制命令时提醒（复制后消失）
        self.password_label = _label()
        self.password_label.hide()
        command_text.addWidget(self.password_label)
        self.copy_button = dialogs.style_button(QPushButton(), "secondary")
        self.copy_button.clicked.connect(self._copy_command)
        # WeGame 版不能经协议启动（只能由 WeGame 客户端拉起），只在 Steam 平台显示；连上后最常点的按钮，放大做主按钮
        self.launch_button = dialogs.style_button(QPushButton(), "primary")
        self.launch_button.setFont(theme.font("FONT_SIZE_MD", bold=True))
        self.launch_button.setMinimumSize(136, 40)
        self.launch_button.clicked.connect(self._launch_game)
        command_row.addLayout(command_text, 1)
        command_row.addWidget(self.copy_button, 0, Qt.AlignmentFlag.AlignVCenter)
        command_row.addWidget(self.launch_button, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.command_box)
        # 走中继时才显示：立即重新检测地址、重新打洞（本来也在自动重试，刚关掉 VPN、网络刚恢复时更快）。
        # 放在连接日志旁边：由 JoinRoomView 放到日志卡片标题行
        self.retry_button = dialogs.style_button(QPushButton(self), "secondary")
        self.retry_button.hide()
        self.retry_button.clicked.connect(self._retry_direct)

        # 房间成员：按房主发来的名单显示（房主、各位好友和自己），连上后才显示
        self.members = RoomMembersView(self, rename=False)
        self.members.hide()
        layout.addWidget(self.members)

        self.keep_label = _label(muted=True)      # 「连接在后台保持」：连上后才显示
        layout.addWidget(self.keep_label)
        # 「生成日志包」由页面放到右下角
        self.bundle_button = dialogs.style_button(QPushButton(self), "secondary")
        self.bundle_button.clicked.connect(self._make_bundle)
        self._bundle_busy = False

        session.changed.connect(self._refresh)
        session.renamed.connect(self._show_my_name)
        session.command_changed.connect(self._on_command_changed)
        theme.changed.connect(self._refresh)
        self._rebuild_rooms(0)
        self.retranslate()

    def retranslate(self) -> None:
        self.heading.setText(t("netjoin.title"))
        self.intro_label.setText(t("netjoin.intro"))
        self.room_label.setText(t("netjoin.room_label"))
        self.name_title.setText(t("netjoin.my_name"))
        self.name_button.setText(t("netjoin.rename_me_btn"))
        self._show_my_name()
        self.rename_button.setText(t("netjoin.rename_btn"))
        self.delete_button.setText(t("netjoin.delete_btn"))
        self.alias_edit.setPlaceholderText(t("netjoin.alias_placeholder"))
        self.alias_edit.setToolTip(t("netjoin.alias_tip"))
        self._rebuild_rooms(self.room_combo.currentIndex())   # 「新房间」一项和时间文字随语言变
        self.copy_button.setText(t("netjoin.copy_btn"))
        self.reply_label.setText(t("netjoin.reply_hint"))
        self.reply_copy_button.setText(t("netjoin.reply_copy_btn"))
        self.retry_button.setText(t("netlog.retry_btn"))
        self.retry_button.setToolTip(t("netlog.retry_tip"))
        self.keep_label.setText(t("netjoin.keep_hint"))
        self.bundle_button.setText(t("netjoin.bundle_busy" if self._bundle_busy else "netjoin.bundle_btn"))
        self.bundle_button.setToolTip(t("netjoin.bundle_tip"))
        self._refresh()

    def showEvent(self, event) -> None:
        steam = bool(self._is_steam())                # 平台可能在别的页签切换过
        self.launch_button.setVisible(steam)
        # 没有「启动游戏」（WeGame）时「复制命令」就是主操作
        variant = "secondary" if steam else "primary"
        if self.copy_button.property("variant") != variant:
            dialogs.style_button(self.copy_button, variant)
        super().showEvent(event)

    # ---- 操作 ----
    def _on_connect(self) -> None:
        room = self._selected_room()
        text = room["code"] if room else self.code_edit.text().strip()
        if self.session.running and (not text or self._is_current(text)):
            if self._joined() and not dialogs.ask_yes_no(self.window(), t("netjoin.title"),
                                                         t("netjoin.disconnect_confirm")):
                return
            self.session.stop()
            return
        if not text:
            self._show_error(t("netjoin.err_empty"))
            return
        try:
            code = room_code.decode(text)
        except room_code.RoomCodeError as e:
            self._show_error(t(_DECODE_ERRORS.get(e.reason, "netjoin.err_format")))
            return
        # 新粘贴的房间码已在最近房间里：直接当那个房间（备注填了就用新的）
        if room is None and (index := recent_rooms.find(self._rooms, code)) >= 0:
            room = self._rooms[index]
        if self.session.running and self._joined():
            name = room["alias"] if room else (self.alias_edit.text().strip() or t("netjoin.room_new_short"))
            if not dialogs.ask_yes_no(self.window(), t("netjoin.title"), t("netjoin.switch_confirm", name=name)):
                return
        self._show_error("")
        alias = "" if self._selected_room() else self.alias_edit.text()   # 选的已存房间：保留原备注
        try:
            self.session.start(code)
        except OSError as e:
            self._show_error(str(e))
            return
        self._pending = (code, text, alias)

    def _show_members(self, joined: bool, roster: dict | None) -> None:
        self.members.setVisible(joined)
        if not joined:
            return
        room, host = self.session.room_info
        server = (roster or {}).get("server")
        sub = t("netroom.player_host_sub", server=t(f"netroom.server_{server}")) if server else t("netroom.host_tag")
        members = (roster or {}).get("members") or []
        self.members.set_members(host, sub, members, t("netroom.loading" if roster is None else "netroom.alone"),
                                 me=(self.session.status or {}).get("me"), total=(roster or {}).get("total"))

    def _is_current(self, text: str) -> bool:
        """text 是不是正在连接的那个房间。"""
        current = self.session.code if self.session.running else None
        if current is None:
            return False
        try:
            return room_code.decode(text).same_room(current)
        except room_code.RoomCodeError:
            return False

    # ---- 最近房间 ----
    def _selected_room(self) -> dict | None:
        index = self.room_combo.currentData()
        return self._rooms[index] if isinstance(index, int) and 0 <= index < len(self._rooms) else None

    def _room_text(self, room: dict) -> str:
        current = "● " if self._is_current(room["code"]) else ""
        when = time.strftime("%m-%d %H:%M", time.localtime(room["last"])) if room["last"] else "--"
        if room.get("fail") and not current:       # 上次连这个房间没连上（正在连的不标，状态行里看得到）
            when += t("netjoin.room_failed")
        return t("netjoin.room_item", current=current, alias=room["alias"], when=when)

    def _rebuild_rooms(self, select: int) -> None:
        """按 self._rooms 重填下拉框并选中第 select 项（超出范围选「新房间」）。"""
        combo = self.room_combo
        combo.blockSignals(True)
        combo.clear()
        for index, room in enumerate(self._rooms):
            combo.addItem(self._room_text(room), index)
        combo.addItem(t("netjoin.room_new"), -1)
        combo.setCurrentIndex(select if 0 <= select < len(self._rooms) else len(self._rooms))
        combo.blockSignals(False)
        self._on_room_changed()

    def _save_rooms(self, rooms: list[dict], select: int) -> None:
        self._rooms = rooms
        set_netbridge_recent_rooms(rooms)
        self._rebuild_rooms(select)

    def _on_room_changed(self, _index: int = -1) -> None:
        """选了已存的房间：隐藏房间码输入行；选「新房间」或还没有存过：显示输入行。连接按钮跟着放到显示的那一行末尾。"""
        has_rooms = bool(self._rooms)
        new_room = self._selected_room() is None
        self.room_box.setVisible(has_rooms)
        self.rename_button.setVisible(not new_room)
        self.delete_button.setVisible(not new_room)
        self.code_box.setVisible(new_room)
        if self.connect_button.parentWidget() is not (self.code_box if new_room else self.room_box):
            if new_room:
                self._code_row.insertWidget(self._code_row.indexOf(self.alias_edit) + 1, self.connect_button)
            else:                                    # 紧跟下拉框，在「改备注」「删除」前面
                self._room_row.insertWidget(self._room_row.indexOf(self.room_combo) + 1, self.connect_button)
        if new_room and has_rooms and self.isVisible():
            self.code_edit.setFocus()
        self._show_error("")
        self._refresh()

    def _remember_joined(self) -> None:
        """这次连接连上房主了：记进最近房间（同一个房间只更新时间、换成这次的房间码原文），选中它。"""
        pending, self._pending = self._pending, None
        code, text, alias = pending
        custom = bool(alias.strip())               # 自己填了备注：以后优先显示它，房主改名不影响
        if not custom and recent_rooms.find(self._rooms, code) < 0:
            alias = self.session.room_info[0]       # 新房间没填备注：用房主的房间名，房主改名后跟着变
        self._save_rooms(recent_rooms.remember(self._rooms, text, alias, time.time(), custom), 0)
        self.code_edit.clear()
        self.alias_edit.clear()

    def _sync_room_alias(self) -> None:
        """连着的房间：没自己填备注的，备注跟着房主的房间名变；自己填了的，告诉会话优先显示备注。"""
        session = self.session
        index = recent_rooms.find(self._rooms, session.code) if session.code is not None else -1
        if index < 0:
            session.room_alias = None
            return
        rooms = recent_rooms.follow_room_name(self._rooms, session.code, session.room_info[0])
        if rooms is not None:
            self._save_rooms(rooms, self.room_combo.currentIndex())
        room = self._rooms[index]
        session.room_alias = room["alias"] if room.get("custom", True) else None

    def _rename_room(self) -> None:
        room = self._selected_room()
        if room is None:
            return
        dialog = TextInputDialog(self.window(), t("netjoin.rename_title"), t("netjoin.rename_prompt"), room["alias"],
                                 recent_rooms.MAX_ALIAS)
        if not dialog.exec() or dialog.value is None:
            return
        index = self._rooms.index(room)
        rooms = [dict(r) for r in self._rooms]
        alias = recent_rooms.clean_alias(dialog.value)
        if alias:                                  # 自己填的备注：优先显示
            rooms[index].update(alias=alias, custom=True)
        else:                                      # 清空：改回跟随房主的房间名（连着这个房间时立即换上）
            host_room = self.session.room_info[0] if self._is_current(room["code"]) else ""
            rooms[index].update(alias=recent_rooms.clean_alias(host_room) or room["alias"], custom=False)
        self._save_rooms(rooms, index)

    # ---- 我的名字 ----
    def _show_my_name(self) -> None:
        name, source = self.session.name_func()
        self.name_label.setText(name)
        self.name_source.setText(t(f"netjoin.name_source_{source}"))

    def _rename_me(self) -> None:
        name, source = self.session.name_func()
        dialog = TextInputDialog(self.window(), t("netjoin.rename_me_title"), t("netjoin.rename_me_prompt"),
                                 name if source == identity.SOURCE_CUSTOM else "", identity.MAX_NAME,
                                 placeholder=t("netjoin.rename_me_placeholder"))
        if not dialog.exec() or dialog.value is None:
            return
        set_netbridge_my_name(identity.clean_name(dialog.value))
        self.session.name_changed()

    def _delete_room(self) -> None:
        room = self._selected_room()
        if room is None:
            return
        # 删的正是连着的房间：一起断开（不然连接还挂着，下拉框里却没了这个房间）
        current = self.session.running and self._is_current(room["code"])
        text = t("netjoin.delete_connected_confirm" if current else "netjoin.delete_confirm", name=room["alias"])
        if not dialogs.ask_yes_no(self.window(), t("netjoin.title"), text, danger=True):
            return
        if current:
            self.session.stop()
        rooms = [r for r in self._rooms if r is not room]
        self._save_rooms(rooms, 0)

    def _retry_direct(self) -> None:
        if self.session.retry_direct():
            dialogs.show_toast(self.window(), t("netlog.retry_sent"))

    def _copy_reply(self) -> None:
        text = self.session.reply_text()
        if text is None:
            return
        QGuiApplication.clipboard().setText(text)
        dialogs.show_toast(self.window(), t("netjoin.reply_copied"), ms=2400)

    def _copy_command(self) -> None:
        info = self.session.connect_info()
        if info is None:
            return
        QGuiApplication.clipboard().setText(connect_command(*info))
        dialogs.show_toast(self.window(), t("netjoin.copied"))
        if self.session.command_notice:            # 复制到的已是新的命令：提醒完成
            self.session.command_notice = set()
            self._refresh()

    def _on_command_changed(self) -> None:
        if self.isVisible():
            dialogs.show_toast(self.window(), t("netjoin.command_changed_toast", what=self.session.command_notice_what()),
                               ms=3200)

    def _can_direct_join(self) -> bool:
        """连上房主、房主服务器已开启：「启动游戏」变成「启动游戏并进服」。"""
        return bool(self.session.connect_info()) and (self.session.roster or {}).get("server") == protocol.SERVER_READY

    def _launch_game(self) -> None:
        info = self.session.connect_info()
        url, toast = f"steam://rungameid/{CLIENT_APP_ID}", t("netjoin.launch_sent")
        if info is not None and self._can_direct_join():
            # 进服命令先复制一份备用（Steam 确认框点了取消、或启动参数没生效时还能粘贴）
            QGuiApplication.clipboard().setText(connect_command(*info))
            if self.session.command_notice:        # 复制到的已是新的命令：提醒完成
                self.session.command_notice = set()
            if is_dst_client_running():            # 游戏已在运行：Steam 只会切到前台、忽略启动参数
                self._show_error("")
                dialogs.show_toast(self.window(), t("netjoin.launch_running"), ms=3600)
                self._refresh()
                return
            join_url = direct_join_url(*info)
            if join_url is not None:
                url, toast = join_url, t("netjoin.launch_join_sent")
            else:
                toast = t("netjoin.launch_unsafe_password")
        # 游戏已在运行时 Steam 只会把它切到前台，不会再开一个
        try:
            os.startfile(url)
        except OSError as e:
            self._show_error(t("netjoin.launch_failed", detail=e.strerror or e))
            return
        self._show_error("")
        dialogs.show_toast(self.window(), toast, ms=4000 if toast != t("netjoin.launch_sent") else 1400)
        self._refresh()

    def log_status(self) -> tuple[list, list[str]]:
        """连接日志的（概要小标签, 详细状态行）。概要只在连上房主后显示：路径、延迟、直连通道、切换次数、流量、时长。"""
        session, status = self.session, self.session.status or {}
        chips = []
        if session.running and session.joined and status:
            direct = status.get("path") == path_state.DIRECT
            elapsed = int(time.monotonic() - session.started_at)
            ready = bool(status.get("direct_ready"))
            chips = [
                chip(t("netlog.chip_path"), t(path_key(status)),
                     "SUCCESS" if direct else "BANNER_TEXT"),
                chip(t("netlog.chip_rtt"), fmt_ms(status.get("direct_rtt_ms" if direct else "relay_rtt_ms"))),
                chip(t("netlog.chip_direct"), t("netlog.chip_ready" if ready else "netlog.chip_none"),
                     None if ready else "BANNER_TEXT"),
                chip(t("netlog.chip_switches"), str(status.get("switches", 0))),
                chip(t("netlog.chip_traffic"), f"{round((status.get('relay_bytes') or 0) / 1024)} KB"),
                chip(t("netlog.chip_elapsed"), f"{elapsed // 60}:{elapsed % 60:02d}"),
            ]
        return chips, self.log_status_lines()

    def log_status_lines(self) -> list[str]:
        """连接日志的详细状态行（勾选「显示详细日志」时显示）；不含房间码、服务器密码和中继节点地址。"""
        session, status = self.session, self.session.status or {}
        lines = []
        info = session.connect_info()
        room, host = session.room_info
        if room:
            lines.append(t("netlog.player_room_name", room=room, host=host, me=session.name_func()[0]))
        if info is not None:
            ports, password = info
            elapsed = int(time.monotonic() - session.started_at)
            lines.append(t("netlog.player_room", worlds=len(ports), ports="/".join(map(str, ports)),
                           password=t("netlog.password_yes" if password else "netlog.password_no"),
                           elapsed=f"{elapsed // 60}:{elapsed % 60:02d}"))
        if status:
            lines.extend(path_lines(status))
            lines.append(t("netlog.listen", ip=status.get("listen_ip"),
                           ports="/".join(map(str, status.get("listening") or [])) or "--"))
            if status.get("listen_errors"):
                lines.append(t("netlog.listen_errors", errors="; ".join(
                    f"{port} {detail}" for port, detail in sorted(status["listen_errors"].items()))))
        return lines

    def _make_bundle(self) -> None:
        """后台打包客户端日志包，复制到剪贴板（复制不了时复制路径）。"""
        if self._bundle_busy:
            return
        from dstools.features.local_service.log_bundle import create_client_log_bundle
        from dstools.shared.app_settings import is_client_mode
        from dstools.shared.clipboard import copy_file_to_clipboard

        lines = self.bundle_lines()                       # 界面状态在界面线程取好
        mode = "客户端模式" if is_client_mode() else "完整模式"
        self._set_bundle_busy(True)

        def work():
            zip_path = create_client_log_bundle(lines, mode)
            return zip_path, copy_file_to_clipboard(zip_path)

        def done(result) -> None:
            self._set_bundle_busy(False)
            zip_path, copied = result
            if copied:
                dialogs.show_file_location(self.window(), t("local.logs_bundle_title"), zip_path,
                                           t("local.logs_bundle_title"), t("local.logs_bundle_copied"),
                                           emphasize_message=True)
            else:
                QGuiApplication.clipboard().setText(str(zip_path))
                dialogs.show_warning(self.window(), t("local.logs_bundle_title"),
                                     t("local.logs_bundle_path_copied", path=str(zip_path)))

        def error(exc: Exception) -> None:
            self._set_bundle_busy(False)
            dialogs.show_error(self.window(), t("local.logs_bundle_title"), t("local.logs_bundle_failed", error=exc))

        run_async(work, done, error)

    def _set_bundle_busy(self, busy: bool) -> None:
        self._bundle_busy = busy
        self.bundle_button.setEnabled(not busy)
        self.bundle_button.setText(t("netjoin.bundle_busy" if busy else "netjoin.bundle_btn"))

    def bundle_lines(self) -> list[str]:
        """写进客户端日志包 manifest 的连接状态：界面上的状态文字和引擎的路径统计。
        不写房间码、服务器密码和中继节点地址（房间码等同进房凭证）。"""
        session, status = self.session, self.session.status or {}
        lines = [f"好友直连（加入房间）：{self.status_label.text() or t('netjoin.status_idle')}"]
        code, info = (session.code if session.running else None), session.connect_info()
        if code is not None:
            elapsed = int(time.monotonic() - session.started_at)
            room = (f"{len(info[0])} 个世界（端口 {'/'.join(map(str, info[0]))}），{'有' if info[1] else '没有'}服务器密码，"
                    if info else "还没连上房主（世界端口、密码由房主下发），")
            if code.is_direct:
                lines.append(f"  房间：{room}仅 IPv6（不建隧道，房主地址 {len(code.direct_addrs)} 个），"
                             f"已连接 {elapsed} 秒")
            else:
                lines.append(f"  房间：{room}中继端口 {code.relay_port}，"
                             f"{'带兜底 IP' if code.relay_ip else '无兜底 IP'}，已连接 {elapsed} 秒")
        if status:
            def ms(key):
                return f"{status[key]} ms" if status.get(key) is not None else "--"
            lines.append(f"  当前路径：{status.get('path')}，切换 {status.get('switches', 0)} 次；"
                         f"直连通道：{'已就绪' if status.get('direct_ready') else '没有（本机没有可用的 IPv6）'}；"
                         f"直连延迟 {ms('direct_rtt_ms')}，中继延迟 {ms('relay_rtt_ms')}；"
                         f"中继流量 {round((status.get('relay_bytes') or 0) / 1024)} KB")
            lines.append(f"  本机监听：{status.get('listen_ip')} 端口 {status.get('listening')}；"
                         f"端口占用：{status.get('listen_errors') or '无'}；"
                         f"超大包 {status.get('oversize', 0)} 个（最大 {status.get('max_wire')} 字节）")
        return lines

    # ---- 显示 ----
    def _joined(self) -> bool:
        return self.session.joined

    def fill_from_clipboard(self) -> bool:
        """（客户端模式）没在连接、输入框空着时，剪贴板里是有效房间码就填进去并轻提示，不自动连接；
        是已存过的房间就直接在下拉框里选中它。同一个房间码只处理一次：用户清空输入框后切回窗口不会又被填上。"""
        if self.session.running or self.code_edit.text().strip():
            return False
        text = (QGuiApplication.clipboard().text() or "").strip()
        if not text or text == self._clipboard_filled:
            return False
        try:
            code = room_code.decode(text)
        except room_code.RoomCodeError:
            return False
        self._clipboard_filled = text
        self._show_error("")
        index = recent_rooms.find(self._rooms, code)
        if index >= 0:
            self._rebuild_rooms(index)
            dialogs.show_toast(self.window(), t("netjoin.selected_from_clipboard", name=self._rooms[index]["alias"]),
                               ms=2400, near=self.room_combo)
            return True
        self._rebuild_rooms(len(self._rooms))   # 切到「新房间」
        self.code_edit.setText(text)
        dialogs.show_toast(self.window(), t("netjoin.filled_from_clipboard"), ms=2400, near=self.code_edit)
        return True

    def _show_error(self, text: str) -> None:
        self.error.setText(text)
        self.error.setStyleSheet(f"color: {theme.hex('ERROR')};")
        self.error.setVisible(bool(text))

    def _set_status(self, text: str, color_key: str | None) -> None:
        self.status_label.setText(text)
        self.status_label.setStyleSheet(f"color: {theme.hex(color_key)};" if color_key else "")

    def _refresh(self) -> None:
        session, status = self.session, self.session.status
        running = session.running
        joined = self._joined()
        pending = self._pending
        if pending is not None and (not running or session.code is not pending[0]):
            self._pending = None                   # 没连上就断开了、或已换成别的房间：不记
        elif pending is not None and joined:
            self._remember_joined()
        if joined:
            self._sync_room_alias()
        room = self._selected_room()
        target = room["code"] if room else self.code_edit.text().strip()
        if running and (not target or self._is_current(target)):
            button = "netjoin.disconnect_btn"
        else:
            button = "netjoin.switch_btn" if running else "netjoin.connect_btn"
        self.connect_button.setText(t(button))
        variant = "secondary" if button == "netjoin.disconnect_btn" else "primary"
        if self.connect_button.property("variant") != variant:   # 每秒刷新，变了才重新套样式
            dialogs.style_button(self.connect_button, variant)
        for index, item in enumerate(self._rooms):  # 正在连的房间前面带圆点
            text = self._room_text(item)
            if self.room_combo.itemText(index) != text:
                self.room_combo.setItemText(index, text)
        self.copy_button.setEnabled(running and joined)
        # 房主服务器开着：一键启动游戏并直接进服；否则只是启动游戏
        launch = t("netjoin.launch_join_btn" if self._can_direct_join() else "netjoin.launch_btn")
        if self.launch_button.text() != launch:
            self.launch_button.setText(launch)
        info = session.connect_info()
        roster = session.roster
        server = (roster or {}).get("server")
        if info:
            room, host = session.display_room(), session.room_info[1]
            self.command_label.setText(t("netjoin.in_room", room=room, host=host) if room
                                       else t("netjoin.command_ready", port=info[0][0]))
            self.command_label.setToolTip(t("netjoin.command_tip", command=connect_command(*info, hide_password=True)))
        else:
            self.command_label.setText(t("netjoin.command_waiting"))
            self.command_label.setToolTip("")
        self.server_label.setVisible(bool(info and server))
        if info and server:
            self.server_label.setText(("● " if server == protocol.SERVER_READY else "○ ") + t(f"netjoin.server_{server}"))
            color = "SUCCESS" if server == protocol.SERVER_READY else "BANNER_TEXT"
            self.server_label.setStyleSheet(f"color: {theme.hex(color)};")
        notice = bool(info and session.command_notice)
        self.password_label.setVisible(notice)
        if notice:
            self.password_label.setText("! " + t("netjoin.command_changed", what=session.command_notice_what()))
            self.password_label.setStyleSheet(f"color: {theme.hex('BANNER_TEXT')}; font-weight: bold;")
        self._show_members(joined, roster)
        self.command_box.setVisible(running)
        self.reply_box.setVisible(session.reply_text() is not None)
        self.keep_label.setVisible(running)
        self.retry_button.setVisible(joined and (status or {}).get("path") == path_state.RELAY)
        if self.error.isVisible():
            self.error.setStyleSheet(f"color: {theme.hex('ERROR')};")
        if not running and session.end_reason and session.end_reason != self._shown_end_reason:
            self._shown_end_reason = session.end_reason    # 只显示一次：之后用户改输入时照常清掉
            self._show_error(session.end_reason)
        if not running:
            self._set_status(t("netjoin.status_idle"), None)
        elif not joined and session.direct_only:
            # 不建隧道：本机没有 IPv6、房主又没给公网 IPv4 就连不了；连了一会儿没连上就让玩家发回码
            # （琥珀色，是要做的事不是故障）
            late = time.monotonic() - session.started_at >= _UNREACHABLE_AFTER
            if status and not status.get("direct_ready") and not (session.code and session.code.direct_v4):
                self._set_status(t("netjoin.status_no_ipv6_direct"), "ERROR")
            elif session.reply_text() is not None:
                self._set_status(t("netjoin.status_need_reply"), "BANNER_TEXT")
            else:
                self._set_status(t("netjoin.status_connecting"), None)
            if late and pending is not None:       # 记进最近房间：下拉框里标「上次没连上」
                rooms = recent_rooms.mark_failed(self._rooms, pending[0])
                if rooms is not None:
                    self._save_rooms(rooms, self.room_combo.currentIndex())
        elif not joined:
            late = time.monotonic() - session.started_at >= _UNREACHABLE_AFTER
            if (status or {}).get("relay_resolved") is False:   # 中继节点地址都解析不出来：多半是网络 / DNS 问题
                self._set_status(t("netjoin.status_no_relay"), "ERROR")
            else:
                self._set_status(t("netjoin.status_unreachable" if late else "netjoin.status_connecting"),
                                 "ERROR" if late else None)
            if late and pending is not None:       # 记进最近房间：下拉框里标「上次没连上」
                rooms = recent_rooms.mark_failed(self._rooms, pending[0])
                if rooms is not None:
                    self._save_rooms(rooms, self.room_combo.currentIndex())
        elif status.get("listen_errors"):
            errors = status["listen_errors"]
            self._set_status(t("netjoin.port_busy", ports="/".join(str(p) for p in sorted(errors)),
                               detail=next(iter(errors.values()))), "ERROR")
        elif session.direct_only and not status.get("direct_up") and status.get("direct_rtt_ms") is not None:
            self._set_status(t("netjoin.status_direct_down"), "ERROR")
        else:
            direct = status.get("path") == path_state.DIRECT
            rtt = status.get("direct_rtt_ms" if direct else "relay_rtt_ms")
            key = ("netjoin.status_direct_v4" if status.get("direct_v4") else "netjoin.status_direct") if direct \
                else "netjoin.status_relay"
            text = t(key, rtt=f"{rtt} ms" if rtt is not None else "--")
            # 走中继时说明为什么打不通：房主给了公网 IPv4 时还在经它尝试；否则本机没有 IPv6（自己能去光猫、
            # 路由器开）或房主没有
            if not direct and status.get("host_v4"):
                text += t("netjoin.relay_host_v4")
            elif not direct and not status.get("direct_ready"):
                text += t("netjoin.relay_only")
            elif not direct and not status.get("peer_ipv6"):
                text += t("netjoin.relay_host_no_ipv6")
            self._set_status(text, "SUCCESS")


class TextInputDialog(dialogs.Dialog):
    """改房间备注、改我的名字用的单行输入框。value 为 None 表示取消；确定时是输入的原文（调用方再清理）。"""

    def __init__(self, parent, title: str, prompt: str, value: str, max_length: int, placeholder: str = ""):
        super().__init__(parent, title, "sm")
        self.value: str | None = None
        self.body.addWidget(self.text_label(prompt))
        self._edit = QLineEdit(value)
        self._edit.setMaxLength(max_length)
        self._edit.setPlaceholderText(placeholder)
        self._edit.setFont(theme.font("FONT_SIZE_BASE"))
        self._edit.selectAll()
        self.body.addWidget(self._edit)
        self.add_buttons()
        self._edit.setFocus()

    def accept_if_valid(self) -> None:
        self.value = self._edit.text()
        self.accept()


class JoinRoomView(QWidget):
    """「加入好友房间」整块：上面是面板卡片，下面是占满剩余空间的连接日志卡片（标题行右边是「重试直连」）。
    客户端模式页面和完整模式「好友直连」页的「加入好友房间」子页签共用；「生成日志包」（panel.bundle_button）
    由页面放到右下角。"""

    def __init__(self, session: PlayerSession, is_steam, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        join_card, join_layout = section_card()          # 标题在面板的标题行里（与状态同一行）
        self.panel = JoinRoomPanel(session, is_steam)
        join_layout.addWidget(self.panel)
        layout.addWidget(join_card)
        # 当前连接已在面板的状态行，日志卡片不再重复大字，只放概要小标签和日志
        log_card, log_layout = section_card()
        self.log_view = ConnectionLogView(lambda: session.log, None, self.panel.log_status, min_log_height=100,
                                          title=t("netlog.card_title"), actions=[self.panel.retry_button])
        log_layout.addWidget(self.log_view, 1)
        layout.addWidget(log_card, 1)

    def retranslate(self) -> None:
        self.log_view.title_label.setText(t("netlog.card_title"))
        self.panel.retranslate()
