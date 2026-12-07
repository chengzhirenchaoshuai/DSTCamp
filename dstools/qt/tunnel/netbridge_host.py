"""好友直连（房间码）房主侧运行管理：随开服自动拉起房主桥接与桥接隧道的 frpc，停服时一起停。

专服的启停路径很多（手动开停、重启、崩溃自动重启、关控制台页……），不逐个插钩子，而是每秒检查一次：
存档开了好友直连且有世界在运行就确保桥接在跑，所有世界都停了就停掉。无人值守，失败不弹窗：
原因写进状态（开服页显示）和日志（cache/frpc_log，日志包收录）。

桥接引擎在后台线程运行，状态回调经 post_to_ui 回到界面线程；frpc 由 FrpcManager 管理，
上次 DSTCamp 退出时遗留的桥接 frpc 会被认领后重启（与 Lolia 游戏映射相同）。
"""

import threading
import time
from collections import deque
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QObject, QTimer, Signal

from dstools.features.cluster_config.config_manager import load_shard_config
from dstools.features.frp_selfhost.client import FrpcManager, FrpcStatus
from dstools.features.lolia import config as lolia_config
from dstools.features.netbridge import host_setup
from dstools.features.netbridge.engine import HostBridge
from dstools.i18n import t
from dstools.qt.threads import post_to_ui, run_async
from dstools.qt.tunnel import frpc_tool
from dstools.qt.tunnel.lan_mapping_guard import remote_failure_item
from dstools.shared import app_settings, frpc_diagnosis, host_resolve
from dstools.shared.frpc_log import FrpcOutputLog

_TICK_MS = 1000
_FRPC_RETRY_SECONDS = 30      # 桥接 frpc 意外退出后多久自动重试（无人值守，不等用户处理）
_LOG_SOURCE = "好友直连"


class _Run:
    """一个存档正在运行的桥接。"""

    def __init__(self, cluster):
        self.cluster = cluster
        self.bridge: HostBridge | None = None
        self.thread: threading.Thread | None = None
        self.snapshot: dict = {}
        self.error = ""
        self.preparing = False         # 正在解析节点地址/认领遗留 frpc
        self.crashed_at = 0.0          # 桥接 frpc 意外退出的时间，过一会儿自动重试
        self.world_ready = False       # 主世界加载完成：之前好友连进来也进不了服，不显示"已就绪"
        self.master = _master_name(cluster)


def _master_name(cluster) -> str | None:
    for shard in cluster.shards:
        try:
            if load_shard_config(shard.path).shard.get("is_master", True):
                return shard.name
        except (OSError, ValueError):
            continue
    return None


class NetbridgeHost(QObject):
    changed = Signal(str)            # 存档路径：状态变了，开服页据此刷新

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.frpc = FrpcManager()
        self._runs: dict[str, _Run] = {}
        self._tails: dict[str, deque] = {}   # 各桥接 frpc 最后几行输出，退出时据此给出原因
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(_TICK_MS)
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)

    # ---- 对外 ----
    def status(self, cluster) -> dict:
        """{"state": off|waiting|starting|running|error, "error": str, "players": [...], "direct": n, "relay": n}"""
        settings = app_settings.get_netbridge_host(cluster.path) if cluster else None
        if not settings or not settings["enabled"]:
            return {"state": "off"}
        run = self._runs.get(str(cluster.path))
        if run is None:
            return {"state": "waiting"}           # 开了但没开服
        if run.error:
            return {"state": "error", "error": run.error}
        proc = self.frpc.get(self._frpc_key(cluster))
        if proc is not None and proc.status == FrpcStatus.CRASHED:
            return {"state": "error", "error": proc.error or "frpc"}
        if run.preparing or not run.snapshot or not run.world_ready:
            return {"state": "starting"}
        return {"state": "running", **run.snapshot}

    def restart(self, cluster) -> None:
        """设置变了（开启/关闭、换了隧道）：停掉后由下一次检查按新设置重新拉起。"""
        self._stop(str(cluster.path))
        self._tick()

    def release_cluster(self, cluster, remote: bool):
        """存档被删除（或新存档撞上同一路径的旧记录）时：设置立即清掉并停掉桥接，返回在后台删本地 frpc 配置、
        remote 为 True 时再删账号上的桥接隧道的函数，结果是未能删除的隧道说明列表（同 release_cluster_mappings）。"""
        settings = app_settings.get_netbridge_host(cluster.path)
        if settings is None:
            return None
        app_settings.set_netbridge_host(cluster.path, None)
        self._stop(str(cluster.path))
        tunnel = settings["tunnel"] if remote and settings["provider"] == host_setup.PROVIDER_LOLIA else None

        def work() -> list[str]:
            try:
                host_setup.delete_lolia_bridge(cluster, tunnel)
            except (lolia_config.LoliaError, OSError) as exc:
                return [remote_failure_item("lolia", [t("netbridge.label")], exc)]
            return []

        return work

    def shutdown(self) -> None:
        for key in list(self._runs):
            self._stop(key, blocking=True)

    # ---- 内部 ----
    @staticmethod
    def _frpc_key(cluster) -> Path:
        return cluster.path / "__netbridge__"

    def _tick(self) -> None:
        self._watch_frpc()
        self._watch_world_ready()
        running = {str(p.cluster_path) for p in self.ctx.manager.running()}
        for key in list(self._runs):
            settings = app_settings.get_netbridge_host(Path(key))
            if key not in running or not settings or not settings["enabled"]:
                self._stop(key)
        for key in running - set(self._runs):
            settings = app_settings.get_netbridge_host(Path(key))
            if settings and settings["enabled"]:
                cluster = next((c for c in self.ctx.env.clusters if str(c.path) == key), None)
                if cluster is not None:
                    self._start(cluster, settings)

    def _watch_world_ready(self) -> None:
        for key, run in self._runs.items():
            proc = self.ctx.manager.get(run.cluster.path, run.master) if run.master else None
            ready = bool(proc is not None and getattr(proc, "world_ready", False))
            if ready != run.world_ready:
                run.world_ready = ready
                self.changed.emit(key)

    def _fail(self, run: _Run, message: str) -> None:
        run.error = message
        FrpcOutputLog(run.cluster.path, _LOG_SOURCE).note(f"启动失败：{message}")
        self.changed.emit(str(run.cluster.path))

    def _start(self, cluster, settings: dict) -> None:
        key = str(cluster.path)
        run = self._runs[key] = _Run(cluster)
        if settings["provider"] != host_setup.PROVIDER_LOLIA or not settings["relay_port"]:
            self._fail(run, t("netbridge.err_no_tunnel"))
            return
        config_path = host_setup.bridge_frpc_config_path(cluster)
        if not config_path.exists():
            self._fail(run, t("netbridge.err_config_missing"))
            return
        exe = frpc_tool.frpc_exe_path()
        if not frpc_tool.ensure(exe, lambda: self.restart(cluster)):
            run.preparing = True               # 发布版不打包 frpc：后台下载完成后再拉起
            return
        try:
            run.bridge = HostBridge(bytes.fromhex(settings["key"]), settings["relay_port"],
                                    host_setup.world_ports(cluster), direct_port=settings["direct_port"],
                                    log=self._log_func(cluster),
                                    on_status=lambda snap, k=key: post_to_ui(self._on_snapshot, (k, snap)))
        except OSError as e:
            self._fail(run, t("netbridge.err_relay_port", port=settings["relay_port"], detail=e))
            return
        run.thread = threading.Thread(target=run.bridge.run, name=f"netbridge-{cluster.path.name}", daemon=True)
        run.thread.start()
        run.preparing = True
        frpc_key = self._frpc_key(cluster)
        host = settings["host"]

        def work():
            # 上次退出遗留的桥接 frpc：认领后停掉，由这里重新启动（拿不到遗留进程的输出）
            if self.frpc.reconcile(frpc_key, exe, config_path) is not None:
                self.frpc.stop_blocking(frpc_key)
            # 本机 DNS 解析不了节点域名时改填公共 DNS 查到的 IP（同 Lolia 游戏映射）
            addr = host_resolve.resolve_for_frpc(host) or host
            text = config_path.read_text(encoding="utf-8")
            updated = lolia_config.with_server_addr(text, addr)
            if updated != text:
                config_path.write_text(updated, encoding="utf-8")

        def start_frpc(_result=None) -> None:
            if self._runs.get(key) is not run:
                return                          # 准备期间已停止
            run.preparing = False
            self.frpc.start(frpc_key, exe, config_path, log=FrpcOutputLog(cluster.path, f"{_LOG_SOURCE} frpc"))
            self.changed.emit(key)

        run_async(work, start_frpc, start_frpc)   # 改写失败也照常启动，frpc 会报出原本的错误
        self.changed.emit(key)

    def _watch_frpc(self) -> None:
        """收走 frpc 输出（只留最后几行）、发现意外退出、到时自动重试。"""
        now = time.monotonic()
        for proc in self.frpc.processes():
            tail = self._tails.setdefault(str(proc.cluster_path), deque(maxlen=30))
            tail.extend(proc.read_available_lines())
            if proc.proc is not None and proc.status == FrpcStatus.RUNNING \
                    and (code := proc.poll_exit_code()) is not None:
                proc.status = FrpcStatus.CRASHED
                reason = lolia_config.frpc_failure_reason(list(tail)) or frpc_diagnosis.tunnel_hint(tail, exited=True)
                proc.error = t("sakura.frpc_exited", code=code) + (f"：{reason}" if reason else "")
                run = self._runs.get(str(proc.cluster_path.parent))
                if run is not None:
                    run.crashed_at = now
                    self.changed.emit(str(run.cluster.path))
        for run in list(self._runs.values()):
            if run.crashed_at and now - run.crashed_at > _FRPC_RETRY_SECONDS:
                FrpcOutputLog(run.cluster.path, _LOG_SOURCE).note("frpc 意外退出，自动重试")
                self.restart(run.cluster)

    def _log_func(self, cluster):
        log = FrpcOutputLog(cluster.path, _LOG_SOURCE)
        return log.note

    def _on_snapshot(self, arg) -> None:
        key, snap = arg
        run = self._runs.get(key)
        if run is None:
            return
        changed = (run.snapshot.get("direct"), run.snapshot.get("relay"), len(run.snapshot.get("players", []))) != \
                  (snap.get("direct"), snap.get("relay"), len(snap.get("players", [])))
        run.snapshot = snap
        if changed:
            self.changed.emit(key)

    def _stop(self, key: str, blocking: bool = False) -> None:
        run = self._runs.pop(key, None)
        if run is None:
            return
        if run.bridge is not None:
            run.bridge.stop()                   # 引擎线程退出时给玩家发 BYE
        frpc_key = self._frpc_key(run.cluster)
        if blocking:
            if run.thread is not None:
                run.thread.join(2)
            self.frpc.stop_blocking(frpc_key)
        else:
            self.frpc.stop(frpc_key)
        self.changed.emit(key)
