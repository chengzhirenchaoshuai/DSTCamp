"""开服页"连接代码"区里的「好友直连」一行：开启/关闭、复制房间码、显示运行状态。

行控件沿用开服页的 _ConnectRow（标题 + 值 + 状态），这里只往行尾加一个开关按钮并负责逻辑：
- 开启：桥接隧道跟这个存档的游戏映射用同一种穿透（没开游戏映射时按已配置的：Lolia、自建节点、樱花依次）。
  Lolia 要先登录、选好节点；自建节点要先配置好服务器；樱花要有 Token、选好节点（免费账号名额常不够）。确认后在后台建桥接隧道，写入设置，由 NetbridgeHost 随开服拉起。
- 关闭：确认后删桥接隧道（自建节点是释放端口）；房间密钥保留，下次开启房间码不变。
- 点值：开启时复制房间码（后台把节点地址解析成 IP，玩家电脑就不用解析节点域名），未开启时等同点"开启"。
房间码等同进房凭证，界面上不显示内容，只能点击复制。
"""

from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QPushButton

from dstools.features.lolia import api as lolia_api
from dstools.features.netbridge import host_setup
from dstools.i18n import t
from dstools.models import SaveSource
from dstools.qt import dialogs
from dstools.qt.theme import theme
from dstools.qt.threads import run_async
from dstools.shared import app_settings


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


class NetbridgeRowController(QObject):
    def __init__(self, page, row, on_status_text_changed=None):
        super().__init__(page)
        self.page = page
        self.ctx = page.ctx
        self.row = row
        self._on_status_text_changed = on_status_text_changed or (lambda: None)
        self._cluster = None
        self._busy = False
        self._codes: dict[str, str] = {}     # 存档路径 -> 已生成的房间码（解析节点 IP 可能要几秒）
        self.button = dialogs.style_button(QPushButton(t("netbridge.enable_btn")), "secondary")
        self.button.clicked.connect(self._on_button)
        row.layout().insertWidget(3, self.button)   # 状态之后、行尾弹簧之前
        self.ctx.netbridge_host.changed.connect(self._on_host_changed)
        self.ctx.cluster_config_saved.connect(self._on_config_saved)

    # ---- 对外 ----
    def set_cluster(self, cluster) -> None:
        self._cluster = cluster
        self.refresh()

    def on_value_click(self) -> None:
        settings = self._settings()
        if settings and settings["enabled"] and settings["provider"]:
            self._copy_code()
        elif not self._busy:
            self._enable()

    # ---- 显示 ----
    def _settings(self):
        return app_settings.get_netbridge_host(self._cluster.path) if self._cluster else None

    def refresh(self) -> None:
        cluster = self._cluster
        if cluster is None:
            return
        settings = self._settings()
        enabled = bool(settings and settings["enabled"])
        self.button.setText(t("netbridge.busy") if self._busy else
                            t("netbridge.disable_btn") if enabled else t("netbridge.enable_btn"))
        self.button.setEnabled(not self._busy)
        old_status = self.row._status.text()
        if not enabled:
            self.row.set_value(t("netbridge.value_off"))
            self.row.set_status(f"● {t('netbridge.status_off')}", theme.hex("TEXT_MUTED"))
        else:
            self.row.set_value(t("netbridge.value_code"))   # 房间码是进房凭证，界面上不显示内容
            self._show_status(self.ctx.netbridge_host.status(cluster))
        if self.row._status.text() != old_status:
            self._on_status_text_changed()

    def _show_status(self, status: dict) -> None:
        state = status.get("state")
        muted, ok = theme.hex("TEXT_MUTED"), theme.hex("SUCCESS")
        if state == "error":
            self.row.set_status(f"● {t('netbridge.status_error')}", theme.hex("ERROR"), status.get("error", ""))
        elif state == "running":
            players = status.get("players") or []
            if players:
                text = t("netbridge.status_players", direct=status.get("direct", 0), relay=status.get("relay", 0))
                self.row.set_status(f"● {text}", ok)
            else:
                self.row.set_status(f"● {t('netbridge.status_ready')}", ok)
        elif state == "starting":
            self.row.set_status(f"● {t('netbridge.status_starting')}", muted)
        else:
            self.row.set_status(f"● {t('netbridge.status_waiting')}", muted)

    def _on_host_changed(self, cluster_path: str) -> None:
        if self._cluster is not None and str(self._cluster.path) == cluster_path:
            self.refresh()

    def _on_config_saved(self, cluster) -> None:
        self._codes.pop(str(cluster.path), None)        # 服务器密码、端口可能变了

    # ---- 开启 / 关闭 ----
    def _on_button(self) -> None:
        settings = self._settings()
        if settings and settings["enabled"]:
            self._disable(settings)
        else:
            self._enable()

    def _goto_lolia(self, text_key: str) -> None:
        if dialogs.ask_yes_no(self.page.window(), t("netbridge.label"), t(text_key)):
            self.ctx.goto_tab("sakura")

    def _pick_provider(self, cluster) -> str | None:
        """跟游戏映射用同一种穿透；没开游戏映射时按已配置的选。"""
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

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.refresh()

    def _enable(self) -> None:
        cluster = self._cluster
        if cluster is None or self._busy:
            return
        provider = self._pick_provider(cluster)
        if provider is None:
            self._goto_lolia("netbridge.need_tunnel")
            return
        node_id = None
        if provider == host_setup.PROVIDER_LOLIA:
            if not lolia_api.is_logged_in():
                self._goto_lolia("netbridge.need_lolia_login")
                return
            node_id = app_settings.get_lolia_last_node_id()
            if node_id is None:
                self._goto_lolia("netbridge.need_lolia_node")
                return
        elif provider == host_setup.PROVIDER_SAKURA:
            node_id = app_settings.get_sakura_last_node_id()
            if not app_settings.get_sakura_token() or node_id is None:
                self._goto_lolia("netbridge.need_sakura")
                return
        elif not app_settings.get_selfhost_frp_server():
            self._goto_lolia("netbridge.need_selfhost")
            return
        if not dialogs.ask_yes_no(self.page.window(), t("netbridge.label"),
                                  t("netbridge.enable_confirm", where=t(f"netbridge.where_{provider}"))):
            return
        self._set_busy(True)
        server_clusters = [c for c in self.ctx.env.clusters if c.source == SaveSource.SERVER]

        def work():
            settings = host_setup.ensure_host_settings(cluster)
            if provider == host_setup.PROVIDER_LOLIA:
                return settings, host_setup.prepare_lolia_bridge(cluster, node_id)
            if provider == host_setup.PROVIDER_SAKURA:
                return settings, host_setup.prepare_sakura_bridge(cluster, node_id)
            return settings, host_setup.prepare_selfhost_bridge(cluster, _selfhost_used_ports(),
                                                                _local_world_ports(server_clusters))

        def done(result) -> None:
            settings, info = result
            settings.update(enabled=True, provider=provider, **info)
            app_settings.set_netbridge_host(cluster.path, settings)
            self._codes.pop(str(cluster.path), None)
            self._set_busy(False)
            self.ctx.netbridge_host.restart(cluster)
            if provider == host_setup.PROVIDER_SELFHOST:
                self.ctx.check_selfhost_firewall(cluster)   # 服务器防火墙没放行桥接端口时提示放行

        def error(exc: Exception) -> None:
            self._set_busy(False)
            dialogs.show_error(self.page.window(), t("netbridge.label"), t("netbridge.enable_failed", detail=exc))

        run_async(work, done, error)

    def _disable(self, settings: dict) -> None:
        cluster = self._cluster
        if not dialogs.ask_yes_no(self.page.window(), t("netbridge.label"), t("netbridge.disable_confirm"),
                                  danger=True):
            return
        old = dict(settings)
        # 先改设置并停掉桥接：删隧道失败也不再随开服启动
        settings.update(enabled=False, provider=None, tunnel=None, host="", relay_port=None)
        app_settings.set_netbridge_host(cluster.path, settings)
        self._codes.pop(str(cluster.path), None)
        self.ctx.netbridge_host.restart(cluster)
        self._set_busy(True)

        def done(_result) -> None:
            self._set_busy(False)

        def error(exc: Exception) -> None:
            self._set_busy(False)
            dialogs.show_error(self.page.window(), t("netbridge.label"), t("netbridge.disable_failed", detail=exc))

        run_async(lambda: host_setup.delete_bridge(cluster, old), done, error)

    # ---- 复制房间码 ----
    def _copy_code(self) -> None:
        cluster = self._cluster
        key = str(cluster.path)
        if key in self._codes:
            self._put_on_clipboard(self._codes[key])
            return
        settings = self._settings()

        def work():
            from dstools.shared.host_resolve import resolve_for_players
            return host_setup.build_room_code(cluster, settings, resolve_for_players(settings["host"]))

        def done(code: str) -> None:
            self._codes[key] = code
            if self._cluster is cluster:
                self._put_on_clipboard(code)

        def error(exc: Exception) -> None:
            dialogs.show_error(self.page.window(), t("netbridge.label"), t("netbridge.copy_failed", detail=exc))

        run_async(work, done, error)

    def _put_on_clipboard(self, code: str) -> None:
        QGuiApplication.clipboard().setText(code)
        dialogs.show_toast(self.page.window(), t("netbridge.copied"), ms=2400, near=self.row.value_label)
