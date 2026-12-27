"""本地服务器页：世界启动/停止/重启、各世界控制台（qt/server/local_console.py）、直连代码
（局域网/公网/内网穿透）、安装目录、Steam 更新与 LuaJIT 补丁。

内网穿透的映射与 frpc 状态通过 AppContext 的钩子获取。
"""

import ctypes
import html
import ipaddress
import logging
import os
import re
import shutil
import socket
import threading
import time
import webbrowser
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QPoint, QTimer, Qt, Signal
from PySide6.QtGui import QFontMetrics, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QProgressBar, QSizePolicy, QSplitter, QTextEdit, QVBoxLayout, QWidget,
)

from dstools.features.cluster_config.config_manager import (
    ServerIniDamagedError, console_disabled, enable_console, enable_sharding_for_launch, find_server_ini_problems,
    get_cluster_option, get_shard_option, load_cluster_config, load_shard_config, set_server_port,
)
from dstools.features.local_service import luajit_injector, luajit_runtime, steam_client_updater, steamcmd_updater
from dstools.features.local_service import network_check, save_integrity
from dstools.features.local_service.keep_awake import set_keep_awake
from dstools.features.local_service.backup_manager import (
    backup_dir, changed_since_last_backup, create_backup, list_backups,
)
from dstools.features.local_service.dedicated_server import (
    ServerStatus, detect_external_running_clusters,
    detect_external_shard_processes, find_bin64_dir, is_valid_install_dir,
    resolve_storage_args,
)
from dstools.features.local_service.server_runtime import (
    RuntimeKind, RuntimeMode, accepts_install_dir, dedicated_dir_wrong_channel, find_runtime_of_kind,
    get_runtime_mode, remember_install_dir,
    resolve_runtime, set_runtime_mode,
)
from dstools.features.local_service.launch_name_check import (
    guess_original_name, non_ascii_names, non_ascii_storage_root, unencodable_entries,
)
from dstools.features.local_service.local_save_launch import (
    can_host as _can_launch, local_storage_args, sync_local_save_for_launch,
)
from dstools.features.mod import sound_limit, sound_registry
from dstools.features.save_browser import initial_map
from dstools.features.mod.shardindex import LOCAL_SAVE_RUNNING, ShardIndexError, local_save_play_state
from dstools.shared.lua_parser import LuaParseError
from dstools.features.local_service.log_bundle import create_log_bundle
from dstools.features.local_service.steam_backend import (
    SteamBackend, get_backend, set_backend, update_blocker,
)
from dstools.features.local_service.usage_scenario import (
    UsageScenario, backend_for, current_scenario, suggested_scenario,
)
from dstools.features.local_service.shard_helpers import (
    RUNNING_LIKE, STATUS_TEXT_KEYS, find_process_unregistered_mods, ordered_shards,
)
from dstools.features.local_service.auto_restart import TOKEN_HOLD_DURATION, TOKEN_WAIT_LIMIT
from dstools.features.local_service.token_scheduler import TokenSelection, TokenUse, select_token_for_cluster
from dstools.features.sakura import api as sakura_frp
from dstools.i18n import get_lang, t
from dstools.models import Platform, SaveSource
from dstools.qt import dialogs
from dstools.qt.server.local_console import (
    ConsolePane, ConsoleTabWidget, DiagnosticDetailDialog, report_detail_text, status_color,
)
from dstools.qt.server.rollback_dialog import RollbackDialog
from dstools.qt.option_cards import OptionCard, OptionCardsDialog
from dstools.qt.pages.base import Page
from dstools.qt.theme import theme
from dstools.qt.threads import post_to_ui, run_async, run_async_with_log
from dstools.qt.server.auto_restart import AutoRestartController
from dstools.qt.server.hang_monitor import HangMonitor
from dstools.qt.server.hosted_log import HostedLogPane
from dstools.qt.server.local_save_watch import LocalSaveWatch
from dstools.qt.server.update_watch import ModOutdatedWatcher
from dstools.qt.widgets import Banner, Card, ElidedLabel, StableWidthLabel, VScrollArea, text_width
from dstools.shared.app_settings import (
    blocking_token_holds, get_auto_restart_enabled, get_update_restart_enabled, set_update_restart_enabled,
    get_autostart_enabled, get_launch_resume_enabled, get_keep_awake_enabled, get_resume_shards, forget_resume_shards, set_resume_shard, get_backup_auto_enabled, get_backup_interval_minutes,
    get_dedicated_server_extra_args, get_global_tokens, get_lolia_mapping, get_netbridge_host, get_public_connect_host,
    get_sakura_token,
    get_show_public_connect,
    get_selfhost_frp_mapping, get_sound_limit_dismissed,
    get_selfhost_frp_server, get_steamcmd_account, get_token_holds, get_token_switch_on_timeout, clear_token_hold, prune_token_holds,
    set_auto_restart_enabled, set_sound_limit_dismissed,
    set_dedicated_server_extra_args, set_global_tokens, set_steamcmd_account, set_steamcmd_path,
    set_token_hold,
)
from dstools.shared.clipboard import copy_file_to_clipboard
from dstools.shared.resource_paths import path_is_ascii
from dstools.shared.server_ports import (
    collect_cluster_port_claims, describe_conflict_owners, disable_lan_restrictions, find_port_conflicts,
    format_lan_port_issues, lan_restriction_names, rewrite_cluster_ports_atomic,
    rewrite_lan_server_ports_atomic, scan_udp_ports, system_port_claims,
)
# 公网 IPv4 查询与代理检测（好友直连也用）；保留原来的私有名字，调用处和测试不用改
from dstools.shared.public_ipv4 import (fetch_public_ipv4 as _fetch_public_ipv4, route_source_ip as _route_source_ip,
                                       tun_proxy_detected as _tun_proxy_detected)
from dstools.shared.token_manager import (
    ServerTokenKind, classify_token, is_valid_token, read_token, token_fingerprint, write_token,
)

_POLL_MS = 150
# 窗口最小化或缩到托盘时的轮询间隔：只剩进程监督要做，不必高频刷新界面
_POLL_HIDDEN_MS = 1000
# 按钮、横幅等非控制台状态的兜底刷新间隔；进程状态变化时立即刷新，不等这个间隔
_SLOW_POLL_S = 1.0
# SteamCMD 通道启动前的 Mod 更新检查：后台定期查，启动时只读缓存，结果超过有效期就不拿来拦启动
_STEAMCMD_MOD_CHECK_INTERVAL_MS = 15 * 60 * 1000
_STEAMCMD_MOD_CHECK_TTL = 30 * 60
# 实测专服安装后约 4.5 GB，下载期间还要暂存，低于这个剩余空间不开始安装
_DEDICATED_SERVER_MIN_FREE = 6 * 1024 ** 3
_STEAMCMD_LOG_HEIGHT = 620  # SteamCMD 日志窗口高度（逻辑像素），超出屏幕时由 fit_to_screen 压缩
_STEAM_REMOTE_BUILD_TTL = 300.0
# 修复"文件在、Steam 清单没登记"时取消订阅后等 Steam 清掉订阅记录的上限与轮询间隔（秒）；
# 超时也继续重新订阅，不把流程卡死
_UNSUBSCRIBE_WAIT_S = 20.0
_UNSUBSCRIBE_POLL_S = 2.0
_PUBLIC_CONNECT_TIMEOUT_S = 18.0
_NAT_CONNECT_TIMEOUT_S = 28.0
# 公网/穿透直连代码获取失败或超时后的自动重试间隔（秒），用完即停，可点击该行手动重试
_CONNECT_RETRY_DELAYS_S = (5, 15, 30, 60)
# 网盘里的 VC++ x64 运行库（14.51.36247）：官网下载失败时的备用
_LUAJIT_VCREDIST_DOWNLOAD_URL = "https://wwblt.lanzout.com/i9oFG4d3r92j"
_LUAJIT_VCREDIST_PASSWORD = "6666"
# LuaJIT 补丁作者的说明文档：中文界面打开 README.md，英文界面打开 README_EN.md
_LUAJIT_README_URLS = {
    "zh": "https://github.com/fesily/dontstarveluajit2/blob/master/README.md",
    "en": "https://github.com/fesily/dontstarveluajit2/blob/master/README_EN.md",
}
# 局域网直连只认 RFC1918 私网段；198.18/15（代理 TUN）、100.64/10（Tailscale、运营商 NAT）都不算。
_LAN_NETWORKS = tuple(ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
_ERROR_INSUFFICIENT_BUFFER = 122


class _IpForwardRow(ctypes.Structure):
    """Windows MIB_IPFORWARDROW：IPv4 路由表的一行。"""
    _fields_ = [(name, ctypes.c_ulong) for name in (
        "dest", "mask", "policy", "next_hop", "if_index", "type", "proto", "age",
        "next_hop_as", "metric1", "metric2", "metric3", "metric4", "metric5")]


def _default_gateways() -> list[tuple[int, str]]:
    """读取 IPv4 路由表里带网关的默认路由，返回 [(跃点, 网关地址)]；读取失败返回空列表。"""
    get_table = ctypes.windll.iphlpapi.GetIpForwardTable
    size = ctypes.c_ulong(0)
    # 两次调用之间路由表可能变大，缓冲不够时按新大小重试。
    for _ in range(3):
        buffer = ctypes.create_string_buffer(max(size.value, 4))
        result = get_table(buffer, ctypes.byref(size), False)
        if result == 0:
            break
        if result != _ERROR_INSUFFICIENT_BUFFER:
            return []
    else:
        return []
    count = ctypes.c_ulong.from_buffer(buffer).value
    rows = (_IpForwardRow * count).from_buffer(buffer, ctypes.sizeof(ctypes.c_ulong))
    gateways = []
    for row in rows:
        # 地址字段按网络字节序存放；网关为 0 的是不经网关的直连路由（如 WireGuard 全局隧道），跳过。
        if row.dest == 0 and row.mask == 0 and row.next_hop != 0:
            gateways.append((row.metric1, socket.inet_ntoa(row.next_hop.to_bytes(4, "little"))))
    return gateways


def _route_source_is_public() -> bool:
    """本机默认出口地址本身就是公网 IPv4（电脑直接拨号拿到公网地址、机房主机等）。
    家庭路由器后面是 192.168 等私网地址，运营商 NAT 拨号是 100.64/10，代理 TUN 是 198.18/15，都不算。"""
    try:
        return ipaddress.ip_address(_route_source_ip("8.8.8.8")).is_global
    except (OSError, ValueError):
        return False


# 世界目录 -> ((server.ini 修改时间, 大小), 是否主世界)。轮询每 150ms 要判断好几次主世界，文件没变就不重新解析
_is_master_cache: dict[Path, tuple[tuple[int, int] | None, bool]] = {}


def _shard_is_master(shard_dir: Path) -> bool:
    ini = shard_dir / "server.ini"
    try:
        st = ini.stat()
        stamp = (st.st_mtime_ns, st.st_size)
    except OSError:
        stamp = None
    cached = _is_master_cache.get(shard_dir)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    is_master = bool(load_shard_config(shard_dir).shard.get("is_master", True))
    _is_master_cache[shard_dir] = (stamp, is_master)
    return is_master


def _set_button_state(button, enabled: bool, reason: str = "") -> None:
    """按钮置灰时必须把原因放进悬停提示，让用户知道为什么点不了；启用时清空提示。
    只在状态真的变化时写入，避免定时轮询反复触发重绘。"""
    if button.isEnabled() != enabled:
        button.setEnabled(enabled)
    tip = "" if enabled else reason
    if button.toolTip() != tip:
        button.setToolTip(tip)


_RUNTIME_KIND_KEYS = {RuntimeKind.CLIENT: "local.runtime_mode_client", RuntimeKind.DEDICATED: "local.runtime_mode_dedicated"}


def _show_not_found_warning(parent, wanted_kind: RuntimeKind) -> None:
    body = {RuntimeKind.CLIENT: "local.install_client_body",
            RuntimeKind.DEDICATED: "local.install_dedicated_body"}[wanted_kind]
    if wanted_kind is not RuntimeKind.CLIENT and get_backend() is SteamBackend.STEAMCMD:
        body = "local.install_dedicated_body_steamcmd"  # SteamCMD 通道直接在本页安装，不用去 Steam 客户端
    dialogs.show_warning(parent, t("local.install_title"), t(body), min_width=720)


def _label_colon() -> str:
    """代码里拼接的标签冒号：中文界面用全角，与文案里的标签一致。"""
    return "：" if get_lang() == "zh" else ":"


class _LinkLabel(QLabel):
    """可点击的一行富文本（无人值守状态条）：左键点击发 clicked，悬停有浅色底。
    QPushButton 的文字不能分段上色，所以用标签。"""

    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setTextFormat(Qt.TextFormat.RichText)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class _ShardRow(QWidget):
    """世界启动器的一行：世界名字 + 带圆点的状态 + 启动/停止（同一个按钮按状态切换）+ 重启（只在运行时出现）。

    以前启动、停止、重启三个按钮常驻，总有两个是灰的，开服停服时整排按钮像在换色。"""

    def __init__(self, page: "LocalServicePage", cluster, shard):
        super().__init__()
        self.page = page
        self.shard = shard
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.setSpacing(6)
        # 名字列按本存档最长的世界名定宽（几行对齐），状态列按最长的状态文字定宽（换状态不跳）；
        # 都随字体、字号重量：以前按建行时的字宽写死，运行中切到大字号后「未启动」被裁掉一截
        self.name_label = StableWidthLabel([s.name for s in cluster.shards], shard.name, min_width=90)
        self.status_label = StableWidthLabel([f"● {t(key)}" for key in STATUS_TEXT_KEYS.values()])
        self.toggle_btn = dialogs.style_button(QPushButton(t("local.start_btn")), "secondary")
        self.restart_btn = dialogs.style_button(QPushButton(t("local.restart_btn")), "secondary")
        # 与上方批量按钮统一字号；切换按钮按两种文字里较宽的定宽，换字时不左右跳
        for button in (self.toggle_btn, self.restart_btn):
            button.setFont(theme.font("FONT_SIZE_SM"))
        self.toggle_btn.setMinimumWidth(max(self._hint_width(t("local.start_btn")),
                                            self._hint_width(t("local.stop_btn"))))
        # 不运行时隐藏「重启」但保留占位：行宽不变，「额外启动参数」按它的右端对齐
        policy = self.restart_btn.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.restart_btn.setSizePolicy(policy)
        self._running = False
        self.toggle_btn.clicked.connect(self._on_toggle)
        self.restart_btn.clicked.connect(lambda: page.restart_shard(page.get_cluster(), shard))
        layout.addWidget(self.name_label)
        layout.addWidget(self.status_label)
        layout.addWidget(self.toggle_btn)
        layout.addWidget(self.restart_btn)
        layout.addStretch()
        self.cluster_path = cluster.path
        self.update_state()

    def _hint_width(self, text: str) -> int:
        probe = dialogs.style_button(QPushButton(text), "secondary")
        probe.setFont(self.toggle_btn.font())
        return probe.sizeHint().width()

    def _on_toggle(self) -> None:
        cluster = self.page.get_cluster()
        if self._running:
            self.page.stop_shard(cluster, self.shard)
        else:
            self.page.start_shard(cluster, self.shard)

    def update_state(self) -> None:
        manager = self.page.ctx.manager
        proc = manager.get(self.cluster_path, self.shard.name)
        key = (str(self.cluster_path), self.shard.name)
        status = proc.status if proc else (
            ServerStatus.STARTING if key in self.page._launching_keys else ServerStatus.STOPPED)
        text, style = f"● {t(STATUS_TEXT_KEYS[status])}", f"color: {status_color(status)};"
        # 轮询频繁调用：只在变化时写入，重设样式表会触发样式重算和重绘
        if self.status_label.text() != text:
            self.status_label.setText(text)
        if self.status_label.styleSheet() != style:
            self.status_label.setStyleSheet(style)
        running = status in RUNNING_LIKE
        restarting = key in self.page._restarting_keys
        self._running = running
        label = t("local.stop_btn") if running else t("local.start_btn")
        if self.toggle_btn.text() != label:
            self.toggle_btn.setText(label)
        if running:
            _set_button_state(self.toggle_btn, not restarting)
        else:
            cluster = self.page.get_cluster()
            locked = bool(cluster and cluster.platform == Platform.WEGAME)
            block_reason = self.page._start_block_reason(cluster)
            _set_button_state(self.toggle_btn, not (locked or restarting or block_reason), block_reason)
        if self.restart_btn.isHidden() == running:
            self.restart_btn.setHidden(not running)
        self.restart_btn.setEnabled(status == ServerStatus.RUNNING and not restarting)


class _RuntimeModeDialog(OptionCardsDialog):
    """"切换程序"窗口：游戏专服 / 独立专服两张选项卡，右下角标明本机是否已安装，点"保存"才生效。"""

    _MODES = ((RuntimeMode.CLIENT, RuntimeKind.CLIENT, "local.runtime_mode_client_points"),
              (RuntimeMode.DEDICATED, RuntimeKind.DEDICATED, "local.runtime_mode_dedicated_points"))

    def __init__(self, parent, current: RuntimeMode, installed: dict):
        super().__init__(parent, t("local.runtime_mode_title"), "lg", confirm_text=t("local.runtime_mode_save_btn"))
        self.result_mode = current
        self.body.addWidget(self.heading_label(t("local.runtime_mode_heading")))
        self.body.addWidget(self.text_label(t("local.runtime_mode_intro"), muted=True))
        cards = []
        for mode, kind, points_key in self._MODES:
            ok = installed[kind]
            # 没装某一种是正常情况（一般只用游戏专服），不算错误：已安装用绿色，未安装用灰色
            card = OptionCard(t(_RUNTIME_KIND_KEYS[kind]), t(points_key), recommended=mode is RuntimeMode.CLIENT,
                               tag=t("local.runtime_mode_current_tag") if mode is current else "",
                               corner=t("local.runtime_installed" if ok else "local.runtime_not_installed"),
                               corner_color="SUCCESS" if ok else "TEXT_MUTED")
            cards.append((mode, card))
        self._add_cards(cards, current)
        self.body.addWidget(self.text_label(t("local.runtime_mode_note"), muted=True))
        self.add_buttons()

    def accept_if_valid(self) -> None:
        self.result_mode = self._selected()
        self.accept()


class _UsageScenarioDialog(OptionCardsDialog):
    """"开服场景"窗口：自己电脑 / 云服务器两张选项卡二选一。
    首次启动时没有"取消"，关掉窗口（含按 Esc）也按当前选中的场景处理。"""

    _SCENARIOS = (
        (UsageScenario.LOCAL, "local.scenario_local", "local.scenario_local_points", "local.scenario_local_hint"),
        (UsageScenario.CLOUD, "local.scenario_cloud", "local.scenario_cloud_points", "local.scenario_cloud_hint"),
    )

    def __init__(self, parent, current: UsageScenario, first_run: bool):
        super().__init__(parent, t("local.scenario_title"), "lg",
                         confirm_text=t("dlg.confirm_btn") if first_run else t("local.runtime_mode_save_btn"))
        self.result_scenario = current
        self._first_run = first_run
        self.body.addWidget(self.heading_label(t("local.scenario_heading")))
        self.body.addWidget(self.text_label(t("local.scenario_intro"), muted=True))
        self._add_cards([(scenario, OptionCard(t(title_key), t(points_key), t(hint_key),
                                                recommended=scenario is UsageScenario.LOCAL,
                                                tag=t("local.runtime_mode_current_tag")
                                                if scenario is current and not first_run else ""))
                         for scenario, title_key, points_key, hint_key in self._SCENARIOS], current)
        self.body.addWidget(self.text_label(t("local.scenario_note"), muted=True))
        if first_run:
            confirm = QPushButton(self._confirm_text)
            confirm.clicked.connect(self.accept_if_valid)
            confirm.setDefault(True)
            self.add_footer([], [confirm])
        else:
            self.add_buttons()

    def accept_if_valid(self) -> None:
        self.result_scenario = self._selected()
        self.accept()

    def reject(self) -> None:
        if self._first_run:
            self.accept_if_valid()
        else:
            super().reject()


class _SteamcmdLoginDialog(dialogs.Dialog):
    """SteamCMD 账号登录：密码和令牌验证码只交给 SteamCMD，DSTCamp 只记用户名；登录成功才关闭。"""

    def __init__(self, parent, steamcmd: Path, username: str):
        super().__init__(parent, t("local.steamcmd_login_title"), "md", confirm_text=t("local.steamcmd_login_btn"))
        self._steamcmd = steamcmd
        self._cancel = threading.Event()
        self._busy = False
        self.result_username = ""
        self.body.addWidget(self.text_label(t("local.steamcmd_login_note"), muted=True))
        grid = QGridLayout()
        self._user_edit = QLineEdit(username)
        self._password_edit = QLineEdit()
        self._password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._guard_edit = QLineEdit()
        self._guard_edit.setPlaceholderText(t("local.steamcmd_login_guard_placeholder"))
        labels = []
        for row, (key, edit) in enumerate((("local.steamcmd_login_user", self._user_edit),
                                           ("local.steamcmd_login_password", self._password_edit),
                                           ("local.steamcmd_login_guard", self._guard_edit))):
            labels.append(QLabel(t(key)))
            grid.addWidget(labels[-1], row, 0)
            grid.addWidget(edit, row, 1)
        self.body.addLayout(grid)
        # 和常见网站一样：平时只要用户名和密码，Steam 确实要求验证码时才显示这一行
        self._guard_label = labels[-1]
        self._guard_label.hide()
        self._guard_edit.hide()
        # 状态框：登录中显示标题 + 不定进度条 + 分条提示；出错时标题变红，详情放下面
        self._status = QFrame()
        self._status.setObjectName("loginStatus")
        status_layout = QVBoxLayout(self._status)
        status_layout.setContentsMargins(12, 10, 12, 10)
        status_layout.setSpacing(6)
        self._status_title = QLabel()
        self._status_title.setWordWrap(True)
        self._status_title.setFont(theme.font("FONT_SIZE_BASE", bold=True))
        self._status_progress = QProgressBar()
        self._status_progress.setRange(0, 0)  # 不定进度：SteamCMD 不报告登录进度
        self._status_progress.setTextVisible(False)
        self._status_progress.setFixedHeight(4)
        self._status_detail = self.text_label("", muted=True)
        for widget in (self._status_title, self._status_progress, self._status_detail):
            status_layout.addWidget(widget)
        self._status.hide()
        self.body.addWidget(self._status)
        self._confirm = self.add_buttons()

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for widget in (self._user_edit, self._password_edit, self._guard_edit, self._confirm):
            widget.setEnabled(not busy)

    def _show_status(self, title: str, error: bool, detail: str = "", busy: bool = False) -> None:
        border = theme.hex("ERROR" if error else "CARD_BORDER")
        self._status.setStyleSheet(f"QFrame#loginStatus {{ background: {theme.hex('BG_SOFT')}; "
                                   f"border: 1px solid {border}; border-radius: 6px; }}")
        self._status_title.setStyleSheet(f"color: {theme.hex('ERROR')};" if error else "")
        # 短标题（带详情或进行中）加粗；整段的错误说明不加粗，免得满屏粗体红字
        self._status_title.setFont(theme.font("FONT_SIZE_BASE" if (detail or busy) else "FONT_SIZE_SM",
                                              bold=bool(detail or busy)))
        self._status_title.setText(title)
        self._status_detail.setText(detail)
        self._status_detail.setVisible(bool(detail))
        self._status_progress.setVisible(busy)
        self._status.show()
        # 自动换行的标签高度随宽度变化，布局算最小高度时不够，提示变长会把输入框压扁：按当前宽度定下最小高度再加高窗口
        margins = self.body.contentsMargins()
        # 标签刚显示时自身宽度还没更新，按窗口内容区宽度减去状态框内边距算
        width = self.width() - margins.left() - margins.right() - 24
        for label in (self._status_title, self._status_detail):
            label.setMinimumHeight(label.heightForWidth(width) if label.isVisible() else 0)
        self.adjustSize()

    def accept_if_valid(self) -> None:
        if self._busy:
            return
        username = self._user_edit.text().strip()
        password = self._password_edit.text()
        guard = self._guard_edit.text().strip()
        if not username or not password:
            self._show_status(t("local.steamcmd_login_empty"), error=True)
            return
        self._set_busy(True)
        self._show_status(t("local.steamcmd_login_running", user=username), error=False,
                          detail=t("local.steamcmd_login_running_detail"), busy=True)
        lines: list[str] = []
        cancel = self._cancel

        def done(code: int) -> None:
            if cancel.is_set():
                return  # 已取消，窗口已关闭
            if code == 0:
                self.result_username = username
                self.accept()
                return
            self._set_busy(False)
            if steamcmd_updater.needs_guard_code(lines) and not guard:
                # 实测：SteamCMD 读完密码会提示 "Steam Guard code:"，没读到就 Account Logon Denied，
                # 同时 Steam 往邮箱发验证码。密码保留，用户只需补填验证码
                self._guard_label.show()
                self._guard_edit.show()
                self._show_status(t("local.steamcmd_login_need_guard"), error=True,
                                  detail=t("local.steamcmd_login_need_guard_detail"))
                self._guard_edit.setFocus()
                return
            self._password_edit.clear()
            # 失败原因是 SteamCMD 的英文原文，附上最后几行便于判断（密码不会出现在里面）
            tail = "\n".join(line for line in lines if "Logging in" in line or "ERROR" in line or "FAILED" in line)
            key = ("local.steamcmd_login_failed_password" if code == steamcmd_updater.LOGIN_FAILED_EXIT_CODE
                   else "local.steamcmd_login_failed")
            self._show_status(t(key, code=code) + (f"\n{tail}" if tail else ""), error=True)

        def error(exc: Exception) -> None:
            if isinstance(exc, InterruptedError) or cancel.is_set():
                return
            self._set_busy(False)
            self._show_status(t("local.steamcmd_login_failed", code=f"{type(exc).__name__}: {exc}"), error=True)

        run_async(lambda: steamcmd_updater.login(self._steamcmd, username, password, guard,
                                                 on_line=lines.append, cancel_event=cancel), done, error)

    def reject(self) -> None:
        # 关闭窗口即取消：结束正在等待（如手机令牌确认）的 SteamCMD
        self._cancel.set()
        super().reject()


class _SteamcmdSettingsDialog(dialogs.Dialog):
    """云服务器场景的「SteamCMD 设置」窗口：指定 steamcmd.exe 和登录账号，点"保存"才生效。
    切换 Steam 客户端 / SteamCMD 由「开服场景」负责。"""

    def __init__(self, parent, steamcmd: Path | None, account: str):
        super().__init__(parent, t("local.backend_title"), "md", confirm_text=t("local.runtime_mode_save_btn"))
        self.result_steamcmd = steamcmd
        self.result_account = account
        self._logged_in_with: Path | None = None
        self.body.addWidget(self.text_label(t("local.backend_note"), muted=True))

        # 默认用内置版本，只显示位置；自选 steamcmd.exe 收在勾选项里，大多数用户用不到。
        # 完整路径太长，正文用占位写法，悬停看完整路径，「打开位置」直接打开所在文件夹
        self._bundled_label = QWidget()
        bundled_row = QHBoxLayout(self._bundled_label)
        bundled_row.setContentsMargins(0, 0, 0, 0)
        bundled_path = str(steamcmd_updater.bundled_steamcmd_path())
        # 文案里的 {{缓存目录}} 是转义花括号，带参数调用 t() 才会经 format 还原成单个花括号
        bundled_text = self.text_label(t("local.backend_steamcmd_bundled", path=bundled_path), muted=True, wrap=False)
        bundled_text.setToolTip(bundled_path)
        self._open_bundled_btn = dialogs.style_button(QPushButton(t("env.open_location")), "secondary")
        self._open_bundled_btn.setFont(theme.font("FONT_SIZE_SM"))
        self._open_bundled_btn.clicked.connect(self._open_bundled_location)
        bundled_row.addWidget(bundled_text)
        bundled_row.addWidget(self._open_bundled_btn)
        bundled_row.addStretch(1)
        self.body.addWidget(self._bundled_label)
        self._custom_check = QCheckBox(t("local.backend_steamcmd_custom"))
        self._custom_check.setChecked(steamcmd is not None)
        self._custom_check.toggled.connect(self._sync_path_enabled)
        self._custom_check.toggled.connect(self._adopt_cached_login)
        self.body.addWidget(self._custom_check)
        self._path_box = QWidget()
        path_row = QHBoxLayout(self._path_box)
        path_row.setContentsMargins(24, 0, 0, 0)
        self._path_edit = QLineEdit(str(steamcmd) if steamcmd else "")
        self._path_edit.setPlaceholderText(t("local.backend_steamcmd_placeholder"))
        self._path_edit.editingFinished.connect(self._adopt_cached_login)
        self._browse_btn = dialogs.style_button(QPushButton(t("local.backend_browse_btn")), "secondary")
        self._browse_btn.clicked.connect(self._browse)
        path_row.addWidget(self._path_edit, 1)
        path_row.addWidget(self._browse_btn)
        self.body.addWidget(self._path_box)

        # 账号下拉框：这份 SteamCMD 保存着登录的账号 + 匿名，随时切换；新账号经「登录新账号…」加入
        account_row = QHBoxLayout()
        self._account_combo = QComboBox()
        self._account_combo.activated.connect(
            lambda _index: self._set_account(self._account_combo.currentData() or ""))
        self._login_btn = dialogs.style_button(QPushButton(t("local.steamcmd_login_open_btn")), "secondary")
        self._login_btn.clicked.connect(self._open_login)
        account_row.addWidget(QLabel(t("local.steamcmd_account_label")))
        account_row.addWidget(self._account_combo, 1)
        account_row.addWidget(self._login_btn)
        self.body.addLayout(account_row)

        self._set_account(account)
        self.add_buttons()

    def _sync_path_enabled(self) -> None:
        custom = self._custom_check.isChecked()
        # 勾选自选时才出现路径框，内置版本的位置说明随之隐藏
        self._path_box.setVisible(custom)
        self._bundled_label.setVisible(not custom)
        # 等布局按新的可见性和实际宽度排好再调整，否则自动换行的说明文字按窄宽度估高，窗口多出一截空白
        QTimer.singleShot(0, self.adjustSize)

    def _set_account(self, account: str) -> None:
        """选定账号并按当前 SteamCMD 的登录缓存重建下拉框：保存着登录的账号、选中但没保存登录的账号（标注需要登录）、匿名。"""
        self.result_account = account
        cached = steamcmd_updater.cached_login_accounts(self._selected_steamcmd())
        self._account_combo.clear()
        for name in cached:
            self._account_combo.addItem(t("local.steamcmd_account_user", user=name), name)
        if account and not any(name.casefold() == account.casefold() for name in cached):
            self._account_combo.addItem(t("local.steamcmd_account_user_uncached", user=account), account)
        self._account_combo.addItem(t("local.steamcmd_account_anonymous"), "")
        index = next((i for i in range(self._account_combo.count())
                      if (self._account_combo.itemData(i) or "").casefold() == account.casefold()), 0)
        self._account_combo.setCurrentIndex(index)
        self._sync_path_enabled()

    def _selected_steamcmd(self) -> Path | None:
        """当前选中的 steamcmd.exe（只算路径，不释放内置版本）；自选路径无效时为 None。"""
        if not self._custom_check.isChecked():
            return steamcmd_updater.bundled_steamcmd_path()
        path = Path(self._path_edit.text().strip().strip('"'))
        return path if steamcmd_updater.is_steamcmd_exe(path) else None

    def _adopt_cached_login(self) -> None:
        """换了 SteamCMD：当前账号在它那里没有保存登录、而它保存着别的账号时，默认选第一个（下拉框里可改），
        登录缓存在每份 SteamCMD 自己的 config 里；它什么都没保存时保留当前账号，保存时再提示重新登录。"""
        steamcmd = self._selected_steamcmd()
        cached = steamcmd_updater.cached_login_accounts(steamcmd)
        if cached and not steamcmd_updater.login_cached(steamcmd, self.result_account):
            self._set_account(cached[0])
        else:
            self._set_account(self.result_account)  # 按新的 SteamCMD 刷新下拉框

    def _open_bundled_location(self) -> None:
        """打开内置 SteamCMD 所在文件夹；还没释放过就先释放，打开时就能看到程序。"""
        bundled = steamcmd_updater.ensure_bundled_steamcmd()
        if bundled is None:
            key = ("local.backend_steamcmd_cache_non_ascii"
                   if not path_is_ascii(steamcmd_updater.bundled_steamcmd_path())
                   else "local.backend_steamcmd_extract_failed")
            dialogs.show_warning(self, t("env.open_location"), t(key))
            return
        try:
            os.startfile(str(bundled.parent))
        except OSError as exc:
            dialogs.show_error(self, t("env.open_location"), str(exc))

    def _steamcmd_from_edit(self) -> tuple[Path, Path | None] | None:
        """返回 (实际使用的 steamcmd.exe, 自选路径)；没勾选自选时用内置的（自选路径为 None）。不可用时提示并返回 None。"""
        text = self._path_edit.text().strip().strip('"')
        if not self._custom_check.isChecked():
            bundled = steamcmd_updater.ensure_bundled_steamcmd()
            if bundled is None:
                key = ("local.backend_steamcmd_cache_non_ascii"
                       if not path_is_ascii(steamcmd_updater.bundled_steamcmd_path())
                       else "local.backend_steamcmd_extract_failed")
                dialogs.show_warning(self, t("local.backend_title"), t(key))
                return None
            return bundled, None
        path = Path(text)
        if not steamcmd_updater.is_steamcmd_exe(path):
            dialogs.show_warning(self, t("local.backend_title"), t("local.steamcmd_invalid"))
            return None
        if not path_is_ascii(path):
            dialogs.show_warning(self, t("local.backend_title"), t("local.backend_steamcmd_custom_non_ascii"))
            return None
        return path, path

    def _open_login(self) -> None:
        picked = self._steamcmd_from_edit()
        if picked is None:
            return
        dialog = _SteamcmdLoginDialog(self, picked[0], self.result_account)
        if dialog.exec():
            self._set_account(dialog.result_username)
            self._logged_in_with = picked[0]

    @staticmethod
    def _same_path(a: Path | None, b: Path | None) -> bool:
        return a is not None and b is not None and str(a).casefold() == str(b).casefold()

    def _confirm_relogin(self, steamcmd: Path) -> bool:
        """选了账号但这份 SteamCMD 没有保存它的登录（换了 SteamCMD、清过缓存目录等）：要求先登录或改用匿名，
        否则之后的更新和 Mod 下载会因要输密码而失败。返回 True 表示可以保存。"""
        if (not self.result_account or self._same_path(steamcmd, self._logged_in_with)
                or steamcmd_updater.login_cached(steamcmd, self.result_account)):
            return True
        choice = dialogs.ask_choice(
            self, t("local.backend_title"),
            t("local.steamcmd_relogin_msg", path=str(steamcmd), user=self.result_account),
            [(t("dlg.cancel_btn"), "cancel"), (t("local.steamcmd_use_anonymous_btn"), "anonymous"),
             (t("local.steamcmd_relogin_btn"), "login")],
            default="login")
        if choice == "anonymous":
            self._set_account("")
            return True
        if choice == "login":
            dialog = _SteamcmdLoginDialog(self, steamcmd, self.result_account)
            if dialog.exec():
                self._set_account(dialog.result_username)
                self._logged_in_with = steamcmd
                return True
        return False

    def _browse(self) -> None:
        picked, _ = QFileDialog.getOpenFileName(
            self, t("local.steamcmd_pick_title"), self._path_edit.text(), "steamcmd.exe (steamcmd.exe)")
        if picked:
            self._path_edit.setText(str(Path(picked)))
            self._adopt_cached_login()

    def accept_if_valid(self) -> None:
        picked = self._steamcmd_from_edit()
        if picked is None or not self._confirm_relogin(picked[0]):
            return
        self.result_steamcmd = picked[1]
        self.accept()


class _ConnectRow(QWidget):
    """一行直连代码：标题 + 值（点击复制）+ 状态。

    值只显示「地址:端口」，不把整串 c_connect(...) 摆出来占地方；完整代码在悬停提示里，点击复制的也是完整代码。"""

    # 值列按最长的现实地址（IPv4 + 5 位端口）定宽，避免状态文字被拉伸推到最右侧；
    # 「获取失败，N 秒后重试」等状态文字更长时按它们算（见 _value_width）
    _VALUE_SAMPLE = "255.255.255.255:65535"
    _CODE_RE = re.compile(r'c_connect\("([^"]+)",\s*(\d+)')
    _STATE_TEXT_KEYS = ("local.connect_loading", "local.connect_failed_click", "local.nat_not_mapped_short",
                        "local.connect_unavailable")

    def __init__(self, title: str, hint: str, on_click):
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 2)
        self._title = QLabel(title + _label_colon())
        self._title.setProperty("muted", True)
        self._title.setFixedWidth(90)
        self._hint = hint
        self._display = ""
        self._shown = ""
        self._value = QLabel("")
        self._value.setCursor(Qt.CursorShape.PointingHandCursor)
        self._value.setToolTip(hint)
        self._value.setFixedWidth(self._value_width())
        self._status = QLabel("")
        self._status.setFixedWidth(90)
        layout.addWidget(self._title)
        layout.addWidget(self._value)
        layout.addWidget(self._status)
        layout.addStretch()
        self._value.mousePressEvent = lambda _e: on_click()
        self._title.mousePressEvent = lambda _e: on_click()
        self._title.setCursor(Qt.CursorShape.PointingHandCursor)

    @property
    def value_label(self) -> QLabel:
        """复制提示贴着它显示。"""
        return self._value

    def set_hint(self, hint: str) -> None:
        """换掉值的悬停说明（下次 set_value 时生效）。"""
        self._hint = hint

    def set_title(self, title: str) -> None:
        self._title.setText(title + _label_colon())

    def _value_width(self) -> int:
        texts = [self._VALUE_SAMPLE, t("local.connect_retry_in", seconds=60)] + [t(k) for k in self._STATE_TEXT_KEYS]
        width = text_width(self._value, texts)
        # 标签比字宽多出的部分（内边距和字形出界的余量），省略长文字时扣掉，见 _show_display
        self._value_pad = width - QFontMetrics(self._value.font()).horizontalAdvance(self._VALUE_SAMPLE)
        return width + 4

    def _show_display(self) -> None:
        # 自定义的长域名放不下时中间省略，完整代码在悬停提示里、点击照常复制
        fm = QFontMetrics(self._value.font())
        avail = self._value.width() - max(8, self._value_pad)
        self._value.setText(fm.elidedText(self._shown, Qt.TextElideMode.ElideMiddle, avail))

    def set_value(self, display: str, original: str | None = None) -> None:
        self._display = display          # 日志包里照旧写打码后的完整代码
        match = self._CODE_RE.match(display) if original is not None else None
        self._shown = f"{match[1]}:{match[2]}" if match else display
        self._show_display()
        if original is None:  # 获取中、不可用等状态文字，点击不是复制
            self._value.setToolTip(self._hint)
            return
        # 提示里显示完整代码（界面上密码已打码），不换行，提示框按它撑宽；下面是说明
        self._value.setToolTip(
            f"<p style='white-space:pre; margin-bottom:4px;'><b><code>{html.escape(original)}</code></b></p>"
            f"<p>{html.escape(self._hint)}</p>")

    def set_status(self, text: str, color: str, reason: str = "") -> None:
        self._status.setText(text)
        self._status.setStyleSheet(f"color: {color};")
        self._status.setToolTip(reason)

    def bundle_line(self, include_value: bool = True) -> str:
        """日志包里的一行：标题、界面上显示的代码（密码已打码）、状态和原因。
        公网那行传 include_value=False：那是房主家宽 IP，日志包会发到群里。"""
        parts = [self._title.text()]
        if include_value and self._display:
            parts.append(self._display)
        parts.append(self._status.text().lstrip("● ").strip() or "未知")
        reason = self._status.toolTip().replace("\n", " ").strip()
        line = " ".join(parts)
        return f"{line}（{reason}）" if reason else line

    def update_widths(self, title_width: int, status_width: int) -> None:
        """切字号后重设标题/状态列宽；值列按 _VALUE_SAMPLE 用当前字号重算。"""
        self._title.setFixedWidth(title_width)
        self._status.setFixedWidth(status_width)
        self._value.setFixedWidth(self._value_width())
        self._show_display()


def _analyze_sounds(cluster_path, ids, content_root, mods_root, install_dir):
    """后台统计一个存档的 Mod 音效占用；有相符的开服记录时按记录算。"""
    folders = sound_limit.resolve_mod_folders(ids, content_root, mods_root)
    registered = sound_registry.load(cluster_path, sound_registry.fingerprint(cluster_path, folders))
    return sound_limit.analyze(sound_limit.read_base_sounds(install_dir), folders, registered)


def _last_run_text(runs, note: str | None = None) -> str:
    """诊断结果正文：逐个世界写运行状态、诊断详情和没加载上的 Mod，末尾附说明。
    用于「诊断上次运行」和游戏里开的存档的实时提醒（后者没有日志写入时间，只写世界名）。"""
    from dstools.features.local_service.server_diagnostics import summarize_mod_error

    blocks = []
    for run in runs:
        if not run.found:
            blocks.append(t("local.diag_last_run_no_log", shard=run.shard_name))
            continue
        if run.last_write is None:
            lines = [t("local.live_diag_shard_header", shard=run.shard_name)]
        else:
            written = time.strftime("%Y-%m-%d %H:%M", time.localtime(run.last_write))
            lines = [t("local.diag_last_run_header", shard=run.shard_name, time=written,
                       ready=t("local.diag_last_run_ready" if run.world_ready else "local.diag_last_run_not_ready"),
                       ended=t("local.diag_last_run_ended" if run.ended_normally else "local.diag_last_run_not_ended"))]
        if run.report is not None:
            related = tuple(run.mod_display.get(mod_id, mod_id) for mod_id in run.report.related_mods)
            lines.append(run.report.title)
            lines.append(report_detail_text(run.report, related))
        if run.failed_mods:
            lines.append(t("local.diag_last_run_failed_mods"))
            for mod_id in run.failed_mods:
                error = run.mod_errors.get(mod_id)
                name = run.mod_display.get(mod_id, mod_id)
                lines.append(f"  {name}{_label_colon()}{summarize_mod_error(error)}" if error else f"  {name}")
        if run.report is None and not run.failed_mods:
            lines.append(t("local.diag_last_run_ok"))
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks + [note or t("local.diag_last_run_note")])


def _registered_after(ids) -> set[int] | None:
    """修完后立即读一次专服用的工坊清单（Steam 重订后 1 秒内写盘，已实测）；读不到返回 None。"""
    from dstools.features.mod.parser import find_shared_ugc_directory
    from dstools.features.mod.workshop_acf import read_acf_installed_ids

    ugc_directory = find_shared_ugc_directory()
    return read_acf_installed_ids(Path(ugc_directory) / "content" / "322330" if ugc_directory else None)


def _registration_after(ids) -> str:
    from dstools.features.mod.resubscribe_log import registration_summary

    return registration_summary(ids, _registered_after(ids))


class LocalServicePage(Page):
    def __init__(self, ctx):
        super().__init__(ctx)
        self.manager = ctx.manager
        self._shard_rows: dict[str, _ShardRow] = {}
        self._shard_rows_cluster_path: str | None = None
        self._console_panes: dict[tuple[str, str], ConsolePane] = {}
        self._launching_keys: set[tuple[str, str]] = set()
        self._restarting_keys: set[tuple[str, str]] = set()
        # 日志打包进行中：按钮保持禁用并显示「正在打包…」，切换存档等刷新也不重新启用
        self._logs_busy = False
        self._diag_busy = False  # 本地存档「诊断上次运行」进行中
        self._diag_dialog: DiagnosticDetailDialog | None = None
        self._token_reservations: dict[str, str] = {}
        self._auto_restart = AutoRestartController(self)
        self._update_watch = ModOutdatedWatcher(self, self._auto_restart)
        self._hang_monitor = HangMonitor(self, self._auto_restart)
        self._local_save_watch = LocalSaveWatch(self, self._refresh_live_diag_banner, self._on_hosted_log)
        # 游戏里开的世界的只读日志页：日志路径 -> 页（用户关掉的下次开服再出现）
        self._hosted_panes: dict[str, HostedLogPane] = {}
        # 开服程序只从 server_runtime.resolve_runtime() 取；_install_dir 保留给自动重启等旧调用方。
        self._runtime_resolution = None
        self._runtime = None
        self._sound_check = None  # 后台算好的 Mod 音效统计：(键, SoundReport)
        self._sound_gen = 0
        self._install_dir: Path | None = None
        # LuaJIT 安装/更新进行中：轮询刷新不能把按钮重新启用。
        self._luajit_busy = False
        self._steam_update_dialog: dialogs.LogDialog | None = None
        self._steam_remote_build_id: str | None = None
        self._steam_remote_build_checked_at = 0.0
        # 远程版本属于哪个 App：开服程序在独立专服和游戏客户端之间切换后旧结果作废。
        self._steam_remote_build_app: str | None = None
        self._steam_remote_build_fetching = False
        self._steam_update_running = False
        # 程序退出时通知 Steam 更新监控立即结束，否则线程池会等它最长 15 分钟，进程退不掉。
        self._steam_monitor_cancel = threading.Event()
        self._steamcmd_preparing = False
        self._steamcmd_prepare_active = False  # 确实在后台登录准备（约 1 分钟），通道一行显示提示
        self._steamcmd_prepare_tried: set[str] = set()  # 每份 SteamCMD 本次运行只在后台试一次，断网时不反复登录
        QGuiApplication.instance().aboutToQuit.connect(self._steam_monitor_cancel.set)
        # 公网/穿透两行各自独立获取与重试：state 为 loading/ok/failed/unavailable/nomap，
        # gen 用来丢弃过期结果，retry_due 是下次自动重试的时刻（monotonic）
        self._public_state = self._nat_state = None
        self._public_gen = self._nat_gen = 0
        self._public_retry_attempt = self._nat_retry_attempt = 0
        self._public_retry_due: float | None = None
        self._nat_retry_due: float | None = None
        self._last_master_ready = False
        self._last_auto_backup_ts: dict[str, float] = {}
        self._lan_status_key = self._public_status_key = self._nat_status_key = None
        self._lan_code = self._public_code = self._nat_code = None
        self._public_proxy_suspected = False
        self._public_pending_since: float | None = None
        self._public_timed_out = False
        self._nat_pending_since: float | None = None
        self._nat_timed_out = False
        self._lan_only_cache_key = None
        self._lan_only_cache_value = False

        ctx.token_uses = self.token_usage_snapshot
        ctx.restart_running_shards = self._restart_after_config_saved
        ctx.cluster_config_saved.connect(self._on_cluster_config_saved)
        ctx.public_connect_host_changed.connect(self._on_public_host_changed)
        # 切到其他页签时仍需监督运行中的专服与直连代码，所以直接订阅存档切换，不走懒加载
        ctx.cluster_changed.connect(self.on_cluster_changed)
        ctx.workshop_mods_changed.connect(self._refresh_steamcmd_mod_check)
        ctx.workshop_mods_changed.connect(self._refresh_sound_check)
        ctx.server_runtime_changed.connect(self._refresh_sound_check)
        ctx.cluster_config_saved.connect(lambda _cluster: self._refresh_sound_check())
        ctx.workshop_mods_changed.connect(self._refresh_backend_label)  # 下载 Mod 时可能发现登录失效
        # F5/刷新全部：重新探测专用服务器工具（运行期间才装好的专服也能识别），WeGame 存档顺带重查进程
        ctx.env_changed.connect(self._on_env_refreshed)

        # 与其他主页签相同的外壳：主题色圆角边框、内部透明透出背景图
        page_layout = QVBoxLayout(self)
        page_layout.setContentsMargins(24, 12, 24, 12)
        card = Card(radius=15, alpha=0, border=True)
        page_layout.addWidget(card)
        root = QVBoxLayout(card)
        # 与其他主页签统一的内边距
        root.setContentsMargins(15, 13, 15, 13)
        root.setSpacing(6)

        # 开服程序相关的几行收进一张淡色卡片，与下面的开服控制分开；按钮紧跟各自的数值
        # 只留淡底色、不画描边：外层页面已有一圈边框，再套描边就是框套框
        runtime_card = Card(radius=10, alpha=40, border=False)
        runtime_box = QVBoxLayout(runtime_card)
        runtime_box.setContentsMargins(12, 8, 12, 8)
        runtime_box.setSpacing(4)
        self._backend_row, self._backend_label, self._backend_btn = self._build_backend_row()
        runtime_box.addWidget(self._backend_row)
        self._mode_row, self._mode_label, self._mode_btn = self._build_mode_row()
        runtime_box.addWidget(self._mode_row)
        (self._install_row, self._install_path_label, self._steam_update_hint,
         self._install_change_btn, self._steam_update_btn) = self._build_install_row()
        runtime_box.addWidget(self._install_row)

        self._luajit_row, self._luajit_status_label, self._luajit_install_btn, self._luajit_uninstall_btn = \
            self._build_luajit_row()
        runtime_box.addWidget(self._luajit_row)
        root.addWidget(runtime_card)
        root.addSpacing(4)

        self._local_banner = Banner()
        self._other_running_banner = Banner()
        root.addWidget(self._local_banner)
        root.addWidget(self._other_running_banner)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        root.addWidget(splitter, 1)
        # 左栏整体可纵向滚动兜底：窗口再矮也只出现滚动条，不会把各行压扁挤没
        splitter.addWidget(VScrollArea(self._build_left_panel()))
        self._console_tabs = ConsoleTabWidget()
        splitter.addWidget(self._console_tabs)
        splitter.setSizes([320, 900])
        # 默认隐藏空控制台；QSplitter 会自动收起隐藏子控件的宽度和手柄
        self._console_tabs.setVisible(False)

        self._detect_install_dir()
        self._poll_timer = QTimer(self, interval=_POLL_MS)
        self._poll_timer.timeout.connect(self._poll)
        self._slow_poll_at = 0.0
        self._poll_signature = None
        self._poll_timer.start()
        # (存档路径与启用的工坊 ID, 检查时刻, [(有更新的 ID, 标题)])
        self._steamcmd_mod_check: tuple | None = None
        self._steamcmd_mod_checking = False
        self._steamcmd_mod_timer = QTimer(self, interval=_STEAMCMD_MOD_CHECK_INTERVAL_MS)
        self._steamcmd_mod_timer.timeout.connect(self._refresh_steamcmd_mod_check)
        self._steamcmd_mod_timer.start()

    # ── 装配 ────────────────────────────────────────────────────────────
    def _build_mode_row(self):
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        mode_label = QLabel()
        mode_label.setProperty("muted", True)
        layout.addWidget(QLabel(t("local.runtime_mode_label")))
        layout.addWidget(mode_label)
        mode_btn = dialogs.style_button(QPushButton(t("local.runtime_mode_btn")), "secondary")
        mode_btn.setFont(theme.font("FONT_SIZE_SM"))
        mode_btn.clicked.connect(self._choose_runtime_mode)
        layout.addSpacing(6)
        layout.addWidget(mode_btn)
        layout.addStretch(1)
        return row, mode_label, mode_btn

    def _build_backend_row(self):
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        backend_label = QLabel()
        backend_label.setProperty("muted", True)
        layout.addWidget(QLabel(t("local.backend_label")))
        layout.addWidget(backend_label)
        backend_btn = dialogs.style_button(QPushButton(t("local.backend_btn")), "secondary")
        backend_btn.setFont(theme.font("FONT_SIZE_SM"))
        backend_btn.clicked.connect(self._configure_steamcmd)
        layout.addSpacing(6)
        layout.addWidget(backend_btn)
        layout.addStretch(1)
        return row, backend_label, backend_btn

    def _build_install_row(self):
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        label = QLabel(t("local.install_status_label"))
        # 窄窗口、大字号放不下长路径时中间省略、悬停看全文，不被后面的按钮挤掉一截
        path_label = ElidedLabel(t("local.install_not_found"), Qt.TextElideMode.ElideMiddle)
        path_label.setProperty("muted", True)
        # 有可用更新时紧跟在路径后面显示，没有时隐藏。
        update_hint = QLabel(f"● {t('local.steam_update_available')}")
        update_hint.setStyleSheet(f"color: {theme.hex('ERROR')};")
        update_hint.hide()
        layout.addWidget(label)
        layout.addWidget(path_label)
        layout.addWidget(update_hint)
        layout.addSpacing(6)
        change_btn = dialogs.style_button(QPushButton(t("local.install_change_btn")), "secondary")
        change_btn.clicked.connect(self._change_install_dir)
        update_btn = dialogs.style_button(QPushButton(t("local.steam_update_btn")), "secondary")
        update_btn.clicked.connect(self._on_steam_update_clicked)
        for button in (change_btn, update_btn):
            button.setFont(theme.font("FONT_SIZE_SM"))
        layout.addWidget(change_btn)
        layout.addWidget(update_btn)
        layout.addStretch(1)
        return row, path_label, update_hint, change_btn, update_btn

    def _build_luajit_row(self):
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(QLabel(t("local.luajit_state_label")))
        status_label = QLabel()
        status_label.setProperty("muted", True)
        layout.addWidget(status_label)
        layout.addSpacing(6)
        help_btn = dialogs.style_button(QPushButton(t("local.luajit_help_btn")), "secondary")
        help_btn.clicked.connect(lambda: webbrowser.open(
            _LUAJIT_README_URLS.get(get_lang(), _LUAJIT_README_URLS["zh"])))
        install_btn = dialogs.style_button(QPushButton(t("local.luajit_install_btn")), "secondary")
        install_btn.clicked.connect(self._on_luajit_install_clicked)
        uninstall_btn = dialogs.style_button(QPushButton(t("local.luajit_uninstall_btn")), "secondary", risky=True)
        uninstall_btn.clicked.connect(self._on_luajit_uninstall_clicked)
        for button in (help_btn, install_btn, uninstall_btn):
            button.setFont(theme.font("FONT_SIZE_SM"))
        layout.addWidget(help_btn)
        layout.addWidget(install_btn)
        layout.addWidget(uninstall_btn)
        layout.addStretch(1)
        self._luajit_bin64_dir: Path | None = None
        return row, status_label, install_btn, uninstall_btn

    def _build_left_panel(self) -> QWidget:
        left = QWidget()
        layout = QVBoxLayout(left)
        layout.setContentsMargins(0, 0, 0, 0)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        self._start_all_btn = QPushButton(t("local.start_all_btn"))
        self._stop_all_btn = dialogs.style_button(QPushButton(t("local.stop_all_btn")), "secondary")
        self._restart_all_btn = dialogs.style_button(QPushButton(t("local.restart_all_btn")), "secondary")
        self._logs_btn = dialogs.style_button(QPushButton(t("local.get_logs_btn")), "secondary")
        self._start_all_btn.clicked.connect(self._start_all)
        self._stop_all_btn.clicked.connect(self._stop_all)
        self._restart_all_btn.clicked.connect(self._restart_all)
        self._logs_btn.setToolTip(t("local.get_logs_tip"))
        self._logs_btn.clicked.connect(self._get_logs)
        self._net_check_btn = dialogs.style_button(QPushButton(t("local.net_check_btn")), "secondary")
        self._net_check_btn.clicked.connect(self._run_network_check)
        # 只在选中本地存档时显示（含 WeGame 本地存档：日志照样有，只是不能从这里开服）
        self._diag_btn = dialogs.style_button(QPushButton(t("local.diag_last_run_btn")), "secondary")
        self._diag_btn.setToolTip(t("local.diag_last_run_tip"))
        self._diag_btn.clicked.connect(self._diagnose_last_run)
        self._diag_btn.setVisible(False)
        # 只调小字号（直角边框是全局默认）。QPushButton 默认横向策略会随窗口拉伸，需固定宽度
        buttons = (self._start_all_btn, self._stop_all_btn, self._restart_all_btn, self._logs_btn,
                   self._net_check_btn, self._diag_btn)
        for button in buttons:
            button.setFont(theme.font("FONT_SIZE_SM"))
        # 横向 Fixed、宽度取 sizeHint：随字号自适应，不随窗口拉伸（写死宽度在大字号下会溢出）
        for button in (self._start_all_btn, self._stop_all_btn, self._restart_all_btn, self._net_check_btn):
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        # 启停按钮在前，工具（获取日志、网络体检）紧随其后、隔一段空隙分组；不靠右对齐，
        # 否则开服后控制台出现、左栏变窄时工具按钮会跟着跳位置
        for button in (self._start_all_btn, self._stop_all_btn, self._restart_all_btn):
            btn_row.addWidget(button)
        btn_row.addSpacing(16)
        for button in (self._logs_btn, self._net_check_btn, self._diag_btn):
            btn_row.addWidget(button)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        # 各存档的崩溃/更新自动重启开关在设置窗口「无人值守」里，这里只放入口和当前存档的开关状态
        auto_row = QHBoxLayout()
        self._unattended_btn = _LinkLabel()
        self._unattended_btn.setProperty("link", True)
        self._unattended_btn.setFont(theme.font("FONT_SIZE_SM"))
        self._unattended_btn.setToolTip(t("local.unattended_entry_tip"))
        theme.changed.connect(self._refresh_unattended_summary)  # 开、关的颜色跟着主题换
        self._unattended_btn.clicked.connect(self._open_unattended_settings)
        auto_row.addWidget(self._unattended_btn)
        auto_row.addStretch()
        layout.addLayout(auto_row)
        self._console_banner = Banner()
        self._console_banner.set_clickable(True)
        self._console_banner.clicked.connect(self._enable_console_for_current)
        layout.addWidget(self._console_banner)
        self._auto_restart_banner = Banner()
        layout.addWidget(self._auto_restart_banner)
        # 游戏里开的本地存档出问题时的提醒（不论当前选中哪个存档都显示），点击看详情
        self._live_diag_banner = Banner()
        self._live_diag_banner.set_clickable(True)
        self._live_diag_banner.clicked.connect(self._show_live_diag)
        layout.addWidget(self._live_diag_banner)

        # WeGame 世界不能从这里启动，选中 WeGame 存档时用检测面板代替世界列表下方内容。
        self._wegame_banner = Banner()
        self._wegame_banner.set_text(t("local.wegame_manual_start_hint"))
        self._wegame_detect_btn = dialogs.style_button(QPushButton(t("local.wegame_detect_btn")), "secondary")
        self._wegame_detect_btn.setFont(theme.font("FONT_SIZE_SM"))
        self._wegame_detect_btn.clicked.connect(self._on_wegame_detect)
        self._wegame_detect_text = QTextEdit()
        self._wegame_detect_text.setReadOnly(True)
        self._wegame_detect_text.setFixedHeight(110)
        self._wegame_detect_text.setPlainText(t("local.wegame_detect_placeholder"))

        self._shard_list_layout = QVBoxLayout()
        self._shard_list_layout.setContentsMargins(0, 0, 0, 0)
        shard_list_widget = QWidget()
        shard_list_widget.setLayout(self._shard_list_layout)
        layout.addWidget(shard_list_widget)
        layout.addWidget(self._wegame_banner)
        layout.addWidget(self._wegame_detect_btn)
        layout.addWidget(self._wegame_detect_text)
        self._wegame_detect_btn.setVisible(False)
        self._wegame_detect_text.setVisible(False)

        extra_row = QHBoxLayout()
        extra_row.addWidget(QLabel(t("local.extra_args_label")))
        self._extra_args_edit = QLineEdit(get_dedicated_server_extra_args())
        self._extra_args_edit.setFixedWidth(240)
        # 只接受鼠标点击获得焦点：旁边按钮点击后暂时禁用自己，焦点会顺延落到这个输入框
        self._extra_args_edit.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self._extra_args_edit.editingFinished.connect(self._save_extra_args)
        extra_row.addWidget(self._extra_args_edit)
        extra_row.addStretch()

        self._connect_row = QWidget()
        connect_layout = QVBoxLayout(self._connect_row)
        connect_layout.setContentsMargins(0, 4, 0, 0)
        self._lan_row = _ConnectRow(t("local.lan_connect_label"), t("local.lan_connect_hint"), self._copy_lan_connect)
        self._public_row = _ConnectRow(t("local.public_connect_label"), t("local.public_connect_hint"), self._copy_public_connect)
        self._nat_row = _ConnectRow(t("local.nat_connect_label"), t("local.nat_connect_hint"), self._copy_nat_connect)
        for row in (self._lan_row, self._public_row, self._nat_row):
            connect_layout.addWidget(row)
        # 公网直连那行隐藏、也没开内网穿透和好友直连时，一句话告诉房主外地朋友怎么进（详细说明在悬停提示里）
        # 好友直连在设置里关掉时，提示里不再叫人去用它
        nofd = "" if self.ctx.netbridge_host.active else "_nofd"
        self._remote_hint = QLabel(t(f"local.remote_join_short{nofd}"))
        self._remote_hint.setToolTip(t(f"local.remote_join_hint{nofd}"))
        self._remote_hint.setProperty("muted", True)
        self._remote_hint.setWordWrap(True)
        self._remote_hint.setVisible(False)
        connect_layout.addWidget(self._remote_hint)
        # 不常用的额外启动参数收进「高级选项」；已经填了参数时默认展开，免得忘了它在生效
        self._advanced_btn = QPushButton()
        self._advanced_btn.setProperty("link", True)
        self._advanced_btn.setFont(theme.font("FONT_SIZE_SM"))
        self._advanced_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._advanced_btn.clicked.connect(lambda: self._set_advanced_open(not self._extra_box.isVisibleTo(left)))
        advanced_row = QHBoxLayout()
        advanced_row.setContentsMargins(0, 6, 0, 0)
        advanced_row.addWidget(self._advanced_btn)
        advanced_row.addStretch()
        layout.addLayout(advanced_row)
        self._extra_box = QWidget(left)
        self._extra_box.setLayout(extra_row)
        extra_row.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._extra_box)
        layout.addStretch()
        self._set_advanced_open(bool(self._extra_args_edit.text().strip()))
        # 连接信息固定在左栏最下方（用户习惯的位置）
        layout.addWidget(self._connect_row)
        self._connect_row.setVisible(False)
        # 在「好友直连」页签开关房间后，回来时穿透行和提示要跟着变
        self.ctx.netbridge_host.changed.connect(self._on_netbridge_changed)
        # 切字号后重算三行列宽，避免大/特大字号下直连代码文字被固定宽度裁剪。
        theme.changed.connect(self._update_connect_widths)
        self._apply_connect_titles()  # 按开服场景定名称，内含列宽计算
        return left

    def _set_advanced_open(self, opened: bool) -> None:
        self._extra_box.setVisible(opened)
        self._advanced_btn.setText(f"{'▾' if opened else '▸'} {t('local.advanced_toggle')}")
        if opened:
            QTimer.singleShot(0, self._align_extra_args_width)  # 展开后才有位置可量

    def _update_connect_widths(self) -> None:
        """切字号后重新计算三行直连代码的标题/状态列宽，避免大字号下文字被裁剪。"""
        rows = (self._lan_row, self._public_row, self._nat_row)
        # 按 Qt 的 sizeHint 量（含字形画出字宽外的余量），按字宽量在荆南麦圆体特大字号下会裁掉末字
        title_w = max(text_width(r._title, [r._title.text()]) for r in rows) + 2
        # 状态列宽要按所有可能出现的状态文案计算，否则"● 疑似代理"这类长文案会被截断
        status_texts = [f"● {t(key)}" for key in (
            "local.connect_ready", "local.connect_not_ready", "local.connect_proxy_suspected")]
        status_texts += [r._status.text() for r in rows if r._status.text()]
        status_w = max(text_width(self._lan_row._status, status_texts) + 4, 60)
        for row in rows:
            row.update_widths(title_w, status_w)

    # ── Cluster/世界选择 ────────────────────────────────────────────────
    def get_cluster(self):
        return self.ctx.selected_cluster()

    def _save_extra_args(self) -> None:
        set_dedicated_server_extra_args(self._extra_args_edit.text())

    def _on_cluster_config_saved(self, cluster) -> None:
        current = self.get_cluster()
        if current is not None and cluster is not None and str(current.path) == str(cluster.path):
            self._refresh_connect_labels()
            self._refresh_console_banner(self.unattended_cluster())

    def on_cluster_changed(self, cluster=None) -> None:
        self.stale = False
        c = cluster if cluster is not None else self.get_cluster()
        self._refresh_sound_check()
        is_server = bool(c and _can_launch(c))
        is_wegame = bool(c and c.platform == Platform.WEGAME)
        self._start_all_btn.setEnabled(is_server and not is_wegame)
        self._update_runtime_btns_state(c)
        self._update_stop_all_btn_state(c)
        self._update_main_button_variants(c)
        self._update_restart_all_btn_state(c)
        self._update_logs_btn_state(c)
        self._update_diag_btn_state(c)
        if is_server:
            self._local_banner.set_text(t("local.local_save_launch_hint") if c.source == SaveSource.LOCAL else "")
            self._connect_row.setVisible(True)
            self._refresh_connect_labels()
            if is_wegame:
                self._wegame_detect_text.setVisible(True)
                self._wegame_detect_btn.setVisible(True)
                self._wegame_banner.set_text(t("local.wegame_manual_start_hint"))
                self._wegame_detect_text.setPlainText(t("local.wegame_detect_placeholder"))
            else:
                self._wegame_banner.set_text("")
                self._wegame_detect_btn.setVisible(False)
                self._wegame_detect_text.setVisible(False)
            self._refresh_shard_rows(c)
            self._refresh_steamcmd_mod_check(c)
        else:
            self._wegame_banner.set_text("")
            self._wegame_detect_btn.setVisible(False)
            self._wegame_detect_text.setVisible(False)
            self._connect_row.setVisible(False)
            self._refresh_shard_rows(None)
            self._local_banner.set_text(t("local.no_save_hint") if c is None else t("local.select_server_hint"))
        self._sync_console_tabs_visibility(c if is_server else None)
        self._update_start_lock_state(c)
        self._update_luajit_row(c)
        can_auto_restart = is_server and not is_wegame
        self._refresh_unattended_summary()
        self._refresh_console_banner(c if can_auto_restart else None)
        self._auto_restart_banner.set_text(self._auto_restart.banner_text(c) if can_auto_restart else "")

    # ── 无人值守开关（在设置窗口「无人值守」里改，按存档保存）──────────────
    def unattended_cluster(self):
        """能设置崩溃/更新自动重启的当前存档：选中的是能从这里开服的非 WeGame 存档，否则 None。"""
        c = self.get_cluster()
        if c is None or not _can_launch(c) or c.platform == Platform.WEGAME:
            return None
        return c

    def set_auto_restart_for(self, cluster, checked: bool) -> None:
        set_auto_restart_enabled(str(cluster.path), checked)
        if not checked:
            self._auto_restart.cancel(cluster)
            self._auto_restart_banner.set_text("")
        self._refresh_unattended_summary()

    def set_update_restart_for(self, cluster, checked: bool) -> None:
        set_update_restart_enabled(str(cluster.path), checked)
        if not checked:
            self._auto_restart.updates.cancel(cluster)
        self._refresh_unattended_summary()

    def _refresh_unattended_summary(self) -> None:
        c = self.unattended_cluster()
        if c is None:
            text = html.escape(f"{t('local.unattended_settings_btn')}  ›")
        else:
            def state(enabled: bool) -> str:
                # 开用成功色、关用淡灰，一眼看出哪项开着
                word = t("local.unattended_on") if enabled else t("local.unattended_off")
                color = theme.hex("SUCCESS" if enabled else "TEXT_MUTED")
                return f'<span style="color: {color}; font-weight: bold;">{html.escape(word)}</span>'

            # 文案本身不含 HTML 特殊字符，开关状态是上面拼好的带色片段
            text = t("local.unattended_entry", crash=state(get_auto_restart_enabled(str(c.path))),
                     update=state(get_update_restart_enabled(str(c.path))))
        if self._unattended_btn.text() != text:
            self._unattended_btn.setText(text)

    def _open_unattended_settings(self) -> None:
        self.window().show_settings_window("unattended")

    # ── 控制台关闭提示 ──────────────────────────────────────────────────
    def _refresh_console_banner(self, cluster) -> None:
        """存档关了控制台（console_enabled = false）时提示：专服不执行 DSTCamp 发去的控制台命令（已实测），
        正常关服、在线人数、卡死探测、更新重启公告都做不了；点横幅开启。"""
        disabled = cluster is not None and console_disabled(cluster.path)
        self._console_banner.set_text(t("local.console_disabled_banner") if disabled else "")

    def _enable_console_for_current(self) -> None:
        cluster = self.get_cluster()
        if cluster is None or not console_disabled(cluster.path) or not self.ctx.confirm_unsaved(cluster):
            return
        try:
            enable_console(cluster.path)
        except (OSError, ValueError) as exc:
            dialogs.show_error(self.window(), t("local.console_enable_title"),
                                t("local.console_enable_failed", detail=f"{type(exc).__name__}: {exc}"))
            return
        self.ctx.cluster_config_saved.emit(cluster)
        running = any(str(p.cluster_path) == str(cluster.path) for p in self.manager.running())
        dialogs.show_toast(self.window(), t("local.console_enabled_restart") if running else t("dlg.save_ok"),
                           near=self._console_banner)

    def _refresh_shard_rows(self, cluster) -> None:
        if cluster is None:
            for row in self._shard_rows.values():
                row.setParent(None)
            self._shard_rows = {}
            self._shard_rows_cluster_path = None
            return
        names = {s.name for s in cluster.shards}
        if set(self._shard_rows) != names or self._shard_rows_cluster_path != str(cluster.path):
            for row in self._shard_rows.values():
                row.setParent(None)
            self._shard_rows = {}
            for shard in ordered_shards(cluster):
                row = _ShardRow(self, cluster, shard)
                self._shard_list_layout.addWidget(row)
                self._shard_rows[shard.name] = row
            self._shard_rows_cluster_path = str(cluster.path)
        else:
            for row in self._shard_rows.values():
                row.update_state()
        QTimer.singleShot(0, self._align_extra_args_width)  # 等新行排好版再量位置

    def _align_extra_args_width(self) -> None:
        """「额外启动参数」输入框的右端与世界行「重启」按钮的右端对齐：按实际排版位置算，随字号变化。"""
        row = next(iter(self._shard_rows.values()), None)
        if row is None or not row.isVisible() or not self._extra_args_edit.isVisible():
            return
        right = row.restart_btn.mapTo(self, QPoint(row.restart_btn.width(), 0)).x()
        left = self._extra_args_edit.mapTo(self, QPoint(0, 0)).x()
        if right - left >= 120 and right - left != self._extra_args_edit.width():
            self._extra_args_edit.setFixedWidth(right - left)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self._align_extra_args_width)
        # 没开服时在「好友直连」页签开关房间不一定发 changed，切回来时补一次
        self._update_remote_rows()

    def _sync_console_tabs_visibility(self, cluster) -> None:
        """只在标签条上显示当前选中存档名下的控制台；世界进程/后台读取线程照常跑。"""
        current_path = str(cluster.path) if cluster else None
        self._console_tabs.clear()
        for (cluster_path, shard_name), pane in self._console_panes.items():
            if cluster_path == current_path:
                self._add_console_tab(pane, shard_name)
        for pane in self._hosted_panes.values():
            if str(pane.proc.cluster_path) == current_path:
                self._add_hosted_tab(pane)
        self._update_console_panel_visibility()

    def _add_console_tab(self, pane: ConsolePane, shard_name: str) -> None:
        """添加世界控制台页签，页签右上角带关闭角标（替代原控制台底部的"关闭窗口"按钮）。"""
        self._console_tabs.add_console_tab(pane, shard_name)

    def _update_console_panel_visibility(self) -> None:
        """没有任何控制台标签时收起右侧面板；启动第一个世界/切到有世界在跑的存档才展开。"""
        self._console_tabs.setVisible(self._console_tabs.count() > 0)

    # ── 安装目录/Steam 更新 ─────────────────────────────────────────────
    def _on_env_refreshed(self) -> None:
        self._detect_install_dir()
        self._on_wegame_detect()

    def _detect_install_dir(self) -> None:
        resolution = resolve_runtime()
        self._runtime_resolution = resolution
        self._runtime = resolution.runtime
        self._install_dir = self._runtime.install_dir if self._runtime else None
        self._mode_label.setText(self._runtime_mode_text(resolution))
        self._refresh_backend_label()
        self._install_path_label.setText(str(self._install_dir) if self._install_dir else t("local.install_not_found"))
        self._refresh_steam_update_button()
        self._refresh_steam_remote_build_async()
        self._prepare_steamcmd_async()

    def _prepare_steamcmd_async(self) -> None:
        """SteamCMD 通道下提前在后台登录一次取回应用信息，免得用户首次更新时多等；静默进行，失败不提示。"""
        if get_backend() is not SteamBackend.STEAMCMD or self._steamcmd_preparing:
            return
        self._steamcmd_preparing = True
        account = get_steamcmd_account()
        cancel_event = self._steam_monitor_cancel

        def work():
            steamcmd = steamcmd_updater.find_steamcmd()
            if (steamcmd is None or str(steamcmd) in self._steamcmd_prepare_tried
                    or not steamcmd_updater.steamcmd_needs_prepare(steamcmd)):
                return
            self._steamcmd_prepare_tried.add(str(steamcmd))
            post_to_ui(lambda _arg: self._set_steamcmd_prepare_active(True))
            steamcmd_updater.prepare_steamcmd(steamcmd, on_line=lambda _line: None, account=account,
                                              cancel_event=cancel_event)

        def finished(_result=None) -> None:
            self._steamcmd_preparing = False
            self._steamcmd_prepare_active = False
            self._refresh_backend_label()  # 后台准备可能发现账号登录已失效

        run_async(work, finished, finished)

    def _set_steamcmd_prepare_active(self, active: bool) -> None:
        self._steamcmd_prepare_active = active
        self._refresh_backend_label()

    @staticmethod
    def _runtime_mode_text(resolution) -> str:
        name = t(_RUNTIME_KIND_KEYS[resolution.wanted_kind])
        return name if resolution.runtime is not None else t("local.runtime_mode_missing", mode=name)

    def _update_runtime_btns_state(self, cluster) -> None:
        """开服程序一行的按钮：WeGame 存档不使用这些设置；有世界在运行时模式和目录只读
        （运行中的程序、mods 和 LuaJIT 副本都属于当前开服程序）。"""
        is_wegame = bool(cluster and cluster.platform == Platform.WEGAME)
        wegame_reason = t("local.runtime_wegame_hint")
        if is_wegame:
            switch_reason = wegame_reason
        elif self.manager.running():
            switch_reason = t("local.runtime_mode_running")
        else:
            switch_reason = ""
        for button in (self._mode_btn, self._install_change_btn):
            _set_button_state(button, not switch_reason, switch_reason)
        if is_wegame:
            backend_reason = wegame_reason
        elif self._steam_update_running:
            backend_reason = t("local.backend_settings_update_running")
        else:
            backend_reason = ""
        _set_button_state(self._backend_btn, not backend_reason, backend_reason)
        # 运行中开服程序文件被占用，Steam 校验/更新可能失败；但更新进行中按钮是"查看更新日志"，保持可点。
        if self._steam_update_running:
            update_reason = ""
        elif is_wegame:
            update_reason = wegame_reason
        elif self.manager.running():
            update_reason = t("local.steam_update_running_hint")
        else:
            blocker = update_blocker(get_backend(), self._runtime)
            update_reason = t(blocker) if blocker else ""
        _set_button_state(self._steam_update_btn, not update_reason, update_reason)

    def _wanted_runtime_kind(self) -> RuntimeKind:
        # 页面构造时已同步检测过开服程序，这里兜底只为防御
        return (self._runtime_resolution or resolve_runtime()).wanted_kind

    def _runtime_switch_blocked(self) -> bool:
        """正在运行的程序文件、mods 和 LuaJIT 副本都属于当前开服程序，运行中不允许切换。"""
        if self.manager.running():
            dialogs.show_warning(self.window(), t("local.runtime_mode_title"), t("local.runtime_mode_running"))
            return True
        return False

    def _on_runtime_changed(self) -> None:
        self._detect_install_dir()
        self._update_luajit_row(self.get_cluster())
        self._update_runtime_btns_state(self.get_cluster())
        self.ctx.server_runtime_changed.emit()

    def _configure_steamcmd(self) -> None:
        """「SteamCMD 设置」：换了 steamcmd.exe 时工坊目录跟着换，与切换开服场景一样运行中不允许，并提议复制已下载的 Mod。"""
        if self._runtime_switch_blocked():
            return
        dialog = _SteamcmdSettingsDialog(self.window(), steamcmd_updater.custom_steamcmd_path(), get_steamcmd_account())
        if not dialog.exec():
            return
        from dstools.features.mod.parser import find_workshop_dir
        previous_workshop = find_workshop_dir()  # 改设置前那份 SteamCMD 的工坊内容目录
        set_steamcmd_path(dialog.result_steamcmd)
        set_steamcmd_account(dialog.result_account)
        self._apply_backend(SteamBackend.STEAMCMD, previous_workshop)

    def _apply_backend(self, backend: SteamBackend, previous_workshop: Path | None) -> None:
        changed = backend is not get_backend()
        set_backend(backend)
        self._on_runtime_changed()
        if changed:
            self.ctx.steam_backend_changed()  # SteamCMD 通道不显示本地存档，存档列表随之变化
            # 场景变了，连接代码三行的名称和说明跟着换；公网那行的说明在取代码时设置，重新获取一次
            self._apply_connect_titles()
            if not self._connect_row.isHidden():
                self._refresh_connect_labels()
        if backend is SteamBackend.STEAMCMD and previous_workshop is not None:
            self._offer_workshop_transfer(previous_workshop)

    def choose_scenario(self, first_run: bool = False) -> None:
        """「设置 → 开服场景」与首次启动弹窗：场景就是 Steam 通道（唯一的切换入口），
        SteamCMD 程序位置和账号沿用已保存的（之后在「SteamCMD 设置」里改）。首次启动也要保存一次通道，之后不再弹窗。"""
        if not first_run and self._steam_update_running:
            dialogs.show_warning(self.window(), t("local.scenario_title"), t("local.backend_update_running"))
            return
        current = suggested_scenario() if first_run else current_scenario()
        dialog = _UsageScenarioDialog(self.window(), current, first_run)
        if not dialog.exec() and not first_run:
            return
        target = backend_for(dialog.result_scenario)
        if not first_run and target is get_backend():
            return
        if target is not get_backend() and self._runtime_switch_blocked():
            return
        from dstools.features.mod.parser import find_workshop_dir
        self._apply_backend(target, find_workshop_dir())

    def _offer_workshop_transfer(self, source: Path) -> None:
        """改用（另一份）SteamCMD 后，原工坊目录里有、现在这份没有的 Mod 提议复制过来，免得重新下载。"""
        from dstools.features.mod.steamcmd_mod_cleanup import workshop_ids_by_cluster
        from dstools.features.mod.workshop_transfer import copy_workshop_items, transfer_size, transferable_ids
        target = steamcmd_updater.steamcmd_workshop_dir() / "content" / steamcmd_updater.WORKSHOP_APP_ID
        try:
            ids = transferable_ids(source, target)
        except OSError:
            return
        if not ids:
            return
        used = set(workshop_ids_by_cluster(self.ctx.clusters()))
        used_ids = [wid for wid in ids if wid in used]
        size = transfer_size(source, ids)
        size_text = f"{size / 1024 ** 3:.1f} GB" if size >= 1024 ** 3 else f"{size / 1024 ** 2:.0f} MB"
        title = t("local.workshop_transfer_title")
        choices = [(t("local.workshop_transfer_skip_btn"), "cancel")]
        if used_ids and len(used_ids) < len(ids):
            choices.append((t("local.workshop_transfer_used_btn", count=len(used_ids)), "used"))
        choices.append((t("local.workshop_transfer_all_btn", count=len(ids)), "all"))
        choice = dialogs.ask_choice(
            self.window(), title,
            t("local.workshop_transfer_msg", source=str(source), count=len(ids), size=size_text, used=len(used_ids)),
            choices, default="used" if any(value == "used" for _label, value in choices) else "all")
        if choice not in ("used", "all"):
            return
        selected = used_ids if choice == "used" else ids
        log = dialogs.LogDialog(self.window(), title)
        log.show()

        def work(emit):
            emit(t("local.workshop_transfer_start", count=len(selected), source=str(source), target=str(target)))
            if steamcmd_updater.steamcmd_busy():
                emit(t("steamcmd.waiting_other_task"))
            return steamcmd_updater.run_when_idle(
                copy_workshop_items, source, target, selected, wait=True,
                on_item=lambda wid: emit(t("local.workshop_transfer_item", id=wid)))

        def done(result) -> None:
            copied, failures = result
            for wid, reason in failures:
                log.append(t("local.workshop_transfer_failed_item", id=wid, reason=reason))
            log.append(t("local.workshop_transfer_done", ok=len(copied), failed=len(failures)),
                       "result_warning" if failures else "result_success")
            log.finish()
            self.ctx.workshop_mods_changed.emit()

        def error(exc: Exception) -> None:
            log.append(t("local.workshop_transfer_error", detail=f"{type(exc).__name__}: {exc}"), "result_error")
            log.finish()

        run_async_with_log(work, log.append, done, error)

    def _refresh_backend_label(self) -> None:
        steamcmd = get_backend() is SteamBackend.STEAMCMD
        text, expired = "", False
        if steamcmd:
            account = get_steamcmd_account()
            # 只算路径不释放程序：内置版尚未释放时也不会有失效记录
            exe = steamcmd_updater.custom_steamcmd_path() or steamcmd_updater.bundled_steamcmd_path()
            expired = steamcmd_updater.login_expired(exe, account)
            # 程序已释放/存在却没有该账号的登录凭据（比如清空过缓存目录、换了 SteamCMD）：同样需要重新登录
            not_cached = bool(account) and exe.is_file() and not steamcmd_updater.login_cached(exe, account)
            if expired:
                text = t("local.backend_steamcmd_expired", user=account)
            elif not_cached:
                text, expired = t("local.backend_steamcmd_not_cached", user=account), True
            elif account:
                text = t("local.backend_steamcmd_user", user=account)
            else:
                text = t("local.backend_steamcmd_anonymous")
            if self._steamcmd_prepare_active:
                text += t("local.backend_steamcmd_preparing")
        self._backend_label.setText(text)
        self._backend_label.setStyleSheet(f"color: {theme.hex('ERROR')};" if expired else "")
        # SteamCMD 通道固定用独立专服，「开服程序」一行没有可选的，隐藏；
        # Steam 客户端通道隐藏「SteamCMD」一行，改用 SteamCMD 的入口在「设置 → 开服场景」，本地开服用户不用看到它
        self._mode_row.setVisible(not steamcmd)
        self._backend_row.setVisible(steamcmd)

    def _choose_runtime_mode(self) -> None:
        if self._runtime_switch_blocked():
            return
        installed = {kind: find_runtime_of_kind(kind) is not None for kind in RuntimeKind}
        current = self._runtime_resolution.mode if self._runtime_resolution else get_runtime_mode()
        dialog = _RuntimeModeDialog(self.window(), current, installed)
        if not dialog.exec() or dialog.result_mode is current:
            return
        set_runtime_mode(dialog.result_mode)
        self._on_runtime_changed()
        if self._runtime is None:
            _show_not_found_warning(self.window(), self._wanted_runtime_kind())

    def _change_install_dir(self) -> None:
        if self._runtime_switch_blocked():
            return
        picked = QFileDialog.getExistingDirectory(self.window())
        if not picked:
            return
        path = Path(picked)
        if dedicated_dir_wrong_channel(path):
            # 两个通道的独立专服互不使用：Steam 库里的归 Steam 客户端，库以外的归 SteamCMD
            key = ("local.install_dedicated_steam_library" if get_backend() is SteamBackend.STEAMCMD
                   else "local.install_dedicated_steamcmd_dir")
            dialogs.show_warning(self.window(), t("local.install_title"), t(key))
            return
        wanted = self._wanted_runtime_kind()
        if not accepts_install_dir(wanted, path):
            invalid_key = ("local.install_invalid_client_dir" if wanted is RuntimeKind.CLIENT
                           else "local.install_invalid_dedicated_dir")
            dialogs.show_warning(self.window(), t("local.install_title"), t(invalid_key))
            return
        remember_install_dir(wanted, path)
        self._on_runtime_changed()
        self._validate_adopted_dir()

    def _validate_adopted_dir(self) -> None:
        """SteamCMD 通道下选用了已有的专服：立即校验并更新，省得用户再点一次（Steam 库里的等不能用时不做）。"""
        if (get_backend() is SteamBackend.STEAMCMD and self._runtime is not None and not self._runtime.is_client
                and update_blocker(get_backend(), self._runtime) is None):
            self._on_steam_update_clicked()

    def _runtime_app_id(self) -> str:
        """当前开服程序对应的 Steam App；未检测到时按选项要求的那种引导安装。"""
        if self._runtime is not None:
            return self._runtime.app_id
        if self._wanted_runtime_kind() is RuntimeKind.CLIENT:
            return steam_client_updater.CLIENT_APP_ID
        return steam_client_updater.DEDICATED_SERVER_APP_ID

    def _is_steamcmd_install(self) -> bool:
        """独立专服不在 Steam 库里时是 SteamCMD 安装，版本要读它自己目录下的清单。"""
        runtime = self._runtime
        return (runtime is not None and not runtime.is_client
                and not steamcmd_updater.is_steam_library_install(runtime.install_dir))

    def _runtime_snapshot(self):
        if self._runtime is None and get_backend() is SteamBackend.STEAMCMD:
            # SteamCMD 通道还没有专服：按未安装处理，不去看 Steam 库
            return steam_client_updater.SteamAppSnapshot(
                steam_client_updater.DEDICATED_SERVER_APP_ID, None, None, None, None, None, None, None)
        if self._is_steamcmd_install():
            return steamcmd_updater.snapshot_install(self._runtime.install_dir)
        return steam_client_updater.snapshot_app(self._runtime_app_id())

    def _remote_build_for_runtime(self) -> str | None:
        """只返回属于当前开服程序 App 的远程版本。"""
        if self._steam_remote_build_app != self._runtime_app_id():
            return None
        return self._steam_remote_build_id

    def _refresh_steam_update_button(self) -> None:
        snapshot = self._runtime_snapshot()
        remote_build_id = self._remote_build_for_runtime()
        mode = steam_client_updater.action_for_snapshot(snapshot, remote_build_id=remote_build_id)
        if get_backend() is SteamBackend.STEAMCMD:
            labels = {"install": "local.steamcmd_install_btn", "update": "local.steamcmd_update_btn",
                      "validate": "local.steamcmd_validate_btn"}
        else:
            labels = {"install": "local.steam_install_btn", "update": "local.steam_update_btn",
                      "validate": "local.steam_validate_btn"}
        # 更新进行中按钮保持"查看更新日志"，不被定时刷新改回去。
        self._steam_update_btn.setText(t("local.steam_view_log_btn" if self._steam_update_running else labels[mode]))
        self._steam_update_hint.setVisible(mode == "update")
        if mode == "update":
            if steam_client_updater.remote_requires_update(snapshot, remote_build_id):
                reason = t("local.steam_update_available_build",
                           remote=remote_build_id, local=snapshot.build_id or "-")
            else:
                reason = t("local.steam_update_available_pending")
            self._steam_update_hint.setToolTip(reason)

    def _refresh_steam_remote_build_async(self, force: bool = False) -> None:
        if self._steam_remote_build_fetching:
            return
        app_id = self._runtime_app_id()
        if (not force and self._steam_remote_build_app == app_id and self._steam_remote_build_checked_at
                and time.monotonic() - self._steam_remote_build_checked_at < _STEAM_REMOTE_BUILD_TTL):
            return
        self._steam_remote_build_fetching = True

        def _done(build_id) -> None:
            self._steam_remote_build_id = build_id
            self._steam_remote_build_app = app_id
            self._steam_remote_build_checked_at = time.monotonic()
            self._steam_remote_build_fetching = False
            self._refresh_steam_update_button()
            self._request_game_update_restarts()
            if app_id != self._runtime_app_id():
                self._refresh_steam_remote_build_async()  # 查询期间切换了开服程序

        run_async(lambda: steam_client_updater.fetch_public_build_id(app_id), _done, lambda _exc: _done(None))

    def _game_update_available(self) -> bool:
        """开服程序有新版本（远程 Build 更高或 Steam 已在排队更新），且当前通道能更新它。"""
        if self._runtime is None or update_blocker(get_backend(), self._runtime):
            return False
        mode = steam_client_updater.action_for_snapshot(self._runtime_snapshot(),
                                                        remote_build_id=self._remote_build_for_runtime())
        return mode == "update"

    def _request_game_update_restarts(self) -> None:
        """游戏有新版本时，已更新的玩家进不了旧版服务器：对运行中的存档发起更新重启（存档开了开关才会执行）。"""
        running = {str(proc.cluster_path) for proc in self.manager.running()}
        if not running or self._steam_update_running or not self._game_update_available():
            return
        for cluster in self.ctx.env.clusters:
            if str(cluster.path) in running and cluster.platform == Platform.STEAM:
                self._auto_restart.updates.request(cluster, "game")

    def _game_update_blocker(self, allowed=()) -> str:
        """现在能不能无人值守地更新开服程序：不能时返回简短原因，能则返回空串。
        allowed 是一起参与这轮更新重启的存档路径：它们的服务器会先被关掉，不算占用。
        更新重启关服前先查一遍，更新不了就不关服——否则只是白白踢掉玩家、按旧版本拉起。"""
        blocker = update_blocker(get_backend(), self._runtime)
        if self._runtime is None or blocker:
            return (t(blocker) if blocker else t("local.game_update_no_runtime")).rstrip("。.")
        allowed = {str(key) for key in allowed}
        others = sorted({proc.cluster_name for proc in self.manager.running()
                         if str(proc.cluster_path) not in allowed})
        if others:
            return t("local.game_update_other_running_named", names="、".join(others))
        if self._steam_update_running:
            return t("local.game_update_busy")
        if get_backend() is not SteamBackend.STEAMCMD and not steam_client_updater.is_steam_running():
            return t("local.game_update_steam_not_running")
        return ""

    def _unattended_game_update(self, log, done) -> None:
        """无人值守流程用：服务器都停下后静默更新开服程序，不弹窗；done(ok, 说明) 在界面线程回调。
        还有别的服务器在用这份程序、更新失败或超时都返回 False，由调用方按现有版本拉起。"""
        blocker = self._game_update_blocker()
        if blocker:
            done(False, blocker)
            return
        install_dir = self._runtime.install_dir
        remote_build_id = self._remote_build_for_runtime()
        steamcmd_channel = get_backend() is SteamBackend.STEAMCMD
        app_id = self._runtime_app_id()
        cancel_event = self._steam_monitor_cancel
        self._steam_update_running = True
        self._update_runtime_btns_state(self.get_cluster())

        def work():
            if steamcmd_channel:
                snapshot = steamcmd_updater.run_update(
                    steamcmd_updater.find_steamcmd(), install_dir, on_line=log, cancel_event=cancel_event,
                    account=get_steamcmd_account())
                return snapshot.build_id or "-"
            before = steam_client_updater.snapshot_app(app_id)
            # 与手动更新相同：已安装的 App 发 validate 才会立即以最高优先级更新（真机 content_log 核实）
            steam_client_updater.request_update(app_id, validate=True)
            after = steam_client_updater.monitor_update(before, app_id=app_id, remote_build_id=remote_build_id,
                                                        cancel_event=cancel_event)
            return getattr(after, "build_id", None) or "-"

        def finish(ok: bool, detail: str) -> None:
            self._steam_update_running = False
            self._update_runtime_btns_state(self.get_cluster())
            self._detect_install_dir()
            self._refresh_steam_update_button()
            done(ok, detail)

        def error(exc: Exception) -> None:
            if isinstance(exc, InterruptedError):
                return  # 程序正在退出
            finish(False, f"{type(exc).__name__}: {exc}")

        run_async(work, lambda build: finish(True, build), error)

    def _on_steam_update_clicked(self) -> None:
        title = t("local.steam_update_title")
        if self._steam_update_dialog is not None and (self._steam_update_running or self._steam_update_dialog.isVisible()):
            # 更新仍在进行时只把日志窗口重新显示出来，不重复发请求、不叠加监控。
            self._steam_update_dialog.show()
            self._steam_update_dialog.raise_()
            self._steam_update_dialog.activateWindow()
            return
        blocker = update_blocker(get_backend(), self._runtime)
        if blocker:
            dialogs.show_warning(self.window(), title, t(blocker))
            return
        if get_backend() is SteamBackend.STEAMCMD:
            self._start_steamcmd_update()
            return
        if steam_client_updater.find_steam_executable() is None:
            dialogs.show_warning(self.window(), title, t("local.steam_update_no_client"))
            return
        if not steam_client_updater.is_steam_running():
            dialogs.show_warning(self.window(), title, t("local.steam_update_not_running"))
            return
        app_id = self._runtime_app_id()
        before = steam_client_updater.snapshot_app(app_id)
        remote_build_id = self._remote_build_for_runtime()
        mode = steam_client_updater.action_for_snapshot(before, remote_build_id=remote_build_id)
        dialog = dialogs.LogDialog(self.window(), title, closable=True)
        self._steam_update_dialog = dialog
        if remote_build_id:
            dialog.append(t("local.steam_remote_build", remote=remote_build_id, local=before.build_id or "-"))
        else:
            dialog.append(t("local.steam_remote_fallback"))
        # 已安装时"更新"也要发 validate：steam://install 对已安装 App 会被忽略，且从未运行过的
        # 专服自动更新可能被推迟数天；validate 会以最高优先级立即更新（真机 content_log 核实）
        validate = mode != "install"
        uri = steam_client_updater.build_update_uri(app_id, validate=validate)
        dialog.append(t("local.steam_update_requested", uri=uri))
        dialog.show()
        self._steam_update_running = True
        self._steam_update_btn.setText(t("local.steam_view_log_btn"))
        self._update_runtime_btns_state(self.get_cluster())
        cancel_event = self._steam_monitor_cancel

        last_state = [None]

        def work():
            steam_client_updater.request_update(app_id, validate=validate)

            def on_snapshot(_snapshot, state):
                if state != last_state[0]:
                    last_state[0] = state
                    post_to_ui(lambda _s: dialog.append(t("local.steam_update_state", state=_s)), state)
            steam_client_updater.monitor_update(before, app_id=app_id, on_snapshot=on_snapshot,
                                                remote_build_id=remote_build_id, cancel_event=cancel_event)

        def done(_result) -> None:
            dialog.append(t("local.steam_update_done"))
            self._finish_steam_update(dialog)

        def error(exc: Exception) -> None:
            if isinstance(exc, InterruptedError):
                return  # 程序正在退出
            if isinstance(exc, TimeoutError):
                dialog.append(t("local.steam_update_timeout"))
            else:
                dialog.append(t("local.steam_update_failed", detail=str(exc)))
            self._finish_steam_update(dialog)

        run_async(work, done, error)

    def _start_steamcmd_update(self) -> None:
        if self._runtime is None:
            self._start_steamcmd_install()
            return
        self._run_steamcmd_app_update(self._runtime.install_dir, t("local.steamcmd_update_title"))

    def _start_steamcmd_install(self) -> None:
        """SteamCMD 通道还没有开服程序：选目录后全新安装独立专服，装好即设为当前开服程序。"""
        title = t("local.steamcmd_install_title")
        picked = QFileDialog.getExistingDirectory(self.window(), t("local.steamcmd_install_pick"))
        if not picked:
            return
        target = Path(picked)
        # 先排除 Steam 库：库里已有的专服归 Steam 客户端通道，不能被 SteamCMD 接管
        if steamcmd_updater.is_steam_library_install(target):
            dialogs.show_warning(self.window(), title, t("local.steamcmd_install_library_dir"))
            return
        if is_valid_install_dir(target):
            # 选到的目录里已经有专服（比如之前装过）：直接使用，不重复下载
            if dialogs.ask_yes_no(self.window(), title, t("local.steamcmd_install_existing", path=str(target))):
                self._adopt_dedicated_dir(target)
                self._validate_adopted_dir()
            return
        try:
            free = shutil.disk_usage(target).free
            not_empty = any(target.iterdir())
        except OSError as exc:
            dialogs.show_warning(self.window(), title, t("local.steamcmd_failed", detail=str(exc)))
            return
        if free < _DEDICATED_SERVER_MIN_FREE:
            dialogs.show_warning(self.window(), title,
                                 t("local.steamcmd_install_low_space", free=f"{free / 1024 ** 3:.1f}"))
            return
        key = "local.steamcmd_install_confirm_not_empty" if not_empty else "local.steamcmd_install_confirm"
        if not dialogs.ask_yes_no(self.window(), title, t(key, path=str(target))):
            return
        self._run_steamcmd_app_update(target, title, on_success=lambda _snapshot: self._adopt_dedicated_dir(target))

    def _adopt_dedicated_dir(self, path: Path) -> None:
        remember_install_dir(RuntimeKind.DEDICATED, path)
        self._on_runtime_changed()

    def _run_steamcmd_app_update(self, install_dir: Path, title: str, on_success=None) -> None:
        steamcmd = steamcmd_updater.find_steamcmd()
        account = get_steamcmd_account()
        remote_build_id = self._remote_build_for_runtime()
        before = steamcmd_updater.snapshot_install(install_dir)
        dialog = dialogs.LogDialog(self.window(), title, closable=True)
        # 安装要持续十几分钟、每 2 秒一行进度，默认的日志窗口太小
        dialogs.fit_to_screen(dialog, dialogs.DIALOG_WIDTHS["lg"], _STEAMCMD_LOG_HEIGHT)
        self._steam_update_dialog = dialog
        if remote_build_id:
            dialog.append(t("local.steam_remote_build", remote=remote_build_id, local=before.build_id or "-"))
        dialog.append(t("local.steamcmd_using", path=str(steamcmd),
                        account=account or t("local.steamcmd_account_anonymous")))
        dialog.show()
        self._steam_update_running = True
        self._steam_update_btn.setText(t("local.steam_view_log_btn"))
        self._update_runtime_btns_state(self.get_cluster())
        cancel_event = self._steam_monitor_cancel

        def work(emit):
            return steamcmd_updater.run_update(
                steamcmd, install_dir, on_line=emit, cancel_event=cancel_event, account=account,
                on_retry=lambda code: emit(t("local.steamcmd_retry", code=code)),
                on_suspended=lambda: emit(t("local.steamcmd_suspended")))

        def done(snapshot) -> None:
            dialog.append(t("local.steamcmd_done", build=snapshot.build_id or "-"))
            if on_success is not None:
                on_success(snapshot)
            self._finish_steam_update(dialog)

        def error(exc: Exception) -> None:
            if isinstance(exc, InterruptedError):
                return  # 程序正在退出
            if isinstance(exc, steamcmd_updater.SteamcmdLoginError):
                dialog.append(t("local.steamcmd_login_expired", user=account))
            else:
                dialog.append(t("local.steamcmd_failed", detail=str(exc)))
            self._finish_steam_update(dialog)

        run_async_with_log(work, dialog.append, done, error)

    def _finish_steam_update(self, dialog) -> None:
        self._steam_update_running = False
        self._update_runtime_btns_state(self.get_cluster())
        self._refresh_steam_update_button()
        self._detect_install_dir()
        dialog.finish()

    # ── LuaJIT ──────────────────────────────────────────────────────────
    def _any_running_for_bin64(self, bin64_dir: Path) -> bool:
        install_dir = bin64_dir.parent
        return any(p.install_dir == install_dir for p in self.manager.running())

    def _set_luajit_btns(self, install_reason: str, uninstall_reason: str, hidden: bool = False) -> None:
        """原因为空表示可点；非空即置灰并把原因放进悬停提示。hidden：世界运行中两个按钮都点不了，干脆隐藏。"""
        _set_button_state(self._luajit_install_btn, not install_reason, install_reason)
        _set_button_state(self._luajit_uninstall_btn, not uninstall_reason, uninstall_reason)
        for button in (self._luajit_install_btn, self._luajit_uninstall_btn):
            if button.isHidden() != hidden:
                button.setHidden(hidden)

    def _update_luajit_row(self, cluster) -> None:
        if self._luajit_busy:
            busy = t("local.luajit_busy_hint")
            self._set_luajit_btns(busy, busy)
            return
        is_steam_server = bool(cluster and _can_launch(cluster) and cluster.platform == Platform.STEAM)
        if not is_steam_server:
            self._luajit_bin64_dir = None
            self._luajit_status_label.setText(t("local.luajit_steam_only_hint"))
            self._luajit_install_btn.setText(t("local.luajit_install_btn"))
            reason = t("local.luajit_steam_only_hint")
            self._set_luajit_btns(reason, reason)
            return
        bin64_dir = find_bin64_dir(self._install_dir) if self._install_dir else None
        self._luajit_bin64_dir = bin64_dir
        if bin64_dir is None:
            self._luajit_status_label.setText(t("local.luajit_bin64_not_found"))
            reason = t("local.luajit_bin64_not_found")
            self._set_luajit_btns(reason, reason)
            return
        shared = luajit_injector.uses_game_bin64(bin64_dir.parent)
        state = luajit_injector.detect_state(bin64_dir)
        if self._any_running_for_bin64(bin64_dir):
            # 运行中照常显示补丁状态（以前整行换成"请先停止再操作"，看不出装没装），
            # 补一句停服后可更改；安装、卸载都点不了，隐藏，免得一排灰按钮把文字挤长
            if state is luajit_injector.InjectorState.ACTIVE:
                key = "local.luajit_state_active_shared" if shared else "local.luajit_state_active"
            elif state is luajit_injector.InjectorState.DISABLED_LEFTOVER:
                key = "local.luajit_state_leftover"
            else:
                key = "local.luajit_state_not_installed"
            self._luajit_status_label.setText(f"{t(key)}  {t('local.luajit_running_note')}")
            reason = t("local.luajit_blocked_running")
            self._set_luajit_btns(reason, reason, hidden=True)
            return
        if shared and luajit_injector.game_trigger_in_use(bin64_dir):
            self._luajit_status_label.setText(t("local.luajit_state_active_shared"))
            self._luajit_install_btn.setText(t("local.luajit_reinstall_btn"))
            reason = t("local.luajit_blocked_game_running")
            self._set_luajit_btns(reason, reason)
            return
        if state is luajit_injector.InjectorState.ACTIVE:
            self._luajit_status_label.setText(t("local.luajit_state_active_shared" if shared else "local.luajit_state_active"))
            self._luajit_install_btn.setText(t("local.luajit_reinstall_btn"))
            self._set_luajit_btns("", "")
        elif state is luajit_injector.InjectorState.DISABLED_LEFTOVER:
            # 已关闭但副本还在：卸载按钮用于彻底删除残留
            self._luajit_status_label.setText(t("local.luajit_state_leftover"))
            self._luajit_install_btn.setText(t("local.luajit_reinstall_btn"))
            self._set_luajit_btns("", "")
        else:
            self._luajit_status_label.setText(t("local.luajit_state_not_installed"))
            self._luajit_install_btn.setText(t("local.luajit_install_btn"))
            # 未生效但仍有中断遗留的临时目录或路径标记时，也允许彻底卸载
            leftover = luajit_injector.has_leftovers(bin64_dir)
            self._set_luajit_btns("", "" if leftover else t("local.luajit_uninstall_not_installed_hint"))

    def _on_luajit_install_clicked(self) -> None:
        bin64_dir = self._luajit_bin64_dir
        server_running = bin64_dir is not None and self._any_running_for_bin64(bin64_dir)
        plan = luajit_injector.plan_install(bin64_dir, server_running)
        if plan.blocked_reason == "bin64_not_found":
            dialogs.show_warning(self.window(), t("local.luajit_confirm_install_title"), t("local.luajit_bin64_not_found"))
            return
        if plan.blocked_reason == "server_running":
            dialogs.show_warning(self.window(), t("local.luajit_confirm_install_title"), t("local.luajit_blocked_running"))
            return
        if plan.blocked_reason == "game_running":
            dialogs.show_warning(self.window(), t("local.luajit_confirm_install_title"), t("local.luajit_blocked_game_running"))
            return
        if plan.blocked_reason == "foreign_winmm":
            dialogs.show_warning(self.window(), t("local.luajit_confirm_install_title"),
                                 t("local.luajit_blocked_foreign_winmm",
                                   path=str(luajit_injector.foreign_winmm(plan.bin64_dir))))
            return
        if plan.blocked_reason == "workshop_not_subscribed":
            if get_backend() is SteamBackend.STEAMCMD:
                # SteamCMD 没有订阅：直接下载配套 Mod 到它的工坊目录
                if dialogs.ask_yes_no(self.window(), t("local.luajit_confirm_install_title"),
                                       t("local.luajit_workshop_steamcmd_msg")):
                    from dstools.qt.mod.steamcmd_mods import run_steamcmd_mod_update
                    run_steamcmd_mod_update(self.window(), [luajit_injector.WORKSHOP_ID],
                                            on_finished=self.ctx.workshop_mods_changed.emit)
            elif dialogs.ask_yes_no(self.window(), t("local.luajit_confirm_install_title"),
                                     t("local.luajit_workshop_not_subscribed_msg")):
                webbrowser.open(luajit_injector.WORKSHOP_PAGE_URL)
            return
        cluster = self.get_cluster()
        mod_overrides_paths = [s.mod_overrides_path for s in cluster.shards if s.mod_overrides_path] if cluster else []
        shared = luajit_injector.uses_game_bin64(plan.bin64_dir.parent)
        if not dialogs.ask_yes_no(
                self.window(), t("local.luajit_confirm_install_title"),
                t("local.luajit_confirm_install_msg_shared" if shared else "local.luajit_confirm_install_msg"),
                min_width=560):
            return
        self._ensure_luajit_runtime(lambda: self._start_luajit_install(plan.bin64_dir, mod_overrides_paths))

    def _start_luajit_install(self, bin64_dir: Path, mod_overrides_paths: list[Path]) -> None:
        cluster = self.get_cluster()
        self._luajit_busy = True
        self._update_luajit_row(cluster)
        log_dialog = dialogs.LogDialog(self.window(), t("local.luajit_confirm_install_title"))
        log_dialog.append(t("local.luajit_log_preparing"))
        log_dialog.show()
        shared = luajit_injector.uses_game_bin64(bin64_dir.parent)

        def work(emit):
            return luajit_injector.apply_install(bin64_dir, mod_overrides_paths, on_log=emit)

        def done(result) -> None:
            self._luajit_busy = False
            log_dialog.finish()
            if result.ok:
                # 安装通常瞬间完成，只靠"确认"按钮变亮看不出已结束
                log_dialog.append(t("local.luajit_log_install_done_shared" if shared
                                    else "local.luajit_log_install_done"), "result_success")
            else:
                dialogs.show_error(self.window(), t("local.luajit_confirm_install_title"), "\n".join(result.errors))
            self._update_luajit_row(self.get_cluster())

        def error(exc: Exception) -> None:
            done(luajit_injector.InstallResult(ok=False, errors=[
                t("local.luajit_error_operation_failed", detail=f"{type(exc).__name__}: {exc}")]))

        run_async_with_log(work, log_dialog.append, done, error)

    def _ensure_luajit_runtime(self, then) -> None:
        """补丁依赖的 VC++ x64 运行库已满足时直接 then()；否则询问后从微软官网下载安装，装好再 then()。"""
        dlls = luajit_injector.runtime_dlls()
        if luajit_runtime.is_satisfied(dlls):
            then()
            return
        title = t("local.luajit_runtime_title")
        installed = luajit_runtime.installed_version()
        required = "%d.%d" % luajit_runtime.required_version(dlls)
        text = (t("local.luajit_runtime_missing_msg") if installed is None
                else t("local.luajit_runtime_outdated_msg", installed="%d.%d" % installed, required=required))
        choice = dialogs.ask_choice(self.window(), title, text, [
            (t("dlg.cancel_btn"), "cancel"),
            (t("local.luajit_runtime_skip_btn"), "skip"),
            (t("local.luajit_runtime_lanzou_btn"), "lanzou"),
            (t("local.luajit_runtime_install_btn"), "official"),
        ], default="official", min_width=560)
        if choice == "skip":
            then()
        elif choice == "lanzou":
            self._open_luajit_runtime_download()
        elif choice == "official":
            self._install_luajit_runtime(then)

    def _install_luajit_runtime(self, then) -> None:
        title = t("local.luajit_runtime_title")
        log_dialog = dialogs.LogDialog(self.window(), title)
        log_dialog.append(t("local.luajit_runtime_downloading"), "section")
        log_dialog.show()
        shown = [0]

        def work(emit):
            def progress(done: int, total: int) -> None:
                percent = done * 100 // max(1, total)
                if total and percent >= shown[0] + 20:
                    shown[0] = percent - percent % 20
                    emit(t("tools.download_progress", percent=shown[0]))

            installer = luajit_runtime.download(progress)
            emit(t("local.luajit_runtime_installing"))
            luajit_runtime.install(installer)
            return luajit_runtime.is_satisfied(luajit_injector.runtime_dlls())

        def done(satisfied: bool) -> None:
            log_dialog.finish()
            if not satisfied:
                log_dialog.append(t("local.luajit_runtime_still_missing"), "result_error")
                return
            log_dialog.accept()
            then()

        def error(exc: Exception) -> None:
            log_dialog.finish()
            if isinstance(exc, InterruptedError):
                log_dialog.append(t("local.luajit_runtime_cancelled"), "note")
                return
            log_dialog.accept()
            if dialogs.ask_yes_no(self.window(), title, t("local.luajit_runtime_failed_msg", error=exc), min_width=560):
                self._open_luajit_runtime_download()

        run_async_with_log(work, log_dialog.append, done, error)

    def _open_luajit_runtime_download(self) -> None:
        """打开网盘里的 VC++ 运行库前复制提取码，避免用户在蓝奏页与应用间来回找。"""
        QGuiApplication.clipboard().setText(_LUAJIT_VCREDIST_PASSWORD)
        dialogs.show_toast(self.window(), t("local.luajit_runtime_copied"))
        webbrowser.open(_LUAJIT_VCREDIST_DOWNLOAD_URL)

    def _on_luajit_uninstall_clicked(self) -> None:
        bin64_dir = self._luajit_bin64_dir
        if bin64_dir is None:
            return
        if self._any_running_for_bin64(bin64_dir):
            dialogs.show_warning(self.window(), t("local.luajit_confirm_uninstall_title"), t("local.luajit_blocked_running"))
            return
        shared = luajit_injector.uses_game_bin64(bin64_dir.parent)
        if shared and luajit_injector.game_trigger_in_use(bin64_dir):
            dialogs.show_warning(self.window(), t("local.luajit_confirm_uninstall_title"), t("local.luajit_blocked_game_running"))
            return
        title = t("local.luajit_confirm_uninstall_title")
        active = luajit_injector.detect_state(bin64_dir) is luajit_injector.InjectorState.ACTIVE
        if shared and active:
            # 游戏专服与客户端共用游戏 bin64 的 Winmm.dll：卸载会连客户端的 LuaJIT 一起卸载，必须讲清楚。
            if not dialogs.ask_yes_no(self.window(), title, t("local.luajit_confirm_uninstall_msg_shared")):
                return
        elif active:
            choice = dialogs.ask_choice(
                self.window(), title, t("local.luajit_uninstall_choice_msg"),
                [(t("local.luajit_disable_only_btn"), "disable"),
                 (t("local.luajit_full_uninstall_btn"), "full"),
                 (t("dlg.cancel_btn"), "cancel")],
                default="disable", min_width=560, danger_values=("full",))
            if choice == "disable":
                lines: list[str] = []
                luajit_injector.apply_uninstall(bin64_dir, on_log=lines.append)
                dialogs.show_info(self.window(), title, "\n".join(lines))
                self._update_luajit_row(self.get_cluster())
                return
            if choice != "full":
                return
        elif not dialogs.ask_yes_no(self.window(), title, t("local.luajit_uninstall_leftover_msg")):
            return
        self._run_luajit_full_uninstall(bin64_dir)

    def _run_luajit_full_uninstall(self, bin64_dir: Path) -> None:
        """彻底卸载可能要删除整份 bin64 副本，放后台执行并显示日志。"""
        cluster = self.get_cluster()
        mod_overrides_paths = [s.mod_overrides_path for s in cluster.shards if s.mod_overrides_path] if cluster else []
        self._luajit_busy = True
        self._update_luajit_row(cluster)
        log_dialog = dialogs.LogDialog(self.window(), t("local.luajit_confirm_uninstall_title"))
        log_dialog.show()

        def work(emit):
            return luajit_injector.apply_full_uninstall(bin64_dir, mod_overrides_paths, on_log=emit)

        def done(result) -> None:
            self._luajit_busy = False
            log_dialog.finish()
            if not result.ok:
                dialogs.show_error(self.window(), t("local.luajit_confirm_uninstall_title"), "\n".join(result.errors))
            self._update_luajit_row(self.get_cluster())

        def error(exc: Exception) -> None:
            done(luajit_injector.InstallResult(ok=False, errors=[
                t("local.luajit_error_uninstall_failed", detail=f"{type(exc).__name__}: {exc}")]))

        run_async_with_log(work, log_dialog.append, done, error)

    # ── WeGame 检测 ─────────────────────────────────────────────────────
    def _on_wegame_detect(self) -> None:
        cluster = self.get_cluster()
        if not cluster or cluster.platform != Platform.WEGAME:
            return
        result = detect_external_shard_processes(cluster)
        lines = []
        for shard in ordered_shards(cluster):
            info = result.get(shard.name, {})
            port = info.get("configured_port")
            port_display = port if port is not None else t("local.wegame_detect_unknown_port")
            if info.get("running"):
                lines.append(t("local.wegame_detect_running", shard=shard.name, pid=info["pid"], mem=info["mem_mb"], port=port_display))
            else:
                lines.append(t("local.wegame_detect_not_running", shard=shard.name, port=port_display))
        self._wegame_detect_text.setPlainText("\n".join(lines))

    # ── 令牌 ────────────────────────────────────────────────────────────
    def token_usage_snapshot(self) -> tuple[TokenUse, ...]:
        names = {str(cluster.path): cluster.name for cluster in getattr(self.ctx.env, "clusters", ())}
        clusters = tuple(getattr(self.ctx.env, "clusters", ()))
        paths = ({str(proc.cluster_path) for proc in self.manager.running()}
                 | set(self._token_reservations) | detect_external_running_clusters(clusters))
        uses = []
        for cluster_key in sorted(paths, key=str.lower):
            token = self._token_reservations.get(cluster_key)
            if token is None:
                token = read_token(Path(cluster_key) / "cluster_token.txt")
            if is_valid_token(token):
                uses.append(TokenUse(token, cluster_key, names.get(cluster_key, Path(cluster_key).name)))
        return tuple(uses)

    def _token_unavailable_details(self) -> str:
        active = [use.cluster_name for use in self.token_usage_snapshot() if classify_token(use.token) == ServerTokenKind.NEW]
        holds = blocking_token_holds(time.time())
        held = [item.get("cluster_name") or item.get("cluster_key") or "-" for item in holds.values()]
        lines = []
        if active:
            lines.append(t("local.token_active_detail", names="、".join(sorted(set(active)))))
        if held:
            lines.append(t("local.token_held_detail", names="、".join(sorted(set(held)))))
            retry_at = min(item["retry_at"] for item in holds.values())
            lines.append(t("local.token_held_retry_detail", time=time.strftime("%H:%M", time.localtime(retry_at))))
        return "\n".join(lines) or t("local.token_pool_empty_detail")

    @staticmethod
    def _start_token_path(cluster) -> Path:
        return cluster.token_path or (cluster.path / "cluster_token.txt")

    def _start_token_selection(self, cluster, *, retry_current: bool = False) -> TokenSelection | None:
        """只计算启动要用的令牌，不写文件；离线存档返回 None。

        跳过仍在 Klei 释放等待期内的新令牌；``retry_current`` 为 True 时忽略当前令牌自己的
        等待标记，用原令牌再试。"""
        if load_cluster_config(cluster.path).network.get("offline_cluster", False):
            return None
        current = read_token(self._start_token_path(cluster))
        pool = get_global_tokens()
        prune_token_holds(pool, expire_before=time.time() - TOKEN_WAIT_LIMIT)
        held = set(blocking_token_holds(time.time()))
        if retry_current and current:
            held.discard(token_fingerprint(current))
        return select_token_for_cluster(
            current_token=current, pool=pool, target_cluster_key=str(cluster.path),
            active_uses=self.token_usage_snapshot(), held_fingerprints=held)

    def _apply_start_token(self, cluster, selection: TokenSelection | None) -> bool | str:
        """把选中的令牌写入存档并预占。没有可用令牌返回 False；换了令牌返回 "changed"。"""
        cluster_key = str(cluster.path)
        if selection is None:
            self._token_reservations.pop(cluster_key, None)
            return True
        if selection.token is None:
            return False
        if selection.changed:
            token_path = self._start_token_path(cluster)
            write_token(token_path, selection.token)
            cluster.token_path = token_path
        self._token_reservations[cluster_key] = selection.token
        return "changed" if selection.changed else True

    def _choose_start_token(self, cluster, *, allow_switch: bool = True, retry_current: bool = False) -> bool | str:
        """为启动选令牌并写入存档，不弹窗（自动重启用）。

        ``allow_switch`` 为 False 时保留存档已有的有效令牌：崩溃后用原令牌拉起、冲突时让专服
        自己重试，避免每崩一次就多占一个令牌。"""
        selection = self._start_token_selection(cluster, retry_current=retry_current)
        if (selection is not None and selection.changed and not allow_switch
                and is_valid_token(read_token(self._start_token_path(cluster)))):
            return False
        return self._apply_start_token(cluster, selection)

    def _alternative_start_token(self, cluster) -> str | None:
        """令牌池中能替换当前令牌的另一个（不写文件），没有返回 None；存档自身的占用不计入。"""
        cluster_key = str(cluster.path)
        current = read_token(self._start_token_path(cluster))
        held = set(blocking_token_holds(time.time()))
        if current:
            held.add(token_fingerprint(current))
        uses = [use for use in self.token_usage_snapshot() if use.cluster_key != cluster_key]
        return select_token_for_cluster(
            current_token="", pool=get_global_tokens(), target_cluster_key=cluster_key,
            active_uses=uses, held_fingerprints=held).token

    def _switch_to_alternative_token(self, cluster) -> bool:
        """把存档令牌换成令牌池里的另一个可用令牌并预占（自动重启超时换令牌用）。"""
        token = self._alternative_start_token(cluster)
        return bool(token) and bool(self._apply_start_token(cluster, TokenSelection(token, True)))

    def _current_token_hold(self, cluster) -> dict | None:
        """存档当前令牌属于令牌池且仍在 Klei 释放等待期内时，返回它的等待记录。"""
        current = read_token(self._start_token_path(cluster))
        if not is_valid_token(current):
            return None
        fingerprint = token_fingerprint(current)
        if not any(token_fingerprint(token) == fingerprint for token in get_global_tokens()):
            return None
        return blocking_token_holds(time.time()).get(fingerprint)

    def _adopt_token_into_pool(self, cluster) -> None:
        """存档自带的新令牌不在令牌池时收进池里：只有池里的令牌才有冲突/崩溃后的等待记录和一键换用，
        换用后被换下的令牌也还留在池里，不会随存档令牌文件被覆盖而丢失。"""
        if load_cluster_config(cluster.path).network.get("offline_cluster", False):
            return
        current = read_token(self._start_token_path(cluster))
        if classify_token(current) != ServerTokenKind.NEW:
            return
        pool = get_global_tokens()
        fingerprint = token_fingerprint(current)
        if any(token_fingerprint(token) == fingerprint for token in pool):
            return
        set_global_tokens(pool + [current])
        dialogs.show_toast(self.window(), t("local.token_adopted", cluster=cluster.name), ms=3000)

    def _prepare_token_for_start(self, cluster) -> bool:
        self._adopt_token_into_pool(cluster)
        selection = self._start_token_selection(cluster)
        hold = self._current_token_hold(cluster) if selection is not None else None
        if hold is not None and (selection.token is None or selection.changed):
            # 原令牌还没释放：有空闲令牌时默认换用、马上上线（关闭了"崩溃后换用空闲令牌"则默认仍用原令牌）
            # 没有空闲令牌时改为提供"添加令牌"：加完重新走一遍，弹窗里就会出现"换用其它令牌"
            first = (t("local.token_held_switch_btn"), "switch") if selection.token else (t("local.token_held_add_btn"), "add")
            options = [first, (t("local.token_held_retry_btn"), "retry"), (t("dlg.cancel_btn"), "cancel")]
            prefer_switch = bool(selection.token) and get_token_switch_on_timeout()
            message = t("local.token_held_ask" if selection.token else "local.token_held_ask_no_spare",
                        cluster=cluster.name, time=time.strftime("%H:%M", time.localtime(hold["retry_at"])))
            choice = dialogs.ask_choice(self.window(), t("local.token_held_title"), message,
                                        options, default="switch" if prefer_switch else "retry")
            if choice == "add":
                self._open_token_pool(cluster)
                return self._prepare_token_for_start(cluster)
            if choice == "retry":
                selection = self._start_token_selection(cluster, retry_current=True)
            elif choice != "switch":
                return False
        chosen = self._apply_start_token(cluster, selection)
        if not chosen:
            dialogs.show_warning(self.window(), t("local.token_unavailable_title"),
                                  t("local.token_unavailable_msg", details=self._token_unavailable_details()))
            return False
        if chosen == "changed":
            dialogs.show_toast(self.window(), t("local.token_auto_selected", cluster=cluster.name))
        return True

    def _token_conflict_actions(self, proc) -> list:
        """令牌冲突诊断弹窗的处理按钮：池里有空闲令牌就一键换用并重启，没有就引导添加备用令牌。"""
        cluster = self._cluster_for_running_process(proc, self.get_cluster())
        if cluster is None or not _can_launch(cluster) or cluster.platform == Platform.WEGAME:
            return []
        if self._alternative_start_token(cluster):
            return [(t("local.token_conflict_switch_btn"), lambda: self._switch_token_and_restart(cluster))]
        return [(t("local.token_conflict_add_btn"), lambda: self._add_spare_token_for_conflict(cluster))]

    def _switch_token_and_restart(self, cluster) -> None:
        """换用池中空闲令牌，并用新令牌重启这个存档正在运行的世界；原令牌的等待记录保留，到期自动恢复可用。"""
        self._auto_restart.cancel(cluster)
        if not self._switch_to_alternative_token(cluster):
            dialogs.show_warning(self.window(), t("local.token_unavailable_title"),
                                  t("local.token_unavailable_msg", details=self._token_unavailable_details()))
            return
        dialogs.show_toast(self.window(), t("local.token_auto_selected", cluster=cluster.name))
        self._restart_running_shards(cluster)

    def _restart_after_config_saved(self, cluster) -> None:
        """其它页保存配置后用户选了「立即重启」：与「全部重启」一样先处理未保存改动、取消待执行的崩溃重启。"""
        if not self.ctx.confirm_unsaved(cluster):
            return
        self._auto_restart.cancel(cluster)
        self._restart_running_shards(cluster)

    def _restart_running_shards(self, cluster) -> None:
        running = [shard for shard in cluster.shards
                   if (proc := self.manager.get(cluster.path, shard.name)) is not None
                   and proc.status == ServerStatus.RUNNING]
        self._restart_shards(cluster, running)

    def _open_token_pool(self, cluster) -> bool:
        """打开全局令牌池；选了“用于当前存档”且与当前令牌不同就写进存档并返回 True。

        只写令牌文件不预占：随后启动/重启前的令牌检查会照常核对它是否被占用或仍在等待释放。"""
        dialog = dialogs.GlobalTokensDialog(self.window(), token_uses=self.ctx.token_uses())
        dialog.exec()
        chosen = dialog.result_token
        token_path = self._start_token_path(cluster)
        if not chosen or token_fingerprint(chosen) == token_fingerprint(read_token(token_path)):
            return False
        write_token(token_path, chosen)
        cluster.token_path = token_path
        return True

    def _add_spare_token_for_conflict(self, cluster) -> None:
        """打开全局令牌池让用户添加备用令牌；选了“用于当前存档”就直接换上，否则池里有空闲令牌时询问是否换用。"""
        if self._open_token_pool(cluster):
            self._auto_restart.cancel(cluster)
            self._restart_running_shards(cluster)
        elif self._alternative_start_token(cluster) and dialogs.ask_yes_no(
                self.window(), t("diag.token_conflict.title"),
                t("local.token_conflict_switch_ask", cluster=cluster.name)):
            self._switch_token_and_restart(cluster)

    def _release_token_reservation_if_stopped(self, cluster_path) -> None:
        cluster_key = str(cluster_path)
        if not any(str(proc.cluster_path) == cluster_key for proc in self.manager.running()):
            self._token_reservations.pop(cluster_key, None)

    @staticmethod
    def _process_token(proc) -> str:
        return read_token(Path(proc.cluster_path) / "cluster_token.txt")

    def _on_server_failure(self, proc, report) -> None:
        self._record_token_hold(proc, report)
        self._auto_restart.on_failure(proc, report)  # 要在令牌等待标记更新之后，它按标记决定等多久

    def _record_token_hold(self, proc, report) -> None:
        """主世界崩溃或注册冲突时，记录新令牌在 Klei 端尚未释放（TOKEN_HOLD_DURATION 内不分给别的存档）。

        崩溃只在主世界注册成功过时才记录：注册前失败的 Klei 端没有房间要释放，记了只会白白锁住令牌。"""
        if report.category != "token_conflict" and not (
                getattr(proc, "is_master", True) and getattr(proc, "registered", False)):
            return
        token = self._process_token(proc)
        if classify_token(token) != ServerTokenKind.NEW:
            return
        fingerprint = token_fingerprint(token)
        if not any(token_fingerprint(candidate) == fingerprint for candidate in get_global_tokens()):
            return
        now = time.time()
        if report.category == "token_conflict":
            previous = get_token_holds().get(fingerprint)
            state, failures = "conflict", (previous["failures"] + 1 if previous else 1)
        else:
            state, failures = "crashed", 0
        set_token_hold(fingerprint, state=state, cluster_key=str(proc.cluster_path),
                        cluster_name=getattr(proc, "cluster_name", Path(proc.cluster_path).name), since=now,
                        retry_at=now + TOKEN_HOLD_DURATION, failures=failures)
        # 注册冲突时专服仍在运行并自行重试，令牌仍归它用，只有进程都退出了才释放预占
        self._release_token_reservation_if_stopped(proc.cluster_path)

    def _on_server_registered(self, proc) -> None:
        if not getattr(proc, "is_master", True):
            return
        proc.registered = True
        token = self._process_token(proc)
        if classify_token(token) == ServerTokenKind.NEW:
            clear_token_hold(token_fingerprint(token))
        self._auto_restart.on_registered(proc)

    # ── 启动前预检 ──────────────────────────────────────────────────────
    def _lan_port_blocked(self, cluster, shards, issues, target_running, restarting=False) -> bool:
        modes = "、".join(lan_restriction_names(cluster)) or "离线模式"
        details = format_lan_port_issues(issues)
        title = t("lan_conflict.title")
        if target_running:
            dialogs.show_error(self.window(), title, t(
                "lan_conflict.running_msg", modes=modes, details=details, outcome=t("lan_conflict.outcome_launch")),
                min_width=840)
            return False
        choice = dialogs.ask_choice(
            self.window(), title,
            t("lan_conflict.mapping_msg", modes=modes, details=details, outcome=t("lan_conflict.outcome_launch")),
            [(t("lan_conflict.disable_btn", modes=modes), "disable"),
             (t("lan_conflict.goto_mapping_btn"), "goto"),
             (t("dlg.cancel_btn"), "cancel")],
            default="cancel", min_width=840)
        if choice == "goto":
            self.ctx.goto_tab("sakura")
            return False
        if choice != "disable":
            return False
        try:
            disable_lan_restrictions(cluster)
        except (OSError, ValueError) as exc:
            dialogs.show_error(self.window(), t("local.port_repair_title"),
                                t("local.port_repair_failed", detail=f"{type(exc).__name__}: {exc}"))
            return False
        self.ctx.cluster_config_saved.emit(cluster)
        return self._preflight_start(cluster, shards, allow_repair=False, restarting=restarting)

    def _steamcmd_update_running(self) -> bool:
        """SteamCMD 正在安装/更新独立专服：程序文件写到一半，此时启动会读到不完整的文件。"""
        return self._steam_update_running and get_backend() is SteamBackend.STEAMCMD

    def _preflight_start(self, cluster, shards, allow_repair=True, restarting=False) -> bool:
        if cluster.platform == Platform.STEAM and self._steamcmd_update_running():
            dialogs.show_info(self.window(), t("local.steamcmd_update_title"), t("local.steamcmd_update_blocks_start"))
            return False
        target_names = {shard.name for shard in shards}
        duplicate = sorted(name for name in target_names if (str(cluster.path), name) in self._launching_keys)
        if duplicate:
            dialogs.show_info(self.window(), t("local.port_preflight_title"),
                               t("local.launch_already_pending", shards="、".join(duplicate)))
            return False
        if not self._check_launch_names(cluster, shards):
            return False
        if not self._enable_sharding(cluster, target_names):
            return False
        if not self._check_server_ini(cluster):
            return False
        # 重启是先正常关服再开，关服时游戏会重写索引并存一份新快照，此时检查只会读到正在写的文件
        if not restarting and not self._check_save_integrity(cluster, shards):
            return False
        if cluster.source == SaveSource.LOCAL and not self._prepare_local_save(cluster):
            return False
        if cluster.platform == Platform.STEAM:
            server_snapshot = self._runtime_snapshot()
            if steam_client_updater.action_for_snapshot(
                    server_snapshot, remote_build_id=self._remote_build_for_runtime()) == "update":
                # 被拦下时直接给出更新入口，不让用户自己去找"通过 Steam 更新"按钮。
                choice = dialogs.ask_choice(
                    self.window(), t("local.steam_update_title"), t("local.server_update_required"),
                    [(t("dlg.cancel_btn"), "cancel"), (t("local.steam_update_now_btn"), "update")],
                    default="update")
                if choice == "update":
                    self._on_steam_update_clicked()
                return False
        if not self._confirm_missing_mods(cluster):
            return False
        if not restarting:
            self._remind_worldgate_disabled(cluster)
        if not self._confirm_outdated_mods(cluster):
            return False
        # 修完端口会重新预检一次（allow_repair=False），不再问第二遍
        if not restarting and allow_repair and not self._confirm_sound_limit(cluster):
            return False
        self._refresh_client_mod_bridge(cluster)
        if not restarting and not self._prepare_legacy_mods_for_start(cluster):
            return False
        candidate_claims, issues = collect_cluster_port_claims(cluster, target_names)
        if issues:
            lines = [f"{issue.cluster_name}/{issue.shard_name or '-'} {issue.field}={issue.value!r}：{issue.message}"
                     for issue in issues]
            lan_issues = [issue for issue in issues if issue.code == "lan_server_port_range"]
            if len(lan_issues) == len(issues):
                target_running = any(str(proc.cluster_path) == str(cluster.path) for proc in self.manager.running())
                has_mapping = any(bool(self.ctx.mapping_owner(cluster, shard)) for shard in cluster.shards)
                if allow_repair and not target_running and not has_mapping:
                    return self._offer_lan_port_repair(cluster, shards, lines, restarting)
                if target_running or has_mapping:
                    return self._lan_port_blocked(cluster, shards, lan_issues, target_running, restarting)
            dialogs.show_error(self.window(), t("local.port_preflight_title"), t("local.port_preflight_invalid", details="\n".join(lines)))
            return False
        return self._check_port_conflicts(cluster, shards, target_names, candidate_claims, allow_repair, restarting)

    def _enable_sharding(self, cluster, target_names) -> bool:
        """多世界一起运行却关着世界互联时自动打开（见 enable_sharding_for_launch），只写日志不弹窗；
        须在 server.ini 检查和端口检查之前，两者都按互联是否开启判断。"""
        running = {proc.shard_name for proc in self.manager.running()
                   if str(proc.cluster_path) == str(cluster.path)}
        try:
            changed = enable_sharding_for_launch(cluster.path, set(target_names) | running)
        except OSError as exc:
            dialogs.show_error(self.window(), t("local.shard_enable_title"),
                               t("local.shard_enable_failed", detail=f"{type(exc).__name__}: {exc}"))
            return False
        if changed:
            logging.getLogger(__name__).info("%s 有多个世界一起运行但 cluster.ini 关着世界互联，已自动开启", cluster.name)
            self.ctx.cluster_config_saved.emit(cluster)
        return True

    def _check_server_ini(self, cluster) -> bool:
        """server.ini 空了、坏了或多世界缺 is_master 时拦下：照常开服只会表现成端口冲突、地上洞穴连不上，
        用户看不出原因；DSTCamp 也不能在这种文件上补写端口（见 config_manager.set_server_port）。"""
        problems = find_server_ini_problems(cluster)
        if not problems:
            return True
        keys = {"damaged": "local.server_ini_damaged_line", "no_is_master": "local.server_ini_no_master_line"}
        details = "\n".join(t(keys[kind], shard=name) for name, kind in problems)
        dialogs.show_error(self.window(), t("local.server_ini_title"),
                           t("local.server_ini_problems", details=details))
        return False

    def _ask_save_damaged(self, text: str, fix_label: str = "") -> str:
        """存档损坏提示：返回 "fix"（有修复项时）、"anyway"（仍然开服）或 "cancel"。
        检查可能误判（曾把 ["session_id"]= 写法的正常索引当成损坏），所以只提示风险、不禁止开服。"""
        choices = [(t("dlg.cancel_btn"), "cancel"), (t("local.save_start_anyway_btn"), "anyway")]
        if fix_label:
            choices.append((fix_label, "fix"))
        choice = dialogs.ask_choice(self.window(), t("local.save_damaged_title"), text, choices,
                                    default="fix" if fix_label else "cancel", danger_values=("anyway",),
                                    min_width=dialogs.DIALOG_WIDTHS["lg"])
        if choice == "anyway":
            logging.getLogger(__name__).warning("存档检查提示损坏，用户选择仍然开服")
        return choice

    def _check_save_integrity(self, cluster, shards) -> bool:
        """存档索引或最新快照在异常关机时写坏了：索引坏了游戏会不报错直接生成新世界，快照坏了读档报错退出。
        前者可从备份取回索引；后者可把写坏的快照移走、回退到上一份（规则见 save_integrity）。都可选择仍然开服。"""
        problems = save_integrity.find_save_problems([shard.path for shard in shards])
        if not problems:
            return True
        lost = [p for p in problems if p.kind == save_integrity.INDEX_LOST]
        corrupt = [p for p in problems if p.kind == save_integrity.SNAPSHOT_CORRUPT]
        if lost:
            return self._repair_lost_index(cluster, shards, lost)
        if any(p.fallback is None for p in corrupt):
            details = "\n".join(t("local.save_snapshot_none_line", shard=p.shard) for p in corrupt
                                if p.fallback is None)
            return self._ask_save_damaged(t("local.save_snapshot_unrecoverable", details=details)) == "anyway"
        dest = save_integrity.quarantine_dir(backup_dir(cluster.path))
        details = "\n".join(t("local.save_snapshot_line", shard=p.shard,
                              bad="、".join(str(slot) for slot in p.bad_slots),
                              good=p.fallback.latest, day=self._day_text(p.fallback.day)) for p in corrupt)
        choice = self._ask_save_damaged(t("local.save_snapshot_corrupt", details=details, path=str(dest)),
                                        t("local.save_snapshot_fix_btn"))
        if choice != "fix":
            return choice == "anyway"
        shard_dirs = {shard.name: shard.path for shard in shards}
        try:
            for problem in corrupt:
                moved = save_integrity.move_bad_snapshots(shard_dirs[problem.shard], problem, dest)
                logging.getLogger(__name__).info("已移走 %s 写坏的快照 %s：%d 个文件 → %s", problem.shard, problem.bad_slots, len(moved), dest)
        except OSError as exc:
            dialogs.show_error(self.window(), t("local.save_damaged_title"),
                               t("local.save_snapshot_fix_failed", detail=f"{type(exc).__name__}: {exc}"))
            return False
        return self._check_save_integrity(cluster, shards)  # 再查一遍：正常应已无问题，直接放行

    def _repair_lost_index(self, cluster, shards, lost) -> bool:
        """存档索引写坏：每个世界都能从备份取回索引时提供"从备份修复"，否则提示用户整份恢复备份；都可仍然开服。"""
        title = t("local.save_damaged_title")
        backups = list_backups(cluster.path)
        repairs = {p.shard: save_integrity.find_index_repair(p, backups) for p in lost}
        if any(repair is None for repair in repairs.values()):
            details = "\n".join(t("local.save_index_lost_line", shard=p.shard, session=p.orphans[0].session_id,
                                  day=self._day_text(p.orphans[0].day)) for p in lost)
            return self._ask_save_damaged(t("local.save_index_lost", details=details)) == "anyway"
        lines = []
        for repair in repairs.values():
            key = "local.save_index_repair_line_rewritten" if repair.rewritten else "local.save_index_repair_line"
            lines.append(t(key, shard=repair.shard, backup=repair.backup.name, session=repair.session.session_id,
                           day=self._day_text(repair.session.day)))
        dest = save_integrity.quarantine_dir(backup_dir(cluster.path))
        choice = self._ask_save_damaged(t("local.save_index_repair", details="\n".join(lines), path=str(dest)),
                                        t("local.save_index_repair_btn"))
        if choice != "fix":
            return choice == "anyway"
        shard_dirs = {shard.name: shard.path for shard in shards}
        try:
            for repair in repairs.values():
                save_integrity.apply_index_repair(shard_dirs[repair.shard], repair, dest)
                logging.getLogger(__name__).info("已从备份 %s 取回 %s 的存档索引，会话 %s",
                                                 repair.backup.name, repair.shard, repair.session.session_id)
        except OSError as exc:
            dialogs.show_error(self.window(), title,
                               t("local.save_index_repair_failed", detail=f"{type(exc).__name__}: {exc}"))
            return False
        return self._check_save_integrity(cluster, shards)  # 取回的会话最新快照若也写坏，接着提示回退

    @staticmethod
    def _day_text(day) -> str:
        return t("local.save_day", day=day) if day is not None else t("local.save_day_unknown")

    def _check_launch_names(self, cluster, shards) -> bool:
        """专服读不了非英文的存档/世界文件夹名；开着 LuaJIT 时 Klei 根目录有系统编码转不了的名字会启动即崩。
        两种都必然失败，直接拦下并说明（规则见 launch_name_check）。"""
        bad = non_ascii_names([cluster.path.name] + [shard.name for shard in shards])
        if bad:
            choice = dialogs.ask_choice(
                self.window(), t("local.name_check_title"),
                t("local.name_check_non_ascii", names="、".join(bad)),
                [(t("dlg.cancel_btn"), "cancel"), (t("local.name_check_open_btn"), "open")],
                default="open", min_width=dialogs.DIALOG_WIDTHS["md"])
            if choice == "open":
                os.startfile(str(cluster.path.parent))
            return False
        if self._install_dir is None:
            return True
        bad_root = non_ascii_storage_root(self._storage_args_for(cluster))
        if bad_root:
            # 早先设置的中文存档目录（当时选择时还没拦），或游戏默认位置以外的中文路径：专服同样读不到存档
            dialogs.show_error(self.window(), t("local.name_check_title"),
                               t("local.name_check_non_ascii_root", path=bad_root))
            return False
        bin64_dir = find_bin64_dir(self._install_dir)
        if bin64_dir is None or luajit_injector.detect_state(bin64_dir) is not luajit_injector.InjectorState.ACTIVE:
            return True
        root = self._storage_root(cluster)  # 与开服的存储参数用同一个根目录
        if root is None:
            return True
        entries = unencodable_entries(root)
        if not entries:
            return True
        lines = []
        for name in entries:
            original = guess_original_name(name)
            lines.append(t("local.luajit_name_check_entry_guess", name=name, original=original) if original
                         else t("local.luajit_name_check_entry", name=name))
        choice = dialogs.ask_choice(
            self.window(), t("local.name_check_title"),
            t("local.luajit_name_check", root=str(root), entries="\n".join(lines)),
            [(t("dlg.cancel_btn"), "cancel"), (t("local.name_check_open_btn"), "open")],
            default="open", min_width=dialogs.DIALOG_WIDTHS["md"])
        if choice == "open":
            os.startfile(str(root))
        return False

    def _offer_lan_port_repair(self, cluster, shards, lines, restarting) -> bool:
        scan = scan_udp_ports()
        if not scan.ok:
            dialogs.show_error(self.window(), t("local.port_preflight_title"), t("local.port_preflight_scan_failed", detail=scan.error))
            return False
        choice = dialogs.ask_choice(
            self.window(), t("local.port_preflight_title"), t("local.lan_port_invalid_confirm", details="\n".join(lines)),
            [(t("cluster.allocate_lan_ports_btn"), "allocate"), (t("dlg.cancel_btn"), "cancel")],
            default="cancel", min_width=840)
        if choice != "allocate":
            return False
        used = {port for ports in scan.ports_by_pid.values() for port in ports}
        own_claims, _ = collect_cluster_port_claims(cluster)
        used.update(claim.port for claim in own_claims if claim.field != "server_port")
        for other in self.ctx.env.clusters:
            if other.source != SaveSource.SERVER or str(other.path) == str(cluster.path):
                continue
            claims, _ = collect_cluster_port_claims(other)
            used.update(claim.port for claim in claims)
        try:
            values = rewrite_lan_server_ports_atomic(cluster, used)
        except (OSError, ValueError) as exc:
            dialogs.show_error(self.window(), t("local.port_repair_title"), t("local.port_repair_failed", detail=f"{type(exc).__name__}: {exc}"))
            return False
        self.ctx.cluster_config_saved.emit(cluster)
        summary = "\n".join(f"{name}: server_port={port}" for name, port in values.items())
        dialogs.show_info(self.window(), t("local.port_repair_title"), t("local.lan_port_repair_done", details=summary))
        return self._preflight_start(cluster, shards, allow_repair=False, restarting=restarting)

    def _check_port_conflicts(self, cluster, shards, target_names, candidate_claims, allow_repair, restarting) -> bool:
        running_claims = []
        managed_bindings: set[tuple[int, int]] = set()
        other_cluster_running = False
        for proc in self.manager.running():
            if str(proc.cluster_path) == str(cluster.path) and proc.shard_name in target_names:
                if restarting:
                    model = self._cluster_for_running_process(proc, cluster)
                    if model is not None:
                        claims, _ = collect_cluster_port_claims(model, [proc.shard_name])
                        pid = proc.proc.pid if proc.proc is not None else None
                        if pid is not None:
                            managed_bindings.update((pid, claim.port) for claim in claims)
                continue
            other_cluster_running |= str(proc.cluster_path) != str(cluster.path)
            model = self._cluster_for_running_process(proc, cluster)
            if model is None:
                continue
            claims, _ = collect_cluster_port_claims(model, [proc.shard_name])
            running_claims.extend(claims)
            pid = proc.proc.pid if proc.proc is not None else None
            if pid is not None:
                managed_bindings.update((pid, claim.port) for claim in claims)
        scan = scan_udp_ports()
        if not scan.ok and other_cluster_running:
            dialogs.show_error(self.window(), t("local.port_preflight_title"), t("local.port_preflight_scan_failed", detail=scan.error))
            return False
        all_claims = candidate_claims + running_claims
        if scan.ok:
            all_claims.extend(system_port_claims(scan, exclude_bindings=managed_bindings))
        candidate_keys = {claim.owner_key for claim in candidate_claims}
        conflicts = [c for c in find_port_conflicts(all_claims) if any(claim.owner_key in candidate_keys for claim in c.claims)]
        if not conflicts:
            return True
        details = []
        for conflict in conflicts[:12]:
            owners = describe_conflict_owners(conflict.claims)
            details.append(f"{conflict.port}: {owners}")
        if len(conflicts) > 12:
            details.append(t("local.port_preflight_more", count=len(conflicts) - 12))
        target_running = any(str(proc.cluster_path) == str(cluster.path) for proc in self.manager.running())
        has_mapping = any(bool(self.ctx.mapping_owner(cluster, shard)) for shard in cluster.shards)
        can_repair = allow_repair and not target_running and not has_mapping
        choices = [(t("dlg.yes_btn"), "continue"), (t("dlg.no_btn"), "cancel")]
        if can_repair:
            choices.append((t("local.allocate_ports_btn"), "allocate"))
        choice = dialogs.ask_choice(self.window(), t("local.port_conflict_title"),
                                     t("local.port_conflict_confirm", details="\n".join(details)), choices,
                                     default="cancel", min_width=840)
        if choice == "continue":
            return True
        if choice == "allocate" and can_repair:
            return self._repair_ports(cluster, shards, running_claims, scan, restarting)
        return False

    def _repair_ports(self, cluster, shards, running_claims, scan, restarting) -> bool:
        used = {claim.port for claim in running_claims}
        for other in self.ctx.env.clusters:
            if other.source != SaveSource.SERVER or other.platform != Platform.STEAM or str(other.path) == str(cluster.path):
                continue
            claims, _ = collect_cluster_port_claims(other)
            used.update(claim.port for claim in claims)
        if scan.ok:
            used.update(port for ports in scan.ports_by_pid.values() for port in ports)
        try:
            master_port, allocated = rewrite_cluster_ports_atomic(cluster, used)
        except OSError as exc:
            dialogs.show_error(self.window(), t("local.port_repair_title"), t("local.port_repair_failed", detail=f"{type(exc).__name__}: {exc}"))
            return False
        self.ctx.cluster_config_saved.emit(cluster)
        summary = [f"master_port={master_port}"]
        for shard_name, ports in allocated.items():
            summary.append(f"{shard_name}: server={ports['server_port']}, steam={ports['master_server_port']}, auth={ports['authentication_port']}")
        dialogs.show_info(self.window(), t("local.port_repair_title"), t("local.port_repair_done", details="\n".join(summary)))
        return self._preflight_start(cluster, shards, allow_repair=False, restarting=restarting)

    def _prepare_local_save(self, cluster) -> bool:
        """本地存档开服前：游戏里正开着这个存档就拦下（两边同时跑会互相覆盖存档）；
        再把 shardindex 里的设置同步到专服读取的文件，相当于游戏里点"开始"时做的。"""
        ours = any(str(proc.cluster_path) == str(cluster.path) for proc in self.manager.running())
        if not ours and local_save_play_state(cluster) == LOCAL_SAVE_RUNNING:
            dialogs.show_warning(self.window(), t("local.local_save_title"), t("local.local_save_in_game", cluster=cluster.name))
            return False
        try:
            changed = sync_local_save_for_launch(cluster)
        except (OSError, ValueError, ShardIndexError, LuaParseError) as exc:
            dialogs.show_error(self.window(), t("local.local_save_title"),
                               t("local.local_save_sync_failed", detail=f"{type(exc).__name__}: {exc}"))
            return False
        if changed:
            self.ctx.cluster_config_saved.emit(cluster)
        return True

    def _storage_root(self, cluster) -> Path | None:
        """专服的存档根目录：本地存档是它所在账号目录的上一级（游戏默认位置，不受"服务器存档目录"设置影响）。"""
        if cluster.source == SaveSource.LOCAL:
            return cluster.path.parent.parent
        return Path(self.ctx.env.klei_root) if self.ctx.env.klei_root is not None else None

    def _storage_args_for(self, cluster) -> list[str]:
        if cluster.source == SaveSource.LOCAL:
            return local_storage_args(cluster)
        return resolve_storage_args(self.ctx.env.klei_root)

    def _cluster_for_running_process(self, proc, current_cluster):
        if current_cluster and str(current_cluster.path) == str(proc.cluster_path):
            return current_cluster
        for candidate in self.ctx.env.clusters:
            if str(candidate.path) == str(proc.cluster_path):
                return candidate
        return None

    def _export_running_mods(self, proc, cluster) -> None:
        """控制台"Mod 全部加载成功"横幅点击：导出该世界实际加载的 Mod 列表图片。"""
        from dstools.qt.mod.mod_export_dialog import export_running_mods_image
        network = cluster.config.network if cluster.config else {}
        label = str(network.get("cluster_name") or cluster.name)
        export_running_mods_image(self.window(), proc, sorted(proc.visible_mod_ids), label)

    def _runtime_mods_root(self) -> Path | None:
        """开服程序实际读取的 mods 目录：独立专服或游戏客户端安装目录下的 mods。"""
        # 只用页面已探测到的结果：预检不应触发设置迁移等写操作。
        return self._runtime.mods_dir if self._runtime else None

    def _refresh_client_mod_bridge(self, cluster) -> None:
        """「客户端Mod转为服务器Mod」：按本机当前版本和配置重写 client_mods_list，相当于替用户在游戏建服界面
        点一次"创建"；否则被转换的 Mod 更新后记录的版本过时，专服没下载该 Mod 时对外报旧版本。
        崩溃自动重启也会走这里，出错只写日志、不弹窗、不挡启动。本地存档要放在 _prepare_local_save 之后：
        它会先把 shardindex 同步到 modoverrides.lua，专服启动后再按 modoverrides.lua 回写 shardindex。"""
        from dstools.features.mod import client_mod_bridge
        from dstools.features.mod.parser import find_mod_folder, resolve_wegame_client_mods_dir
        platform = cluster.platform
        wegame_dir = resolve_wegame_client_mods_dir(platform)
        try:
            changed = client_mod_bridge.refresh_cluster(
                cluster, lambda key: find_mod_folder(key, platform, wegame_dir))
        except Exception:
            logging.getLogger(__name__).exception("开服前刷新客户端 Mod 转换列表失败：%s", cluster.path)
            return
        if changed:
            logging.getLogger(__name__).info("开服前已刷新客户端 Mod 转换列表：%s %s", cluster.name, changed)
            self.ctx.cluster_config_saved.emit(cluster)

    def _remind_worldgate_disabled(self, cluster) -> None:
        """新增的世界只能靠万界之门进入：存档里有这种世界、万界之门却被关掉时轻提示一下，不挡启动
        （Mod 世界可能另有连通方式，判断不一定准）。"""
        from dstools.features.world.shard_management import unreachable_shards
        try:
            shards = unreachable_shards(cluster)
        except (OSError, ValueError):  # modoverrides.lua 读不了，交给游戏自己报错
            return
        if shards:
            dialogs.show_toast(self.window(), t("local.worldgate_off_msg", shards="、".join(shards)), ms=4000)

    def _confirm_missing_mods(self, cluster) -> bool:
        """存档启用、专服却加载不了的 Mod：专服会跳过它们照常启动，世界在缺 Mod 的
        状态下保存可能永久丢失相关内容，所以启动前拦下，让用户先修复或明确选择继续。

        分两类：文件根本不在（订阅后下载），以及文件在但 Steam 清单没登记（重新订阅让 Steam 重新登记，
        见 missing_mods 模块说明）。崩溃自动重启走 _continue_start_shard，不经过这里，无人值守不会被弹窗挡住。"""
        if cluster.platform != Platform.STEAM:
            return True
        from dstools.features.mod.missing_mods import find_missing_enabled_mods
        from dstools.features.mod.parser import find_shared_ugc_directory
        from dstools.features.mod.sync import get_enabled_mod_ids
        from dstools.features.mod.workshop_acf import read_acf_installed_ids
        ugc_directory = find_shared_ugc_directory()
        content_root = Path(ugc_directory) / "content" / "322330" if ugc_directory else None
        missing = find_missing_enabled_mods(
            get_enabled_mod_ids(cluster),
            ugc_content_root=content_root,
            server_mods_root=self._runtime_mods_root(),
            acf_installed_ids=read_acf_installed_ids(content_root))
        client_only = self._steamcmd_client_only_ids(cluster)
        if client_only and (missing.workshop_ids or missing.unregistered_ids):
            # 仅客户端 Mod 专服不加载，缺了也不影响存档，不拦启动（依据后台检查拿到的工坊标签）
            missing = replace(
                missing,
                workshop_ids=tuple(w for w in missing.workshop_ids if w not in client_only),
                unregistered_ids=tuple(w for w in missing.unregistered_ids if w not in client_only))
        if not missing:
            return True
        steamcmd = get_backend() is SteamBackend.STEAMCMD
        if missing.unregistered_ids and not missing.workshop_ids and not missing.local_names:
            # 只有未登记这一类时单独说明：处置是重新登记，不是去下载，混在"缺失"里会把用户带错方向
            return self._confirm_unregistered_mods(list(missing.unregistered_ids), steamcmd)
        names = [f"workshop-{wid}" for wid in missing.workshop_ids] + list(missing.local_names)
        shown = names[:20]
        if len(names) > len(shown):
            shown.append(t("local.missing_mods_more", count=len(names) - len(shown)))
        choices = [(t("dlg.cancel_btn"), "cancel")]
        if missing.workshop_ids:
            choices.append((t("local.missing_mods_steamcmd_btn" if steamcmd else "local.missing_mods_subscribe_btn"),
                            "subscribe"))
        choices.append((t("local.missing_mods_start_anyway_btn"), "start"))
        if not missing.workshop_ids:
            message_key = "local.missing_mods_local_only"
        else:
            message_key = "local.missing_mods_confirm_steamcmd" if steamcmd else "local.missing_mods_confirm"
        message = t(message_key, count=len(names), mods="\n".join(shown))
        if missing.unregistered_ids:
            unregistered_shown = [f"workshop-{wid}" for wid in missing.unregistered_ids[:20]]
            if len(missing.unregistered_ids) > len(unregistered_shown):
                unregistered_shown.append(t("local.missing_mods_more",
                                            count=len(missing.unregistered_ids) - len(unregistered_shown)))
            message += "\n\n" + t("local.unregistered_mods_section", count=len(missing.unregistered_ids),
                                  mods="\n".join(unregistered_shown))
        choice = dialogs.ask_choice(
            self.window(), t("local.missing_mods_title"), message, choices,
            default="subscribe" if missing.workshop_ids else "cancel", danger_values=("start",))
        if choice == "subscribe":
            all_ids = list(missing.workshop_ids) + list(missing.unregistered_ids)

            def fix(source: str = "开服前检查（缺失）") -> None:
                if steamcmd:
                    # SteamCMD 没有订阅，直接下载到它的工坊目录；完成后由用户重新点启动
                    from dstools.qt.mod.steamcmd_mods import run_steamcmd_mod_update
                    run_steamcmd_mod_update(self.window(), all_ids,
                                            on_finished=self.ctx.workshop_mods_changed.emit)
                else:
                    self._subscribe_missing_mods(all_ids, resubscribe_ids=list(missing.unregistered_ids),
                                                 source=source)

            # 新订阅的登记同样会被运行中专服关服时写回的旧清单抹掉
            if self._registry_fix_allowed(all_ids, "开服前检查（缺失）", lambda: fix("开服前检查（缺失，停服后）")):
                fix()
            return False
        return choice == "start"

    # ── Mod 音效上限：超了崩的是玩家的客户端，服务器不报错，所以在开服前提醒 ──────────
    # 统计要读 Mod 代码（约 1 秒），放后台先算好；启动时只读结果，没算完不拦启动

    def _sound_check_input(self, cluster):
        """返回 (键, 启用的 Mod, 工坊目录, mods 目录, 开服程序目录)；不适用时为 None。"""
        if cluster is None or cluster.platform != Platform.STEAM or self._runtime is None:
            return None
        from dstools.features.mod.parser import find_shared_ugc_directory
        from dstools.features.mod.sync import get_enabled_mod_ids
        try:
            ids = tuple(get_enabled_mod_ids(cluster))
        except (OSError, ValueError):  # modoverrides.lua 读不了，交给游戏自己报错
            return None
        ugc = find_shared_ugc_directory()
        content_root = Path(ugc) / "content" / "322330" if ugc else None
        install_dir = self._runtime.install_dir
        return (str(cluster.path), ids, str(install_dir)), ids, content_root, self._runtime.mods_dir, install_dir

    def _refresh_sound_check(self) -> None:
        self._sound_gen += 1
        gen = self._sound_gen
        data = self._sound_check_input(self.get_cluster())
        if data is None:
            return
        key, ids, content_root, mods_root, install_dir = data

        def done(report) -> None:
            if gen == self._sound_gen:
                self._sound_check = (key, report)

        run_async(lambda: _analyze_sounds(key[0], ids, content_root, mods_root, install_dir), done, lambda _exc: None)

    def _on_console_lines(self, proc, lines) -> None:
        """控制台新到的输出行：交给自动重启查在线人数，并记录玩家进服方式与大厅注册（大厅加速子页显示）。"""
        self._auto_restart.feed_lines(proc, lines)
        self.ctx.player_routes.feed(proc.cluster_path, proc.shard_name, proc, lines, is_master=proc.is_master)
        self.ctx.lobby_registrations.feed(proc.cluster_path, proc, lines, is_master=proc.is_master)
        self.ctx.tunnel_drops.feed_server(proc.cluster_path, proc.shard_name, lines)
        if any(initial_map.WORLD_LOADED_MARK in line for line in lines):
            # 世界刚载入（含控制台重置后重新生成）：趁初始快照还没被游戏清掉留一份，供重置时保留地图
            run_async(lambda: initial_map.capture(Path(proc.cluster_path) / proc.shard_name), lambda _saved: None,
                      lambda exc: logging.getLogger(__name__).warning("留存初始地图失败：%s", exc))

    def _on_sounds_read(self, proc, mods) -> None:
        """主世界就绪后读到了各 Mod 登记的音效：按启动时的指纹记下来。加载失败的 Mod 清单不完整，不记。"""
        failed = {sound_registry.plain_id(mod_id) for mod_id in proc.mods_failed}
        kept = {mod_id: files for mod_id, files in mods.items() if mod_id not in failed}
        stamp = proc.sound_fingerprint
        if not kept or not stamp:
            return

        def done(_result) -> None:
            self._refresh_sound_check()
            self.ctx.mod_sounds_read.emit()

        def error(exc: Exception) -> None:
            logging.getLogger(__name__).warning("保存 Mod 音效登记清单失败：%s", exc)

        run_async(lambda: sound_registry.save(proc.cluster_path, stamp, kept), done, error)

    def _confirm_sound_limit(self, cluster) -> bool:
        """确定会用的音效文件已超过上限：玩家很可能在加载时闪退。只提醒，可以继续启动。"""
        data = self._sound_check_input(cluster)
        if data is None:
            return True
        if self._sound_check is None or self._sound_check[0] != data[0]:
            self._refresh_sound_check()  # 没算完不拦这次启动，供下次使用
            return True
        report = self._sound_check[1]
        if report is None or not report.files_over:
            return True
        # 选过「不再提醒」的存档：文件数上界没比当时多就不再问（例如房主和玩家都装了放开上限的 Mod）
        cluster_key = str(cluster.path)
        dismissed = get_sound_limit_dismissed(cluster_key)
        if dismissed is not None and report.max_files <= dismissed:
            return True
        choice = dialogs.ask_choice(
            self.window(), t("local.sound_limit_title"),
            t("local.sound_limit_confirm", count=report.files_text(t("mod.sound_range_dash")), limit=sound_limit.MAX_FILES,
              over=report.min_files - sound_limit.MAX_FILES),
            [(t("dlg.cancel_btn"), "cancel"), (t("local.sound_limit_mute_btn"), "mute"),
             (t("local.missing_mods_start_anyway_btn"), "start")], default="cancel", min_width=560)
        if choice == "mute":
            set_sound_limit_dismissed(cluster_key, report.max_files)
        return choice in ("start", "mute")

    def _confirm_unregistered_mods(self, ids: list[str], steamcmd: bool) -> bool:
        """文件齐全但 Steam 清单没登记：专服静默跳过，日志里一个字都不提，所以必须在这里讲清楚。"""
        shown = [f"workshop-{wid}" for wid in ids[:20]]
        if len(ids) > len(shown):
            shown.append(t("local.missing_mods_more", count=len(ids) - len(shown)))
        choices = [(t("dlg.cancel_btn"), "cancel"),
                   (t("local.missing_mods_steamcmd_btn" if steamcmd else "local.unregistered_mods_fix_btn"), "fix"),
                   (t("local.missing_mods_start_anyway_btn"), "start")]
        choice = dialogs.ask_choice(
            self.window(), t("local.unregistered_mods_title"),
            t("local.unregistered_mods_confirm_steamcmd" if steamcmd else "local.unregistered_mods_confirm",
              count=len(ids), mods="\n".join(shown)),
            choices, default="fix", danger_values=("start",))
        if choice == "fix":
            self._fix_unregistered_mods(ids, source="开服前检查")
            return False
        return choice == "start"

    def _fix_unregistered_mods(self, ids: list[str], source: str = "控制台加载失败列表") -> None:
        """修复"文件在、Steam 清单没登记"的 Mod（``ids`` 为纯数字 ID）：开服前检查和控制台加载失败列表共用。

        专服关服时会把开服时读到的工坊清单写回磁盘，运行中修好的登记一关服就被改回去（用户 12-12 日志包：
        清单修改时间与四个世界关服同一秒），所以有专服在跑时先停服再修；停不了的只说明原因、不修。
        ``source`` 只写进修复记录，说明是从哪里点的。"""
        from dstools.features.mod.resubscribe_log import record_registration_fix

        if not self._registry_fix_allowed(
                ids, source, lambda: self._fix_unregistered_mods(ids, source=f"{source}（停服后）")):
            return
        if get_backend() is SteamBackend.STEAMCMD:
            # SteamCMD 没有订阅，重新下载一遍就会把条目写回清单
            from dstools.qt.mod.steamcmd_mods import run_steamcmd_mod_update

            def finished() -> None:
                record_registration_fix(source, ids, "SteamCMD 重新下载；修完清单：" + _registration_after(ids))
                self.ctx.workshop_mods_changed.emit()

            run_steamcmd_mod_update(self.window(), list(ids), on_finished=finished)
        else:
            self._subscribe_missing_mods(list(ids), resubscribe_ids=list(ids), source=source)

    def _registry_fix_allowed(self, ids, source: str, retry) -> bool:
        """改工坊清单（订阅、重新订阅、SteamCMD 下载）前的检查：没有专服在运行时返回 True。

        有专服在跑时，关服会把开服时读到的清单写回，现在登记的条目会被抹掉。本程序启动的问用户是否先停服，
        同意则停服后调用 ``retry``；别处启动的或正在重启的只说明原因。这两种情况都返回 False 并写修复记录。"""
        from dstools.features.mod.resubscribe_log import record_registration_fix

        procs, external = self.ctx.workshop_registry_blockers()
        if not procs and not external:
            return True
        worlds = [f"{proc.cluster_name} / {proc.shard_name}" for proc in procs]
        if external:
            worlds.append(t("local.registry_fix_external_servers"))
        restarting = any((str(proc.cluster_path), proc.shard_name) in self._restarting_keys for proc in procs)
        text = t("local.registry_fix_servers_running", worlds="\n".join(worlds))
        if external or restarting:
            # 别处启动的专服本程序停不了；正在重启的等它起来再说
            dialogs.show_warning(self.window(), t("local.registry_fix_servers_title"),
                                 text + "\n\n" + t("local.registry_fix_stop_yourself"))
            record_registration_fix(source, ids, "没修：有专服在运行（" + "、".join(worlds) + "），请用户先停服")
            return False
        choice = dialogs.ask_choice(
            self.window(), t("local.registry_fix_servers_title"),
            text + "\n\n" + t("local.registry_fix_stop_ask"),
            [(t("dlg.cancel_btn"), "cancel"), (t("local.registry_fix_stop_btn"), "stop")], default="stop")
        if choice == "stop":
            self._stop_servers_then(procs, retry)
        else:
            record_registration_fix(source, ids, "没修：有专服在运行（" + "、".join(worlds) + "），用户取消")
        return False

    def _stop_servers_then(self, procs, on_all_done) -> None:
        """按手动停止的方式（取消自动重启、开机不恢复、停对应 frpc）停掉这些专服，全部停下后在界面线程回调。"""
        remaining = len(procs)

        def one_stopped(cluster) -> None:
            nonlocal remaining
            if cluster is not None:
                self._on_stop_done(cluster)
            remaining -= 1
            if remaining == 0:
                on_all_done()

        for proc in procs:
            cluster = self._cluster_for_running_process(proc, self.get_cluster())
            shard = next((s for s in cluster.shards if s.name == proc.shard_name), None) if cluster else None
            if cluster is None or shard is None:
                # 存档已在外面删掉或改名：只停进程
                self.manager.stop(proc.cluster_path, proc.shard_name,
                                  on_done=lambda _p: post_to_ui(lambda _a: one_stopped(None)))
                continue
            self._auto_restart.cancel(cluster)
            set_resume_shard(str(cluster.path), shard.name, False)
            self._stop_and_then(cluster, shard, lambda c=cluster: one_stopped(c))

    def _unregistered_failed_mods(self, proc, mod_ids) -> tuple[str, ...]:
        """控制台加载失败列表里属于"Steam 清单没登记"的 Mod；只有 Steam 存档能这样修复。"""
        cluster = self._cluster_for_running_process(proc, self.get_cluster())
        if cluster is None or cluster.platform != Platform.STEAM:
            return ()
        return find_process_unregistered_mods(proc, mod_ids, self._runtime_mods_root())

    # ── SteamCMD 通道：启动前的 Mod 更新检查 ─────────────────────────────
    # SteamCMD 不会自动更新 Mod，过期后玩家用新版本进服会因版本不一致被拒。联网检查放后台，
    # 启动时只读缓存；检查失败或结果未出时不拦启动（网络问题不能影响开服）

    @staticmethod
    def _steamcmd_mod_check_key(cluster) -> tuple:
        from dstools.features.mod.sync import get_enabled_mod_ids
        ids = sorted({str(w) for w in get_enabled_mod_ids(cluster) if str(w).isdigit()}, key=int)
        return str(cluster.path), tuple(ids)

    def _refresh_steamcmd_mod_check(self, cluster=None) -> None:
        c = cluster if cluster is not None else self.get_cluster()
        if (c is None or c.source != SaveSource.SERVER or c.platform != Platform.STEAM
                or get_backend() is not SteamBackend.STEAMCMD or self._steamcmd_mod_checking):
            return
        key = self._steamcmd_mod_check_key(c)
        if not key[1]:
            self._steamcmd_mod_check = None
            return
        self._steamcmd_mod_checking = True

        def work():
            from dstools.features.mod.steamcmd_mod_status import inspect_steamcmd_mods
            return inspect_steamcmd_mods(key[1])

        def done(statuses) -> None:
            from dstools.features.mod.steamcmd_mod_status import SteamcmdModState
            self._steamcmd_mod_checking = False
            outdated = [(wid, status.title) for wid, status in statuses.items()
                        if status.state is SteamcmdModState.OUTDATED]
            client_only = {wid for wid, status in statuses.items() if status.state is SteamcmdModState.CLIENT_ONLY}
            self._steamcmd_mod_check = (key, time.monotonic(), outdated, client_only)

        def error(_exc: Exception) -> None:
            self._steamcmd_mod_checking = False  # 下次定时或换存档时再查

        run_async(work, done, error)

    def _steamcmd_client_only_ids(self, cluster) -> set[str]:
        """后台检查查到的仅客户端 Mod（工坊标签不会随时间变化，不看有效期）；不是 SteamCMD 通道或还没查到时为空。"""
        if get_backend() is not SteamBackend.STEAMCMD:
            return set()
        check = self._steamcmd_mod_check
        if check is None or check[0] != self._steamcmd_mod_check_key(cluster):
            return set()
        return check[3]

    def _confirm_outdated_mods(self, cluster) -> bool:
        """SteamCMD 通道下存档启用的 Mod 有更新时，启动前提示先更新；缺失的 Mod 由 _confirm_missing_mods 处理。"""
        if cluster.platform != Platform.STEAM or get_backend() is not SteamBackend.STEAMCMD:
            return True
        check = self._steamcmd_mod_check
        if (check is None or check[0] != self._steamcmd_mod_check_key(cluster)
                or time.monotonic() - check[1] > _STEAMCMD_MOD_CHECK_TTL):
            self._refresh_steamcmd_mod_check(cluster)  # 结果没出来不拦这次启动，供下次使用
            return True
        outdated = check[2]
        if not outdated:
            return True
        names = [f"workshop-{wid}" + (f"（{title}）" if title else "") for wid, title in outdated]
        shown = names[:20]
        if len(names) > len(shown):
            shown.append(t("local.missing_mods_more", count=len(names) - len(shown)))
        choice = dialogs.ask_choice(
            self.window(), t("local.outdated_mods_title"),
            t("local.outdated_mods_confirm", count=len(names), mods="\n".join(shown)),
            [(t("dlg.cancel_btn"), "cancel"), (t("local.missing_mods_start_anyway_btn"), "start"),
             (t("local.outdated_mods_update_btn"), "update")],
            default="update")
        if choice == "update":
            from dstools.qt.mod.steamcmd_mods import run_steamcmd_mod_update
            self._steamcmd_mod_check = None
            run_steamcmd_mod_update(self.window(), [wid for wid, _title in outdated],
                                    on_finished=self.ctx.workshop_mods_changed.emit)
            return False
        return choice == "start"

    def _subscribe_missing_mods(self, ids: list[str], *, resubscribe_ids: list[str] | None = None,
                                source: str = "开服前检查（缺失）") -> None:
        """以当前 Steam 账号订阅缺失的 Mod 并等待下载完成；完成后由用户重新点启动。

        ``resubscribe_ids`` 是"文件在、Steam 清单没登记"的那批：Steam 认为它们已经订阅，再订阅一次不会
        重新登记，所以先取消订阅、等 Steam 清掉订阅记录，再走同一套订阅并下载的流程。
        修完立即读一次清单，结果显示在进度窗口里并和每一步的出错一起写进修复记录（``source`` 为入口）。"""
        target_ids = {str(wid) for wid in ids}
        retarget = [str(wid) for wid in (resubscribe_ids or []) if str(wid) in target_ids]
        title_key = "local.unregistered_mods_title" if retarget and len(retarget) == len(ids) \
            else "local.missing_mods_title"
        log_dialog = dialogs.LogDialog(self.window(), t(title_key))
        log_dialog.append(t("local.unregistered_mods_unsubscribing", count=len(retarget)) if retarget
                          else t("local.missing_mods_subscribing", count=len(ids)))
        log_dialog.show()

        def work(emit):
            from dstools.features.mod.workshop_api import (
                resubscribe_workshop_items,
                subscribe_workshop_items,
                update_workshop_items,
            )
            ok_ids: list[int] = []
            notes: list[str] = []  # 写进修复记录的经过（固定中文，与界面语言无关）
            if retarget:
                # 这批 Steam 认为已订阅，必须先取消订阅、等记录清掉才会重新登记；订阅也由它完成，
                # 不能再并进后面那次 subscribe，否则会重复订阅并把同一条错误打印两遍
                repaired = resubscribe_workshop_items(
                    [int(w) for w in retarget],
                    wait_seconds=_UNSUBSCRIBE_WAIT_S, poll_seconds=_UNSUBSCRIBE_POLL_S,
                    on_wait_start=lambda: emit(t("local.unregistered_mods_waiting_release")))
                for wid, error in repaired.unsubscribe_errors.items():
                    emit(t("local.unregistered_mods_unsubscribe_failed_line", id=wid, error=error))
                    notes.append(f"workshop-{wid} 取消订阅失败：{error}")
                for wid in repaired.still_subscribed:
                    emit(t("local.unregistered_mods_wait_timeout", id=wid))
                    notes.append(f"workshop-{wid} 等清理订阅记录超时")
                for wid, error in repaired.subscribe_errors.items():
                    emit(t("local.missing_mods_subscribe_failed_line", id=wid, error=error))
                    notes.append(f"workshop-{wid} 重新订阅失败：{error}")
                ok_ids += [int(w) for w in retarget if int(w) not in repaired.subscribe_errors]
                emit(t("local.unregistered_mods_resubscribed", count=len(ok_ids)))
            rest = [wid for wid in ids if wid not in set(retarget)]
            if rest:
                if retarget:
                    # 没有 retarget 时首行已经写过"正在订阅"，不重复
                    emit(t("local.missing_mods_subscribing", count=len(rest)))
                subscribed = subscribe_workshop_items([int(wid) for wid in rest])
                ok_ids += [wid for wid, error in subscribed.items() if not error]
                for wid, error in subscribed.items():
                    if error:
                        emit(t("local.missing_mods_subscribe_failed_line", id=wid, error=error))
                        notes.append(f"workshop-{wid} 订阅失败：{error}")
            ready = 0
            if ok_ids:
                emit(t("local.missing_mods_downloading", count=len(ok_ids)))
                batch = update_workshop_items(ok_ids, on_item_complete=lambda current, total, result: emit(
                    f"[{current}/{total}] workshop-{result.workshop_id}: "
                    + (t("local.missing_mods_item_ok") if result.completed
                       else (result.error or t("local.missing_mods_item_failed")))))
                ready = batch.succeeded
                notes.append(f"下载完成 {ready}/{len(ok_ids)}")
            return ready, notes, _registered_after(ids)

        def done(result) -> None:
            from dstools.features.mod.resubscribe_log import record_registration_fix, registration_summary

            ready, notes, installed = result
            log_dialog.append(t("local.missing_mods_done", ready=ready, total=len(ids)))
            if installed is not None:
                missing_after = [f"workshop-{wid}" for wid in ids if int(wid) not in installed]
                log_dialog.append(t("local.registry_fix_still_unregistered", mods="、".join(missing_after))
                                  if missing_after else t("local.registry_fix_registered"))
            kind = "重新订阅" if retarget else "订阅"
            record_registration_fix(source, ids, "；".join(
                [kind, *notes, "修完清单：" + registration_summary(ids, installed)]))
            log_dialog.finish()
            self.ctx.workshop_mods_changed.emit()

        def error(exc: Exception) -> None:
            from dstools.features.mod.resubscribe_log import record_registration_fix

            log_dialog.append(t("local.missing_mods_error", detail=f"{type(exc).__name__}: {exc}"))
            record_registration_fix(source, ids, f"出错：{type(exc).__name__}: {exc}")
            log_dialog.finish()
            # 中途出错时可能已有部分 Mod 订阅、下载成功
            self.ctx.workshop_mods_changed.emit()

        run_async_with_log(work, log_dialog.append, done, error)

    def _prepare_legacy_mods_for_start(self, cluster) -> bool:
        if cluster.platform != Platform.STEAM:
            return True
        mods_root = self._runtime_mods_root()
        if mods_root is None:
            return True
        from dstools.features.mod.legacy_v1 import prepare_enabled_legacy_mods
        from dstools.features.mod.sync import get_enabled_mod_ids
        enabled_ids = get_enabled_mod_ids(cluster)
        if not self._resolve_v1_shadows(enabled_ids, mods_root):
            return False
        prepared = prepare_enabled_legacy_mods(enabled_ids, mods_root)
        if prepared.extras_removed:
            dialogs.show_toast(self.window(), t("local.v1_extras_cleaned", count=len(prepared.extras_removed)), ms=3000)
        if prepared.completed:
            return True
        dialogs.show_error(self.window(), t("local.install_title"), t("local.legacy_prepare_failed", detail="\n".join(prepared.errors)))
        return False

    def _unattended_mod_update(self, cluster, known_outdated, log, done, check_all: bool = False) -> None:
        """无人值守流程用：后台更新存档启用的工坊 Mod 中需要更新的部分，不弹窗；done(outcome) 在界面线程回调。
        非 Steam 存档或没有需要处理的 Mod 时直接回调空结果。check_all：Steam 客户端通道下没有已知过期的
        工坊 ID 时，让 Steam 核对存档启用且已订阅的全部 Mod（专服报的过期名字对不上工坊 ID 时用）。"""
        from dstools.features.local_service.unattended_mods import ModUpdateOutcome, update_mods_unattended
        from dstools.features.mod.sync import get_enabled_mod_ids
        if cluster.platform != Platform.STEAM:
            done(ModUpdateOutcome())
            return
        enabled = [str(w) for w in get_enabled_mod_ids(cluster)]
        steamcmd = get_backend() is SteamBackend.STEAMCMD
        outdated = [w for w in known_outdated if w in enabled]
        fallback: list[str] = []
        if check_all and not steamcmd and not outdated:
            from dstools.features.mod.parser import find_shared_ugc_directory
            from dstools.features.mod.workshop_acf import read_acf_subscribed_ids
            ugc_directory = find_shared_ugc_directory()
            if ugc_directory is not None:
                subscribed = read_acf_subscribed_ids(Path(ugc_directory) / "content" / "322330")
                fallback = [w for w in enabled if w.isdigit() and int(w) in subscribed]

        def work():
            return update_mods_unattended(enabled, steamcmd_channel=steamcmd, known_outdated=outdated,
                                          fallback_ids=fallback, log=log)

        def finished(outcome) -> None:
            if outcome.updated:
                self._steamcmd_mod_check = None
                self.ctx.workshop_mods_changed.emit()
            done(outcome)

        run_async(work, finished, lambda exc: done(ModUpdateOutcome(error=f"{type(exc).__name__}: {exc}")))

    def _prepare_legacy_mods_quiet(self, cluster) -> str:
        """无人值守版的 _prepare_legacy_mods_for_start：不弹窗，失败时返回原因（成功返回空串）。"""
        if cluster.platform != Platform.STEAM:
            return ""
        mods_root = self._runtime_mods_root()
        if mods_root is None:
            return ""
        from dstools.features.mod.legacy_v1 import prepare_enabled_legacy_mods
        from dstools.features.mod.parser import find_shared_ugc_directory
        from dstools.features.mod.sync import get_enabled_mod_ids
        from dstools.features.mod.v1_shadow import find_shadowed_mods, remove_shadowed_mods
        enabled_ids = get_enabled_mod_ids(cluster)
        ugc_directory = find_shared_ugc_directory()
        if ugc_directory is not None:
            shadowed = find_shadowed_mods(enabled_ids, mods_root, Path(ugc_directory) / "content" / "322330",
                                          with_versions=False)
            if shadowed:
                try:
                    remove_shadowed_mods(shadowed)
                except OSError as exc:
                    return t("local.v1_shadow_failed", error=str(exc))
        prepared = prepare_enabled_legacy_mods(enabled_ids, mods_root)
        return "" if prepared.completed else "\n".join(prepared.errors)

    def _resolve_v1_shadows(self, enabled_ids, server_mods_root: Path) -> bool:
        """启用的 V2 Mod 在专服 mods 下还有旧副本时直接清理（见 v1_shadow.py）：文件夹移入回收站、
        链接只删链接，完成后渐隐提示。清理失败返回 False 并报错，否则专服会照样加载旧版本。"""
        from dstools.features.mod.parser import find_shared_ugc_directory
        from dstools.features.mod.v1_shadow import find_shadowed_mods, remove_shadowed_mods

        ugc_directory = find_shared_ugc_directory()
        if ugc_directory is None:
            return True  # 不传 -ugc_directory 时专服走自己的下载目录，不在这里判断
        shadowed = find_shadowed_mods(enabled_ids, server_mods_root, Path(ugc_directory) / "content" / "322330",
                                      with_versions=False)
        if not shadowed:
            return True
        try:
            remove_shadowed_mods(shadowed)
        except OSError as exc:
            dialogs.show_error(self.window(), t("local.v1_shadow_title"), t("local.v1_shadow_failed", error=str(exc)))
            return False
        names = "、".join(item.name or f"workshop-{item.workshop_id}" for item in shadowed)
        dialogs.show_toast(self.window(), t("local.v1_shadow_cleaned", count=len(shadowed), names=names), ms=3000)
        return True

    # ── 启动/停止/重启 ──────────────────────────────────────────────────
    def start_shard(self, cluster, shard) -> None:
        if not cluster or (str(cluster.path), shard.name) in self._restarting_keys:
            return
        if not self.ctx.confirm_unsaved(cluster):
            return
        self._auto_restart.cancel(cluster)
        if not self._prepare_token_for_start(cluster):
            return
        if not self._preflight_start(cluster, [shard]):
            self._release_token_reservation_if_stopped(cluster.path)
            return
        key = (str(cluster.path), shard.name)
        self._launching_keys.add(key)

        def _after_accel(ok, detail):
            self._launching_keys.discard(key)
            if not ok:
                self._release_token_reservation_if_stopped(cluster.path)
                dialogs.show_error(self.window(), t("selfhost.lobby_accel_label"), t("selfhost.lobby_accel_start_failed", detail=detail))
                self._refresh_shard_rows(self.get_cluster())
                return
            self._do_start_shard(cluster, shard)

        self.ctx.ensure_lobby_accel(cluster, _after_accel)

    def _do_start_shard(self, cluster, shard) -> None:
        existing = self.manager.get(cluster.path, shard.name)
        if existing and existing.status in RUNNING_LIKE:
            return
        if cluster.platform == Platform.WEGAME:
            self._release_token_reservation_if_stopped(cluster.path)
            return
        if self._install_dir is None:
            self._detect_install_dir()
            if self._install_dir is None:
                _show_not_found_warning(self.window(), self._wanted_runtime_kind())
                self._release_token_reservation_if_stopped(cluster.path)
                return
        storage_args = self._storage_args_for(cluster)
        # 已开启 LuaJIT 模式时副本过期就直接更新，不再询问：取消只会中止启动，没有别的选择。
        if luajit_injector.needs_regeneration(self._install_dir):
            self._launching_keys.add((str(cluster.path), shard.name))
            self._regenerate_luajit_then_start(cluster, [shard], storage_args)
            return
        self._continue_start_shard(cluster, shard, storage_args)

    def _regenerate_luajit_then_start(self, cluster, shards, storage_args, on_success=None, on_failure=None) -> None:
        bin64_dir = find_bin64_dir(self._install_dir)
        log_dialog = dialogs.LogDialog(self.window(), t("local.luajit_regenerate_title"))
        log_dialog.append(t("local.luajit_log_preparing"))
        log_dialog.show()

        def work(emit):
            return luajit_injector.regenerate(bin64_dir, on_log=emit)

        def done(result) -> None:
            log_dialog.finish()
            try:
                if result.ok:
                    # 成功后自动关闭进度窗口直接启动，不用再点"确认"。
                    log_dialog.accept()
                    if on_success is not None:
                        on_success()
                    else:
                        for target in shards:
                            self._continue_start_shard(cluster, target, storage_args)
                        if len(shards) > 1:
                            self._select_master_console_tab(cluster)
                else:
                    # 具体原因 regenerate 已逐条写进日志，这里只补一行结论，不再另弹错误框。
                    log_dialog.append(t("local.luajit_regenerate_failed"), "result_error")
                    if on_failure is not None:
                        on_failure()
                    else:
                        self._release_token_reservation_if_stopped(cluster.path)
            finally:
                for target in shards:
                    self._launching_keys.discard((str(cluster.path), target.name))

        def error(exc: Exception) -> None:
            # 异常没经过 regenerate 的日志，先把原因写进窗口。
            detail = t("local.luajit_error_operation_failed", detail=f"{type(exc).__name__}: {exc}")
            log_dialog.append(detail)
            done(luajit_injector.InstallResult(ok=False, errors=[detail]))

        run_async_with_log(work, log_dialog.append, done, error)

    def _sync_mapped_port(self, cluster, shard) -> None:
        """开服前把 server_port 改回映射的远程端口。专服关服时会按内存里的配置重写 server.ini
        （2026-11-02 实测），世界运行中切换映射节点写入的新端口会被冲回旧值，frpc 转发到的本地端口就没人监听。"""
        port = self.ctx.mapped_server_port(cluster, shard)
        if port is None:
            return
        try:
            changed = set_server_port(Path(shard.path), port)
        except ServerIniDamagedError:
            # 开服预检已拦下这种文件；万一预检后才坏，宁可不同步端口也不把它写成只剩端口的一行
            return
        if changed:
            self.ctx.cluster_config_saved.emit(cluster)

    def _continue_start_shard(self, cluster, shard, storage_args, on_error=None) -> None:
        """on_error：无人值守流程传入，启动失败时交给它（参数为原因）而不弹窗。"""
        self._save_extra_args()
        self._sync_mapped_port(cluster, shard)
        is_master = load_shard_config(shard.path).shard.get("is_master", True)
        from dstools.features.mod.parser import find_shared_ugc_directory
        ugc_directory = find_shared_ugc_directory()
        bin64_override = luajit_injector.resolve_launch_bin64_dir(self._install_dir)
        try:
            proc = self.manager.start(
                cluster.name, cluster.path, shard.name, self._install_dir, storage_args, is_master,
                str(ugc_directory) if ugc_directory else None, bin64_override=bin64_override,
                extra_args=get_dedicated_server_extra_args())
        except (OSError, ValueError) as exc:
            self._release_token_reservation_if_stopped(cluster.path)
            message = t("local.start_failed", shard=shard.name, detail=f"{type(exc).__name__}: {exc}")
            if on_error is not None:
                on_error(message)
            else:
                dialogs.show_error(self.window(), t("local.local_save_title"), message)
            return
        self.ctx.maybe_start_frpc(cluster, shard)
        set_resume_shard(str(cluster.path), shard.name, True)  # 开机恢复开服的范围
        key = (str(cluster.path), shard.name)
        existing = self._console_panes.get(key)
        if existing is not None:
            existing.rebind(proc)
            index = self._console_tabs.indexOf(existing)
            if index >= 0:
                self._console_tabs.setCurrentIndex(index)
        else:
            pane = ConsolePane(proc, on_close=lambda: self._close_console_pane(key, cluster, shard),
                                on_rollback=lambda: self._open_rollback_dialog(), on_failure=self._on_server_failure,
                                on_registered=self._on_server_registered,
                                on_export_mods=lambda p, c=cluster: self._export_running_mods(p, c),
                                token_conflict_actions=self._token_conflict_actions,
                                cluster_procs=lambda c=cluster: self._cluster_procs(c),
                                unregistered_mods=self._unregistered_failed_mods,
                                on_fix_unregistered=self._fix_unregistered_mods,
                                on_sounds_read=self._on_sounds_read,
                                on_lines=self._on_console_lines)
            self._console_panes[key] = pane
            if str(cluster.path) == (str(self.get_cluster().path) if self.get_cluster() else None):
                self._add_console_tab(pane, shard.name)
                self._console_tabs.setCurrentWidget(pane)
        self._update_console_panel_visibility()
        self._refresh_shard_rows(self.get_cluster())

    def _cluster_procs(self, cluster) -> list:
        """存档各世界当前的专服进程（按世界顺序，跳过没启动过的）；控制台"在线玩家"按它查询。"""
        procs = (self.manager.get(cluster.path, shard.name) for shard in ordered_shards(cluster))
        return [proc for proc in procs if proc is not None]

    def _close_console_pane(self, key, cluster, shard) -> None:
        proc = self.manager.get(cluster.path, shard.name)
        if proc and proc.status in (ServerStatus.STARTING, ServerStatus.RUNNING, ServerStatus.STOPPING):
            if not dialogs.ask_yes_no(self.window(), t("local.console_close_btn"), t("local.console_close_confirm", shard=shard.name)):
                return
            set_resume_shard(str(cluster.path), shard.name, False)
            self._stop_and_then(cluster, shard, lambda: self._on_pane_close_stopped(key, cluster))
        else:
            self._remove_console_pane(key)

    def _on_pane_close_stopped(self, key, cluster) -> None:
        self._on_stop_done(cluster)
        self._remove_console_pane(key)

    def _remove_console_pane(self, key) -> None:
        pane = self._console_panes.pop(key, None)
        if pane is None:
            return
        index = self._console_tabs.indexOf(pane)
        if index >= 0:
            self._console_tabs.removeTab(index)
        pane.setParent(None)
        pane.deleteLater()
        self._update_console_panel_visibility()

    def _stop_and_then(self, cluster, shard, on_done) -> None:
        def _dst_stopped(_proc) -> None:
            self.ctx.stop_frpc_for_shard(cluster, shard, on_done=lambda: post_to_ui(lambda _a: on_done()))

        self.manager.stop(cluster.path, shard.name, on_done=lambda proc: post_to_ui(lambda _a: _dst_stopped(proc)))

    def stop_shard(self, cluster, shard) -> None:
        if not cluster or (str(cluster.path), shard.name) in self._restarting_keys:
            return
        self._auto_restart.cancel(cluster)
        set_resume_shard(str(cluster.path), shard.name, False)  # 用户手动停的，开机不再恢复
        self._stop_and_then(cluster, shard, lambda: self._on_stop_done(cluster))

    def restart_shard(self, cluster, shard) -> None:
        if not cluster or not _can_launch(cluster) or cluster.platform == Platform.WEGAME:
            return
        proc = self.manager.get(cluster.path, shard.name)
        if proc is None or proc.status != ServerStatus.RUNNING:
            return
        if not self.ctx.confirm_unsaved(cluster):
            return
        self._auto_restart.cancel(cluster)
        self._restart_shards(cluster, [shard])

    def _restart_shards(self, cluster, shards) -> None:
        targets = list(shards)
        if not targets:
            return
        keys = {(str(cluster.path), shard.name) for shard in targets}
        if keys & self._restarting_keys:
            return
        if any((proc := self.manager.get(cluster.path, shard.name)) is None or proc.status != ServerStatus.RUNNING for shard in targets):
            return
        if not self._prepare_token_for_start(cluster):
            return
        if not self._preflight_start(cluster, targets, restarting=True):
            return

        def _after_accel(ok, detail):
            if not ok:
                dialogs.show_error(self.window(), t("selfhost.lobby_accel_label"), t("selfhost.lobby_accel_start_failed", detail=detail))
                return
            self._restart_shards_after_lobby_accel(cluster, targets, keys)

        self.ctx.ensure_lobby_accel(cluster, _after_accel)

    def _restart_shards_after_lobby_accel(self, cluster, targets, keys) -> None:
        if self._install_dir is None:
            self._detect_install_dir()
            if self._install_dir is None:
                _show_not_found_warning(self.window(), self._wanted_runtime_kind())
                return
        storage_args = self._storage_args_for(cluster)

        def clear_pending():
            self._restarting_keys.difference_update(keys)
            self._refresh_shard_rows(self.get_cluster())
            self._update_restart_all_btn_state(self.get_cluster())

        def start_after_stop():
            try:
                if not self._prepare_legacy_mods_for_start(cluster):
                    return
                for target in targets:
                    self._continue_start_shard(cluster, target, storage_args)
                if any(load_shard_config(target.path).shard.get("is_master", True) for target in targets):
                    self._select_master_console_tab(cluster)
            finally:
                clear_pending()

        def stop_then_start():
            self._stop_shards_and_then(cluster, targets, start_after_stop)

        if luajit_injector.needs_regeneration(self._install_dir):
            self._restarting_keys.update(keys)
            self._regenerate_luajit_then_start(cluster, targets, storage_args, on_success=stop_then_start, on_failure=clear_pending)
            return
        self._restarting_keys.update(keys)
        stop_then_start()

    def _stop_shards_and_then(self, cluster, shards, on_done) -> None:
        targets = list(shards)
        if not targets:
            on_done()
            return
        remaining = len(targets)

        def one_stopped():
            nonlocal remaining
            remaining -= 1
            if remaining == 0:
                on_done()

        for target in targets:
            self._stop_and_then(cluster, target, one_stopped)

    def _on_stop_done(self, cluster) -> None:
        self._refresh_shard_rows(self.get_cluster())
        running = self.manager.running()
        if not running:
            self.ctx.stop_lobby_accel_async()
        self._release_token_reservation_if_stopped(cluster.path)
        if get_backup_auto_enabled() and not any(str(p.cluster_path) == str(cluster.path) for p in running):
            try:
                create_backup(cluster.path)
            except OSError:
                pass

    def launch_current_cluster(self) -> None:
        """外部入口（创建向导完成后「立即启动」）：启动当前选中的存档，等价于点「全部启动」。"""
        self._start_all()

    def _start_all(self) -> None:
        c = self.get_cluster()
        if not c or not _can_launch(c):
            dialogs.show_warning(self.window(), t("local.install_title"), t("local.select_cluster_first"))
            return
        if not c.shards:
            dialogs.show_warning(self.window(), t("local.install_title"), t("local.no_shards"))
            return
        if not self.ctx.confirm_unsaved(c):
            return
        self._auto_restart.cancel(c)
        if not self._prepare_token_for_start(c):
            return
        targets = [s for s in ordered_shards(c)
                   if (proc := self.manager.get(c.path, s.name)) is None or proc.status not in RUNNING_LIKE]
        if not targets:
            self._release_token_reservation_if_stopped(c.path)
            return
        if not self._preflight_start(c, targets):
            self._release_token_reservation_if_stopped(c.path)
            return
        accel_keys = {(str(c.path), shard.name) for shard in targets}
        self._launching_keys.update(accel_keys)

        def _after_accel(ok, detail):
            self._launching_keys.difference_update(accel_keys)
            if not ok:
                self._release_token_reservation_if_stopped(c.path)
                dialogs.show_error(self.window(), t("selfhost.lobby_accel_label"), t("selfhost.lobby_accel_start_failed", detail=detail))
                self._refresh_shard_rows(self.get_cluster())
                return
            self._start_all_after_lobby_accel(c, targets)

        self.ctx.ensure_lobby_accel(c, _after_accel)

    def _start_all_after_lobby_accel(self, c, targets) -> None:
        if self._install_dir is None:
            self._detect_install_dir()
            if self._install_dir is None:
                _show_not_found_warning(self.window(), self._wanted_runtime_kind())
                self._release_token_reservation_if_stopped(c.path)
                return
        storage_args = self._storage_args_for(c)
        if luajit_injector.needs_regeneration(self._install_dir):
            self._launching_keys.update((str(c.path), s.name) for s in targets)
            self._regenerate_luajit_then_start(c, targets, storage_args)
        else:
            for s in targets:
                self._continue_start_shard(c, s, storage_args)
        self._select_master_console_tab(c)

    def _select_master_console_tab(self, cluster) -> None:
        for s in cluster.shards:
            if load_shard_config(s.path).shard.get("is_master", True):
                pane = self._console_panes.get((str(cluster.path), s.name))
                if pane is not None:
                    index = self._console_tabs.indexOf(pane)
                    if index >= 0:
                        self._console_tabs.setCurrentIndex(index)
                return

    def _stop_all(self) -> None:
        c = self.get_cluster()
        if not c or not _can_launch(c):
            return
        if any((str(c.path), shard.name) in self._restarting_keys for shard in c.shards):
            return
        for s in ordered_shards(c):
            self.stop_shard(c, s)

    def _restart_all(self) -> None:
        c = self.get_cluster()
        if not c or not _can_launch(c) or c.platform == Platform.WEGAME:
            return
        targets = []
        for shard in ordered_shards(c):
            proc = self.manager.get(c.path, shard.name)
            if proc is not None and proc.status == ServerStatus.RUNNING:
                targets.append(shard)
            elif proc is not None and proc.status in (ServerStatus.STARTING, ServerStatus.STOPPING):
                return
        if targets and not self.ctx.confirm_unsaved(c):
            return
        self._auto_restart.cancel(c)
        self._restart_shards(c, targets)

    def _open_rollback_dialog(self) -> None:
        c = self.get_cluster()
        if not c or not _can_launch(c):
            return
        RollbackDialog(self, c).exec()

    # ── 直连代码 ────────────────────────────────────────────────────────
    @staticmethod
    def _master_shard(cluster):
        for shard in cluster.shards:
            if _shard_is_master(Path(shard.path)):
                return shard
        return cluster.shards[0] if cluster.shards else None

    @staticmethod
    def _get_lan_ip() -> str:
        """本机局域网 IP：优先取默认网关对应的私网地址，多个时取跃点最小的。

        坑：只看外网出口网卡会被 TUN 模式或 Tailscale 抢走默认路由，得到 198.18.x、100.x 这类
        别人连不上的地址。找不到时回退到外网出口地址。
        """
        try:
            gateways = _default_gateways()
        except (OSError, ValueError, AttributeError):
            gateways = []
        candidates = []
        for metric, gateway in gateways:
            try:
                source = _route_source_ip(gateway)
                if any(ipaddress.ip_address(source) in net for net in _LAN_NETWORKS):
                    candidates.append((metric, source))
            except (OSError, ValueError):
                continue
        if candidates:
            return min(candidates)[1]
        try:
            return _route_source_ip("8.8.8.8")
        except OSError:
            return "127.0.0.1"

    def _build_connect_strings(self, host, port, cluster, mask_ipv4=False) -> tuple[str, str]:
        password = get_cluster_option(load_cluster_config(cluster.path), "NETWORK", "cluster_password")
        display_host = str(host)
        if mask_ipv4:
            try:
                address = ipaddress.ip_address(display_host)
                if address.version == 4:
                    first, second, _, _ = str(address).split(".")
                    display_host = f"{first}.{second}.xx.xx"
            except ValueError:
                pass
        if password:
            return f'c_connect("{host}", {port}, "{password}")', f'c_connect("{display_host}", {port}, "***")'
        return f'c_connect("{host}", {port})', f'c_connect("{display_host}", {port})'

    def _lan_connect_code(self, cluster):
        if not cluster:
            return None
        master = self._master_shard(cluster)
        if not master:
            return None
        port = get_shard_option(load_shard_config(master.path), "NETWORK", "server_port")
        if not port:
            return None
        return self._build_connect_strings(self._get_lan_ip(), port, cluster)

    def _copy_lan_connect(self) -> None:
        if self._lan_code:
            self._copy_to_clipboard(self._lan_code, near=self._lan_row.value_label)

    def _copy_public_connect(self) -> None:
        if self._public_code:
            self._copy_to_clipboard(self._public_code, near=self._public_row.value_label)
        elif self._public_state == "failed":
            self._public_retry_attempt = 0
            self._start_public_fetch(self.get_cluster())

    def _on_public_host_changed(self) -> None:
        """设置里改了公网直连地址或「穿透连接代码使用节点 IP」：重新生成公网直连代码和穿透连接代码。"""
        self._public_retry_attempt = self._nat_retry_attempt = 0
        self._start_public_fetch(self.get_cluster())
        self._start_nat_fetch(self.get_cluster())

    def _copy_nat_connect(self) -> None:
        if self._nat_code:
            self._copy_to_clipboard(self._nat_code, near=self._nat_row.value_label)
        elif self._nat_state == "failed":
            self._nat_retry_attempt = 0
            self._start_nat_fetch(self.get_cluster())
        elif self._nat_state != "loading":
            dialogs.show_info(self.window(), "", t("local.nat_not_mapped"))

    def _copy_to_clipboard(self, text: str, near=None) -> None:
        QGuiApplication.clipboard().setText(text)
        dialogs.show_toast(self.window(), t("local.connect_copied"), near=near)

    def _nat_connect_info(self, cluster, owner: str | None) -> tuple[str | None, str | None]:
        """按实际映射方式取穿透地址（工作线程调用，owner 由界面线程预先算好）。
        Lolia/自建的地址就在本地设置里，不调接口；只有樱花映射才调樱花 API，避免网络差时拖慢其它方式的显示。
        Lolia 和樱花的节点域名再解析成 IP 写进代码（host_resolve，最坏约 14 秒）。
        樱花 API 出错时异常向上抛，界面显示"获取失败"并自动重试，而不是误显示"未映射"。"""
        master = self._master_shard(cluster) if cluster else None
        if not master:
            return None, None
        if owner == "lolia":
            lolia = get_lolia_mapping(cluster.path, master.name)
            if not lolia:
                return None, None
            # 给玩家的代码直接写节点 IP：很多玩家电脑解析不了 Lolia 节点域名；查不到 IP 时退回域名
            from dstools.shared.host_resolve import resolve_for_players

            return resolve_for_players(lolia["host"]), lolia["remote_port"]
        if owner == "sakura":
            token = get_sakura_token()
            if not token:
                return None, None
            # 选用的已有隧道不是 DSTCamp 的命名，要连同本地记录的隧道 ID 一起找（与樱花页同一个查找）
            from dstools.qt.pages.sakura import find_mapped_tunnel

            tunnel = find_mapped_tunnel(sakura_frp.list_tunnels(token), cluster, master, self.ctx.env)
            if not tunnel:
                return None, None
            node = sakura_frp.list_nodes(token).get(str(tunnel.get("node")), {})
            host = node.get("host", "")
            # 同 Lolia：给玩家的代码直接写节点 IP，查不到时退回域名
            from dstools.shared.host_resolve import resolve_for_players

            return (resolve_for_players(host) if host else host), tunnel.get("remote", "")
        server = get_selfhost_frp_server()
        remote = get_selfhost_frp_mapping(cluster.path, master.name) if server else None
        return (server.get("host", ""), remote) if remote else (None, None)

    def _nat_lookup_needed(self, cluster) -> bool:
        if not cluster:
            return False
        master = self._master_shard(cluster)
        if not master:
            return False
        if self.ctx.mapping_owner(cluster, master):
            return True
        server = get_selfhost_frp_server()
        return bool(server and get_selfhost_frp_mapping(cluster.path, master.name))

    @staticmethod
    def _connect_text_key(key: str) -> str:
        """云服务器开服时房主也在自己电脑上玩：局域网代码只有服务器本机能用，公网/穿透代码大家都用。"""
        return key + "_cloud" if current_scenario() is UsageScenario.CLOUD else key

    def _apply_connect_titles(self) -> None:
        """按开服场景设置三行的名称和局域网、穿透两行的说明（公网那行的说明在取代码时按自定义地址设置）。"""
        k = self._connect_text_key
        self._lan_row.set_title(t(k("local.lan_connect_label")))
        self._public_row.set_title(t(k("local.public_connect_label")))
        self._nat_row.set_title(t(k("local.nat_connect_label")))
        self._lan_row.set_hint(t(k("local.lan_connect_hint")))
        self._nat_row.set_hint(t(k("local.nat_connect_hint")))
        self._update_connect_widths()

    def _refresh_connect_labels(self) -> None:
        cluster = self.get_cluster()
        self._lan_status_key = self._public_status_key = self._nat_status_key = None
        lan_codes = self._lan_connect_code(cluster)
        self._lan_code = lan_codes[0] if lan_codes else None
        self._lan_row.set_value(lan_codes[1], lan_codes[0]) if lan_codes else self._lan_row.set_value(t("local.connect_unavailable"))
        self._refresh_lan_status()
        self._public_retry_attempt = self._nat_retry_attempt = 0
        self._last_master_ready = self._master_ready()
        self._start_public_fetch(cluster)
        self._start_nat_fetch(cluster)

    def _start_public_fetch(self, cluster) -> None:
        self._public_gen += 1
        gen = self._public_gen
        cluster_key = str(cluster.path) if cluster else None
        self._public_state = "loading"
        self._public_retry_due = None
        self._public_code = None
        self._public_proxy_suspected = False
        self._public_status_key = None
        self._public_row.set_value(t("local.connect_loading"))
        self._public_row.set_status("", theme.hex("TEXT_MUTED"))
        self._public_pending_since = time.monotonic()
        self._public_timed_out = False
        custom_host = get_public_connect_host()
        self._public_row.set_hint(t("local.public_custom_hint", host=custom_host) if custom_host
                                  else t(self._connect_text_key("local.public_connect_hint")))
        # 家庭宽带大多没有公网 IP，查到的出口 IP 外面连不进来：本机开服默认不显示这一行，
        # 云服务器、填了自定义地址或在设置里开启时才显示；否则等后台确认本机出口就是公网地址再显示
        wanted = bool(custom_host) or get_show_public_connect() or current_scenario() is UsageScenario.CLOUD
        self._public_row.setVisible(wanted)
        self._update_remote_rows()

        def done(result):
            if gen != self._public_gen:
                return
            if result is None:
                self._hide_public_row()
                return
            self._public_row.setVisible(True)
            self._update_remote_rows()
            codes, ip_available, proxy_suspected = result
            self._apply_public_result(codes, cluster_key, ip_available, proxy_suspected)

        def error(_exc):
            if gen == self._public_gen:
                self._public_row.setVisible(True)
                self._update_remote_rows()
                self._connect_failed("public")

        run_async(lambda: self._fetch_public_result(cluster, custom_host, wanted), done, error)

    def _hide_public_row(self) -> None:
        """本机出口不是公网地址、用户也没开启：不显示公网直连代码，也不再重试。"""
        self._public_pending_since = None
        self._public_retry_due = None
        self._public_state = "hidden"
        self._public_code = None
        self._public_row.setVisible(False)
        self._update_remote_rows()

    def _update_remote_rows(self) -> None:
        """按公网直连行、穿透和好友直连状态决定穿透行与外地朋友提示的显示。
        公网直连那行在显示（云服务器、有公网 IP 或主动开启）或开着好友直连时，外地朋友已有办法进：
        没开映射时穿透行整行不显示，免得「未映射」让人以为还得去配；开了映射照常显示。
        三样都没有时，提示外地朋友用好友直连、开穿透或走大厅。"""
        cluster = self.get_cluster()
        netbridge = (bool(cluster) and self.ctx.netbridge_host.active
                     and bool((get_netbridge_host(cluster.path) or {}).get("enabled")))
        no_remote = self._public_row.isHidden() and not netbridge
        unmapped = self._nat_state == "nomap"
        self._nat_row.setVisible(no_remote or not unmapped)
        self._remote_hint.setVisible(no_remote and unmapped)

    def _on_netbridge_changed(self, cluster_key: str) -> None:
        cluster = self.get_cluster()
        if cluster is not None and str(cluster.path) == cluster_key:
            self._update_remote_rows()

    def _start_nat_fetch(self, cluster) -> None:
        self._nat_gen += 1
        gen = self._nat_gen
        self._nat_retry_due = None
        self._nat_code = None
        mapped = self._nat_lookup_needed(cluster)
        if not mapped:
            self._nat_state = "nomap"
            self._nat_row.set_value(t("local.nat_not_mapped_short"))
            self._nat_status_key = "nomap"
            self._nat_row.set_status(f"● {t('local.connect_not_ready')}", theme.hex("TEXT_MUTED"), t("local.nat_not_mapped"))
            self._nat_pending_since = None
            self._update_remote_rows()
            return
        cluster_key = str(cluster.path) if cluster else None
        master = self._master_shard(cluster)
        owner = self.ctx.mapping_owner(cluster, master) if master else None
        self._nat_state = "loading"
        self._update_remote_rows()
        self._nat_status_key = None
        self._nat_row.set_value(t("local.connect_loading"))
        self._nat_row.set_status("", theme.hex("TEXT_MUTED"))
        self._nat_pending_since = time.monotonic()
        self._nat_timed_out = False

        def done(codes):
            if gen == self._nat_gen:
                self._apply_nat_result(codes, cluster_key)

        def error(_exc):
            if gen == self._nat_gen:
                self._connect_failed("nat")

        run_async(lambda: self._fetch_nat_result(cluster, owner), done, error)

    def _connect_row_of(self, kind: str):
        return self._public_row if kind == "public" else self._nat_row

    def _connect_failed(self, kind: str) -> None:
        """获取失败或超时：按 _CONNECT_RETRY_DELAYS_S 安排下次自动重试，次数用完后等用户点击。"""
        setattr(self, f"_{kind}_pending_since", None)
        setattr(self, f"_{kind}_state", "failed")
        attempt = getattr(self, f"_{kind}_retry_attempt")
        due = None
        if attempt < len(_CONNECT_RETRY_DELAYS_S):
            due = time.monotonic() + _CONNECT_RETRY_DELAYS_S[attempt]
            setattr(self, f"_{kind}_retry_attempt", attempt + 1)
        setattr(self, f"_{kind}_retry_due", due)
        # 状态键占住，免得每秒的状态刷新把失败说明覆盖成别的提示
        setattr(self, f"_{kind}_status_key", "failed")
        self._connect_row_of(kind).set_status(
            f"● {t('local.connect_not_ready')}", theme.hex("TEXT_MUTED"), t("local.connect_failed_reason"))
        self._render_connect_failed(kind)

    def _render_connect_failed(self, kind: str) -> None:
        due = getattr(self, f"_{kind}_retry_due")
        if due is not None:
            seconds = max(1, int(due - time.monotonic() + 0.999))
            text = t("local.connect_retry_in", seconds=seconds)
        else:
            text = t("local.connect_failed_click")
        self._connect_row_of(kind).set_value(text)

    def _tick_connect_retries(self) -> None:
        """每秒轮询调用：到点自动重试、刷新倒计时；主世界刚就绪时补获取仍失败/加载中的行。"""
        cluster = self.get_cluster()
        now = time.monotonic()
        for kind, start in (("public", self._start_public_fetch), ("nat", self._start_nat_fetch)):
            due = getattr(self, f"_{kind}_retry_due")
            if due is None:
                continue
            if now >= due:
                start(cluster)
            else:
                self._render_connect_failed(kind)
        ready = self._master_ready()
        if ready and not self._last_master_ready:
            # 开服完成：网络状态可能已经变了，失败或卡在加载中的行重新获取一次
            if self._public_state in ("failed", "loading"):
                self._public_retry_attempt = 0
                self._start_public_fetch(cluster)
            # 内网穿透代码每次开服都重取：隧道可能在樱花官网等处被迁移、重建或换了端口，
            # 本程序收不到这类改动，已显示的旧代码不会自己更新
            self._nat_retry_attempt = 0
            self._start_nat_fetch(cluster)
        self._last_master_ready = ready

    def _fetch_public_result(self, cluster, custom_host: str = "", wanted: bool = True):
        """返回 (代码, 是否取到地址, 是否疑似代理)；不该显示这一行时返回 None。"""
        if not wanted and not _route_source_is_public():
            return None
        # 用户设了自定义地址（固定 IP、DDNS 域名）就直接用，不联网查询，也不做代理检测
        public_ip = custom_host or _fetch_public_ipv4()
        codes = None
        if cluster and public_ip:
            master = self._master_shard(cluster)
            if master:
                port = get_shard_option(load_shard_config(master.path), "NETWORK", "server_port")
                if port:
                    codes = self._build_connect_strings(public_ip, port, cluster, mask_ipv4=True)
        proxy_suspected = public_ip is not None and not custom_host and _tun_proxy_detected()
        return codes, public_ip is not None, proxy_suspected

    def _apply_public_result(self, codes, cluster_key, ip_available, proxy_suspected=False) -> None:
        self._public_pending_since = None
        cluster = self.get_cluster()
        # 只在这一行被隐藏时丢弃；不能用 isVisible()：页面不在前台（如在穿透页签开映射）时它为假，
        # 结果被丢掉而加载标记已清，超时也不再触发，回到主页一直显示「获取中」
        if cluster_key != (str(cluster.path) if cluster else None) or self._connect_row.isHidden():
            return
        if not ip_available:
            self._connect_failed("public")
            return
        self._public_retry_due = None
        self._public_state = "ok" if codes else "unavailable"
        self._public_code = codes[0] if codes else None
        self._public_proxy_suspected = proxy_suspected
        if codes:
            self._public_row.set_value(codes[1], codes[0])
        else:
            self._public_row.set_value(t("local.connect_unavailable"))
        self._refresh_public_status(ip_available)

    def _fetch_nat_result(self, cluster, owner: str | None):
        host, port = self._nat_connect_info(cluster, owner)
        if cluster and host and port:
            return self._build_connect_strings(host, port, cluster, mask_ipv4=True)
        return None

    def _master_ready(self) -> bool:
        cluster = self.get_cluster()
        if not cluster:
            return False
        master = self._master_shard(cluster)
        if not master:
            return False
        proc = self.manager.get(cluster.path, master.name)
        return bool(proc is not None and proc.status in RUNNING_LIKE and proc.world_ready)

    def _lan_only_cluster(self) -> bool:
        cluster = self.get_cluster()
        if not cluster:
            return False
        path = cluster.path / "cluster.ini"
        try:
            stat = path.stat()
            key = (str(path), stat.st_mtime_ns, stat.st_size)
        except OSError:
            return False
        if key != self._lan_only_cache_key:
            try:
                config = load_cluster_config(cluster.path)
                value = bool(config.network.get("lan_only_cluster", False))
            except (OSError, ValueError):
                value = False
            self._lan_only_cache_key = key
            self._lan_only_cache_value = value
        return self._lan_only_cache_value

    def _refresh_lan_status(self) -> None:
        ready = self._master_ready()
        key = "ready" if ready else "not_ready"
        if key == self._lan_status_key:
            return
        self._lan_status_key = key
        if ready:
            self._lan_row.set_status(f"● {t('local.connect_ready')}", theme.hex("SUCCESS"))
        else:
            self._lan_row.set_status(f"● {t('local.connect_not_ready')}", theme.hex("TEXT_MUTED"), t("local.lan_not_ready_reason"))

    def _refresh_public_status(self, ip_available=None) -> None:
        if ip_available is None:
            ip_available = self._public_code is not None
        if self._lan_only_cluster():
            key = "lan_only"
        elif not ip_available or self._public_code is None:
            key = "noip"
        elif self._public_proxy_suspected:
            # 疑似代理优先于"未启动"提示，未启动的原因附在悬停说明里。
            key = "proxy_ready" if self._master_ready() else "proxy_nostart"
        elif not self._master_ready():
            key = "nostart"
        else:
            key = "ready"
        if key == self._public_status_key:
            return
        self._public_status_key = key
        if key.startswith("proxy_"):
            reason = t("local.public_ip_proxy_reason")
            if key == "proxy_nostart":
                reason += "\n" + t("local.lan_not_ready_reason")
            self._public_row.set_status(f"● {t('local.connect_proxy_suspected')}", theme.hex("ERROR"), reason)
        elif key == "ready":
            # 这一行只对有公网 IP（或主动开启）的用户显示，开服后照常亮绿灯；悬停说明连不上时查端口放行
            self._public_row.set_status(f"● {t('local.connect_ready')}", theme.hex("SUCCESS"),
                                        t("local.public_ready_reason"))
        elif key == "lan_only":
            self._public_row.set_status(f"● {t('local.connect_not_ready')}", theme.hex("TEXT_MUTED"), t("local.external_lan_only_reason"))
        elif key == "nostart":
            self._public_row.set_status(f"● {t('local.connect_not_ready')}", theme.hex("TEXT_MUTED"), t("local.lan_not_ready_reason"))
        else:
            self._public_row.set_status(f"● {t('local.connect_not_ready')}", theme.hex("TEXT_MUTED"), t("local.public_ip_unavailable_reason"))

    def _apply_nat_result(self, codes, cluster_key) -> None:
        self._nat_pending_since = None
        cluster = self.get_cluster()
        if cluster_key != (str(cluster.path) if cluster else None) or self._connect_row.isHidden():
            return  # 同 _apply_public_result，页面不在前台时也要填上
        mapped = codes is not None
        self._nat_retry_due = None
        self._nat_state = "ok" if mapped else "nomap"
        self._update_remote_rows()
        self._nat_code = codes[0] if codes else None
        self._nat_row.set_value(codes[1], codes[0]) if codes else self._nat_row.set_value(t("local.nat_not_mapped_short"))
        if not mapped:
            self._nat_status_key = "nomap"
            self._nat_row.set_status(f"● {t('local.connect_not_ready')}", theme.hex("TEXT_MUTED"), t("local.nat_not_mapped"))
        elif self._lan_only_cluster():
            self._nat_status_key = "lan_only"
            self._nat_row.set_status(f"● {t('local.connect_not_ready')}", theme.hex("TEXT_MUTED"), t("local.external_lan_only_reason"))
        elif not self._master_ready():
            self._nat_status_key = "nostart"
            self._nat_row.set_status(f"● {t('local.connect_not_ready')}", theme.hex("TEXT_MUTED"), t("local.lan_not_ready_reason"))
        elif not self.ctx.frpc_ready(cluster):
            self._nat_status_key = "nofrpc"
            self._nat_row.set_status(f"● {t('local.connect_not_ready')}", theme.hex("TEXT_MUTED"), t("local.nat_frpc_not_ready_reason"))
        else:
            self._nat_status_key = "ready"
            self._nat_row.set_status(f"● {t('local.connect_ready')}", theme.hex("SUCCESS"))

    def _refresh_nat_status(self) -> None:
        if self._nat_code is None:
            return
        cluster = self.get_cluster()
        if self._lan_only_cluster():
            key = "lan_only"
        elif not self._master_ready():
            key = "nostart"
        elif not self.ctx.frpc_ready(cluster):
            key = "nofrpc"
        else:
            key = "ready"
        if key == self._nat_status_key:
            return
        self._nat_status_key = key
        if key == "lan_only":
            self._nat_row.set_status(f"● {t('local.connect_not_ready')}", theme.hex("TEXT_MUTED"), t("local.external_lan_only_reason"))
        elif key == "nostart":
            self._nat_row.set_status(f"● {t('local.connect_not_ready')}", theme.hex("TEXT_MUTED"), t("local.lan_not_ready_reason"))
        elif key == "nofrpc":
            self._nat_row.set_status(f"● {t('local.connect_not_ready')}", theme.hex("TEXT_MUTED"), t("local.nat_frpc_not_ready_reason"))
        else:
            self._nat_row.set_status(f"● {t('local.connect_ready')}", theme.hex("SUCCESS"))

    def _check_connect_fetch_timeouts(self) -> None:
        now = time.monotonic()
        if (self._public_pending_since is not None and not self._public_timed_out
                and now - self._public_pending_since >= _PUBLIC_CONNECT_TIMEOUT_S):
            self._public_timed_out = True
            self._connect_failed("public")
        if (self._nat_pending_since is not None and not self._nat_timed_out
                and now - self._nat_pending_since >= _NAT_CONNECT_TIMEOUT_S):
            self._nat_timed_out = True
            self._connect_failed("nat")

    # ── 按钮状态 ────────────────────────────────────────────────────────
    def _other_cluster_running(self, cluster) -> bool:
        if not cluster:
            return False
        return any(p.cluster_path != cluster.path for p in self.manager.running())

    def _update_start_lock_state(self, cluster) -> None:
        if not cluster or not _can_launch(cluster):
            self._other_running_banner.set_text("")
            return
        if cluster.platform == Platform.WEGAME:
            self._other_running_banner.set_text("")
            return
        other = self._other_cluster_running(cluster)
        if other:
            running_names = sorted({p.cluster_name for p in self.manager.running() if p.cluster_path != cluster.path})
            self._other_running_banner.set_text(t("local.other_cluster_running_hint", clusters="、".join(running_names)))
        else:
            self._other_running_banner.set_text("")

        def shard_running(s):
            proc = self.manager.get(cluster.path, s.name)
            return proc is not None and proc.status in RUNNING_LIKE

        all_running = bool(cluster.shards) and all(
            shard_running(s) or (str(cluster.path), s.name) in self._launching_keys for s in cluster.shards)
        restart_pending = any((str(cluster.path), shard.name) in self._restarting_keys for shard in cluster.shards)
        block_reason = self._start_block_reason(cluster)
        _set_button_state(self._start_all_btn, not (all_running or restart_pending or block_reason), block_reason)

    def _start_block_reason(self, cluster) -> str:
        """Steam 存档现在不能启动的原因（启动按钮置灰并放进悬停提示），可以启动返回空串。
        WeGame 存档不用这里的开服程序，另有限制。"""
        if cluster is None or cluster.platform != Platform.STEAM:
            return ""
        if self._runtime is None:
            return t("local.start_no_runtime")
        if self._steamcmd_update_running():
            return t("local.steamcmd_update_blocks_start")
        return ""

    def _update_main_button_variants(self, cluster) -> None:
        """每块只留一个实心主按钮：当前存档有世界在运行时是「全部停止」，否则是「全部启动」。"""
        running = cluster is not None and any(str(p.cluster_path) == str(cluster.path)
                                              for p in self.manager.running())
        for button, primary in ((self._start_all_btn, not running), (self._stop_all_btn, running)):
            variant = "primary" if primary else "secondary"
            if button.property("variant") != variant:
                dialogs.style_button(button, variant)

    def _update_stop_all_btn_state(self, cluster) -> None:
        if not cluster or not _can_launch(cluster):
            self._stop_all_btn.setEnabled(False)
            return
        if any((str(cluster.path), shard.name) in self._restarting_keys for shard in cluster.shards):
            self._stop_all_btn.setEnabled(False)
            return
        self._stop_all_btn.setEnabled(any(p.cluster_path == cluster.path for p in self.manager.running()))

    def _update_restart_all_btn_state(self, cluster) -> None:
        if not cluster or not _can_launch(cluster) or cluster.platform == Platform.WEGAME:
            self._restart_all_btn.setEnabled(False)
            return
        procs = [self.manager.get(cluster.path, shard.name) for shard in cluster.shards]
        has_running = any(proc is not None and proc.status == ServerStatus.RUNNING for proc in procs)
        has_transition = any(proc is not None and proc.status in (ServerStatus.STARTING, ServerStatus.STOPPING) for proc in procs)
        has_pending = any((str(cluster.path), shard.name) in self._restarting_keys for shard in cluster.shards)
        self._restart_all_btn.setEnabled(has_running and not has_transition and not has_pending)

    def _update_logs_btn_state(self, cluster) -> None:
        self._logs_btn.setText(t("local.get_logs_busy" if self._logs_busy else "local.get_logs_btn"))
        if self._logs_busy or not cluster or not _can_launch(cluster):
            self._logs_btn.setEnabled(False)
            return
        has_logs = any((Path(shard.path) / "server_log.txt").is_file() for shard in cluster.shards)
        has_logs = has_logs or any(p.cluster_path == cluster.path for p in self.manager.running())
        self._logs_btn.setEnabled(has_logs)

    def _run_network_check(self) -> None:
        """网络体检：后台测 Klei 服务和当前存档的穿透节点，结果显示在日志窗口并保存给日志包。
        测完前随时能停：点「停止体检」或关掉窗口即停止，半截结果不保存，不覆盖上次完整的体检报告。"""
        cluster = self.get_cluster()
        nodes = self.ctx.tunnel_check_targets(cluster) if cluster and _can_launch(cluster) else []
        self._net_check_btn.setEnabled(False)
        cancel = threading.Event()

        def stop() -> None:
            cancel.set()
            self._net_check_btn.setEnabled(True)
            dialog.close()

        dialog = dialogs.LogDialog(self.window(), t("local.net_check_title"), closable=True,
                                   on_cancel=stop, cancel_text=t("local.net_check_stop_btn"))
        dialog.enable_copy_image()  # 测完可以复制成图片直接发群里
        dialogs.fit_to_screen(dialog, dialogs.DIALOG_WIDTHS["lg"], 620)
        dialog.append(t("local.net_check_running"), "note")
        dialog.show()

        def work(emit):
            # 每个目标测完就打印一行，测完再在末尾给结论；保存给日志包的仍是完整报告
            results = network_check.run_check(nodes, on_progress=lambda text, ok: emit((text, ok)), cancel=cancel)
            if results is None:
                return None
            network_check.save_report(network_check.format_report(results))
            return network_check.conclusions(results), bool(network_check.problems(results))

        def on_line(item) -> None:
            if cancel.is_set():
                return
            text, ok = item
            # 轮次是小标题；成功的明细用浅色，失败的标红
            dialog.append(text, "section" if ok is None else "note" if ok else "result_warning")

        def done(result) -> None:
            if cancel.is_set() or result is None:
                return
            conclusions, has_problem = result
            self._net_check_btn.setEnabled(True)
            dialog.append("")
            dialog.append(t("netcheck.report_conclusion"), "section")
            for line in conclusions:
                dialog.append("- " + line, "result_warning" if has_problem else "result_success")
            dialog.append("")
            dialog.append(t("local.net_check_saved"), "note")
            dialog.finish()

        def error(exc: Exception) -> None:
            if cancel.is_set():
                return
            self._net_check_btn.setEnabled(True)
            dialog.append(t("local.net_check_failed", error=str(exc)), "result_error")
            dialog.finish()

        run_async_with_log(work, on_line, done, error)

    def _log_bundle_status_lines(self, cluster) -> list[str]:
        """打包时主页上的状态：各世界运行状态和三行连接代码，群里排查时不用再要截图。"""
        states = []
        for shard in cluster.shards:
            proc = self.manager.get(cluster.path, shard.name)
            states.append(f"{shard.name}={proc.status.value if proc is not None else 'stopped'}")
        lines = [f"世界状态：{'、'.join(states) or '无'}"]
        if not self._connect_row.isHidden():
            lines += ["主页连接代码（打包时界面显示，密码已打码，公网地址不写出）：",
                      "  " + self._lan_row.bundle_line()]
            if self._public_row.isHidden():
                lines.append("  公网直连：未显示（本机出口不是公网地址，设置里也没有开启）")
            else:
                lines.append("  " + self._public_row.bundle_line(include_value=False))
            if not self._nat_row.isHidden():  # 公网直连那行在显示、又没开映射时这行不显示
                lines.append("  " + self._nat_row.bundle_line())
            lines.append("  " + self.ctx.netbridge_host.bundle_line(cluster))  # 好友直连页的状态，不写房间码
        return lines

    def _get_logs(self) -> None:
        cluster = self.get_cluster()
        if self._logs_busy or not cluster or not _can_launch(cluster):
            return
        self._logs_busy = True
        self._update_logs_btn_state(cluster)
        shard_names = [s.name for s in cluster.shards]
        # 映射归属要问穿透页的控件状态，在界面线程算好
        nat_owners = {s.name: self.ctx.mapping_owner(cluster, s) for s in cluster.shards}
        status_lines = self._log_bundle_status_lines(cluster)
        sound_data = self._sound_check_input(cluster)

        def work():
            if sound_data is not None:
                try:
                    report = _analyze_sounds(cluster.path, *sound_data[1:])
                    status_lines.extend(sound_limit.log_bundle_lines(report, sound_limit.recent_client_heap_crashes()))
                except Exception as exc:  # noqa: BLE001 单项信息失败不能让整个日志包生成失败
                    status_lines.append(f"Mod 音效：统计失败（{type(exc).__name__}）")
            zip_path = create_log_bundle(cluster.path, shard_names, nat_owners=nat_owners,
                                         status_lines=status_lines)
            return zip_path, copy_file_to_clipboard(zip_path)

        def done(result) -> None:
            zip_path, copied = result
            self._logs_busy = False
            self._update_logs_btn_state(self.get_cluster())
            if copied:
                dialogs.show_file_location(self.window(), t("local.logs_bundle_title"), zip_path,
                                            t("local.logs_bundle_title"), t("local.logs_bundle_copied"),
                                            emphasize_message=True)
            else:
                self._copy_to_clipboard(str(zip_path))
                dialogs.show_warning(self.window(), t("local.logs_bundle_title"),
                                      t("local.logs_bundle_path_copied", path=str(zip_path)))

        def error(exc: Exception) -> None:
            self._logs_busy = False
            self._update_logs_btn_state(self.get_cluster())
            dialogs.show_error(self.window(), t("local.logs_bundle_title"), t("local.logs_bundle_failed", error=str(exc)))

        run_async(work, done, error)

    # ── 本地存档：诊断上次运行 ──────────────────────────────────────────
    def _update_diag_btn_state(self, cluster) -> None:
        is_local = bool(cluster and cluster.source == SaveSource.LOCAL)
        self._diag_btn.setVisible(is_local)
        self._diag_btn.setText(t("local.diag_last_run_busy" if self._diag_busy else "local.diag_last_run_btn"))
        self._diag_btn.setEnabled(is_local and not self._diag_busy and any(
            (Path(shard.path) / "server_log.txt").is_file() for shard in cluster.shards))

    def _diagnose_last_run(self) -> None:
        cluster = self.get_cluster()
        if self._diag_busy or not cluster or cluster.source != SaveSource.LOCAL:
            return
        from dstools.features.local_service.local_save_diagnostics import analyze_local_save

        self._diag_busy = True
        self._update_diag_btn_state(cluster)

        def finish() -> None:
            self._diag_busy = False
            self._update_diag_btn_state(self.get_cluster())

        def done(runs) -> None:
            finish()
            if self._diag_dialog is None:
                self._diag_dialog = DiagnosticDetailDialog(self.window())
            self._diag_dialog.show_detail(
                f"{t('local.diag_last_run_title')} - {cluster.name}", _last_run_text(runs))

        def error(exc: Exception) -> None:
            finish()
            dialogs.show_error(self.window(), t("local.diag_last_run_title"),
                               t("local.diag_last_run_failed", error=f"{type(exc).__name__}: {exc}"), exc=exc)

        run_async(lambda: analyze_local_save(cluster), done, error)

    # ── 本地存档：游戏里开的存档实时诊断 ────────────────────────────────
    def _add_hosted_tab(self, pane: HostedLogPane) -> None:
        self._console_tabs.add_console_tab(pane, t("local.hosted_tab_title", shard=pane.proc.shard_name))

    def _on_hosted_log(self, event) -> None:
        """实时监视读到的日志事件：建/更新游戏里开的世界的只读日志页。"""
        key = event.log_key
        pane = self._hosted_panes.get(key)
        if event.kind == "attached":
            if pane is None:
                pane = HostedLogPane(event.cluster.path, event.run.shard_name, event.run.log_path,
                                     lambda k=key: self._close_hosted_pane(k))
                self._hosted_panes[key] = pane
                pane.append_lines(event.lines)
                current = self.get_cluster()
                if current is not None and str(current.path) == str(event.cluster.path):
                    self._add_hosted_tab(pane)
                    self._update_console_panel_visibility()
            else:
                # 停止后又开了这个存档：接着显示新一次运行
                pane.mark_restarted()
                pane.append_lines(event.lines)
        elif pane is None:
            return  # 用户关掉了这个页
        elif event.kind == "lines":
            pane.append_lines(event.lines)
        elif event.kind == "started" and event.restart:
            pane.mark_restarted()
        elif event.kind == "detached":
            pane.set_running(False)

    def _close_hosted_pane(self, key: str) -> None:
        pane = self._hosted_panes.pop(key, None)
        if pane is None:
            return
        index = self._console_tabs.indexOf(pane)
        if index >= 0:
            self._console_tabs.removeTab(index)
        pane.setParent(None)
        pane.deleteLater()
        self._update_console_panel_visibility()

    def _refresh_live_diag_banner(self) -> None:
        self._live_diag_banner.set_text(self._local_save_watch.banner_text())

    def _show_live_diag(self) -> None:
        watch = self._local_save_watch
        key = watch.latest_key
        if key is None or key not in watch.findings:
            return
        name, runs = watch.findings[key]
        if self._diag_dialog is None:
            self._diag_dialog = DiagnosticDetailDialog(self.window())
        self._diag_dialog.show_detail(
            t("local.live_diag_title", name=name), _last_run_text(runs, note=t("local.live_diag_note")),
            [(t("local.live_diag_clear_btn"), lambda: watch.clear(key))])


    def _maybe_periodic_backup(self) -> None:
        if not get_backup_auto_enabled():
            return
        interval_s = get_backup_interval_minutes() * 60
        now = time.monotonic()
        running_paths = {str(p.cluster_path) for p in self.manager.running() if p.status == ServerStatus.RUNNING}
        for key in list(self._last_auto_backup_ts):
            if key not in running_paths:
                del self._last_auto_backup_ts[key]
        for path_str in running_paths:
            last = self._last_auto_backup_ts.get(path_str)
            if last is None:
                self._last_auto_backup_ts[path_str] = now
                continue
            if now - last >= interval_s:
                self._last_auto_backup_ts[path_str] = now

                def work(path=Path(path_str)):
                    # 存档没变（没人在线时世界暂停不存盘等）就不备份，免得重复的备份把有用的旧备份挤掉
                    if changed_since_last_backup(path):
                        create_backup(path)

                # 压缩整个存档要一两秒，放后台，免得界面定时卡顿
                run_async(work, lambda _result: None, lambda _exc: None)

    def _state_signature(self, cluster) -> tuple:
        """影响按钮和横幅的进程状态摘要：与上次不同就立即走一遍慢速刷新。"""
        procs = tuple(sorted((str(p.cluster_path), p.shard_name, p.status.value, p.world_ready)
                             for p in self.manager.running()))
        return (str(cluster.path) if cluster else None, procs, self._luajit_busy, self._steam_update_running,
                frozenset(self._launching_keys), frozenset(self._restarting_keys), self.window().isVisible())

    def _poll(self) -> None:
        """快路径每次都跑（控制台输出、自动重启、直连状态）；其余状态每秒刷新一次或在进程状态变化时刷新。"""
        try:
            window = self.window()
            hidden = not window.isVisible() or window.isMinimized()
            interval = _POLL_HIDDEN_MS if hidden else _POLL_MS
            if self._poll_timer.interval() != interval:
                self._poll_timer.setInterval(interval)
            for pane in self._console_panes.values():
                pane.pump()
            cluster = self.get_cluster()
            self._auto_restart.poll()
            if cluster is not None and cluster.platform != Platform.WEGAME:
                # 倒计时按秒走，放在快路径免得跳数；文字没变不写入
                banner_text = self._auto_restart.banner_text(cluster)
                if banner_text != self._auto_restart_banner.text():
                    self._auto_restart_banner.set_text(banner_text)
            if self._connect_row.isVisible():
                self._refresh_lan_status()
                self._refresh_public_status()
                self._refresh_nat_status()
                self._check_connect_fetch_timeouts()
                self._tick_connect_retries()
            signature = self._state_signature(cluster)
            now = time.monotonic()
            if signature == self._poll_signature and now - self._slow_poll_at < _SLOW_POLL_S:
                return
            self._poll_signature = signature
            self._slow_poll_at = now
            self._slow_poll(cluster)
        except Exception:
            import traceback
            traceback.print_exc()

    def _slow_poll(self, cluster) -> None:
        self._refresh_steam_remote_build_async()
        for row in self._shard_rows.values():
            row.update_state()
        self._update_start_lock_state(cluster)
        self._update_runtime_btns_state(cluster)
        self._update_stop_all_btn_state(cluster)
        self._update_main_button_variants(cluster)
        self._update_restart_all_btn_state(cluster)
        self._update_logs_btn_state(cluster)
        # 没运行过的本地存档在游戏里开过之后才有日志，选中期间也要跟着变成可点
        self._update_diag_btn_state(cluster)
        self._update_luajit_row(cluster)
        self.ctx.poll_lobby_accel()
        self._maybe_periodic_backup()
        self._update_watch.poll()
        self._hang_monitor.poll()
        self._local_save_watch.poll()
        # 有专服在运行时阻止电脑自动睡眠（状态没变时不调用系统）
        set_keep_awake(get_keep_awake_enabled() and bool(self.manager.running()))

    def resume_after_boot(self) -> None:
        """开机自动启动（命令行带 --autostart）后恢复上次在运行、且没被用户手动停止的服务器，全程不弹窗。"""
        if get_autostart_enabled():
            self._resume_shards(get_resume_shards(), "resume")
        else:
            self._auto_restart.log_resume("开机恢复", "带 --autostart 启动，但「开机自动启动」已关闭，不恢复开服")

    def resume_after_restart(self, resume: dict[str, list[str]]) -> None:
        """程序自更新或重启后，拉回重启前为此停掉的服务器（app_settings.take_restart_resume），全程不弹窗。"""
        self._resume_shards(resume, "resume_restart")

    def resume_after_launch(self) -> None:
        """普通打开软件（非开机自动启动）时恢复上次关闭的服务器：状态栏倒计时结束后由主窗口调用。"""
        if get_launch_resume_enabled():
            self._resume_shards(get_resume_shards(), "resume_launch")
        else:
            self._auto_restart.log_resume("启动恢复", "倒计时期间关闭了「打开软件时恢复上次的服务器」，不恢复开服")

    def cancel_launch_resume(self) -> None:
        """用户在状态栏倒计时里点了「取消」：等同把这些世界手动停止，之后开机或再打开软件也不再恢复。"""
        resume = get_resume_shards()
        forget_resume_shards([(key, name) for key, names in resume.items() for name in names])
        self._auto_restart.log_resume("启动恢复", "用户在倒计时中取消了恢复，已清空待恢复的世界")

    def auto_start_pending(self, cluster) -> bool:
        """这个存档马上可能被无人值守流程拉起：崩溃/更新重启在排队或等令牌，或打开软件时恢复正在倒计时。
        回档窗口据此不让停服回档，免得移动快照文件时专服刚好启动。"""
        if self._auto_restart.busy(cluster):
            return True
        pending = getattr(self.window(), "launch_resume_pending", None)
        return bool(pending and pending()
                    and any(c.path == cluster.path for c in self.resumable_clusters(get_resume_shards())))

    def resumable_clusters(self, resume: dict[str, list[str]]) -> list:
        """记下的世界里能自动恢复的存档：Steam 服务器存档（本地存档、WeGame、已删除的不恢复）。"""
        return [cluster for cluster in self.ctx.env.clusters
                if resume.get(str(cluster.path)) and cluster.platform == Platform.STEAM
                and cluster.source == SaveSource.SERVER]

    def _resume_shards(self, resume: dict[str, list[str]], kind: str) -> None:
        # 不恢复的原因都写进 auto_restart.log：用户反馈"软件起来了、存档没起来"时据此判断是哪种情况
        label = {"resume": "开机恢复", "resume_restart": "重启恢复", "resume_launch": "启动恢复"}[kind]
        if not resume:
            self._auto_restart.log_resume(
                label, "没有要恢复的世界（上次的世界都已手动停止、退出程序时选了一并关闭，或还没开过服）")
            return
        found: set[str] = set()
        for cluster in self.ctx.env.clusters:
            key = str(cluster.path)
            names = resume.get(key)
            if not names:
                continue
            found.add(key)
            # 本地存档手动启动前要同步存档，不适合无人值守；WeGame 不支持直接启动专服。只恢复 Steam 服务器存档
            if cluster.platform != Platform.STEAM:
                self._auto_restart.log_resume(label, f"跳过 {cluster.name}：WeGame 存档不支持自动开服（{key}）")
            elif cluster.source != SaveSource.SERVER:
                self._auto_restart.log_resume(label, f"跳过 {cluster.name}：本地存档不支持自动开服，只恢复服务器存档（{key}）")
            else:
                self._auto_restart.start_resume(cluster, names, kind)
        for key in sorted(set(resume) - found):
            self._auto_restart.log_resume(label, f"找不到存档，跳过：{key}（已删除、改名，或存档根目录变了）")

    def retranslate(self) -> None:
        self.on_cluster_changed(self.get_cluster())
        self._set_advanced_open(self._extra_box.isVisibleTo(self))  # 带箭头的文字不在对照表里
