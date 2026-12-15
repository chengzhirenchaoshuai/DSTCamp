"""「好友直连」页签的房间卡片：标题行是房间名（存档的服务器名）、状态（房间是否开放 + 专服情况），
右边是「复制房间码」（开着房时）或「开启房间」（没开时）和「房间设置」；「重试直连」由页面放在连接日志标题行；
下面是一句说明、「房间成员」（房主自己 + 连进来的好友：名字、直连/中继、延迟）。
「房间设置」弹窗里是牵线隧道选择与迁移、节点、名额用量和「关闭房间」。
房间开着就常驻（见 NetbridgeHost），不用开服好友也能先连进来。
好友的详细统计（切换次数、流量）在页面下方的「连接日志」卡片里（log_headline / log_status）。

跟着主窗口当前选的存档走；只有服务器存档能开房。
- 牵线隧道：下拉框列出 Lolia、自建节点、樱花三种，各自显示名额用量（页面显示时后台查询一次）。
  没开启时选的是"开启时用哪种"，默认跟这个存档的游戏映射同一种（没开游戏映射时按已配置的：Lolia、自建节点、
  樱花依次）；已开启时换一种就是迁移：先建好新隧道，成功后再删旧的（房间码随之改变）。
  Lolia、樱花的节点在下拉框后面单独选、按存档记，可以跟游戏映射不同（没选过时沿用「内网穿透」页当前选的节点）；
  已开启时换节点就是迁移，房间码随之改变。
- 开启：确认后在后台建桥接隧道，写入设置，由 NetbridgeHost 随开服拉起。
- 关闭：确认后停止桥接，牵线隧道和设置都保留（仍占 1 个隧道名额 / 自建节点端口），下次开启复用同一条隧道，
  房间码不变；删除存档时才删隧道。关闭期间改选了别的隧道类型再开启，新隧道建好后删掉旧的那条。
- 复制房间码：后台把节点地址解析成 IP（玩家电脑就不用解析节点域名）。房间码等同进房凭证，界面上不显示内容。
- 连接日志：log_headline() / log_status() 给「好友直连」页下面的日志卡片用（每个好友的路径、延迟、切换次数）。
- 仅 IPv6（不建隧道）：下拉框最后一项，只要本机有稳定的公网 IPv6 就能开。房间码取自运行中的桥接（本机地址和
  实际直连端口），不缓存；开着房时标题行多一个「粘贴好友回码」（好友连不进来时发来的 DSR- 码，房主粘贴后主动
  打洞）。从隧道换成仅 IPv6 时删掉原来的牵线隧道（同换隧道类型）。
- 公网 IPv4 直连：房间设置里牵线隧道下面一张卡片（隧道牵线和不建隧道都能用），开关按存档记（房主设置 public_v4），
  开着房时切换就重启桥接；卡片下面一行显示是否已告诉好友、没告诉的原因（地址打码）。
  打开房间设置时后台用 UPnP 问路由器 WAN 口地址（shared/upnp_wan.py），在说明下面一行写是不是真公网
  （运营商大内网、多层路由、路由器没开 UPnP 判断不了），不显示地址本身。
"""

import html
import time

from PySide6.QtCore import QCoreApplication, QEvent, Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from dstools.features.lolia import api as lolia_api
from dstools.features.netbridge import host_setup, identity
from dstools.features.netbridge.engine import mask_ip
from dstools.i18n import t
from dstools.models import SaveSource
from dstools.qt import dialogs
from dstools.qt.theme import theme
from dstools.qt.threads import run_async
from dstools.qt.tunnel.netbridge_log import TAG_DIRECT, TAG_DOWN, TAG_RELAY, chip, fmt_bytes, fmt_ms, path_key
from dstools.qt.tunnel.netbridge_room import RoomMembersView
from dstools.qt.tunnel.node_picker import NodePickerDialog, lolia_choices, sakura_choices, sakura_rows
from dstools.qt.widgets import ToggleSwitch, section_card
from dstools.shared import app_settings, upnp_wan

# 页面显示时多久刷新一次好友列表（延迟每秒都在变，NetbridgeHost 只在人数变化时发信号）
_PLAYERS_REFRESH_MS = 2000
# 牵线隧道一行的最小宽度按这些样例文字量：查询中→查到结果时下拉框和节点按钮不变宽，后面的按钮不左右跳
_SAMPLE_USED, _SAMPLE_MAX = 10, 10
_SAMPLE_NODE_NAME = "测" * 9                # 常见节点名（如「[BETA]济南三线PLUS6」）的宽度
_CONTROL_PADDING = 44                        # 文字以外的边距、下拉箭头（逻辑像素）
# 名额用量多久重新查一次（每次切到这个页签时，距上次超过这么久才查，免得来回切页签反复联网）
_OVERVIEW_TTL_S = 60
_LOW_TRAFFIC = 1024 ** 3                    # 牵线隧道账号剩余流量低于 1 GB 时在房间卡片上提醒
# 打开房间设置时问路由器 WAN 口地址（只在局域网收发，约 3 秒），距上次超过这么久才重问
_V4_ROUTER_TTL_S = 120
# 下拉框里的牵线方式：三种隧道 + 不建隧道（IPv6 / 公网 IPv4）
_CHOICES = host_setup.PROVIDERS + (host_setup.PROVIDER_DIRECT,)
# 不建隧道刚开启时桥接还没绑上地址、公网 IPv4 还在查（三个查询源各最多 4 秒）：复制房间码等一会儿再试
_COPY_RETRY_MS, _COPY_RETRIES = 300, 40
_REPLY_ERRORS = {"format": "netbridge.reply_err_format", "checksum": "netbridge.reply_err_checksum",
                 "room_code": "netbridge.reply_err_room_code", "room": "netbridge.reply_err_room",
                 "offline": "netbridge.reply_err_offline"}


def _selfhost_used_ports() -> frozenset:
    """（工作线程）经 SSH 查自建服务器上已占用的端口，避免分到别人共用节点时占着的端口；查不了返回空。"""
    conn = app_settings.get_selfhost_ssh_connection()
    if not conn:
        return frozenset()
    from dstools.features.frp_selfhost import probe
    status = probe.probe_server_status(conn["host"], conn["port"], conn["username"])
    return status.used_ports if status.reachable else frozenset()


def _local_world_ports(clusters) -> set[int]:
    """（工作线程）本机各服务器存档的世界端口；个别存档读不了配置时跳过。"""
    ports = set()
    for cluster in clusters:
        try:
            ports |= set(host_setup.world_ports(cluster))
        except (OSError, ValueError):
            continue
    return ports


def _center_frame_at(window: QWidget, center) -> None:
    """把窗口（含标题栏和边框）的中心摆到 center。move() 摆的是带边框的整个窗口，
    不能拿只含内容区的 rect().center() 去减：每次都会往下偏约半个标题栏高，反复重算时越挪越低。"""
    frame = window.frameGeometry()
    frame.moveCenter(center)
    window.move(frame.topLeft())


def _label(muted: bool = False, wrap: bool = True) -> QLabel:
    label = QLabel()
    label.setWordWrap(wrap)
    label.setFont(theme.font("FONT_SIZE_SM"))
    label.setProperty("muted", muted)
    return label


class HostPanel(QWidget):
    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self._cluster = None
        self._busy = False
        self._picking = False                # 正在读节点列表 / 选节点框开着（防止连点弹出两个）
        self._codes: dict[str, str] = {}     # 存档路径 -> 已生成的房间码（解析节点 IP 可能要几秒）
        self._choice: str | None = None      # 没开启时下拉框选的隧道类型（用户选过才有）
        self._overview: dict[str, dict] = {}  # 隧道类型 -> host_setup.provider_status() 的结果
        self._overview_at = 0.0
        self._overview_gen = 0
        self._room_names: dict[str, str] = {}     # 存档路径 -> 房间名（cluster.ini 的服务器名，保存配置时重读）
        # 路由器 WAN 口查询：(查完的时刻, upnp_wan.WanResult；查询出错为 None)；路由器是整台电脑共用的，不分存档
        self._v4_router: tuple[float, upnp_wan.WanResult | None] | None = None
        self._v4_router_busy = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        # 标题行：房间名 + 状态，右边是重试直连、复制房间码和开启/关闭房间
        header = QHBoxLayout()
        header.setSpacing(10)
        self.heading = QLabel()
        self.heading.setProperty("heading", True)
        self.heading.setFont(theme.font("FONT_SIZE_MD", bold=True))
        self.status_label = _label()
        # 开着房时最该点的就是复制房间码：当主按钮（「开启房间」只在没开时显示，两者不同时当主按钮）
        self.copy_button = dialogs.style_button(QPushButton(), "primary")
        self.copy_button.clicked.connect(lambda: self._copy_code())
        # 仅 IPv6 开着房时才显示：好友连不进来时发来的回码
        self.reply_button = dialogs.style_button(QPushButton(self), "secondary")
        self.reply_button.hide()
        self.reply_button.clicked.connect(self._paste_reply)
        self.toggle_button = QPushButton()
        self.toggle_button.clicked.connect(self._on_toggle)
        self.settings_button = dialogs.style_button(QPushButton(), "secondary")
        self.settings_button.clicked.connect(self._open_settings)
        self._settings_dialog: dialogs.Dialog | None = None
        # 上次摆好弹窗后的（上沿, 中心）：内容变多时 Qt 先把弹窗往下撑高（上沿不动，左右也会微调几像素），
        # 重算时读到的中心已经下移；上沿没变（用户没拖过）就按这里记的中心摆，不然反复开关公网 IPv4 时弹窗一次次往下挪
        self._dlg_anchor = None
        header.addWidget(self.heading)
        header.addWidget(self.status_label, 1)
        # 有好友走中继时才显示：立即重新检测地址、重新打洞（本来也在自动重试）。
        # 由「好友直连」页放到连接日志标题行；先挂在面板下隐藏，没父控件时设可见会闪独立小窗口
        self.retry_button = dialogs.style_button(QPushButton(self), "secondary")
        self.retry_button.hide()
        self.retry_button.clicked.connect(self._retry_direct)
        header.addWidget(self.reply_button)
        header.addWidget(self.copy_button)
        header.addWidget(self.toggle_button)
        header.addWidget(self.settings_button)
        layout.addLayout(header)
        self.not_server_label = _label(muted=True)
        layout.addWidget(self.not_server_label)
        # 一句说明：没开房时说开了能干什么，开着时说好友怎么进
        self.hint_label = _label(muted=True)
        layout.addWidget(self.hint_label)
        # 房间开着但本机没有公网 IPv6 时提示：好友都只能走中继
        self.ipv6_label = _label()
        self.ipv6_label.hide()
        layout.addWidget(self.ipv6_label)

        # 房间成员：开着房时显示
        self.members = RoomMembersView(self, kick=True)
        self.members.rename_requested.connect(self._rename_me)
        self.members.kick_requested.connect(self._kick)
        layout.addSpacing(2)
        layout.addWidget(self.members)
        # 标题行按钮右边缘与成员卡片里「改名」对齐：不对齐时正好压在成员卡片右边框那条竖线上，
        # 又贴近外框圆角，看起来挤
        header.setContentsMargins(0, 0, self.members.layout().contentsMargins().right()
                                  + self.members.host_row.layout().contentsMargins().right(), 0)

        # 「房间设置」弹窗的内容：先挂在面板下隐藏（没有父控件时设可见会闪独立小窗口），打开弹窗时移进去
        self.body = QWidget(self)
        self.body.hide()
        body = QVBoxLayout(self.body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(6)

        tunnel_row = QHBoxLayout()
        self.tunnel_title = _label(wrap=False)
        self.provider_combo = QComboBox()
        # 按最长一项定宽：否则下拉列表跟着框宽，较长的一项会被截成省略号
        self.provider_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.provider_combo.activated.connect(self._on_provider_activated)
        self.node_button = dialogs.style_button(QPushButton(), "secondary")
        self.node_button.clicked.connect(lambda: self._on_pick_node())
        self.refresh_button = dialogs.style_button(QPushButton(), "secondary")
        self.refresh_button.clicked.connect(lambda: self._load_overview(force=True))
        tunnel_row.addWidget(self.tunnel_title)
        tunnel_row.addWidget(self.provider_combo)
        tunnel_row.addWidget(self.node_button)
        tunnel_row.addWidget(self.refresh_button)
        tunnel_row.addStretch(1)
        body.addLayout(tunnel_row)
        self.desc_label = _label(muted=True)
        body.addWidget(self.desc_label)

        self._timer = QTimer(self)
        self._timer.setInterval(_PLAYERS_REFRESH_MS)
        self._timer.timeout.connect(self.refresh)
        ctx.netbridge_host.changed.connect(self._on_host_changed)
        ctx.netbridge_player.renamed.connect(self.refresh)
        ctx.cluster_config_saved.connect(self._on_config_saved)
        theme.changed.connect(self._update_row_widths)
        theme.changed.connect(self.refresh)
        self.retranslate()

    # ---- 对外 ----
    def set_cluster(self, cluster) -> None:
        changed = cluster is not self._cluster
        self._cluster = cluster
        if changed:
            self._choice = None
            if self.isVisible():
                self._load_overview(force=True)      # 桥接隧道所在节点按存档查
        self.refresh()

    def retranslate(self) -> None:
        self.copy_button.setText(t("netbridge.copy_code_btn"))   # 房间码是进房凭证，界面上不显示内容
        self.reply_button.setText(t("netbridge.reply_btn"))
        self.retry_button.setText(t("netlog.retry_btn"))
        self.retry_button.setToolTip(t("netlog.retry_tip"))
        self.not_server_label.setText(t("netbridge.host_not_server"))
        self.settings_button.setText(t("netroom.settings_btn"))
        self.tunnel_title.setText(t("netbridge.tunnel_title"))
        self.tunnel_title.setToolTip(t("netbridge.tunnel_tip"))
        self.refresh_button.setText(t("netbridge.refresh_quota_btn"))
        self._update_row_widths()
        self.refresh()

    def _update_row_widths(self) -> None:
        """按样例文字给下拉框、节点按钮定最小宽度（换语言、换字体后重算）；更长的内容照样撑开。"""
        # 不算「（已满）」：按它量会空出一大截，用满时撑宽一点即可
        quota = t("netbridge.quota_used", used=_SAMPLE_USED, max=_SAMPLE_MAX)
        metrics = self.provider_combo.fontMetrics()
        combo_text = max([metrics.horizontalAdvance(f"{t(f'netbridge.provider_{p}')} · {quota}")
                          for p in host_setup.PROVIDERS]
                         + [metrics.horizontalAdvance(f"{t('netbridge.provider_direct')} · "
                                                      f"{t('netbridge.quota_direct_ok')}")])
        self.provider_combo.setMinimumWidth(combo_text + _CONTROL_PADDING)
        node_text = self.node_button.fontMetrics().horizontalAdvance(t("netbridge.node_btn", node=_SAMPLE_NODE_NAME))
        self.node_button.setMinimumWidth(node_text + _CONTROL_PADDING)

    def showEvent(self, event) -> None:
        self._timer.start()
        self._update_row_widths()            # 构造时可能还没套上主题字体，显示时按实际字体再量一次
        self._load_overview()
        self.refresh()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    # ---- 名额用量 ----
    def _load_overview(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and self._overview and now - self._overview_at < _OVERVIEW_TTL_S:
            return
        self._overview_at = now
        self._overview_gen += 1
        gen = self._overview_gen
        self._overview = {}
        self.refresh()
        settings = self._settings()
        bridge = (settings["provider"], settings["tunnel"]) if settings and settings["enabled"] else (None, None)
        cluster = self._cluster

        def work():
            return {p: host_setup.provider_status(p, cluster, bridge[1] if p == bridge[0] else None)
                    for p in _CHOICES}

        def done(result) -> None:
            if gen == self._overview_gen:
                self._overview = result
                self.refresh()

        run_async(work, done, lambda _exc: None)

    def _traffic_left(self) -> int | None:
        """当前牵线隧道所在账号的剩余流量（字节）；自建节点、还没查到或查询失败时为 None。"""
        settings = self._settings()
        provider = settings.get("provider") if settings else None
        return (self._overview.get(provider) or {}).get("traffic_left") if provider else None

    def _quota_text(self, provider: str, current: bool) -> str:
        status = self._overview.get(provider)
        if status is None:
            return t("netbridge.quota_loading")
        if provider == host_setup.PROVIDER_DIRECT:     # 没有名额，只看本机有没有 IPv6
            return t("netbridge.quota_direct_ok") if status["ready"] else status["reason"]
        if not status["ready"] and status.get("used") is None:
            return status["reason"]
        if status.get("max") is None:
            return t("netbridge.quota_selfhost", used=status["used"])
        text = t("netbridge.quota_used", used=status["used"], max=status["max"])
        if status["used"] >= status["max"] and not current:
            text += t("netbridge.quota_full")
        return text

    # ---- 显示 ----
    def _settings(self):
        return app_settings.get_netbridge_host(self._cluster.path) if self._cluster else None

    def _selected_provider(self, settings) -> str | None:
        if settings and settings["enabled"] and settings["provider"]:
            return settings["provider"]
        # 关闭时保留着隧道：默认还用它（重新开启房间码不变），用户在下拉框改选了才换
        kept = settings["provider"] if settings else None
        return self._choice or kept or self._pick_provider(self._cluster)

    def refresh(self) -> None:
        cluster = self._cluster
        is_server = cluster is not None and cluster.source == SaveSource.SERVER
        self.not_server_label.setVisible(not is_server)
        for widget in (self.status_label, self.retry_button, self.copy_button, self.toggle_button,
                       self.hint_label, self.settings_button):
            widget.setVisible(is_server)
        if not is_server:
            self.heading.setText(t("netroom.title_none"))
            self.reply_button.setVisible(False)
            self.ipv6_label.setVisible(False)
            self.members.setVisible(False)
            if self._settings_dialog is not None:
                self._settings_dialog.close()
            return
        settings = self._settings()
        enabled = bool(settings and settings["enabled"])
        self.heading.setText(self._room_name(cluster))
        # 「开启房间」是主按钮，只在没开时显示；「关闭房间」在房间设置弹窗里
        self.toggle_button.setText(t("netbridge.busy") if self._busy else t("netroom.open_btn"))
        self.toggle_button.setEnabled(not self._busy)
        self.toggle_button.setVisible(not enabled or self._busy)
        self.provider_combo.setEnabled(not self._busy)
        self.copy_button.setEnabled(enabled and not self._busy)
        self.copy_button.setVisible(enabled)
        dialogs.set_variant(self.copy_button, "secondary" if self.toggle_button.isVisibleTo(self) else "primary")
        self._fill_providers(settings, enabled)
        status = self.ctx.netbridge_host.status(cluster) if enabled else {"state": "off"}
        self._show_status(status)
        self.retry_button.setVisible(status.get("state") == "running" and bool(status.get("relay")))
        self.reply_button.setVisible(enabled and host_setup.is_direct(settings) and status.get("state") == "running")
        self._show_members(enabled, status)
        self._refresh_settings_dialog(enabled)

    def _room_name(self, cluster) -> str:
        key = str(cluster.path)
        if key not in self._room_names:
            self._room_names[key] = host_setup.room_name(cluster)
        return self._room_names[key]

    def _show_members(self, enabled: bool, status: dict) -> None:
        state = status.get("state")
        direct = host_setup.is_direct(self._settings())
        self.hint_label.setText(t("netbridge.hint_direct" if direct else "netbridge.hint") if enabled
                                else t("netroom.intro_off"))
        # 琥珀色提醒（可能几条）：本机没有公网 IPv6、牵线隧道剩余流量不多
        warnings = []
        # 已告诉好友公网 IPv4 时，没有 IPv6 的好友仍能直连，不再提醒
        if state == "running" and not status.get("direct_ready") and not status.get("public_v4"):
            warnings.append(t("netroom.no_ipv6"))
        left = self._traffic_left() if enabled else None
        if left is not None and left < _LOW_TRAFFIC:
            warnings.append(t("netroom.low_traffic", size=fmt_bytes(left)))
        self.ipv6_label.setVisible(bool(warnings))
        if warnings:
            self.ipv6_label.setText("\n".join(warnings))
            self.ipv6_label.setStyleSheet(f"color: {theme.hex('BANNER_TEXT')};")   # 每次刷新重设，跟随主题切换
        self.members.setVisible(enabled)
        if not enabled:
            return
        name, source = self.ctx.netbridge_host.host_name()
        players = (status.get("players") or []) if state == "running" else []
        empty = {"running": t("netroom.empty"), "starting": t("netroom.empty_starting")}.get(state, "")
        server = t(f"netroom.server_{status.get('server') or 'offline'}")
        self.members.set_members(name, t("netroom.host_sub", source=t(f"netjoin.name_source_{source}"), server=server),
                                 players, empty)

    # ---- 房间设置弹窗 ----
    def _ui_parent(self):
        """提示框、选节点框的父窗口：房间设置弹窗开着时挂在它上面，免得被它挡住。"""
        dialog = self._settings_dialog
        return dialog if dialog is not None and dialog.isVisible() else self.window()

    def _open_settings(self) -> None:
        """房间设置弹窗：顶部房间名与状态；「牵线隧道」卡片（用途说明 + 隧道、节点、用量）；
        开着房时下面是「关闭房间」卡片（说明关闭后会怎样 + 红色按钮）；底部只有「完成」。"""
        if self._settings_dialog is None:          # 只建一次，关掉只是隐藏
            dialog = dialogs.Dialog(self.window(), t("netroom.settings_title"), "lg")
            # 房间名和状态同一行（同页面标题行）：两行可换行标签按换行估高，弹窗尺寸一变就会被拉开
            self._dlg_title = dialog.heading_label("")
            self._dlg_title.setWordWrap(False)
            self._dlg_status = dialog.text_label("")      # 出错时原因可能很长，允许换行，不撑宽弹窗
            title_row = QHBoxLayout()
            title_row.setSpacing(10)
            title_row.addWidget(self._dlg_title)
            title_row.addWidget(self._dlg_status, 1)
            dialog.body.addLayout(title_row)

            tunnel_card, tunnel_layout = section_card(t("netroom.tunnel_card"))
            self._dlg_tunnel_intro = dialog.text_label(t("netroom.tunnel_intro"), muted=True)
            tunnel_layout.addWidget(self._dlg_tunnel_intro)
            tunnel_layout.addSpacing(4)
            self.tunnel_title.hide()               # 卡片标题已经是「牵线隧道」，行首不再重复
            tunnel_layout.addWidget(self.body)
            self.body.show()
            dialog.body.addWidget(tunnel_card)

            # 「公网 IPv4 直连」卡片：有公网 IPv4 的房主让没有 IPv6 的好友也能直连（隧道牵线、不建隧道都能用）
            # 标题与开关同一行（不再单列一行开关说明）；下面一句用途、一行要做的事（端口醒目）、一行状态，
            # 地址来源、DDNS 等细节放悬停提示
            self._v4_card, v4_layout = section_card()
            v4_head = QHBoxLayout()
            v4_title = QLabel(t("netroom.v4_card"))
            v4_title.setProperty("heading", True)
            v4_title.setFont(theme.font("FONT_SIZE_BASE", bold=True))   # 同 section_card 的标题
            v4_head.addWidget(v4_title)
            v4_head.addStretch(1)
            self._v4_switch = ToggleSwitch(False)
            self._v4_switch.setToolTip(t("netroom.v4_switch"))
            self._v4_switch.toggled.connect(self._on_v4_toggled)
            v4_head.addWidget(self._v4_switch)
            v4_layout.addLayout(v4_head)
            self._v4_desc = dialog.text_label("", muted=True)
            self._v4_desc.setToolTip(t("netroom.v4_tip"))
            v4_layout.addWidget(self._v4_desc)
            # 用 UPnP 问路由器 WAN 口地址，替用户判断是不是真公网（路由器没开 UPnP 时说明判断不了）
            self._v4_router_label = dialog.text_label("")
            self._v4_router_label.setToolTip(t("netroom.v4_tip"))
            v4_layout.addWidget(self._v4_router_label)
            self._v4_need = dialog.text_label("")
            self._v4_need.setTextFormat(Qt.TextFormat.RichText)
            v4_layout.addWidget(self._v4_need)
            self._v4_status = dialog.text_label("")
            v4_layout.addWidget(self._v4_status)
            dialog.body.addWidget(self._v4_card)

            # 「房间码」卡片：房间码发错人、想让旧码作废时重新生成（开着房时才显示）
            self._code_card, code_layout = section_card(t("netroom.code_card"))
            code_row = QHBoxLayout()
            code_row.setSpacing(12)
            code_row.addWidget(dialog.text_label(t("netroom.regen_desc"), muted=True), 1)
            self._regen_button = dialogs.style_button(QPushButton(t("netroom.regen_btn")), "secondary")
            self._regen_button.setAutoDefault(False)
            self._regen_button.clicked.connect(self._regenerate_code)
            code_row.addWidget(self._regen_button)
            code_layout.addLayout(code_row)
            dialog.body.addWidget(self._code_card)

            self._close_card, close_layout = section_card(t("netroom.close_card"))
            close_row = QHBoxLayout()
            close_row.setSpacing(12)
            self._dlg_close_text = dialog.text_label(t("netroom.close_desc"), muted=True)
            self._close_room_button = dialogs.style_button(QPushButton(), "danger")
            self._close_room_button.setAutoDefault(False)
            self._close_room_button.clicked.connect(self._close_room)
            close_row.addWidget(self._dlg_close_text, 1)
            close_row.addWidget(self._close_room_button)
            close_layout.addLayout(close_row)
            dialog.body.addWidget(self._close_card)

            # 「保留的牵线隧道」卡片：关闭房间只停桥接、隧道保留（房间码不变），这里可以删掉腾出名额（关着房时才显示）
            self._release_card, release_layout = section_card(t("netroom.release_card"))
            release_row = QHBoxLayout()
            release_row.setSpacing(12)
            self._dlg_release_text = dialog.text_label("", muted=True)
            self._release_button = dialogs.style_button(QPushButton(t("netroom.release_btn")), "danger")
            self._release_button.setAutoDefault(False)
            self._release_button.clicked.connect(self._release_tunnel)
            release_row.addWidget(self._dlg_release_text, 1)
            release_row.addWidget(self._release_button)
            release_layout.addLayout(release_row)
            dialog.body.addWidget(self._release_card)

            # 多余的高度放到「完成」上方，不分给标题行（不然房间名上下空出一大块）
            dialog.body.addStretch(1)
            self._dlg_done = QPushButton(t("netroom.settings_done"))   # 不叫「关闭」，免得和「关闭房间」混淆
            self._dlg_done.clicked.connect(dialog.close)
            dialog.add_footer(right=[self._dlg_done])
            self._settings_dialog = dialog
        self._settings_dialog.setWindowTitle(t("netroom.settings_title"))
        self._load_overview()
        self.refresh()
        self._update_row_widths()                  # 按弹窗里的实际字体量下拉框、节点按钮
        self._scan_bridges()                       # 后台查三种穿透上这个存档留下的牵线隧道
        self._query_v4_router()                    # 后台问路由器 WAN 口地址，判断是不是真公网
        self._settings_dialog.adjustSize()
        # 弹窗只建一次、尺寸随内容变：每次打开都按当前尺寸摆到主窗口正中（Qt 只在第一次显示时居中）
        _center_frame_at(self._settings_dialog, self.window().frameGeometry().center())
        self._dlg_anchor = None                    # 刚摆到主窗口正中：下次重算按当前中心
        self._settings_dialog.open()
        QTimer.singleShot(0, self._fit_settings_dialog)   # 显示后按实际宽度再算一次高度

    def _refresh_settings_dialog(self, enabled: bool) -> None:
        if self._settings_dialog is None:
            return
        self._dlg_title.setText(self.heading.text())
        self._dlg_status.setText(self.status_label.text())
        self._dlg_status.setStyleSheet(self.status_label.styleSheet())
        self._dlg_close_text.setText(t("netroom.close_desc_direct" if host_setup.is_direct(self._settings())
                                       else "netroom.close_desc"))
        # 不建隧道时「好友经它找到你的房间」不成立，说明只看下拉框下面那句
        self._dlg_tunnel_intro.setVisible(self._selected_provider(self._settings()) != host_setup.PROVIDER_DIRECT)
        self._close_room_button.setText(t("netbridge.busy") if self._busy else t("netroom.close_btn"))
        self._close_room_button.setEnabled(not self._busy)
        self._close_card.setVisible(enabled)
        self._code_card.setVisible(enabled)
        self._regen_button.setEnabled(not self._busy)
        extra = self._spare_bridges(enabled)
        # 哪个平台没查成（网络、Token 失效等）要说出来：不然只列出查到的，看起来像那个平台上没有
        scan_errors = (getattr(self, "_bridge_scan", None) or ([], []))[1]
        kept = bool(extra) or bool(scan_errors)
        self._release_card.setVisible(kept)
        if kept:
            counts = {}
            for bridge in extra:
                counts[bridge["provider"]] = counts.get(bridge["provider"], 0) + 1
            where = t("netroom.release_sep").join(
                t("netroom.release_item", provider=t(f"netbridge.provider_{p}"), n=n) for p, n in counts.items())
            lines = [t("netroom.release_desc_open" if enabled else "netroom.release_desc", where=where)] if extra else []
            lines += [t("netroom.release_scan_failed", detail=detail) for detail in scan_errors]
            self._dlg_release_text.setText("\n".join(lines))
        self._release_button.setVisible(bool(extra))
        self._release_button.setEnabled(not self._busy)
        v4_rows = self._refresh_v4_card(enabled)
        # 卡片显隐变了（开关房间、删除隧道、公网 IPv4 状态行）：弹窗按内容收紧高度，不然多出的空白会把标题和状态行拉开；
        # 开关房间、换隧道后重新查一遍留下的牵线隧道
        cards = (enabled, kept, v4_rows)
        if cards != getattr(self, "_dlg_cards", None):
            if getattr(self, "_dlg_cards", None) is not None and cards[0] != self._dlg_cards[0]:
                self._scan_bridges()
            self._dlg_cards = cards
            if self._settings_dialog.isVisible():
                QTimer.singleShot(0, self._fit_settings_dialog)

    # ---- 公网 IPv4 直连 ----
    def _refresh_v4_card(self, enabled: bool) -> tuple:
        """刷新「公网 IPv4 直连」卡片，返回影响弹窗高度的部分（说明与状态行的文字）。
        不建隧道时说明换成「地址写进房间码」的版本。"""
        settings = self._settings()
        direct = self._selected_provider(settings) == host_setup.PROVIDER_DIRECT
        on = bool(settings and settings.get("public_v4"))
        self._v4_switch.setChecked(on)
        self._v4_switch.setEnabled(not self._busy)
        port = settings["direct_port"] if settings else host_setup.DEFAULT_DIRECT_PORT
        self._v4_desc.setText(t("netroom.v4_desc_direct" if direct else "netroom.v4_desc"))
        # 端口加粗、主题色（每次刷新重设颜色，跟随主题切换）；其余文字照常转义
        mark = "\x00"
        need = html.escape(t("netroom.v4_need", port=mark))
        self._v4_need.setText(need.replace(mark, f'<b style="color:{theme.hex("PRIMARY")}">{port}</b>'))
        text, color = self._v4_status_text(enabled, on)
        self._v4_status.setText(text)
        self._v4_status.setVisible(bool(text))
        if color:
            self._v4_status.setStyleSheet(f"color: {theme.hex(color)};")   # 每次刷新重设，跟随主题切换
        router_text, router_color = self._v4_router_text(enabled)
        self._v4_router_label.setText(router_text)
        self._v4_router_label.setStyleSheet(f"color: {theme.hex(router_color)};")
        return direct, text, router_text

    def _query_v4_router(self) -> None:
        """后台用 UPnP 问路由器 WAN 口地址；距上次不到 _V4_ROUTER_TTL_S 秒或正在查时不重复。
        只在局域网收发，不联网、不加端口映射。"""
        entry = self._v4_router
        if self._v4_router_busy or (entry is not None and time.monotonic() - entry[0] < _V4_ROUTER_TTL_S):
            return
        self._v4_router_busy = True

        def finish(result) -> None:
            self._v4_router_busy = False
            self._v4_router = (time.monotonic(), result)
            self.refresh()

        run_async(upnp_wan.query_wan_ip, finish, lambda _exc: finish(None))

    def _v4_router_text(self, enabled: bool) -> tuple[str, str]:
        """（文字, 颜色键）：路由器 WAN 口是不是公网地址。WAN 口是公网、本机也查到了公网 IPv4 时再对一下，
        不一样多半是开着代理或有多条宽带。不显示 WAN 口地址本身（截图、日志包会发到群里）。"""
        if self._v4_router is None:
            return t("netroom.v4_router_checking"), "TEXT_MUTED"
        result = self._v4_router[1]
        kind = upnp_wan.wan_kind(result.wan_ip) if result is not None and result.wan_ip else "unknown"
        if kind == "public":
            public = self.ctx.netbridge_host.status(self._cluster).get("public_v4") if enabled else None
            if public and public != result.wan_ip:
                return t("netroom.v4_router_mismatch"), "BANNER_TEXT"
            return t("netroom.v4_router_public"), "SUCCESS"
        if kind in ("cgnat", "private"):
            return t(f"netroom.v4_router_{kind}"), "BANNER_TEXT"
        return t("netroom.v4_router_unknown"), "TEXT_MUTED"

    def _v4_status_text(self, enabled: bool, on: bool) -> tuple[str, str | None]:
        """（文字, 颜色键）：开关打开时说明是否已告诉好友公网 IPv4；没打开时不显示。"""
        if not on:
            return "", None
        if not enabled:
            return t("netroom.v4_status_closed"), "TEXT_MUTED"
        status = self.ctx.netbridge_host.status(self._cluster)
        if status.get("state") != "running" or not status.get("v4"):
            return t("netroom.v4_status_checking"), "TEXT_MUTED"   # 刚打开开关，桥接正按新设置重启
        if not status.get("v4_ready"):
            return t("netroom.v4_status_port", port=status.get("v4_port")), "ERROR"
        reason = status.get("v4_reason")
        if reason and reason != "checking":
            return t(f"netroom.v4_reason_{reason}"), "BANNER_TEXT"
        if not status.get("public_v4"):
            return t("netroom.v4_status_checking"), "TEXT_MUTED"
        n = sum(1 for p in status.get("players") or [] if p.get("direct_v4"))
        return t("netroom.v4_status_ok", addr=mask_ip(status["public_v4"]), port=status.get("v4_port"), n=n), "SUCCESS"

    def _on_v4_toggled(self, value: bool) -> None:
        cluster = self._cluster
        if cluster is None or self._busy:
            self.refresh()
            return
        settings = dict(host_setup.ensure_host_settings(cluster))
        settings["public_v4"] = value
        app_settings.set_netbridge_host(cluster.path, settings)
        if settings["enabled"]:
            self.ctx.netbridge_host.restart(cluster)      # 按新设置重新拉起桥接（好友会自动重连）
            if host_setup.is_direct(settings):            # 不建隧道：公网地址在房间码里，开关一变房间码就变
                dialogs.show_toast(self._ui_parent(), t("netroom.v4_code_changed"))
        self.refresh()

    # ---- 留下的牵线隧道 ----
    def _scan_bridges(self) -> None:
        """后台在 Lolia、樱花、自建节点上找这个存档的所有牵线隧道（含换类型 / 换节点时没删成的旧隧道）。"""
        cluster = self._cluster
        self._bridge_scan_gen = getattr(self, "_bridge_scan_gen", 0) + 1
        gen = self._bridge_scan_gen
        self._bridge_scan = None
        if cluster is None or cluster.source != SaveSource.SERVER:
            return

        def done(result) -> None:
            if gen == self._bridge_scan_gen and cluster is self._cluster:
                self._bridge_scan = result
                self.refresh()

        run_async(lambda: host_setup.find_bridges(cluster), done, lambda _exc: None)

    def _spare_bridges(self, enabled: bool) -> list[dict]:
        """可以删的牵线隧道：房间关着时是查到的全部；开着时去掉正在用的那条（只剩别的平台、旧节点上的）。"""
        found = (getattr(self, "_bridge_scan", None) or ([], []))[0]
        settings = self._settings()
        if not enabled or not settings:
            return list(found)
        provider, tunnel = settings.get("provider"), str(settings.get("tunnel"))
        return [b for b in found if b["provider"] != provider
                or (provider != host_setup.PROVIDER_SELFHOST and str(b["tunnel"]) != tunnel)]

    def _fit_settings_dialog(self) -> None:
        """按内容重设弹窗大小，保持中心位置不动。"""
        dialog = self._settings_dialog
        if dialog is None or not dialog.isVisible():
            return
        frame = dialog.frameGeometry()
        anchor = self._dlg_anchor
        center = anchor[1] if anchor is not None and anchor[0] == frame.top() else frame.center()
        # 说明文字在嵌套的子控件里：改了文字后布局更新要靠排队的 LayoutRequest 逐层往上传，不先处理掉，
        # 下面算出的是上一次文字的高度（实测换长说明算出短的高），设下去比最小高度还小，
        # Windows 拒绝并打出 QWindowsWindow::setGeometry: Unable to set geometry 警告
        QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
        dialog.adjustSize()
        # adjustSize 按折行估的高度偏大：按实际宽度算换行后的高度（卡片说明文字是可换行标签）
        layout = dialog.layout()
        height = layout.totalHeightForWidth(dialog.width()) if layout.hasHeightForWidth() else -1
        if height > 0:
            dialog.resize(dialog.width(), max(height, layout.totalMinimumSize().height()))
        _center_frame_at(dialog, center)
        self._dlg_anchor = (dialog.frameGeometry().top(), center)

    def _release_tunnel(self) -> None:
        """一起删掉这个存档留下的牵线隧道（三种穿透上查到的全部；开着房时不动正在用的那条），腾出名额。
        房间关着时这个存档的房间设置一起清掉，之后再开房会建新隧道、房间码会变；
        账号上的隧道删不掉（没登录、没 Token、网络失败）时提示原因，本地照样清掉。"""
        cluster = self._cluster
        settings = self._settings()
        enabled = bool(settings and settings["enabled"])
        bridges = self._spare_bridges(enabled)
        if cluster is None or self._busy or not bridges:
            return
        if not dialogs.ask_yes_no(self._ui_parent(), t("netroom.release_card"),
                                  t("netroom.release_confirm_open" if enabled else "netroom.release_confirm"),
                                  danger=True):
            return
        # 关着房：先在界面线程清掉房间设置、停桥接、删本地配置（账号上的隧道下面按查到的列表删）
        release = None if enabled else self.ctx.netbridge_host.release_cluster(cluster, False)
        if not enabled:
            self._codes.pop(str(cluster.path), None)
        self._set_busy(True)

        def work() -> list[str]:
            failures = release() if release is not None else []
            return failures + host_setup.delete_found_bridges(cluster, bridges, keep_config=enabled)

        def done(failures: list[str]) -> None:
            self._set_busy(False)
            self._load_overview(force=True)        # 名额用量变了
            self._scan_bridges()
            if failures:
                dialogs.show_warning(self._ui_parent(), t("netroom.release_card"),
                                     t("netroom.release_partial", detail="\n".join(failures)))
            else:
                dialogs.show_toast(self._ui_parent(), t("netroom.released"))

        def error(exc: Exception) -> None:
            self._set_busy(False)
            self._scan_bridges()
            dialogs.show_error(self._ui_parent(), t("netroom.release_card"), t("netroom.release_partial", detail=exc))

        run_async(work, done, error)

    def _kick(self, player_id: str, name: str) -> None:
        cluster = self._cluster
        if cluster is None:
            return
        if not dialogs.ask_yes_no(self._ui_parent(), t("netroom.kick_title"), t("netroom.kick_confirm", name=name),
                                  danger=True):
            return
        if self.ctx.netbridge_host.kick(cluster, player_id):
            dialogs.show_toast(self._ui_parent(), t("netroom.kicked", name=name))

    def _regenerate_code(self) -> None:
        cluster = self._cluster
        if cluster is None or self._busy:
            return
        if not dialogs.ask_yes_no(self._ui_parent(), t("netroom.regen_btn"), t("netroom.regen_confirm"), danger=True):
            return
        self.ctx.netbridge_host.regenerate_code(cluster)
        self._codes.pop(str(cluster.path), None)
        self.refresh()
        if dialogs.ask_yes_no(self._ui_parent(), t("netroom.regen_btn"), t("netroom.regen_done")):
            self._copy_code()

    def _close_settings(self) -> None:
        """迁移开始、要去别的页签处理时关掉房间设置：后面的进度和提示都在页面上，不叠在弹窗后面。"""
        if self._settings_dialog is not None and self._settings_dialog.isVisible():
            self._settings_dialog.close()

    def _close_room(self) -> None:
        settings = self._settings()
        if not settings or not settings["enabled"] or self._busy:
            return
        self._disable(settings)
        settings = self._settings()
        if not (settings and settings["enabled"]) and self._settings_dialog is not None:
            self._settings_dialog.close()

    def _rename_me(self) -> None:
        from dstools.qt.tunnel.netbridge_join import TextInputDialog
        from dstools.shared.app_settings import set_netbridge_my_name

        name, source = self.ctx.netbridge_host.host_name()
        dialog = TextInputDialog(self._ui_parent(), t("netjoin.rename_me_title"), t("netroom.rename_prompt"),
                                 name if source == identity.SOURCE_CUSTOM else "", identity.MAX_NAME,
                                 placeholder=t("netjoin.rename_me_placeholder"))
        if not dialog.exec() or dialog.value is None:
            return
        set_netbridge_my_name(identity.clean_name(dialog.value))
        self.ctx.netbridge_player.name_changed()   # 主窗口据此给在线好友补发房主名字，这里随 renamed 刷新

    def _fill_providers(self, settings, enabled: bool) -> None:
        selected = self._selected_provider(settings)
        combo = self.provider_combo
        texts = [f"{t(f'netbridge.provider_{p}')} · "
                 f"{self._quota_text(p, enabled and p == settings['provider'])}" for p in _CHOICES]
        index = _CHOICES.index(selected) if selected in _CHOICES else -1
        # 只在内容变了时重建：好友列表每 2 秒刷新一次，每次都重建会把正在展开的下拉列表关掉
        if [combo.itemText(i) for i in range(combo.count())] != texts or combo.currentIndex() != index:
            combo.blockSignals(True)
            combo.clear()
            for provider, text in zip(_CHOICES, texts):
                combo.addItem(text, provider)
            combo.setCurrentIndex(index)
            combo.blockSignals(False)
        # 说明：这种隧道占什么；节点按钮显示牵线隧道的节点（已开启时是它实际所在的节点）
        status = self._overview.get(selected) or {}
        lines = [t(f"netbridge.desc_{selected}")] if selected else [t("netbridge.desc_none")]
        if status and not status.get("ready") and status.get("reason") and status.get("used") is not None:
            lines.append(status["reason"])
        if status.get("traffic_left") is not None:   # 好友走中继的流量从这里扣
            lines.append(t("netbridge.traffic_left", size=fmt_bytes(status["traffic_left"])))
        # 查询中也显示（不然查完才冒出来，后面的按钮跟着跳）；没登录 / 没 Token 时隐藏
        node_name = status.get("node_name")
        if not status:
            node_text = t("netbridge.node_btn", node=t("netbridge.quota_loading"))
        else:
            node_text = t("netbridge.node_btn", node=node_name) if node_name else t("netbridge.node_btn_none")
        self.node_button.setText(node_text)
        self.node_button.setVisible(selected in (host_setup.PROVIDER_LOLIA, host_setup.PROVIDER_SAKURA)
                                    and (not status or status.get("used") is not None))
        self.node_button.setEnabled(not self._busy and not self._picking)
        self.refresh_button.setVisible(selected != host_setup.PROVIDER_DIRECT)   # 不建隧道没有名额、用量可刷新
        text = "\n".join(lines)
        if text != self.desc_label.text():
            self.desc_label.setText(text)
            # 换隧道类型后说明行数会变（「仅 IPv6」那段很长）：房间设置弹窗跟着重算高度，不然文字被挤在原高度里截断
            dialog = self._settings_dialog
            if dialog is not None and dialog.isVisible():
                QTimer.singleShot(0, self._fit_settings_dialog)

    def _retry_direct(self) -> None:
        if self._cluster is not None and self.ctx.netbridge_host.retry_direct(self._cluster):
            dialogs.show_toast(self._ui_parent(), t("netlog.retry_sent"))

    def _set_status(self, text: str, color_key: str, tooltip: str = "") -> None:
        self.status_label.setText(f"● {text}")
        self.status_label.setStyleSheet(f"color: {theme.hex(color_key)};")
        self.status_label.setToolTip(tooltip)

    def _show_status(self, status: dict) -> None:
        state = status.get("state")
        if state == "off":
            self._set_status(t("netbridge.status_off"), "TEXT_MUTED")
        elif state == "error":
            # 原因直接写在状态后面（页面空间够），不用再悬停看
            self._set_status(f"{t('netbridge.status_error')}：{status.get('error', '')}", "ERROR")
        elif state == "running":
            server = t(f"netroom.server_{status.get('server') or 'offline'}")
            # 有好友时不再重复服务器状态（房间成员里房主那一行写着），状态行短一些，不被右边按钮挤到折行
            if status.get("players") and status.get("relay"):
                self._set_status(t("netroom.status_players", n=len(status["players"]),
                                   direct=status.get("direct", 0), relay=status.get("relay", 0)), "SUCCESS")
            elif status.get("players"):
                self._set_status(t("netroom.status_players_direct", n=len(status["players"])), "SUCCESS")
            else:
                self._set_status(t("netroom.status_open", server=server), "SUCCESS")
        else:
            self._set_status(t("netbridge.status_starting"), "TEXT_MUTED")

    def log_headline(self) -> tuple[str, str | None]:
        """连接日志窗口最上面的大字：沿用状态行（「直连 N · 中继 N」等）；有人走中继时琥珀色，全直连绿色。"""
        cluster = self._cluster
        if cluster is None or cluster.source != SaveSource.SERVER:
            return t("netlog.headline", state=t("netbridge.status_off")), None
        settings = self._settings()
        enabled = bool(settings and settings["enabled"])
        status = self.ctx.netbridge_host.status(cluster) if enabled else {"state": "off"}
        text = t("netlog.headline", state=self.status_label.text().lstrip("● "))
        if status.get("state") == "error":
            return text, TAG_DOWN
        if status.get("state") == "running" and status.get("players"):
            return text, TAG_RELAY if status.get("relay") else TAG_DIRECT
        return text, None

    def _running_status(self) -> dict | None:
        """房间开着（running）时的状态快照，否则 None。"""
        cluster = self._cluster
        if cluster is None or cluster.source != SaveSource.SERVER:
            return None
        settings = self._settings()
        if not (settings and settings["enabled"]):
            return None
        status = self.ctx.netbridge_host.status(cluster)
        return status if status.get("state") == "running" else None

    def log_status(self) -> tuple[list, list[str]]:
        """连接日志卡片的（概要小标签, 详细状态行）。概要固定三项（直连通道、好友人数、中继流量合计），
        好友再多也只占一行；每个好友一行的详情只在勾选「显示详细日志」时显示。"""
        status = self._running_status()
        if status is None:
            return [], []
        players = status.get("players") or []
        ready = bool(status.get("direct_ready"))
        kb = round(sum(p.get("relay_bytes") or 0 for p in players) / 1024)
        chips = [
            chip(t("netlog.chip_direct"), t("netlog.chip_ready" if ready else "netlog.chip_none"),
                 None if ready else "BANNER_TEXT"),
            chip(t("netlog.chip_friends"), t("netlog.chip_friends_value", n=len(players),
                                             direct=status.get("direct", 0), relay=status.get("relay", 0))
                 if players else "0"),
            chip(t("netlog.chip_traffic"), f"{kb} KB"),
        ]
        return chips, self.log_status_lines(status)

    def log_status_lines(self, status: dict | None = None) -> list[str]:
        """连接日志卡片的详细状态行：开着房时的直连通道和每个好友的路径详情；其它时候为空。
        不写房间码和节点地址。"""
        status = status or self._running_status()
        if status is None:
            return []
        lines = []
        lines.append(t("netlog.direct_ready" if status.get("direct_ready") else "netlog.direct_none"))
        players = status.get("players") or []
        if not players:
            lines.append(t("netlog.host_no_players"))
        for player in players:
            pid = player.get("id", "?")
            lines.append(t("netlog.host_player", who=f"{player['name']}（{pid}）" if player.get("name") else pid,
                           path=t(path_key(player)),
                           switches=player.get("switches", 0), direct=fmt_ms(player.get("direct_rtt_ms")),
                           relay=fmt_ms(player.get("relay_rtt_ms")),
                           kb=round((player.get("relay_bytes") or 0) / 1024)))
        return lines

    def _on_host_changed(self, cluster_path: str) -> None:
        if self._cluster is not None and str(self._cluster.path) == cluster_path:
            self.refresh()

    def _on_config_saved(self, cluster) -> None:
        self._codes.pop(str(cluster.path), None)        # 服务器密码、端口可能变了
        self._room_names.pop(str(cluster.path), None)   # 服务器名可能改了（NetbridgeHost 会立即同步给在线好友）
        self.refresh()

    # ---- 选择隧道类型 ----
    def _pick_provider(self, cluster) -> str | None:
        """默认跟游戏映射用同一种穿透；没开游戏映射时按已配置的选。"""
        if cluster is None:
            return None
        owners = {self.ctx.mapping_owner(cluster, shard) for shard in cluster.shards}
        for provider in host_setup.PROVIDERS:
            if provider in owners:
                return provider
        if lolia_api.is_logged_in():
            return host_setup.PROVIDER_LOLIA
        if app_settings.get_selfhost_frp_server():
            return host_setup.PROVIDER_SELFHOST
        if app_settings.get_sakura_token():
            return host_setup.PROVIDER_SAKURA
        return None

    def _on_provider_activated(self, index: int) -> None:
        provider = self.provider_combo.itemData(index)
        settings = self._settings()
        if settings and settings["enabled"]:
            if provider != settings["provider"]:
                self._switch(provider)
            return
        self._choice = provider
        self.refresh()

    def _on_pick_node(self, provider: str | None = None, then=None) -> None:
        """选牵线隧道的节点（provider 为空时是下拉框当前那种）：后台读节点列表后弹出与「内网穿透」页相同的
        选择框。只记下来供开启时用；已开启且就是这种隧道时，选了别的节点就迁移过去。
        then：记下节点后接着做的事（开启时还没选节点，选好后继续开启）。"""
        provider = provider or self._selected_provider(self._settings())
        cluster = self._cluster
        if (provider not in (host_setup.PROVIDER_LOLIA, host_setup.PROVIDER_SAKURA) or cluster is None
                or self._busy or self._picking):
            return
        current = (self._overview.get(provider) or {}).get("node_id")
        self._set_picking(True)

        def work():
            if provider == host_setup.PROVIDER_LOLIA:
                return lolia_choices(*host_setup.lolia_node_options())
            nodes, level, loads = host_setup.sakura_node_options()
            return sakura_choices(sakura_rows(nodes, level), loads)

        def done(choices) -> None:
            if not self.isVisible() or self._cluster is not cluster:     # 读列表期间切了存档
                self._set_picking(False)
                return
            dialog = NodePickerDialog(self._ui_parent(), t("netbridge.node_picker_title"), choices, current)
            accepted = dialog.exec()
            self._set_picking(False)
            if not accepted or dialog.result_id is None or (dialog.result_id == current and then is None):
                return
            node_id = dialog.result_id
            settings = self._settings()
            if settings and settings["enabled"] and settings["provider"] == provider:
                name = next((c.name for c in choices if c.node_id == node_id), str(node_id))
                self._switch(provider, node_id=node_id, node_name=name)
                return
            host_setup.remember_bridge_node(cluster, provider, node_id)
            self._load_overview(force=True)
            if then is not None:
                then()

        def error(exc: Exception) -> None:
            self._set_picking(False)
            dialogs.show_error(self._ui_parent(), t("netbridge.label"), t("netbridge.node_load_failed", detail=exc))

        run_async(work, done, error)

    def _set_picking(self, picking: bool) -> None:
        self._picking = picking
        self.node_button.setEnabled(not self._busy and not picking)

    # ---- 开启 / 关闭 / 迁移 ----
    def _on_toggle(self) -> None:
        settings = self._settings()
        if settings and settings["enabled"]:
            self._disable(settings)
        else:
            self._enable()

    def _goto_tunnel_tab(self, text_key: str) -> None:
        if dialogs.ask_yes_no(self._ui_parent(), t("netbridge.label"), t(text_key)):
            self._close_settings()
            self.ctx.goto_tab("sakura")

    def _check_ready(self, provider: str | None, node_id: int | None = None, retry=None):
        """开启/迁移前检查这种隧道能不能用：返回 (能用, 节点ID)；不能用时已提示去隧道页处理，
        还没选节点时打开选节点，选好后调用 retry 重新走一遍。node_id 为空时用 host_setup.bridge_node_id()。"""
        if provider is None:
            self._goto_tunnel_tab("netbridge.need_tunnel")
            return False, None
        if provider == host_setup.PROVIDER_DIRECT:
            from dstools.features.netbridge import ipv6_addr
            settings = self._settings()
            # 本机读网卡，很快；没有 IPv6 又没开公网 IPv4 就开不了，说明原因
            if not ipv6_addr.stable_ipv6() and not (settings and settings.get("public_v4")):
                dialogs.show_error(self._ui_parent(), t("netbridge.label"), t("netbridge.err_no_ipv6"))
                return False, None
            return True, None
        if provider == host_setup.PROVIDER_LOLIA:
            if not lolia_api.is_logged_in():
                self._goto_tunnel_tab("netbridge.need_lolia_login")
                return False, None
            node_id = node_id if node_id is not None else host_setup.bridge_node_id(provider, self._cluster)
            if node_id is None:
                self._on_pick_node(provider, then=retry)
                return False, None
            return True, node_id
        if provider == host_setup.PROVIDER_SAKURA:
            if not app_settings.get_sakura_token():
                self._goto_tunnel_tab("netbridge.need_sakura")
                return False, None
            # 樱花牵线隧道要用樱花自己的 frpc：没下载或被拦截时先处理，免得建好隧道、换了房间码却开不起来
            from dstools.features.sakura.frpc_recovery import inspect_sakura_frpc
            health = inspect_sakura_frpc()
            if not health.ready:
                # 原因记进连接日志（缺文件 / 被拦截 / 读不了 + 系统报错），排查时不用猜
                self.ctx.netbridge_host.note(self._cluster, f"樱花 frpc 检查未通过：{health.status} {health.detail}".strip())
                if health.status == "not_downloaded":
                    self._download_sakura_frpc(retry)
                else:                              # 被拦截、读不了：要在樱花页按提示恢复
                    self._goto_tunnel_tab("netbridge.need_sakura_frpc")
                return False, None
            node_id = node_id if node_id is not None else host_setup.bridge_node_id(provider, self._cluster)
            if node_id is None:
                self._on_pick_node(provider, then=retry)
                return False, None
            return True, node_id
        if not app_settings.get_selfhost_frp_server():
            self._goto_tunnel_tab("netbridge.need_selfhost")
            return False, None
        return True, None

    def _download_sakura_frpc(self, retry) -> None:
        """樱花 frpc 还没下载（发布版不打包；工具包升级后旧版副本也校验不过）：同樱花页，问一句就下载，
        下好后接着做 retry（开启或换隧道）。"""
        from dstools.features.sakura.frpc_recovery import SAKURA_FRPC_ARCHIVE, inspect_sakura_frpc
        from dstools.qt.tool_download import download_tool_with_dialog
        from dstools.shared import tool_store

        tool = tool_store.store_tool(SAKURA_FRPC_ARCHIVE)
        if not dialogs.ask_yes_no(self._ui_parent(), t("sakura.frpc_download_title"),
                                  t("sakura.frpc_download_confirm", size=f"{tool.size / 1e6:.1f}")):
            self.refresh()                         # 下拉框退回当前隧道
            return

        def downloaded(_path) -> None:
            self.refresh()
            if retry is not None and inspect_sakura_frpc().ready:
                retry()

        download_tool_with_dialog(self._ui_parent(), SAKURA_FRPC_ARCHIVE, t("sakura.frpc_download_title"), downloaded)

    def _prepare_work(self, cluster, provider: str, node_id):
        """返回在工作线程里建好桥接隧道的函数（结果为 (设置, 隧道信息)）。"""
        server_clusters = [c for c in self.ctx.env.clusters if c.source == SaveSource.SERVER]

        def work():
            settings = host_setup.ensure_host_settings(cluster)
            if provider == host_setup.PROVIDER_DIRECT:
                return settings, host_setup.prepare_direct_bridge(bool(settings.get("public_v4")))
            if provider == host_setup.PROVIDER_LOLIA:
                return settings, host_setup.prepare_lolia_bridge(cluster, node_id)
            if provider == host_setup.PROVIDER_SAKURA:
                return settings, host_setup.prepare_sakura_bridge(cluster, node_id)
            return settings, host_setup.prepare_selfhost_bridge(cluster, _selfhost_used_ports(),
                                                                _local_world_ports(server_clusters))

        return work

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.refresh()

    def _after_bridge_built(self, cluster, provider: str, node_id, old: dict | None = None) -> None:
        if node_id is not None:
            host_setup.remember_bridge_node(cluster, provider, node_id)    # 关闭后再开启默认用这个节点
        self._codes.pop(str(cluster.path), None)
        self._set_busy(False)
        self.ctx.netbridge_host.restart(cluster)
        self._load_overview(force=True)
        if provider == host_setup.PROVIDER_SELFHOST:
            self.ctx.check_selfhost_firewall(cluster)   # 服务器防火墙没放行桥接端口时提示放行
        self._remind_if_code_changed(cluster, old)

    def _remind_if_code_changed(self, cluster, old: dict | None) -> None:
        """房间码真的变了（中继节点、端口或密钥不同；兜底 IP 不算）才提醒，并可一键复制新房间码。
        第一次开启（以前没有房间码）不提醒；重新开启复用了原隧道时房间码不变，也不打扰。"""
        new = self._settings()
        if not old or not new:
            return
        if host_setup.is_direct(old) or host_setup.is_direct(new):
            # 隧道牵线 ↔ 仅 IPv6：房间码一定变了。两边都是仅 IPv6（重新开启）时地址没变房间码就不变，不提醒；
            # 以前是隧道但从没建成过（第一次开启）也不提醒
            if host_setup.is_direct(old) == host_setup.is_direct(new):
                return
            if not host_setup.is_direct(old) and not old.get("relay_port"):
                return
        elif not old.get("relay_port") or not old.get("host") or not new.get("relay_port"):
            return
        elif host_setup.room_code_of(old).same_room(host_setup.room_code_of(new)):
            return
        self.ctx.netbridge_host.note(cluster, "房间码已变（换了牵线隧道、节点或端口），旧房间码不能再用，需要把新房间码发给好友")
        if dialogs.ask_yes_no(self._ui_parent(), t("netbridge.label"), t("netbridge.code_changed")):
            self._copy_code()

    def _enable(self) -> None:
        cluster = self._cluster
        if cluster is None or self._busy:
            return
        provider = self._selected_provider(self._settings())
        ok, node_id = self._check_ready(provider, retry=self._enable)
        if not ok:
            return
        if not dialogs.ask_yes_no(self._ui_parent(), t("netbridge.label"),
                                  t("netbridge.enable_confirm", where=t(f"netbridge.where_{provider}"))):
            return
        self._set_busy(True)

        def done(result) -> None:
            settings, info = result
            old = dict(settings)
            settings.update(enabled=True, provider=provider, **info)
            app_settings.set_netbridge_host(cluster.path, settings)
            self._choice = None
            self._after_bridge_built(cluster, provider, info.get("node"), old)
            # 关闭期间改选了别的隧道类型：保留着的旧类型隧道删掉（同一种隧道已被复用或迁移，不用管）
            self._delete_old_provider(cluster, old, provider)

        def error(exc: Exception) -> None:
            self._set_busy(False)
            dialogs.show_error(self._ui_parent(), t("netbridge.label"), t("netbridge.enable_failed", detail=exc))

        run_async(self._prepare_work(cluster, provider, node_id), done, error)

    def _switch(self, provider: str, node_id: int | None = None, node_name: str = "") -> None:
        """已开启时换隧道类型，或（给了 node_id）把同一种隧道迁到这个节点：先建新隧道，成功后改设置、
        重启桥接，再删旧隧道。"""
        cluster = self._cluster
        if cluster is None or self._busy:
            return
        migrate = node_id is not None
        ok, node_id = self._check_ready(provider, node_id, retry=None if migrate else lambda: self._switch(provider))
        text = (t("netbridge.migrate_confirm", node=node_name) if migrate
                else t("netbridge.switch_confirm_direct") if provider == host_setup.PROVIDER_DIRECT
                else t("netbridge.switch_confirm", where=t(f"netbridge.where_{provider}")))
        if not ok or not dialogs.ask_yes_no(self._ui_parent(), t("netbridge.label"), text):
            self.refresh()                                  # 下拉框退回当前隧道
            return
        self._close_settings()                              # 迁移进度看页面状态，完成后的提示也弹在主窗口上
        self._set_busy(True)

        def done(result) -> None:
            settings, info = result
            old = dict(settings)
            settings.update(enabled=True, provider=provider, **info)
            app_settings.set_netbridge_host(cluster.path, settings)
            self._after_bridge_built(cluster, provider, info.get("node"), old)
            self._delete_old_provider(cluster, old, provider)

        def error(exc: Exception) -> None:
            self._set_busy(False)
            dialogs.show_error(self._ui_parent(), t("netbridge.label"), t("netbridge.switch_failed", detail=exc))

        run_async(self._prepare_work(cluster, provider, node_id), done, error)

    def _delete_old_provider(self, cluster, old: dict, provider: str) -> None:
        """换了隧道类型（开启时改选、已开启时切换）：新隧道建好后删掉旧类型那条。同一种隧道迁移时旧隧道已处理
        （Lolia 建新删旧，樱花原隧道迁移）。Lolia、自建节点共用一个 frpc 配置文件：新隧道是这两种时配置已写好，
        清理旧隧道时不能删。"""
        if not old.get("provider") or old["provider"] == provider:
            return
        # 新的是樱花或仅 IPv6 时共用的 frpc 配置已没人用，跟着旧隧道删掉
        keep = provider in (host_setup.PROVIDER_LOLIA, host_setup.PROVIDER_SELFHOST)

        def finished() -> None:
            # 建好新隧道时刷过一次用量，那时旧隧道还没删：删完再刷一次，下拉框里旧平台的「已用 N 条」才对
            self._load_overview(force=True)
            self._scan_bridges()

        def failed(exc: Exception) -> None:
            finished()
            dialogs.show_warning(self._ui_parent(), t("netbridge.label"), t("netbridge.disable_failed", detail=exc))

        run_async(lambda: host_setup.delete_bridge(cluster, old, keep_config=keep), lambda _r: finished(), failed)

    def _disable(self, settings: dict) -> None:
        """关闭：停止桥接，牵线隧道和设置都保留，下次开启复用同一条隧道、房间码不变；删除存档时才删隧道。"""
        cluster = self._cluster
        if not dialogs.ask_yes_no(self._ui_parent(), t("netbridge.label"), t("netbridge.disable_confirm"),
                                  danger=True):
            return
        self._choice = None
        settings.update(enabled=False)
        app_settings.set_netbridge_host(cluster.path, settings)
        self.ctx.netbridge_host.restart(cluster)
        self.refresh()

    # ---- 复制房间码 ----
    def _copy_code(self, tries: int = 0) -> None:
        cluster = self._cluster
        if cluster is None:
            return
        if host_setup.is_direct(self._settings()):
            # 仅 IPv6：房间码取自运行中的桥接（本机地址会变，不缓存）；刚开启时桥接还没绑上地址，稍等再试
            code = self.ctx.netbridge_host.room_code(cluster)
            if code:
                self._put_on_clipboard(code)
            elif tries < _COPY_RETRIES:
                QTimer.singleShot(_COPY_RETRY_MS, lambda: self._cluster is cluster and self._copy_code(tries + 1))
            else:
                dialogs.show_error(self._ui_parent(), t("netbridge.label"), t("netbridge.copy_direct_failed"))
            return
        key = str(cluster.path)
        if key in self._codes:
            self._put_on_clipboard(self._codes[key])
            return
        settings = self._settings()

        def work():
            from dstools.shared.host_resolve import resolve_for_players
            # 房间码存节点域名，另带解析出的 IP 兜底（玩家先解析域名，节点换 IP 后旧房间码照用）
            return host_setup.build_room_code(settings, resolve_for_players(settings["host"]))

        def done(code: str) -> None:
            self._codes[key] = code
            if self._cluster is cluster:
                self._put_on_clipboard(code)

        def error(exc: Exception) -> None:
            dialogs.show_error(self._ui_parent(), t("netbridge.label"), t("netbridge.copy_failed", detail=exc))

        run_async(work, done, error)

    def _paste_reply(self) -> None:
        """粘贴好友回码（仅 IPv6）：剪贴板里就是回码时预先填好。回码不对时说明原因，可以改了再确定。"""
        from dstools.features.netbridge import reply_code
        from dstools.qt.tunnel.netbridge_join import TextInputDialog

        cluster = self._cluster
        if cluster is None:
            return
        clip = (QGuiApplication.clipboard().text() or "").strip()
        value = clip if clip.upper().startswith(reply_code.PREFIX.rstrip("-")) and len(clip) < 200 else ""
        prompt = t("netbridge.reply_prompt")
        while True:
            dialog = TextInputDialog(self._ui_parent(), t("netbridge.reply_btn"), prompt, value, 200,
                                     placeholder=reply_code.PREFIX + "…")
            if not dialog.exec() or not (dialog.value or "").strip():
                return
            value = dialog.value.strip()
            try:
                self.ctx.netbridge_host.punch(cluster, value)
            except reply_code.ReplyCodeError as e:
                prompt = f"{t(_REPLY_ERRORS.get(e.reason, 'netbridge.reply_err_format'))}\n\n{t('netbridge.reply_prompt')}"
                continue
            dialogs.show_toast(self._ui_parent(), t("netbridge.reply_sent"), ms=2400)
            return

    def _put_on_clipboard(self, code: str) -> None:
        QGuiApplication.clipboard().setText(code)
        dialogs.show_toast(self._ui_parent(), t("netbridge.copied"), ms=2400)
