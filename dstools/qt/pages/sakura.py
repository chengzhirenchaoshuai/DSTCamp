"""内网穿透页：樱花映射（SakuraFrp 开放 API，本文件）、Lolia（qt/tunnel/lolia_panel.py）、自建节点（qt/tunnel/selfhost_panel.py，含大厅加速）。

跨页钩子（AppContext.mapping_owner / ensure_lobby_accel 等）在这里接管。
"""

import json
import threading
import time
import webbrowser
from collections import deque
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QStackedWidget,
    QVBoxLayout, QWidget,
)

from dstools.features.cluster_config.config_manager import (
    ServerIniDamagedError, get_cluster_option, get_shard_option, load_cluster_config, load_shard_config,
    set_server_port,
)
from dstools.features.local_service.shard_helpers import RUNNING_LIKE
from dstools.features.sakura import api as sakura_frp
from dstools.features.sakura.frpc import FrpcManager, FrpcStatus
from dstools.features.sakura.frpc_recovery import SAKURA_FRPC_ARCHIVE, SakuraFrpcHealth, inspect_sakura_frpc
from dstools.i18n import t
from dstools.features.local_service.local_save_launch import can_host
from dstools.qt import dialogs
from dstools.qt.pages.base import Page
from dstools.qt.tunnel.lolia_panel import LoliaPanel
from dstools.qt.tunnel.node_picker import NodePickerDialog, sakura_choices, sakura_rows
from dstools.qt.tunnel.selfhost_panel import SelfHostPanel
from dstools.qt.tunnel.switch_notice import show_switch_done
from dstools.qt.theme import theme
from dstools.qt.threads import post_to_ui, run_async
from dstools.qt.tool_download import download_tool_with_dialog
from dstools.qt.widgets import AutoHideLabel, Card, PillTabBar, VScrollArea, clear_layout, section_card
from dstools.shared import app_settings, frpc_diagnosis, host_resolve, tool_store
from dstools.qt.tunnel.lan_mapping_guard import ensure_lan_free_for_mapping, ensure_no_other_mapping, remote_failure_item
from dstools.shared.frpc_restart import FrpcRestartPolicy
from dstools.shared.server_ports import stable_path_key
from dstools.shared.token_manager import mask_token

_FALLBACK_MAX_TUNNELS = 2
_SUB_TAB_KEYS = ["sakura", "lolia", "selfhost"]  # 子页签顺序，同时是 nat_sub_tab 的取值
_FRPC_DATA_NAME = "frpc_config"
_ONLINE_REFRESH_DELAY_MS = 5000  # 停掉 frpc 后等樱花后台更新隧道在线状态再刷新


def _format_bytes_adaptive(num_bytes: float) -> str:
    kib = num_bytes / 1024
    if kib < 1024:
        return f"{kib:.2f} KiB"
    mib = kib / 1024
    if mib < 1024:
        return f"{mib:.2f} MiB"
    return f"{mib / 1024:.2f} GiB"


def _api_error_text(exc: Exception) -> str:
    """樱花 API 报错文案。5xx 时樱花返回的说明可能很误导（实测服务端故障时建隧道报"本地 IP 输入有误"，
    而 IP 是程序自动填的 127.0.0.1），补一句说明是樱花服务器的问题。"""
    if isinstance(exc, ServerIniDamagedError):
        return str(exc)  # 本地配置文件的问题，不是樱花 API 出错
    text = t("sakura.api_error", detail=str(exc))
    status = getattr(exc, "status", None)
    if isinstance(status, int) and status >= 500:
        text += t("sakura.api_server_error_hint")
    return text


def _frpc_pointer_path(cluster_path, shard_name, app_env):
    """本地隧道 ID 指针文件路径（不是完整 frpc 配置，见 dedicated_server 同类说明）。"""
    from dstools.shared.resource_paths import data_dir
    root = data_dir(_FRPC_DATA_NAME, legacy_cache_name=_FRPC_DATA_NAME)
    current = root / f"{cluster_path.name}__{stable_path_key(cluster_path)}__{shard_name}.txt"
    if current.exists():
        return current
    legacy = root / f"{cluster_path.name}__{shard_name}.txt"
    if not legacy.exists():
        return current
    matches = [c for c in app_env.clusters if c.path.name == cluster_path.name
               and any(s.name == shard_name for s in c.shards)]
    if len(matches) == 1 and str(matches[0].path) == str(cluster_path):
        try:
            legacy.replace(current)
        except OSError:
            return legacy
    return current


# ── 选用的已有隧道 ─────────────────────────────────────────────────────
# 用户在樱花后台自己建的隧道也可以给世界用，一个世界还可以挂多条（如 VIP 与普通节点各一条，
# 玩家任选一个节点进）。樱花开放 API 改不了隧道名（/tunnel/edit 只收 note/local_ip/local_port/extra，
# 见 natfrp/api 的 openapi.yaml），所以它们不会叫 DSTCamp 的规则名，只能靠 ID 指针认出来；
# 关闭映射或删存档时不删除，只把本地地址改回原样。原本地地址记在指针旁边。
# 指针内容是逗号分隔的隧道 ID，第一个为主隧道（界面显示与复制直连代码用它）。

def _adopted_marker_path(pointer_path: Path) -> Path:
    return pointer_path.with_name(pointer_path.stem + ".adopted.json")


def _pointer_ids(pointer_path: Path) -> list[int]:
    """指针里记录的隧道 ID，第一个为主隧道；没有指针或读不出时为空。"""
    try:
        text = pointer_path.read_text(encoding="utf-8")
    except OSError:
        return []
    return [int(part) for part in (p.strip() for p in text.split(",")) if part.isdigit()]


def _read_adopted(pointer_path: Path) -> list[dict]:
    """选用记录 [{id, local_ip, local_port}]；没有选用的隧道或读不出时为空。"""
    try:
        data = json.loads(_adopted_marker_path(pointer_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = data.get("tunnels") if isinstance(data, dict) else None
    return [x for x in items or [] if isinstance(x, dict) and str(x.get("id", "")).isdigit()]


def _write_adopted(pointer_path: Path, originals: list[dict]) -> None:
    _adopted_marker_path(pointer_path).write_text(
        json.dumps({"tunnels": originals}, ensure_ascii=False), encoding="utf-8")


def _restore_adopted(token: str, original: dict) -> None:
    """把选用的已有隧道的本地地址改回选用前的样子（失败时抛 SakuraApiError）。"""
    fields = {}
    if original.get("local_ip"):
        fields["local_ip"] = str(original["local_ip"])
    if str(original.get("local_port", "")).isdigit():
        fields["local_port"] = int(original["local_port"])
    if fields:
        sakura_frp.edit_tunnel(token, int(original["id"]), **fields)


def _restore_failed_text(original: dict, error) -> str:
    """改不回原本地地址时的说明，写出原地址：失败后选用记录照样删掉，用户只能照这条提示手动改回。"""
    address = f"{original.get('local_ip') or '?'}:{original.get('local_port') or '?'}"
    return t("sakura.restore_adopted_failed", id=original["id"], error=error, address=address)


def candidate_tunnel(tunnel: dict) -> bool:
    """开启窗口里列出的已有隧道：UDP、未被封禁。在线的也列出但不能勾，让用户知道它为什么用不了。"""
    return tunnel.get("type") == "udp" and tunnel.get("status") != 2


def adoptable_tunnel(tunnel: dict) -> bool:
    """可以选给世界用的已有隧道：在列出的基础上当前不在线（在线说明别处的 frpc 正在用它）。"""
    return candidate_tunnel(tunnel) and not tunnel.get("online")


def _tunnel_by_id(tunnels: list[dict], tunnel_id) -> dict | None:
    return next((item for item in tunnels if str(item.get("id", "")) == str(tunnel_id)), None)


def find_mapped_tunnel(tunnels: list[dict], cluster, shard, app_env) -> dict | None:
    """这个世界对应的（主）隧道：先按 DSTCamp 命名规则找，找不到再按本地记录的隧道 ID 找（选用的已有隧道只能这样认）。"""
    same_name = [c for c in app_env.clusters if c.source == cluster.source and c.platform == cluster.platform
                 and c.path.name == cluster.path.name]
    tunnel = sakura_frp.find_dstcamp_tunnel(
        tunnels, cluster.path.name, shard.name, cluster.source.value, cluster.platform.value,
        cluster_identity=stable_path_key(cluster.path), allow_legacy=len(same_name) == 1)
    if tunnel:
        return tunnel
    ids = _pointer_ids(_frpc_pointer_path(cluster.path, shard.name, app_env))
    return _tunnel_by_id(tunnels, ids[0]) if ids else None


def _preselect_shards(shards, tunnels: list[dict]) -> dict[int, str]:
    """开启时预先勾上的隧道 {隧道 ID: 世界名}：本地端口正指向该世界（等于它当前的 server_port）的，
    认出用户已为它建的隧道（可能有多条，如 VIP + 普通）。同一世界的隧道远程端口必须相同：
    都相同就全勾；不同就只勾远程端口等于世界端口的；还分不出来就不勾，交给用户选。"""
    result: dict[int, str] = {}
    for shard in shards:
        port = str(get_shard_option(load_shard_config(shard.path), "NETWORK", "server_port"))
        pointing = [x for x in tunnels if str(x.get("local_port")) == port]
        if len({str(x.get("remote")) for x in pointing}) > 1:
            pointing = [x for x in pointing if str(x.get("remote")) == port]
        result.update({int(x["id"]): shard.name for x in pointing})
    return result


def mapped_extra_tunnels(tunnels: list[dict], cluster, shard, app_env) -> list[dict]:
    """同一世界挂着的其余隧道（指针里第二个起），账号里已不存在的跳过。"""
    ids = _pointer_ids(_frpc_pointer_path(cluster.path, shard.name, app_env))
    return [x for x in (_tunnel_by_id(tunnels, i) for i in ids[1:]) if x is not None]


class _FrpcRecoveryDialog(dialogs.Dialog):
    """樱花 frpc 缺失/被隔离时的人工恢复引导——只有这条链路会出现（自建节点用的
    是随包分发的 frpc.exe 副本，不经历这个"被杀毒软件删除"的问题）。"""

    def __init__(self, parent, initial: SakuraFrpcHealth):
        super().__init__(parent, t("sakura.frpc_recovery_title"), 640, confirm_text=t("dlg.close_btn"))
        self.restored = False
        self._health = initial
        self._message = self.text_label("")
        self.body.addWidget(self._message)
        self._path_label = self.text_label("", muted=True, size_key="FONT_SIZE_SM")
        self.body.addWidget(self._path_label)
        self._status_label = self.text_label("")
        self.body.addWidget(self._status_label)
        row = QHBoxLayout()
        open_security = dialogs.style_button(QPushButton(t("sakura.frpc_recovery_open_security")), "secondary")
        open_security.clicked.connect(self._open_security)
        open_folder = dialogs.style_button(QPushButton(t("sakura.frpc_recovery_open_folder")), "secondary")
        open_folder.clicked.connect(self._open_folder)
        copy_path = dialogs.style_button(QPushButton(t("sakura.frpc_recovery_copy_path")), "secondary")
        copy_path.clicked.connect(self._copy_path)
        recheck = QPushButton(t("sakura.frpc_recovery_recheck"))
        recheck.clicked.connect(self._recheck)
        for button in (open_security, open_folder, copy_path, recheck):
            row.addWidget(button)
        self.body.addLayout(row)
        self.body.addWidget(self.add_buttons())
        self._render()

    def _render(self) -> None:
        key = {"missing": "sakura.frpc_recovery_missing", "blocked": "sakura.frpc_recovery_blocked",
               "unreadable": "sakura.frpc_recovery_unreadable", "ready": "sakura.frpc_recovery_ready",
               "not_downloaded": "sakura.frpc_recovery_not_downloaded"}[self._health.status]
        self._message.setText(t(key, error=self._health.detail))
        self._path_label.setText(str(self._health.path))
        self._status_label.setText(t("sakura.frpc_recovery_ready" if self._health.ready else "sakura.frpc_recovery_waiting"))
        self._status_label.setStyleSheet(f"color: {theme.hex('ACCENT') if self._health.ready else theme.hex('ERROR')};")

    def _open_security(self) -> None:
        import os
        import subprocess
        import sys
        if sys.platform != "win32":
            return
        try:
            os.startfile("windowsdefender:")
        except OSError:
            try:
                subprocess.Popen(["explorer.exe", "windowsdefender:"])
            except OSError:
                pass

    def _open_folder(self) -> None:
        import os
        import sys
        from dstools.shared.resource_paths import exe_dir
        folder = exe_dir()
        while not folder.exists() and folder != folder.parent:
            folder = folder.parent
        if sys.platform != "win32":
            return
        try:
            os.startfile(str(folder))
        except OSError:
            pass

    def _copy_path(self) -> None:
        QGuiApplication.clipboard().setText(str(self._health.path))

    def _recheck(self) -> None:
        self._health = inspect_sakura_frpc()
        self._render()
        if self._health.ready:
            self.restored = True
            self.accept()


class _SakuraMappingPanel(QWidget):
    """"樱花映射"子页签内容。"""

    _SHARD_ROW_PADY = 6

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.frpc = FrpcManager()
        self._current_cluster = None
        self._tunnels_by_key: dict[tuple[str, str], dict] = {}
        self._nodes: dict[str, dict] = {}
        self._node_loads: dict[int, float] = {}
        self._node_choices: list[tuple[int, dict, bool]] = []
        self._selected_node_id: int | None = None
        self._my_group_level = 0
        self._max_tunnels = _FALLBACK_MAX_TUNNELS
        self._tunnel_count = 0
        self._tunnels_exhausted = False
        self._reload_gen = 0
        self._tunnel_occupants: list[str] = []
        self._adoptable_tunnels: list[dict] = []  # 最近一次加载时列给用户选的已有隧道（含在线、不能勾的）
        self._extra_tunnels_by_key: dict[tuple[str, str], list[dict]] = {}  # 世界挂着的非主隧道
        self._any_mapped = False
        self._sync_button_tiers()
        self._offline = False  # 最近一次加载樱花接口失败，分片行按本机映射记录显示
        self._frpc_health: SakuraFrpcHealth | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 10, 0, 0)
        root.setSpacing(12)

        # ── 分区一：账户与节点（Token/节点两行用网格让标签列对齐，下面是账户数据）
        account_card, account_layout = section_card(t("sakura.section_account"))
        form = QGridLayout()
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(8)
        form.addWidget(QLabel(t("sakura.token_label")), 0, 0)
        row1 = QHBoxLayout()
        row1.setSpacing(8)
        self._token_label = QLabel()
        self._token_label.setFont(theme.font("FONT_SIZE_SM"))
        self._token_label.setStyleSheet(f"font-family: Consolas; color: {theme.hex('TEXT')};")
        row1.addWidget(self._token_label)
        change_btn = dialogs.style_button(QPushButton(t("token.change")), "secondary")
        change_btn.clicked.connect(self._change_token)
        row1.addWidget(change_btn)
        dashboard_btn = dialogs.style_button(QPushButton(t("sakura.open_dashboard_btn")), "secondary")
        dashboard_btn.clicked.connect(lambda: webbrowser.open("https://www.natfrp.com/user/"))
        row1.addWidget(dashboard_btn)
        row1.addStretch()
        form.addLayout(row1, 0, 1)

        form.addWidget(QLabel(t("sakura.node_label")), 1, 0)
        row2 = QHBoxLayout()
        row2.setSpacing(8)
        self._node_btn = dialogs.style_button(QPushButton(t("sakura.node_none_selected")), "secondary")
        self._node_btn.clicked.connect(self._open_node_picker)
        row2.addWidget(self._node_btn)
        refresh_btn = dialogs.style_button(QPushButton(t("sakura.node_refresh_btn")), "secondary")
        refresh_btn.clicked.connect(self._reload_async)
        row2.addWidget(refresh_btn)
        row2.addStretch()
        form.addLayout(row2, 1, 1)
        form.setColumnStretch(1, 1)
        account_layout.addLayout(form)

        # 账户数据跟上面的操作行之间用一条细分隔线隔开，数据列之间拉开间距。
        divider = QFrame()
        divider.setFixedHeight(1)
        divider.setStyleSheet(f"background: {theme.hex('CARD_BORDER')}; border: none;")
        account_layout.addSpacing(2)
        account_layout.addWidget(divider)
        account_grid = QGridLayout()
        account_grid.setHorizontalSpacing(36)
        account_grid.setVerticalSpacing(2)
        self._account_value_labels = []
        # 列顺序与 Lolia 映射一致：可用流量、限速、隧道（已用/上限）
        for col, key in enumerate(("sakura.account_group", "sakura.account_traffic", "sakura.account_speed",
                                    "sakura.account_tunnels_usage")):
            header = QLabel(t(key))
            header.setProperty("muted", True)
            header.setFont(theme.font("FONT_SIZE_SM"))
            account_grid.addWidget(header, 0, col)
            value = QLabel("--")
            value.setFont(theme.font("FONT_SIZE_MD", bold=True))
            account_grid.addWidget(value, 1, col)
            self._account_value_labels.append(value)
        account_grid.setColumnStretch(4, 1)
        account_layout.addLayout(account_grid)

        self._recent_traffic_label = QLabel("")
        self._recent_traffic_label.setProperty("muted", True)
        self._recent_traffic_label.setFont(theme.font("FONT_SIZE_SM"))
        account_layout.addWidget(self._recent_traffic_label)
        root.addWidget(account_card)

        # ── 分区二：世界映射（分片列表 + 开启/关闭 + frpc 状态）
        shards_card, shards_layout = section_card(t("sakura.section_shards"))
        self._status_label = AutoHideLabel()
        self._status_label.setStyleSheet(f"color: {theme.hex('ERROR')};")
        self._status_label.setWordWrap(True)
        shards_layout.addWidget(self._status_label)

        self._shards_grid = QGridLayout()
        self._shards_grid.setHorizontalSpacing(18)
        self._shards_grid.setVerticalSpacing(8)
        # 数据列不给拉伸因子，末尾占一个空列独得全部拉伸，避免多余宽度被平均分给各列（同 FormGrid）
        self._shards_grid.setColumnStretch(4, 1)
        shards_layout.addLayout(self._shards_grid)

        action_row = QHBoxLayout()
        action_row.setSpacing(12)
        self._action_btn = QPushButton(t("sakura.enable_btn"))
        self._action_btn.clicked.connect(self._on_action_btn)
        action_row.addWidget(self._action_btn)

        # frpc 状态和启停按钮放在"开启/关闭映射"的下一行。
        self._frpc_row = QWidget()
        frpc_outer = QVBoxLayout(self._frpc_row)
        frpc_outer.setContentsMargins(0, 0, 0, 0)
        frpc_layout = QHBoxLayout()
        frpc_layout.setSpacing(8)
        frpc_outer.addLayout(frpc_layout)
        # frpc 输出里认出的故障或它自己报的原因，直接显示（只放悬停提示、只说"退出码 1"时用户无从下手）
        self._frpc_hint_label = AutoHideLabel()
        self._frpc_hint_label.setStyleSheet(f"color: {theme.hex('ERROR')};")
        self._frpc_hint_label.setWordWrap(True)
        frpc_outer.addWidget(self._frpc_hint_label)
        self._frpc_status_label = QLabel(t("sakura.frpc_status_stopped"))
        frpc_layout.addWidget(self._frpc_status_label)
        self._frpc_toggle_btn = QPushButton(t("sakura.frpc_start_btn"))
        self._frpc_toggle_btn.clicked.connect(self._on_frpc_toggle)
        frpc_layout.addWidget(self._frpc_toggle_btn)
        frpc_layout.addStretch()
        action_row.addStretch()
        shards_layout.addSpacing(4)
        shards_layout.addLayout(action_row)
        shards_layout.addWidget(self._frpc_row)
        self._frpc_row.setVisible(False)
        self._frpc_shown_running = False
        self._frpc_tails: dict[int, deque] = {}  # id(frpc 进程) → 最近输出
        # 运行中意外退出的 frpc 自动重启：(存档路径, 世界名) → 重启计数 / (到点时刻, 已退出的进程)
        self._restart_policies: dict[tuple[str, str], FrpcRestartPolicy] = {}
        self._restart_due: dict[tuple[str, str], tuple[float, object]] = {}
        # frpc 会被本地服务器页的停服流程停掉、也可能自己退出，状态行要定时跟上实际状态
        self._frpc_timer = QTimer(self, interval=1000)
        self._frpc_timer.timeout.connect(self._tick_frpc_row)
        self._frpc_timer.start()
        root.addWidget(shards_card)
        root.addStretch()

        self._render_account_info("--", "--", "--", "--")
        self._load_token_display()

    # ── Token ───────────────────────────────────────────────────────────
    def _load_token_display(self) -> None:
        token = app_settings.get_sakura_token() or ""
        self._token_label.setText(mask_token(token) if token else t("token.empty"))

    def _change_token(self) -> None:
        dialog = dialogs.TextInputDialog(
            self.window(), t("token.change"), t("sakura.token_prompt"),
            validator=lambda v: None if sakura_frp.is_valid_token(v) else t("sakura.token_invalid_hint"),
            allow_empty=True)
        if not dialog.exec() or dialog.result_text is None:
            return
        if not dialog.result_text:
            # 留空确定 = 清除已保存的 Token（换账号、不再用樱花，或樱花接口一直报错时）
            if not app_settings.get_sakura_token():
                return
            if not dialogs.ask_yes_no(self.window(), t("sakura.token_clear_title"), t("sakura.token_clear_confirm")):
                return
        app_settings.set_sakura_token(dialog.result_text or None)
        self._load_token_display()
        self._reload_async()

    def _open_node_picker(self) -> None:
        if not self._node_choices:
            return
        dialog = NodePickerDialog(self.window(), t("sakura.node_picker_title"),
                                  sakura_choices(self._node_choices, self._node_loads),
                                  self._selected_node_id)
        if not dialog.exec() or dialog.result_id is None:
            return
        self._selected_node_id = dialog.result_id
        app_settings.set_sakura_last_node_id(dialog.result_id)
        self._update_node_display()
        self._maybe_switch_node(dialog.result_id)

    def _update_node_display(self) -> None:
        node = self._nodes.get(str(self._selected_node_id), {}) if self._selected_node_id else {}
        self._node_btn.setText(node.get("name") or t("sakura.node_none_selected"))

    # ── 生命周期 ────────────────────────────────────────────────────────
    def on_cluster_changed(self, cluster) -> None:
        self._current_cluster = cluster
        self._render_shard_placeholders()
        self._reload_async()

    # ── 后台加载 ────────────────────────────────────────────────────────
    def _reload_async(self) -> None:
        self._reload_gen += 1
        gen = self._reload_gen
        token = app_settings.get_sakura_token()
        cluster = self._current_cluster
        cluster_key = str(cluster.path) if cluster else None
        self._status_label.setText("")
        if not token:
            self._render_account_info("--", "--", "--", "--")
            self._recent_traffic_label.setText("")
            # Token 清除后本机可能还留着映射，照样列出来并允许关闭
            self._render_offline_rows(t("sakura.shard_mapped_no_token"), t("sakura.token_not_configured"))
            return

        def work():
            user_info = sakura_frp.get_user_info(token)
            nodes = sakura_frp.list_nodes(token)
            try:
                node_loads = sakura_frp.get_node_loads(token)
            except sakura_frp.SakuraApiError:
                node_loads = {}  # 负载只是参考信息，取不到不影响选节点
            tunnels = sakura_frp.list_tunnels(token)
            by_key = {}
            extras = {}  # 同一世界挂着的其余隧道（VIP + 普通节点这类）
            if can_host(cluster):
                for shard in cluster.shards:
                    tunnel = self._find_cluster_tunnel(tunnels, cluster, shard)
                    if tunnel:
                        by_key[(str(cluster.path), shard.name)] = tunnel
                        extras[(str(cluster.path), shard.name)] = mapped_extra_tunnels(
                            tunnels, cluster, shard, self.ctx.env)
            recent_bytes = 0
            now = time.time()
            cutoff = now - 7 * 86400
            for tunnel in [*by_key.values(), *(x for group in extras.values() for x in group)]:
                try:
                    history = sakura_frp.get_traffic(token, tunnel["id"])
                except sakura_frp.SakuraApiError:
                    continue
                for ts_str, val in history.items():
                    try:
                        ts = float(ts_str)
                    except (TypeError, ValueError):
                        continue
                    if ts > now * 2:
                        ts /= 1000
                    if ts >= cutoff:
                        recent_bytes += val
            occupants = []
            occupied_ids = set()
            for c in self.ctx.env.clusters:
                if not can_host(c):
                    continue
                for shard in c.shards:
                    occupant_tunnel = self._find_cluster_tunnel(tunnels, c, shard)
                    if occupant_tunnel:
                        occupants.append(f"{c.name}（{shard.name}）")
                        occupied_ids.add(occupant_tunnel.get("id"))
                    occupied_ids.update(_pointer_ids(_frpc_pointer_path(c.path, shard.name, self.ctx.env)))
            # 没被任何存档占用、可以选给世界用的已有隧道（含用户在樱花后台自己建的）
            adoptable = [x for x in tunnels if x.get("id") not in occupied_ids and candidate_tunnel(x)]
            return user_info, nodes, node_loads, by_key, extras, recent_bytes, len(tunnels), occupants, adoptable

        def done(result) -> None:
            self._apply_loaded(*result, gen, cluster_key, token)

        def error(exc: Exception) -> None:
            self._apply_error(exc, gen, cluster_key, token)

        run_async(work, done, error)

    def _reload_is_current(self, gen, cluster_key, token) -> bool:
        cluster = self._current_cluster
        return (gen == self._reload_gen and cluster_key == (str(cluster.path) if cluster else None)
                and token == (app_settings.get_sakura_token() or ""))

    def _apply_error(self, exc, gen, cluster_key, token) -> None:
        if not self._reload_is_current(gen, cluster_key, token):
            return
        self._render_account_info("--", "--", "--", "--")
        self._recent_traffic_label.setText("")
        self._status_label.setText(_api_error_text(exc))
        self._render_offline_rows()

    def _render_offline_rows(self, mapped_text: str | None = None, empty_text: str = "--") -> None:
        """樱花接口读不出来（如长时间 HTTP 500）或 Token 已清除时按本机的映射记录显示各世界，并保留「关闭映射」：
        原来分片行一直停在"加载中"、关闭按钮沿用旧状态，接口不恢复用户就关不掉映射。"""
        self._offline = True
        # 上次读到的隧道信息可能已过期，不再沿用
        self._tunnels_by_key = {}
        self._extra_tunnels_by_key = {}
        cluster = self._current_cluster
        mapped = self._mapped_shards(cluster) if cluster and cluster.shards else []
        if not mapped:
            self._any_mapped = False
            self._sync_button_tiers()
            self._frpc_row.setVisible(False)
            self._render_shard_placeholders(empty_text)
            if cluster:
                self._action_btn.setText(t("sakura.enable_btn"))
                self._action_btn.setEnabled(True)
                self._action_btn.setToolTip("")
            return
        clear_layout(self._shards_grid)
        for row, shard in enumerate(cluster.shards):
            self._shards_grid.addWidget(QLabel(shard.name), row, 0)
            if shard in mapped:
                label = QLabel(mapped_text or t("sakura.shard_mapped_offline"))
                label.setStyleSheet(f"color: {theme.hex('ACCENT')};")
            else:
                label = QLabel(t("sakura.shard_unmapped"))
                label.setProperty("muted", True)
            self._shards_grid.addWidget(label, row, 1)
        self._any_mapped = True
        self._sync_button_tiers()
        self._action_btn.setVisible(True)
        self._action_btn.setText(t("sakura.disable_btn"))
        self._action_btn.setEnabled(True)
        self._action_btn.setToolTip("")
        self._frpc_health = inspect_sakura_frpc()
        self._frpc_row.setVisible(True)
        self._refresh_frpc_row()

    def _apply_loaded(self, user_info, nodes, node_loads, by_key, extras, recent_bytes, tunnel_count, occupants,
                      adoptable, gen, cluster_key, token) -> None:
        if not self._reload_is_current(gen, cluster_key, token):
            return
        self._offline = False
        self._adoptable_tunnels = list(adoptable)
        self._extra_tunnels_by_key = extras
        self._nodes = nodes
        self._node_loads = node_loads
        self._tunnels_by_key = by_key
        self._tunnel_count = tunnel_count
        self._tunnel_occupants = list(occupants)
        self._recent_traffic_label.setText(
            t("sakura.recent_traffic", size=_format_bytes_adaptive(recent_bytes)) if by_key else "")
        self._max_tunnels = user_info.get("tunnels") or _FALLBACK_MAX_TUNNELS
        group = user_info.get("group") or {}
        self._my_group_level = group.get("level", 0)
        _today_used, remaining = (user_info.get("traffic") or [0, 0])[:2]
        self._render_account_info(group.get("name", "--"), f"{remaining / (1024 ** 3):.2f} GiB",
                                   user_info.get("speed") or "--", f"{self._tunnel_count}/{self._max_tunnels}")

        self._node_choices = sakura_rows(nodes, self._my_group_level)

        last_node_id = app_settings.get_sakura_last_node_id()
        eligible_ids = [nid for nid, _n, ok in self._node_choices if ok]
        if last_node_id in eligible_ids:
            self._selected_node_id = last_node_id
        elif self._selected_node_id not in eligible_ids:
            self._selected_node_id = eligible_ids[0] if eligible_ids else None
        self._update_node_display()
        self._render_shard_rows()

    def _render_account_info(self, *values) -> None:
        for label, value in zip(self._account_value_labels, values):
            label.setText(str(value))

    def _render_shard_placeholders(self, status_text: str | None = None) -> None:
        clear_layout(self._shards_grid)
        cluster = self._current_cluster
        text = status_text if status_text is not None else t("sakura.loading")
        if not cluster:
            self._shards_grid.addWidget(QLabel(t("local.select_cluster_first")), 0, 0)
            self._action_btn.setVisible(False)
            return
        self._action_btn.setVisible(True)
        if not cluster.shards:
            self._shards_grid.addWidget(QLabel(text), 0, 0)
            return
        for row, shard in enumerate(cluster.shards):
            self._shards_grid.addWidget(QLabel(shard.name), row, 0)
            muted = QLabel(text)
            muted.setProperty("muted", True)
            self._shards_grid.addWidget(muted, row, 1)

    @staticmethod
    def _is_master_shard(shard) -> bool:
        return load_shard_config(shard.path).shard.get("is_master", True)

    def _legacy_tunnel_name_is_unambiguous(self, cluster) -> bool:
        matches = [c for c in self.ctx.env.clusters if c.source == cluster.source and c.platform == cluster.platform
                   and c.path.name == cluster.path.name]
        return len(matches) == 1

    def _find_cluster_tunnel(self, tunnels, cluster, shard):
        return find_mapped_tunnel(tunnels, cluster, shard, self.ctx.env)

    def _render_shard_rows(self) -> None:
        clear_layout(self._shards_grid)
        cluster = self._current_cluster
        if not cluster:
            self._shards_grid.addWidget(QLabel(t("local.select_cluster_first")), 0, 0)
            self._action_btn.setVisible(False)
            return
        if not can_host(cluster):
            self._shards_grid.addWidget(QLabel(t("sakura.local_save_hint")), 0, 0)
            self._action_btn.setVisible(False)
            return
        if not cluster.shards:
            self._shards_grid.addWidget(QLabel(t("sakura.no_shards")), 0, 0)
            self._action_btn.setVisible(False)
            return
        if len(cluster.shards) > self._max_tunnels:
            label = QLabel(t("sakura.too_many_shards", count=len(cluster.shards), max=self._max_tunnels))
            label.setStyleSheet(f"color: {theme.hex('ERROR')};")
            self._shards_grid.addWidget(label, 0, 0)
            self._action_btn.setVisible(False)
            return

        any_mapped = False
        for row, shard in enumerate(cluster.shards):
            key = (str(cluster.path), shard.name)
            tunnel = self._tunnels_by_key.get(key)
            self._shards_grid.addWidget(QLabel(shard.name), row, 0)
            if tunnel:
                any_mapped = True
                remote = tunnel.get("remote", "?")
                mapped_label = QLabel(t("sakura.shard_mapped"))
                mapped_label.setStyleSheet(f"color: {theme.hex('ACCENT')};")
                self._shards_grid.addWidget(mapped_label, row, 1)
                group = [tunnel, *self._extra_tunnels_by_key.get(key, [])]
                port_text = t("sakura.port_display", remote=remote)
                if len(group) > 1:
                    port_text += t("sakura.multi_tunnel_suffix", count=len(group))
                port_label = QLabel(port_text)
                tips = []
                if len(group) > 1:
                    tips.append(t("sakura.multi_tunnel_tip", nodes="、".join(self._node_name(x) for x in group)))
                for item in group:
                    item_remote, local_port = item.get("remote", "?"), item.get("local_port", "?")
                    if str(local_port) != str(item_remote):
                        tips.append(t("sakura.port_mismatch_hint", local=local_port, remote=item_remote))
                port_label.setToolTip("\n".join(tips))
                self._shards_grid.addWidget(port_label, row, 2)
                is_master = self._is_master_shard(shard)
                copy_btn = dialogs.style_button(QPushButton(t("sakura.copy_connect_btn")), "secondary")
                copy_btn.setEnabled(is_master)
                copy_btn.clicked.connect(lambda _c=False, tuns=group: self._copy_connect_string(tuns))
                if not is_master:
                    copy_btn.setToolTip(t("sakura.copy_connect_master_only_hint"))
                self._shards_grid.addWidget(copy_btn, row, 3)
            else:
                unmapped = QLabel(t("sakura.shard_unmapped"))
                unmapped.setProperty("muted", True)
                self._shards_grid.addWidget(unmapped, row, 1)

        self._action_btn.setVisible(True)
        self._action_btn.setText(t("sakura.disable_btn") if any_mapped else t("sakura.enable_btn"))
        self._any_mapped = any_mapped
        self._sync_button_tiers()
        if any_mapped:
            self._frpc_health = inspect_sakura_frpc()
            self._frpc_row.setVisible(True)
            self._refresh_frpc_row()
        else:
            self._frpc_health = None
            self._frpc_row.setVisible(False)
        # 隧道数满了但还有能选用的已有隧道时不算用尽
        self._tunnels_exhausted = (not any_mapped and self._tunnel_count >= self._max_tunnels
                                   and not self._adoptable_tunnels)
        self._action_btn.setEnabled(not self._tunnels_exhausted)
        if self._tunnels_exhausted:
            hint = t("sakura.tunnels_exhausted_hint", max=self._max_tunnels)
            if self._tunnel_occupants:
                hint += "\n" + t("sakura.tunnels_exhausted_occupants", names="、".join(self._tunnel_occupants))
            self._action_btn.setToolTip(hint)
        else:
            self._action_btn.setToolTip("")

    def _node_name(self, tunnel: dict) -> str:
        return str(self._nodes.get(str(tunnel.get("node")), {}).get("name") or tunnel.get("node", "?"))

    def _copy_connect_string(self, tunnels: list[dict]) -> None:
        """复制直连代码；世界挂着多条隧道（多个节点）时每个节点一行、前面标节点名，发给玩家任选一个。"""
        cluster = self._current_cluster
        password = get_cluster_option(load_cluster_config(cluster.path), "NETWORK", "cluster_password") if cluster else None
        hosts = [self._nodes.get(str(tunnel.get("node")), {}).get("host", "") for tunnel in tunnels]

        def copy(resolved: list[str]) -> None:
            lines = []
            for tunnel, host in zip(tunnels, resolved):
                remote = tunnel.get("remote", "")
                code = f'c_connect("{host}", {remote}, "{password}")' if password else f'c_connect("{host}", {remote})'
                lines.append(f"{self._node_name(tunnel)}: {code}" if len(tunnels) > 1 else code)
            QGuiApplication.clipboard().setText("\n".join(lines))
            dialogs.show_toast(self.window(), t("sakura.connect_copied"))

        # 代码里直接给节点 IP：很多玩家电脑解析不了节点域名；查不到 IP 时退回域名
        run_async(lambda: [host_resolve.resolve_for_players(h) if h else h for h in hosts], copy,
                  lambda _exc: copy(hosts))

    # ── frpc 本地进程 ───────────────────────────────────────────────────
    def _mapped_shards(self, cluster):
        return [s for s in cluster.shards if self.has_active_mapping(cluster, s)]

    def has_pointer(self, cluster, shard) -> bool:
        return _frpc_pointer_path(cluster.path, shard.name, self.ctx.env).exists()

    def has_active_mapping(self, cluster, shard) -> bool:
        return self.has_pointer(cluster, shard)

    def check_hosts(self, cluster) -> list[str]:
        """网络体检用：这个存档已映射世界的节点域名（隧道和节点表要已加载过；没加载过就不测）。"""
        hosts = []
        for shard in self._mapped_shards(cluster):
            tunnel = self._tunnels_by_key.get((str(cluster.path), shard.name)) or {}
            host = self._nodes.get(str(tunnel.get("node")), {}).get("host", "")
            if host and host not in hosts:
                hosts.append(host)
        return hosts

    def mapped_remote_port(self, cluster, shard) -> int | None:
        """最近一次读到的隧道远程端口（本地只存隧道 ID）；没加载过或已不是指针里的隧道时返回 None。"""
        tunnel = self._tunnels_by_key.get((str(cluster.path), shard.name))
        ids = _pointer_ids(_frpc_pointer_path(cluster.path, shard.name, self.ctx.env))
        if not ids:
            return None
        remote = str((tunnel or {}).get("remote", ""))
        # 多条隧道时远程端口都相同（开启时校验过），按主隧道取
        if not tunnel or tunnel.get("id") != ids[0] or not remote.isdigit():
            return None
        return int(remote)

    def frpc_all_running(self, cluster) -> bool:
        shards = self._mapped_shards(cluster)
        if not shards:
            return False
        return all((proc := self.frpc.get(cluster.path, s.name)) is not None and proc.status == FrpcStatus.RUNNING
                   for s in shards)

    def _frpc_failed_error(self, cluster) -> str | None:
        health = self._frpc_health
        if health is not None and not health.ready:
            key = {"missing": "sakura.frpc_recovery_missing", "blocked": "sakura.frpc_recovery_blocked",
                   "unreadable": "sakura.frpc_recovery_unreadable",
                   "not_downloaded": "sakura.frpc_recovery_not_downloaded"}[health.status]
            return t(key, error=health.detail)
        for s in self._mapped_shards(cluster):
            proc = self.frpc.get(cluster.path, s.name)
            if proc is not None and proc.status == FrpcStatus.CRASHED and proc.error:
                return proc.error
        return None

    def _ensure_frpc_available(self, retry=None) -> SakuraFrpcHealth | None:
        """客户端可用时返回健康状态；否则引导恢复并返回 None。

        发布版不打包客户端：首次使用时问一句再下载，下完自动重新执行 retry（调用方原本的操作）。"""
        health = inspect_sakura_frpc()
        self._frpc_health = health
        if health.ready:
            return health
        if health.status == "not_downloaded":
            tool = tool_store.store_tool(SAKURA_FRPC_ARCHIVE)
            if dialogs.ask_yes_no(self.window(), t("sakura.frpc_download_title"),
                                  t("sakura.frpc_download_confirm", size=f"{tool.size / 1e6:.1f}")):

                def downloaded(_path) -> None:
                    self._frpc_health = inspect_sakura_frpc()
                    if self._any_mapped:
                        self._refresh_frpc_row()
                    if retry is not None and self._frpc_health.ready:
                        retry()

                download_tool_with_dialog(self.window(), SAKURA_FRPC_ARCHIVE, t("sakura.frpc_download_title"),
                                          downloaded)
            return None
        dialog = _FrpcRecoveryDialog(self.window(), health)
        dialog.exec()
        self._frpc_health = inspect_sakura_frpc()
        if self._any_mapped:
            self._refresh_frpc_row()
        if dialog.restored and self._frpc_health.ready:
            return self._frpc_health
        return None

    def _refresh_frpc_row(self) -> None:
        cluster = self._current_cluster
        running = bool(cluster) and self.frpc_all_running(cluster)
        error = self._frpc_failed_error(cluster) if cluster else None
        not_downloaded = self._frpc_health is not None and self._frpc_health.status == "not_downloaded"
        if error:
            if not_downloaded:
                text = t("sakura.frpc_status_not_downloaded")
            elif self._frpc_health and not self._frpc_health.ready:
                text = t("sakura.frpc_status_file_missing")
            else:
                text = t("sakura.frpc_status_failed")
            color = theme.hex("ERROR")
        elif running:
            text, color = t("sakura.frpc_status_running"), theme.hex("SUCCESS")
        else:
            text, color = t("sakura.frpc_status_stopped"), theme.hex("TEXT_MUTED")
        self._frpc_shown_running = running
        self._frpc_status_label.setText(text)
        self._frpc_status_label.setStyleSheet(f"color: {color};")
        self._frpc_status_label.setToolTip(self._frpc_failed_error(cluster) or "" if cluster else "")
        self._frpc_hint_label.setText(self._frpc_hints(cluster) if cluster else "")
        if not_downloaded:
            button_text = t("sakura.frpc_download_btn")
        elif self._frpc_health is not None and not self._frpc_health.ready:
            button_text = t("sakura.frpc_recovery_btn")
        else:
            button_text = t("sakura.frpc_stop_btn" if running else "sakura.frpc_start_btn")
        self._frpc_toggle_btn.setText(button_text)
        self._sync_button_tiers()

    def _sync_button_tiers(self) -> None:
        """每块只留一个实心主按钮：没开映射时是「开启映射」；开了映射后「关闭映射」退为次要（悬停变红），
        frpc 没在运行时「启动」（或「下载」）是下一步、为主按钮，运行中「停止」为次要。"""
        if not hasattr(self, "_frpc_toggle_btn") or not hasattr(self, "_action_btn"):
            return  # 构造早期按钮还没建好
        mapped = bool(getattr(self, "_any_mapped", False))
        running = bool(getattr(self, "_frpc_shown_running", False))
        dialogs.set_variant(self._action_btn, "secondary" if mapped else "primary", risky=mapped)
        dialogs.set_variant(self._frpc_toggle_btn, "primary" if mapped and not running else "secondary")

    def _frpc_hints(self, cluster) -> str:
        hints = []
        for shard in self._mapped_shards(cluster):
            proc = self.frpc.get(cluster.path, shard.name)
            if proc is not None and proc.status in (FrpcStatus.RUNNING, FrpcStatus.CRASHED):
                hint = frpc_diagnosis.tunnel_hint(self._frpc_tails.get(id(proc)) or (),
                                                  exited=proc.status == FrpcStatus.CRASHED)
                if proc.status == FrpcStatus.CRASHED and (pending := self._restart_pending_text(cluster, shard)):
                    hint = f"{hint} {pending}" if hint else pending
                if hint:
                    hints.append(f"{shard.name}: {hint}")
        return "\n".join(hints)

    def _on_frpc_toggle(self) -> None:
        cluster = self._current_cluster
        if not cluster:
            return
        shards = self._mapped_shards(cluster)
        if not shards:
            return
        running = self.frpc_all_running(cluster)
        if running != self._frpc_shown_running:
            # 显示的状态已过期（如 frpc 已随停服结束），先刷新，不能反过来执行相反的操作
            self._refresh_frpc_row()
            return
        if running:
            remaining = [len(shards)]

            def one_done():
                remaining[0] -= 1
                if remaining[0] <= 0:
                    self._refresh_frpc_row()

            for s in shards:
                self.stop_frpc_for_shard(cluster, s, on_done=lambda: post_to_ui(lambda _a: one_done()))
        else:
            if not app_settings.get_sakura_token():
                # Token 已清除时 maybe_start_frpc 会静默跳过，按钮点了没反应，这里先说明原因
                dialogs.show_warning(self.window(), t("sakura.frpc_start_btn"), t("sakura.token_missing"))
                return
            health = self._ensure_frpc_available(retry=self._on_frpc_toggle)
            if health is None:
                return
            for s in shards:
                self._restart_policies.pop((str(cluster.path), s.name), None)  # 手动启动，重新计数
                self.maybe_start_frpc(cluster, s, frpc_exe=health.path)
            self._refresh_frpc_row()

    def _tick_frpc_row(self) -> None:
        """把已退出的 frpc 标记为失败，并在显示状态与实际不一致时刷新状态行。"""
        exited = False
        procs = self.frpc.processes()
        # 持续收走输出、只留最后几十行，供 frpc_diagnosis 找原因；已不跟踪的进程一并清掉
        self._frpc_tails = {id(p): self._frpc_tails.get(id(p)) or deque(maxlen=60) for p in procs}
        for proc in procs:
            if lines := proc.read_available_lines():
                self._frpc_tails[id(proc)].extend(lines)
                exited = True  # 有新输出就重新诊断
            if proc.status == FrpcStatus.RUNNING and (code := proc.poll_exit_code()) is not None:
                proc.status = FrpcStatus.CRASHED
                proc.error = t("sakura.frpc_exited", code=code)
                self._schedule_restart(proc)
                exited = True
        if self._run_due_restarts():
            exited = True
        cluster = self._current_cluster
        if cluster and self._frpc_row.isVisible() and (
                exited or self.frpc_all_running(cluster) != self._frpc_shown_running):
            self._refresh_frpc_row()

    # ── frpc 意外退出后自动重启 ──────────────────────────────────────────
    @staticmethod
    def _restart_key(proc) -> tuple[str, str]:
        return (str(proc.cluster_path), proc.shard_name)

    def _schedule_restart(self, proc) -> None:
        """frpc 运行中退出：按退避节奏安排重启。只在这里安排，用户停止、停服流程停止都不会走到这里。"""
        key = self._restart_key(proc)
        policy = self._restart_policies.setdefault(key, FrpcRestartPolicy())
        ran = time.monotonic() - proc.started_at if proc.started_at is not None else None
        delay = policy.next_delay(ran)
        if delay is None:
            self._restart_gave_up(proc)
            return
        self._restart_due[key] = (time.monotonic() + delay, proc)
        proc.note(f"frpc 意外退出，{delay} 秒后自动重启（第 {policy.attempts} 次）")
        if policy.attempts == 1:  # 同一轮故障只提醒一次，樱花故障期间反复重启不刷屏
            self._tray_notify(t("frpc_restart.tray_restarting", **self._restart_names(proc)))

    def _run_due_restarts(self) -> bool:
        """到点的重启执行掉；返回是否有变化（要刷新状态行）。"""
        changed = False
        now = time.monotonic()
        for key, (due, proc) in list(self._restart_due.items()):
            if self.frpc.get(key[0], key[1]) is not proc or proc.status != FrpcStatus.CRASHED:
                del self._restart_due[key]  # 已被停服流程停掉、用户手动重启或换节点重启
                self._restart_policies.pop(key, None)
                changed = True
                continue
            if now < due:
                continue
            del self._restart_due[key]
            changed = True
            # 退出原因要改设置才能好（凭据失效、远程端口问题、樱花明确拒绝）时不再重启
            if frpc_diagnosis.restart_futile(self._frpc_tails.get(id(proc)) or ()):
                self._restart_gave_up(proc)
                continue
            target = self._find_shard(key)
            if target is None:
                continue  # 存档已不在列表里
            self.maybe_start_frpc(*target)
            new = self.frpc.get(key[0], key[1])
            if new is None or new is proc:
                continue  # 映射已关闭、Token 已清除或客户端文件不可用，不再管；状态行照常显示原因
            if new.status == FrpcStatus.RUNNING:
                new.note("已自动重启 frpc")
            else:
                self._schedule_restart(new)  # 启动即失败（如被杀软拦截），按同样节奏再试
        return changed

    def _restart_gave_up(self, proc) -> None:
        self._restart_policies.pop(self._restart_key(proc), None)
        reason = frpc_diagnosis.tunnel_hint(self._frpc_tails.get(id(proc)) or (), exited=True) or proc.error or ""
        proc.note(f"不再自动重启 frpc：{reason}")
        self._tray_notify(t("frpc_restart.tray_gave_up", reason=reason, **self._restart_names(proc)))

    def _find_shard(self, key: tuple[str, str]):
        for cluster in self.ctx.clusters():
            if str(cluster.path) == key[0]:
                shard = next((s for s in cluster.shards if s.name == key[1]), None)
                return (cluster, shard) if shard is not None else None
        return None

    def _restart_names(self, proc) -> dict:
        target = self._find_shard(self._restart_key(proc))
        cluster = target[0].name if target else Path(proc.cluster_path).name
        return {"cluster": cluster, "shard": proc.shard_name, "tunnel": t("frpc_restart.sakura")}

    def _tray_notify(self, text: str) -> None:
        if notify := getattr(self.window(), "tray_notify", None):
            notify(t("tab.sakura").strip(), text)

    def _restart_pending_text(self, cluster, shard) -> str:
        entry = self._restart_due.get((str(cluster.path), shard.name))
        if entry is None:
            return ""
        # 状态行只在状态变化时刷新，显示到点时刻而不是倒计时
        at = time.strftime("%H:%M:%S", time.localtime(time.time() + max(0.0, entry[0] - time.monotonic())))
        policy = self._restart_policies.get((str(cluster.path), shard.name))
        return t("frpc_restart.pending", time=at, attempt=policy.attempts if policy else 1)

    def maybe_start_frpc(self, cluster, shard, frpc_exe=None) -> None:
        pointer_path = _frpc_pointer_path(cluster.path, shard.name, self.ctx.env)
        if not pointer_path.exists():
            return
        health = SakuraFrpcHealth("ready", frpc_exe) if frpc_exe is not None else inspect_sakura_frpc()
        self._frpc_health = health
        existing = self.frpc.get(cluster.path, shard.name)
        restartable = existing is None or existing.status in {FrpcStatus.CRASHED, FrpcStatus.STOPPED}
        if health.ready and restartable:
            token = app_settings.get_sakura_token()
            ids = _pointer_ids(pointer_path)
            if token and ids:
                # 世界挂多条隧道时同一个 frpc 进程一起跑（-f 密钥:ID1,ID2）
                self.frpc.start(cluster.path, shard.name, health.path, token, ",".join(map(str, ids)))

    def _stop_frpc_and_wait(self, cluster, timeout: float = 10.0) -> None:
        """停掉这个存档各世界的 frpc 并等进程退出（在后台线程调用）。"""
        events = []
        for shard in cluster.shards:
            if self.frpc.get(cluster.path, shard.name):
                event = threading.Event()
                events.append(event)
                self.frpc.stop(cluster.path, shard.name, on_done=lambda _p, e=event: e.set())
        for event in events:
            event.wait(timeout)

    def stop_frpc_for_shard(self, cluster, shard, on_done=None) -> None:
        if self.frpc.get(cluster.path, shard.name):
            self.frpc.stop(cluster.path, shard.name, on_done=lambda _p: on_done() if on_done else None)
        elif on_done:
            on_done()

    def _running_shard_names(self, cluster) -> list[str]:
        return [s.name for s in cluster.shards
                if (proc := self.ctx.manager.get(cluster.path, s.name)) and proc.status in RUNNING_LIKE]

    # ── 映射开启时切换节点 ──────────────────────────────────────────────
    def _maybe_switch_node(self, node_id: int) -> None:
        """映射开着时改选了节点：确认后把现有隧道迁移到新节点并重启 frpc，不用关了再开。"""
        cluster = self._current_cluster
        token = app_settings.get_sakura_token()
        if not cluster or not self._any_mapped or not token:
            return
        # 挂着多条隧道的世界不迁移：它们本来就分属不同节点（如 VIP 与普通各一条），由用户自己选的
        targets = [(shard, tunnel) for shard in cluster.shards
                   if (tunnel := self._tunnels_by_key.get((str(cluster.path), shard.name)))
                   and sakura_frp.tunnel_node_id(tunnel) != node_id
                   and not self._extra_tunnels_by_key.get((str(cluster.path), shard.name))]
        if not targets:
            return
        node_name = self._nodes.get(str(node_id), {}).get("name") or str(node_id)
        if not dialogs.ask_yes_no(self.window(), t("sakura.switch_node_title"),
                                  t("sakura.switch_node_confirm", node=node_name)):
            return
        progress = dialogs.LogDialog(self.window(), t("sakura.switch_node_title"))
        progress.show()

        def log(text: str) -> None:
            post_to_ui(lambda _a: progress.append(text))

        migrated: list = []  # 已迁到新节点的世界
        changed: list[str] = []  # 远程端口有变化的世界名
        ports: dict[str, int] = {}  # 已迁世界的远程端口
        node_host = self._nodes.get(str(node_id), {}).get("host", "")
        player_host = [node_host]  # 提示框里给玩家的地址，工作线程里换成 IP（玩家电脑不用解析节点域名）

        def work() -> None:
            if node_host:
                player_host[0] = host_resolve.resolve_for_players(node_host)
            failure = None
            for shard, tunnel in targets:
                log(t("sakura.switch_step_migrating", shard=shard.name))
                try:
                    sakura_frp.migrate_tunnel(token, tunnel["id"], node_id)
                except sakura_frp.SakuraApiError as exc:
                    # 不迁回：樱花每条隧道迁移后有 2 分钟冷却（实测），刚迁过去的立刻迁回必然失败。
                    # 已迁的留在新节点，用户稍后重选该节点时只会处理剩下的世界
                    failure = exc
                    break
                migrated.append(shard)
            # 实测远程端口通常不变；变了就跟开启映射一样把本地端口和 server.ini 改成新端口
            for shard, tunnel in targets:
                if shard not in migrated:
                    continue
                remote = self._tunnel_remote(token, tunnel["id"])
                remote_port = int(remote) if remote and str(remote).isdigit() else None
                if remote_port is None or not (1 <= remote_port <= 65535):
                    raise sakura_frp.SakuraApiError(f"invalid remote port for {shard.name}: {remote}")
                if str(remote_port) != str(tunnel.get("remote")):
                    sakura_frp.edit_tunnel(token, tunnel["id"], local_port=remote_port)
                    set_server_port(shard.path, remote_port)
                    changed.append(shard.name)
                ports[shard.name] = remote_port
                log(t("sakura.setup_step_ready", shard=shard.name, port=remote_port))
            if failure is not None:
                if migrated:
                    log(t("sakura.switch_partial", done="、".join(s.name for s in migrated),
                          left="、".join(s.name for s, _t in targets if s not in migrated)))
                raise failure

        def finish() -> None:
            progress.finish()
            # 迁移已（部分）生效时重启 frpc，让进程连到隧道当前所在的节点
            self._restart_frpc(cluster, migrated)
            self._reload_async()
            if migrated:
                # 节点地址必变：端口没变也要通知本地服务器页重取直连代码，否则一直显示旧节点
                self.ctx.cluster_config_saved.emit(cluster)
            running = [name for name in self._running_shard_names(cluster) if name in changed]
            master = next((s for s in migrated if s.name in ports and self._is_master_shard(s)), None)
            if master is not None:
                show_switch_done(self.window(), cluster, player_host[0], ports[master.name], running)
            elif running:
                dialogs.show_info(self.window(), t("sakura.setup_done_title"),
                                   t("sakura.setup_done_msg_restart", shards="、".join(running)))

        def error(exc: Exception) -> None:
            progress.append(_api_error_text(exc), "result_error")
            finish()

        run_async(work, lambda _r: finish(), error)

    @staticmethod
    def _tunnel_remote(token: str, tunnel_id: int):
        """（工作线程）迁移后重新读取隧道的远程端口。"""
        tunnel = next((x for x in sakura_frp.list_tunnels(token) if x.get("id") == tunnel_id), None)
        if tunnel is None:
            raise sakura_frp.SakuraApiError(f"tunnel {tunnel_id} not found after migrate")
        return tunnel.get("remote")

    def _restart_frpc(self, cluster, shards) -> None:
        """frpc 启动时按隧道 ID 向樱花拉取配置，换节点后要重启才会连到新节点。
        正在运行的停掉再启动，已崩溃的直接重启；从没启动过或用户手动停掉的不主动拉起。"""
        for shard in shards:
            proc = self.frpc.get(cluster.path, shard.name)
            if proc is None or proc.status in (FrpcStatus.STOPPED, FrpcStatus.STOPPING):
                continue
            if proc.status == FrpcStatus.CRASHED:
                self.maybe_start_frpc(cluster, shard)
                continue
            self.stop_frpc_for_shard(cluster, shard, on_done=lambda s=shard: post_to_ui(
                lambda _a: self._start_after_restart(cluster, s)))
        self._refresh_frpc_row()

    def _start_after_restart(self, cluster, shard) -> None:
        self.maybe_start_frpc(cluster, shard)
        if self._current_cluster is cluster:
            self._refresh_frpc_row()

    # ── 开启/关闭映射 ────────────────────────────────────────────────────
    def _adopted_label(self, tunnel: dict) -> str:
        node = self._nodes.get(str(tunnel.get("node")), {})
        return t("sakura.adopted_tunnel_label", name=tunnel.get("name", ""), id=tunnel.get("id"),
                 node=node.get("name", tunnel.get("node", "?")), remote=tunnel.get("remote", "?"))

    def _on_action_btn(self) -> None:
        if self._any_mapped:
            self._disable_mapping()
        else:
            self._enable_mapping()

    def _enable_mapping(self) -> None:
        cluster = self._current_cluster
        if not cluster:
            return
        token = app_settings.get_sakura_token()
        if not token:
            dialogs.show_warning(self.window(), t("sakura.enable_btn"), t("sakura.token_missing"))
            return
        node_id = self._selected_node_id
        if node_id is None:
            dialogs.show_warning(self.window(), t("sakura.enable_btn"), t("sakura.select_node_first"))
            return
        running = self._running_shard_names(cluster)
        if running:
            dialogs.show_warning(self.window(), t("sakura.require_stopped_title"),
                                  t("sakura.require_stopped_msg", shards="、".join(running)))
            return
        if not ensure_no_other_mapping(self.window(), self.ctx, cluster, "sakura", t("sakura.enable_btn")):
            return
        if self._ensure_frpc_available(retry=self._enable_mapping) is None:
            return
        if not ensure_lan_free_for_mapping(self.window(), self.ctx, cluster):
            return
        shards = list(cluster.shards)
        # 只对新建的隧道生效：已有隧道的远程端口建好后改不了，照旧复用
        preselect = _preselect_shards(shards, [x for x in self._adoptable_tunnels if adoptable_tunnel(x)])
        existing_choices = [dialogs.ExistingTunnel(int(x["id"]), self._adopted_label(x), str(x.get("remote", "")),
                                                   preselect.get(int(x["id"])), online=bool(x.get("online")))
                            for x in self._adoptable_tunnels]
        port_dialog = dialogs.RemotePortDialog(self.window(), [shard.name for shard in shards],
                                              t("sakura.enable_btn"), existing=existing_choices)
        if not port_dialog.exec():
            return
        remote_ports = port_dialog.result_ports
        adopt_ids = port_dialog.result_adopt  # 世界名 -> 选用的已有隧道 ID 列表（空为新建）

        progress = dialogs.LogDialog(self.window(), t("sakura.setup_progress_title"))
        progress.show()

        def log(text: str) -> None:
            post_to_ui(lambda _a: progress.append(text))

        def rollback(created_ids: list[int], originals: dict, adopted: dict) -> None:
            # 任何一个世界失败：先删这次新建的隧道（复用的旧隧道不动，迁到新节点的也不迁回：
            # 迁移后有 2 分钟冷却），选用的已有隧道把本地地址改回去，再把改过的 server.ini 和指针原样写回
            ok = True
            if created_ids:
                try:
                    sakura_frp.delete_tunnel(token, created_ids)
                except sakura_frp.SakuraApiError as exc:
                    ok = False
                    log(t("dlg.mapping_rollback_failed", tunnels="、".join(map(str, created_ids)), detail=exc))
            for original in (item for group in adopted.values() for item in group):
                try:
                    _restore_adopted(token, original)
                except sakura_frp.SakuraApiError as exc:
                    ok = False
                    log(_restore_failed_text(original, exc))
            for shard in shards:
                if shard.name not in originals:
                    continue
                ini_bytes, pointer_text = originals[shard.name]
                pointer_path = _frpc_pointer_path(cluster.path, shard.name, self.ctx.env)
                try:
                    _adopted_marker_path(pointer_path).unlink(missing_ok=True)
                    (shard.path / "server.ini").write_bytes(ini_bytes)
                    if pointer_text is None:
                        pointer_path.unlink(missing_ok=True)
                    else:
                        pointer_path.write_text(pointer_text, encoding="utf-8")
                except OSError as exc:
                    ok = False
                    log(t("sakura.api_error", detail=f"{shard.name}: {exc}"))
            if ok:
                log(t("dlg.mapping_rollback_done"))

        def work():
            created_ids: list[int] = []
            originals: dict[str, tuple] = {}
            adopted: dict[str, list[dict]] = {}  # 世界名 -> 选用的已有隧道改动前的本地地址
            try:
                # 第一步只动樱花后台：所有世界的隧道都建好/复用成功后，才改本地端口和指针
                ready = []
                for shard in shards:
                    log(t("sakura.setup_step_creating", shard=shard.name))
                    local_port = get_shard_option(load_shard_config(shard.path), "NETWORK", "server_port")
                    tunnels = sakura_frp.list_tunnels(token)
                    name = sakura_frp.sanitize_tunnel_name(cluster.path.name, shard.name, cluster.source.value,
                                                            cluster.platform.value, cluster_identity=stable_path_key(cluster.path))
                    existing = self._find_cluster_tunnel(tunnels, cluster, shard)
                    adopt_list = adopt_ids.get(shard.name) or []
                    if existing is None and adopt_list:
                        # 选用账号里已有的隧道（可多条，如 VIP 与普通节点各一条）：节点和远程端口都不动，
                        # 只改本地地址。跨世界传送时玩家按"当前节点 + 目标世界端口"重连，同一世界的
                        # 各条隧道远程端口必须相同，都等于世界端口
                        for adopt_id in adopt_list:
                            chosen = _tunnel_by_id(tunnels, adopt_id)
                            if chosen is None or not adoptable_tunnel(chosen):
                                raise sakura_frp.SakuraApiError(
                                    t("sakura.adopted_tunnel_gone", shard=shard.name, id=adopt_id))
                        chosen_all = [_tunnel_by_id(tunnels, i) for i in adopt_list]
                        remotes = sorted({str(x.get("remote")) for x in chosen_all})
                        if len(remotes) > 1:
                            raise sakura_frp.SakuraApiError(
                                t("sakura.adopted_remote_mismatch", shard=shard.name, ports="、".join(remotes)))
                        tunnel_ids, remote = [int(x["id"]) for x in chosen_all], chosen_all[0].get("remote")
                        adopted[shard.name] = [{"id": int(x["id"]), "local_ip": x.get("local_ip"),
                                                "local_port": x.get("local_port")} for x in chosen_all]
                    elif existing:
                        tunnel_id, remote = existing["id"], existing.get("remote")
                        old_node = sakura_frp.tunnel_node_id(existing)
                        if old_node is not None and old_node != node_id:
                            # 复用的旧隧道不在当前选的节点上（如上次关闭时远程没删掉），先迁过去
                            log(t("sakura.switch_step_migrating", shard=shard.name))
                            sakura_frp.migrate_tunnel(token, tunnel_id, node_id)
                            remote = self._tunnel_remote(token, tunnel_id)
                    else:
                        created = sakura_frp.create_tunnel(token, name=name, type="udp", node=node_id,
                                                            local_ip="127.0.0.1", local_port=local_port,
                                                            note=f"DSTCamp: {cluster.path.name}/{shard.name}",
                                                            remote=remote_ports.get(shard.name))
                        tunnel_id, remote = created["id"], created.get("remote")
                        created_ids.append(tunnel_id)
                    remote_port = int(remote) if remote and str(remote).isdigit() else None
                    if remote_port is None or not (1 <= remote_port <= 65535):
                        raise sakura_frp.SakuraApiError(f"invalid remote port for {name}: {remote}")
                    if shard.name in adopted:
                        for adopt_id in tunnel_ids:
                            sakura_frp.edit_tunnel(token, adopt_id, local_ip="127.0.0.1", local_port=remote_port)
                    else:
                        sakura_frp.edit_tunnel(token, tunnel_id, name=name, local_port=remote_port)
                        tunnel_ids = [tunnel_id]
                    ready.append((shard, tunnel_ids, remote_port))
                for shard, tunnel_ids, remote_port in ready:
                    pointer_path = _frpc_pointer_path(cluster.path, shard.name, self.ctx.env)
                    originals[shard.name] = ((shard.path / "server.ini").read_bytes(),
                                             pointer_path.read_text(encoding="utf-8") if pointer_path.exists() else None)
                    pointer_path.parent.mkdir(parents=True, exist_ok=True)
                    pointer_path.write_text(",".join(map(str, tunnel_ids)), encoding="utf-8")
                    if shard.name in adopted:
                        _write_adopted(pointer_path, adopted[shard.name])
                    set_server_port(shard.path, remote_port)
                    log(t("sakura.setup_step_ready", shard=shard.name, port=remote_port))
            except Exception:
                rollback(created_ids, originals, adopted)
                raise

        def done(_result) -> None:
            self._on_enable_done(progress)

        def error(exc: Exception) -> None:
            progress.append(_api_error_text(exc))
            progress.finish()
            self._reload_async()
            self.ctx.cluster_config_saved.emit(self._current_cluster)

        run_async(work, done, error)

    def _on_enable_done(self, progress) -> None:
        progress.finish()
        cluster = self._current_cluster
        if cluster:
            for shard in cluster.shards:
                self.maybe_start_frpc(cluster, shard)
        running = self._running_shard_names(cluster) if cluster else []
        if running:
            dialogs.show_info(self.window(), t("sakura.setup_done_title"),
                               t("sakura.setup_done_msg_restart", shards="、".join(running)))
        self._reload_async()
        self.ctx.cluster_config_saved.emit(cluster)

    def _disable_mapping(self) -> None:
        cluster = self._current_cluster
        if not cluster:
            return
        # 选用的已有隧道不删除，只把本地地址改回去
        adopted = [original for shard in cluster.shards
                   for original in _read_adopted(_frpc_pointer_path(cluster.path, shard.name, self.ctx.env))]
        adopted_ids = {int(original["id"]) for original in adopted}
        token = app_settings.get_sakura_token()
        if self._offline:
            # 樱花接口读不出来：按本机指针里的隧道 ID 删除，端口取各世界 server.ini（开启时已改成远程端口）
            shards = self._mapped_shards(cluster)
            ports = "、".join(f"{s.name} {self._local_server_port(s)}" for s in shards)
            ids = [i for s in shards for i in _pointer_ids(_frpc_pointer_path(cluster.path, s.name, self.ctx.env))
                   if i not in adopted_ids]
            if not token:
                # Token 已清除：不调樱花接口，后台隧道不删、选用的隧道也改不回去，确认框里如实说明
                message = t("sakura.disable_no_token_confirm_msg", ports=ports)
                if adopted:
                    message += t("sakura.disable_no_token_adopted", items="、".join(
                        f"#{x['id']} → {x.get('local_ip') or '?'}:{x.get('local_port') or '?'}" for x in adopted))
            else:
                message = t("sakura.disable_offline_confirm_msg", ports=ports)
                if adopted:
                    message += t("sakura.disable_confirm_adopted",
                                 names="、".join(f"#{i}" for i in sorted(adopted_ids)))
        else:
            mapped = [(name, tunnel) for (path, name), tunnel in self._tunnels_by_key.items()
                      if path == str(cluster.path)]
            # 删除后远程端口找不回来，确认框里列出当前端口，方便重新开启时填回去
            ports = "、".join(f"{name} {tunnel.get('remote', '?')}" for name, tunnel in mapped)
            all_mapped = [x for name, tunnel in mapped
                          for x in (tunnel, *self._extra_tunnels_by_key.get((str(cluster.path), name), []))]
            message = t("sakura.disable_confirm_msg", ports=ports)
            if adopted:
                message += t("sakura.disable_confirm_adopted", names="、".join(
                    str(x.get("name") or x["id"]) for x in all_mapped if int(x["id"]) in adopted_ids))
            ids = [tunnel["id"] for _name, tunnel in mapped if int(tunnel["id"]) not in adopted_ids]
        if not dialogs.ask_yes_no(self.window(), t("sakura.disable_confirm_title"), message):
            return

        def work() -> list[str]:
            failures = []
            # 先停掉这个存档各世界的 frpc 并等它退出：原来不停，DSTCamp 自建的隧道被删后 frpc 自己会断，
            # 但选用的已有隧道不删，frpc 一直挂着、隧道保持在线，再开启时它就因"在线"不在可选列表里
            self._stop_frpc_and_wait(cluster)
            ids_text = "、".join(f"#{i}" for i in ids)
            if ids and not token:
                # Token 已清除：调不了樱花接口，只关本机映射
                failures.append(t("sakura.disable_no_token_remote_left", ids=ids_text))
            elif ids:
                try:
                    sakura_frp.delete_tunnel(token, ids)
                except sakura_frp.SakuraApiError as exc:
                    # 本机映射照样关掉；没删掉的隧道留在账号里，下次开启映射按名字认出来会沿用
                    failures.append(t("sakura.disable_remote_failed", ids=ids_text, error=_api_error_text(exc)))
            for original in adopted:
                if not token:
                    failures.append(_restore_failed_text(original, t("sakura.no_token_reason")))
                    continue
                try:
                    _restore_adopted(token, original)
                except sakura_frp.SakuraApiError as exc:
                    failures.append(_restore_failed_text(original, exc))
            for shard in cluster.shards:
                pointer_path = _frpc_pointer_path(cluster.path, shard.name, self.ctx.env)
                pointer_path.unlink(missing_ok=True)
                _adopted_marker_path(pointer_path).unlink(missing_ok=True)
            return failures

        def done(failures) -> None:
            if failures:
                dialogs.show_warning(self.window(), t("sakura.disable_confirm_title"), "\n".join(failures))
            self._reload_async()
            if adopted:
                # 樱花后台的在线状态可能晚几秒才变，过一会儿再刷新一次，选用过的隧道才会回到可选状态
                QTimer.singleShot(_ONLINE_REFRESH_DELAY_MS, self._reload_async)
            self.ctx.cluster_config_saved.emit(cluster)

        run_async(work, done, lambda _exc: done(None))

    @staticmethod
    def _local_server_port(shard) -> str:
        try:
            return str(get_shard_option(load_shard_config(shard.path), "NETWORK", "server_port") or "?")
        except (OSError, ServerIniDamagedError):
            return "?"

    def release_cluster(self, cluster, remote: bool):
        """存档被删除（或新存档撞上旧存档残留的记录）时关闭樱花映射：本地指针与 frpc 立即清掉；
        remote 为 True 时返回在后台删除账号上隧道的函数，结果是未能删除的说明列表。"""
        pointers = {s.name: _frpc_pointer_path(cluster.path, s.name, self.ctx.env) for s in cluster.shards}
        mapped = [s for s in cluster.shards if pointers[s.name].exists()]
        if not mapped:
            return None
        pointer_ids = {}
        adopted = {}  # 世界名 -> 选用的已有隧道（可多条）：不删除，只把本地地址改回去
        for shard in mapped:
            ids = _pointer_ids(pointers[shard.name])
            if ids:
                pointer_ids[shard.name] = ids[0]
            originals = _read_adopted(pointers[shard.name])
            if originals:
                adopted[shard.name] = originals
            _adopted_marker_path(pointers[shard.name]).unlink(missing_ok=True)
            pointers[shard.name].unlink(missing_ok=True)
            if self.frpc.get(cluster.path, shard.name):
                self.frpc.stop(cluster.path, shard.name)
        if not remote:
            return None
        token = app_settings.get_sakura_token()
        identity = stable_path_key(cluster.path)
        # 调用方随后会重新扫描环境（删除的存档不在其中），名字是否唯一要在这里先算好
        allow_legacy = self._legacy_tunnel_name_is_unambiguous(cluster)
        names = [s.name for s in mapped]

        def work() -> list[str]:
            if not token:
                return [remote_failure_item("sakura", names, t("save.delete_mapping_not_logged_in"))]
            failures = []
            for shard_name, originals in adopted.items():
                for original in originals:
                    try:
                        _restore_adopted(token, original)
                    except (sakura_frp.SakuraApiError, OSError) as exc:
                        failures.append(remote_failure_item(
                            "sakura", [shard_name], _restore_failed_text(original, exc)))
            try:
                tunnels = sakura_frp.list_tunnels(token)
                ids = set()
                for shard in mapped:
                    if shard.name in adopted:
                        continue
                    tunnel = sakura_frp.find_dstcamp_tunnel(
                        tunnels, cluster.path.name, shard.name, cluster.source.value, cluster.platform.value,
                        cluster_identity=identity, allow_legacy=allow_legacy)
                    if tunnel is None:
                        tunnel = next((x for x in tunnels if str(x.get("id", "")) == str(pointer_ids.get(shard.name))),
                                      None)
                    if tunnel is not None:
                        ids.add(int(tunnel["id"]))
                if ids:
                    sakura_frp.delete_tunnel(token, sorted(ids))
            except (sakura_frp.SakuraApiError, OSError) as exc:
                deleted = [name for name in names if name not in adopted]
                return failures + ([remote_failure_item("sakura", deleted, exc)] if deleted else [])
            return failures

        return work


class SakuraPage(Page):
    def __init__(self, ctx):
        super().__init__(ctx)
        self._mapping = _SakuraMappingPanel(ctx)
        self._lolia = LoliaPanel(ctx)
        self._selfhost = SelfHostPanel(ctx)

        root = QVBoxLayout(self)
        # 与其他主页签统一的外边距
        root.setContentsMargins(24, 12, 24, 12)
        card = Card(radius=15, alpha=0, border=True)  # 内部全透明，跟其它主页签统一
        root.addWidget(card)
        layout = QVBoxLayout(card)
        # 内容与边框的间距与其他页签一致
        layout.setContentsMargins(15, 13, 15, 13)
        self._tabs = PillTabBar(self._tab_labels(),
                                 height=36, pill_height=28, font_size_key="FONT_SIZE_SM")
        layout.addWidget(self._tabs)
        self._stack = QStackedWidget()
        # 各子页可纵向滚动：窗口矮或世界多时出现滚动条，不把按钮和世界映射文字压扁挤没
        for panel in (self._mapping, self._lolia, self._selfhost):
            self._stack.addWidget(VScrollArea(panel))
        layout.addWidget(self._stack, 1)
        self._tabs.current_changed.connect(self._on_sub_tab_changed)
        initial = app_settings.get_nat_sub_tab()
        if initial in _SUB_TAB_KEYS and initial != _SUB_TAB_KEYS[0]:
            index = _SUB_TAB_KEYS.index(initial)
            self._tabs.set_current_index(index)
            self._stack.setCurrentIndex(index)

        ctx.mapping_owner = self._mapping_owner
        ctx.mapped_server_port = self._mapped_server_port
        ctx.ensure_lobby_accel = self._selfhost.ensure_lobby_accel
        ctx.stop_lobby_accel_async = self._selfhost.stop_lobby_accel_async
        ctx.poll_lobby_accel = self._selfhost.poll_lobby_accel
        ctx.stop_frpc_for_shard = self._stop_frpc_for_shard
        ctx.maybe_start_frpc = self._maybe_start_frpc
        ctx.frpc_ready = self._frpc_ready
        ctx.tunnel_check_targets = self._tunnel_check_targets
        ctx.release_cluster_mappings = self._release_cluster_mappings
        ctx.check_selfhost_firewall = self._selfhost.check_firewall_async

    @staticmethod
    def _tab_labels() -> list[str]:
        return [t("selfhost.tab_sakura"), t("selfhost.tab_lolia"), t("selfhost.tab_selfhost")]

    def _on_sub_tab_changed(self, index: int) -> None:
        self._stack.setCurrentIndex(index)
        app_settings.set_nat_sub_tab(_SUB_TAB_KEYS[index])

    # ── 跨页钩子 ────────────────────────────────────────────────────────
    def _mapping_owner(self, cluster, shard) -> str | None:
        if self._mapping.has_pointer(cluster, shard):
            return "sakura"
        if self._lolia.has_active_mapping(cluster, shard):
            return "lolia"
        if self._selfhost.has_active_mapping(cluster, shard):
            return "selfhost"
        return None

    def _tunnel_check_targets(self, cluster) -> list[tuple[str, str, int | None]]:
        """网络体检要测的穿透节点 (说明, 地址, frp 服务端口)；樱花接口不给服务端口，只测解析。"""
        targets = [(t("netcheck.node_sakura"), host, None)
                   for host in self._mapping.check_hosts(cluster)]
        targets += [(t("netcheck.node_lolia"), host, port)
                    for host, port in self._lolia.check_targets(cluster)]
        targets += [(t("netcheck.node_selfhost"), host, port)
                    for host, port in self._selfhost.check_targets(cluster)]
        return targets

    def _mapped_server_port(self, cluster, shard) -> int | None:
        if self._mapping.has_pointer(cluster, shard):
            return self._mapping.mapped_remote_port(cluster, shard)
        if (mapping := app_settings.get_lolia_mapping(cluster.path, shard.name)) is not None:
            return mapping["remote_port"]
        return app_settings.get_selfhost_frp_mapping(cluster.path, shard.name)

    def _stop_frpc_for_shard(self, cluster, shard, on_done=None) -> None:
        if self._mapping.frpc.get(cluster.path, shard.name):
            self._mapping.stop_frpc_for_shard(cluster, shard, on_done=on_done)
        elif self._lolia.has_active_mapping(cluster, shard):
            self._lolia.stop_frpc_for_shard(cluster, shard, on_done=on_done)
        else:
            self._selfhost.stop_frpc_for_shard(cluster, shard, on_done=on_done)

    def _maybe_start_frpc(self, cluster, shard) -> None:
        self._mapping.maybe_start_frpc(cluster, shard)
        self._lolia.maybe_start_frpc(cluster, shard)
        self._selfhost.maybe_start_frpc(cluster, shard)

    def _frpc_ready(self, cluster) -> bool:
        return (self._mapping.frpc_all_running(cluster) or self._lolia.frpc_running(cluster)
                or self._selfhost.frpc_running(cluster))

    def _release_cluster_mappings(self, cluster, remote: bool):
        """关闭这个存档上全部三种映射：本地记录立即清掉（须在重新扫描环境前调用），
        返回在后台停 frpc、删远程隧道的函数，结果是未能从账号上删除的隧道说明列表。"""
        jobs = [job for job in (self._mapping.release_cluster(cluster, remote),
                                self._lolia.release_cluster(cluster, remote),
                                self._selfhost.release_cluster(cluster),
                                self.ctx.netbridge_host.release_cluster(cluster, remote)) if job]

        def work() -> list[str]:
            return [item for job in jobs for item in job()]

        return work

    # ── Page 协议 ───────────────────────────────────────────────────────
    def on_cluster_changed(self, cluster) -> None:
        self._mapping.on_cluster_changed(cluster)
        self._lolia.on_cluster_changed(cluster)
        self._selfhost.on_cluster_changed(cluster)

    def retranslate(self) -> None:
        self._tabs.set_labels(self._tab_labels())
        self.on_cluster_changed(self.ctx.selected_cluster())
