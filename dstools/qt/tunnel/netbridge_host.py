"""好友直连（房间码）房主侧运行管理：存档的房间开着，就在 DSTCamp 运行期间常驻房主桥接与桥接隧道的 frpc，
不用等开服：好友可以先连进房间，看着房主开服（房间名单里带专服状态：未开服 / 开服中 / 可以进游戏）。

专服的启停路径很多（手动开停、重启、崩溃自动重启、关控制台页……），不逐个插钩子，而是每秒检查一次：
开着房间的存档确保桥接在跑，关掉房间就停；专服状态变了告诉引擎。无人值守，失败不弹窗：
原因写进状态（好友直连页显示）和日志（cache/frpc_log，日志包收录）。
每个存档另有一份内存日志（桥接引擎、启动失败、frpc 输出），「好友直连」页的「连接日志」窗口实时查看。

桥接引擎在后台线程运行，状态回调经 post_to_ui 回到界面线程。Lolia、自建节点的桥接 frpc 按本地配置启动，
由 FrpcManager 管理，上次 DSTCamp 退出时遗留的会被认领后重启（与 Lolia 游戏映射相同）；樱花用它自己的
frpc 按 Token:隧道ID 启动，进程记在 _sakura（不用樱花页的 FrpcManager：它停止完成后才移除记录，
停了马上重启时会把新进程的记录一起删掉）。

仅 IPv6（不建隧道）的房间只起桥接、不起 frpc；房间码取自桥接状态里的本机地址和实际直连端口（room_code()），
本机 IPv6 变了在日志和托盘提醒重新复制；好友的回码经 punch() 交给引擎打洞。没有中继，好友的直连中断、
恢复都写进连接日志。

房间可另开「公网 IPv4 直连」（房主设置 public_v4；隧道牵线和不建隧道都行）：桥接按直连端口另绑 IPv4 口，后台查到本机公网 IPv4
（「设置 → 公网直连地址」填了就用它）后交给引擎告诉好友；之后每 _PUBLIC_V4_RECHECK 秒重查一次（家宽公网 IP 会变），
改了公网直连地址也立即重查。查不到、开着代理 TUN 时不告诉好友，原因显示在房间设置里。
不建隧道的房间把公网 IPv4 写进房间码（填了 DDNS 域名时写域名）；之后重查失败时沿用上次的地址，
不撤回（没有中继可退，撤回等于把好友全踢掉）；地址真的换了就提醒重新复制房间码。
"""

import ipaddress
import threading
import time
from collections import deque
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QObject, QTimer, Signal

from dstools.features.cluster_config.config_manager import load_shard_config
from dstools.features.frp_selfhost.client import FrpcManager, FrpcStatus
from dstools.features.lolia import config as lolia_config
from dstools.features.netbridge import host_setup, identity, path_state, protocol, reply_code
from dstools.features.netbridge.engine import HostBridge, mask_ip, mask_ipv6
from dstools.features.sakura.frpc import FrpcProcess as SakuraFrpcProcess, FrpcStatus as SakuraStatus
from dstools.features.sakura.api import SakuraApiError
from dstools.features.sakura.frpc_recovery import inspect_sakura_frpc
from dstools.i18n import t
from dstools.models import Platform
from dstools.qt.threads import post_to_ui, run_async
from dstools.qt.tunnel import frpc_tool
from dstools.qt.tunnel.lan_mapping_guard import remote_failure_item
from dstools.qt.tunnel.netbridge_log import (TAG_DETAIL, TAG_DOWN, TAG_RELAY, LogBuffer, fmt_bytes, log_path_name,
                                             path_tag, trying_notice_due, trying_text)
from dstools.shared import app_settings, frpc_diagnosis, host_resolve, public_ipv4
from dstools.shared.frpc_log import FrpcOutputLog

_TICK_MS = 1000
_PUBLIC_V4_RECHECK = 600      # 公网 IPv4 多久重查一次（秒）：家宽拨号的公网 IP 会变
# 公网 IPv4 没告诉好友的原因（日志与日志包用，统一中文）
_V4_REASON_LOG = {"resolve": "公网直连地址解析不出 IPv4", "unavailable": "查不到本机公网 IPv4",
                  "proxy": "开着代理软件的 TUN 模式，查到的可能是代理出口", "checking": "查询中"}
_FRPC_RETRY_SECONDS = 30      # 桥接 frpc 意外退出后多久自动重试（无人值守，不等用户处理）
_LOG_SOURCE = "好友直连"
# 某个好友这次连接走中继用掉的流量到这些值（字节）时提醒一次，之后每多 1 GB 再提醒（流量算在牵线隧道账号上）
_RELAY_TRAFFIC_NOTICES = (200 * 1024 ** 2, 1024 ** 3)
_RELAY_TRAFFIC_EVERY = 1024 ** 3
# 樱花 frpc 的"世界名"：只用于它的日志行标注（日志里显示为"樱花 好友直连"）
_SAKURA_SHARD = "好友直连"
# 日志里的隧道名（日志统一中文，不随界面语言变）
_PROVIDER_LOG_NAMES = {host_setup.PROVIDER_LOLIA: "Lolia", host_setup.PROVIDER_SELFHOST: "自建节点",
                       host_setup.PROVIDER_SAKURA: "樱花",
                       host_setup.PROVIDER_DIRECT: "不建隧道（IPv6 / 公网 IPv4）"}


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
        self.world_ready = False       # 主世界加载完成：之前好友连进来也进不了服
        self.server = protocol.SERVER_OFFLINE    # 专服状态（未开服 / 开服中 / 可以进游戏），随名单发给好友
        self.master = _master_name(cluster)
        self.paths: dict[str, str] = {}  # 好友 ID -> 上一次快照里的路径，变了就在连接日志里写标记行
        self.trying_steps: dict[str, int] = {}   # 好友 ID -> 「仍在尝试直连」已提示几次
        self.relay_noted: set[str] = set()       # 已写过「只能走中继」原因的好友 ID（"*" 表示本机没有 IPv6）
        self.traffic_steps: dict[str, int] = {}  # 好友 ID -> 中继流量已提醒几次
        self.synced: tuple | None = None          # 上次核对过的（服务器密码, 世界端口, 房间名），同样的变化不重复处理
        self.names: dict[str, str] = {}          # 好友 ID -> 名字（断开那一刻快照里已没有它，日志要用记下的）
        self.direct = False                      # 仅 IPv6（不建隧道）的房间
        self.addrs: tuple = ()                   # 仅 IPv6：上次快照里的本机地址与直连端口（房间码的内容），变了要提醒
        self.down: set[str] = set()              # 仅 IPv6：直连中断中的好友 ID
        self.v4 = False                          # 开了公网 IPv4 直连
        self.v4_ip: str | None = None            # 已告诉好友的公网 IPv4
        self.v4_reason = ""                      # 没告诉好友的原因（public_ipv4.resolve_public_ipv4 的原因）；"checking" 查询中
        self.v4_checked_at = 0.0                 # 上次查询时间（monotonic），0 表示还没查
        self.v4_host = ""                        # 不建隧道：写进房间码的公网 IPv4 或 DDNS 域名
        self.v4_code: tuple = ()                 # 不建隧道：上次房间码里的（公网地址, 端口），变了要提醒
        self.v4_stale = ""                       # 不建隧道：重查失败、沿用上次地址时已记过的原因


def _is_ip(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
        return True
    except ValueError:
        return False


def _who(run: _Run, pid: str) -> str:
    """日志里的好友：有名字时「小明（dfd593a1）」，没有时只写 ID。"""
    name = run.names.get(pid)
    return f"{name}（{pid}）" if name else pid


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
    notify = Signal(str)             # 值得托盘通知的事（好友进入、离开房间）；主窗口不在前台时才弹

    def __init__(self, ctx, supervise: bool = True):
        """supervise 为 False（客户端模式）时不开每秒巡检：不会开服，也就不会拉起房主桥接。"""
        super().__init__()
        self.ctx = ctx
        self.frpc = FrpcManager()
        self._sakura: dict[str, SakuraFrpcProcess] = {}   # 存档路径 -> 樱花桥接 frpc
        self._runs: dict[str, _Run] = {}
        self._tails: dict[str, deque] = {}   # 各桥接 frpc 最后几行输出，退出时据此给出原因
        self._logs: dict[str, LogBuffer] = {}  # 存档路径 -> 连接日志（DSTCamp 运行期间保留，停服后仍可查看）
        self._supervise = supervise
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        if supervise:
            self._timer.start(_TICK_MS)
        ctx.cluster_config_saved.connect(self._on_config_saved)
        ctx.env_changed.connect(self._on_env_changed)
        ctx.public_connect_host_changed.connect(self._on_public_host_changed)
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)

    # ---- 对外 ----
    @property
    def active(self) -> bool:
        """本次运行是否启用房主侧（完整模式且没在设置里关掉好友直连；改设置要重启才变）。"""
        return self._supervise

    def status(self, cluster) -> dict:
        """{"state": off|starting|running|error, "error": str, "server": offline|starting|ready,
        "players": [...], "direct": n, "relay": n}。running 只表示房间开放（好友能连进来），专服状态看 server。
        不巡检（客户端模式、好友直连在设置里关掉）时桥接不会拉起，一律按未开启。"""
        if not self._supervise:
            return {"state": "off"}
        settings = app_settings.get_netbridge_host(cluster.path) if cluster else None
        if not settings or not settings["enabled"]:
            return {"state": "off"}
        run = self._runs.get(str(cluster.path))
        if run is None:
            return {"state": "starting", "server": protocol.SERVER_OFFLINE}   # 刚开启，下一秒拉起
        if run.error:
            return {"state": "error", "error": run.error, "server": run.server}
        if run.direct and run.snapshot and not run.snapshot.get("direct_ready"):
            # 不建隧道：本机没有（或暂时没了）稳定 IPv6，又没有可用的公网 IPv4，好友连不进来；桥接照常在跑，
            # 地址回来后自动恢复
            if not run.v4:
                return {"state": "error", "error": t("netbridge.err_no_ipv6"), "server": run.server}
            if not run.snapshot.get("v4_ready"):
                return {"state": "error", "error": t("netroom.v4_status_port", port=run.snapshot.get("v4_port")),
                        "server": run.server}
            if run.v4_reason and run.v4_reason != "checking" and not run.v4_ip:
                return {"state": "error", "error": t(f"netroom.v4_reason_{run.v4_reason}"), "server": run.server}
        proc = self.frpc.get(self._frpc_key(cluster)) or self._sakura.get(str(cluster.path))
        if proc is not None and proc.status in (FrpcStatus.CRASHED, SakuraStatus.CRASHED):
            return {"state": "error", "error": proc.error or "frpc", "server": run.server}
        if run.preparing or not run.snapshot:
            return {"state": "starting", "server": run.server}
        # 公网 IPv4：v4 是否开启，v4_reason 为空且快照里有 public_v4 表示已告诉好友
        return {"state": "running", **run.snapshot, "server": run.server, "v4": run.v4, "v4_reason": run.v4_reason}

    def room_code(self, cluster) -> str | None:
        """不建隧道的房间当前的房间码（本机 IPv6 与实际直连端口取自运行中的桥接，开了公网 IPv4 时另带公网地址）；
        两样都还没有、没在运行时为 None。隧道牵线的房间码不在这里生成（要解析节点地址，见好友直连页）。"""
        run = self._runs.get(str(cluster.path))
        settings = app_settings.get_netbridge_host(cluster.path)
        if run is None or not run.direct or not host_setup.is_direct(settings):
            return None
        snap = run.snapshot
        addrs = tuple(snap.get("local_addrs") or ()) if snap.get("direct_ready") else ()
        v4 = self._v4_code(run)
        if not addrs and not v4:
            return None
        if run.v4 and not v4 and run.v4_reason == "checking" and snap.get("v4_ready"):
            return None                         # 公网 IPv4 还在查：等它，免得复制出缺了 IPv4 的房间码
        try:
            return host_setup.build_room_code(settings, direct_addrs=addrs, direct_port=snap.get("direct_port") or 0,
                                              direct_v4=v4[0] if v4 else "", direct_v4_port=v4[1] if v4 else 0)
        except ValueError:
            return None

    @staticmethod
    def _v4_code(run: _Run) -> tuple:
        """不建隧道：房间码里的（公网 IPv4 或域名, 端口）；没开、端口没绑上或还没查到地址时为空。"""
        if not (run.v4 and run.v4_host and run.snapshot.get("v4_ready")):
            return ()
        return run.v4_host, run.snapshot.get("v4_port")

    def punch(self, cluster, text: str) -> reply_code.ReplyCode:
        """（界面线程，仅 IPv6）按好友发来的回码往它的地址打洞。回码不对时抛 ReplyCodeError（reason 见
        reply_code.ReplyCodeError），房间没在运行时抛 ReplyCodeError("offline")。"""
        run = self._runs.get(str(cluster.path))
        settings = app_settings.get_netbridge_host(cluster.path)
        if run is None or run.bridge is None or not run.direct or not settings:
            raise reply_code.ReplyCodeError("offline")
        code = reply_code.decode(text, bytes.fromhex(settings["key"]))
        run.bridge.punch(code.player_id, code.addrs, code.port)
        self._note(cluster, f"已按好友回码打洞（{code.player_id:08x}，{[mask_ipv6(a) for a in code.addrs]}），"
                            f"好友那边保持连接中即可连上")
        return code

    def host_name(self) -> tuple[str, str]:
        """房主在好友那边显示的名字和来源（自己设的 / 当前 Steam 账号昵称 / 随机名字）。"""
        account = self.ctx.env.current_account(Platform.STEAM)
        return identity.my_name((account.name if account else "") or None)

    def refresh_room_info(self) -> None:
        """（界面线程）改了名字后调用：在跑的房间给在线好友补发新的房间名、房主名字。"""
        name = self.host_name()[0]
        for run in self._runs.values():
            if run.bridge is not None:
                run.bridge.set_room_info(host_setup.room_name(run.cluster), name)

    def _on_config_saved(self, cluster) -> None:
        """（界面线程）存档配置保存了（改了密码、端口等）。"""
        run = self._runs.get(str(cluster.path))
        if run is not None:
            self._sync_config(run)

    def _on_env_changed(self) -> None:
        """（界面线程）重新扫描了存档（添加、删除、改名世界后都会扫描）：开着房间的存档都核对一遍。"""
        for run in list(self._runs.values()):
            self._sync_config(run)

    def _sync_config(self, run: _Run) -> None:
        """开着房间时看服务器密码、世界端口（改了端口、添加或删除了世界）、房间名变没变。
        密码、端口：专服没在运行就立即发给在线好友（他们的进服命令、本机监听跟着更新，界面上会提醒）；
        正在运行的专服还在用旧的（游戏只在启动时读 cluster.ini / server.ini），等重启、主世界加载完成时
        再发（见 _watch_server），房主日志里说明一句。房间名只是好友界面上显示的名字，随时立即发、不提醒好友。
        同样的变化只处理一次（按 F5 重新扫描不会反复写日志）。"""
        if run.bridge is None:
            return
        key = str(run.cluster.path)
        password = host_setup.server_password(run.cluster)
        ports = host_setup.world_ports(run.cluster)      # 现扫存档目录，删除、添加世界后也是最新的
        room = host_setup.room_name(run.cluster)
        if (password, ports, room) == run.synced:
            return
        run.synced = (password, ports, room)
        if room != run.bridge.room:                      # 只读引擎线程整体赋值的字符串 / 元组，不会读到一半
            run.bridge.set_room_info(room, self.host_name()[0])
            self._note(run.cluster, f"房间名改为「{room}」，已同步给在线好友")
        changes = [name for name, changed in (("服务器密码", password != run.bridge.password),
                                              ("世界端口", bool(ports) and ports != run.bridge.world_ports))
                   if changed]
        if not changes:
            return
        what = "、".join(changes)
        if any(str(proc.cluster_path) == key for proc in self.ctx.manager.running()):
            self._note(run.cluster, f"{what}改了：正在运行的服务器仍用旧的，重启服务器后再发给好友")
            return
        run.bridge.set_password(password)
        run.bridge.set_world_ports(ports)
        self._note(run.cluster, f"{what}改了，已发给在线好友（他们的进服命令会自动更新）")

    def log_buffer(self, cluster) -> LogBuffer | None:
        """这个存档的连接日志；还没开过房时先建一个空的，开房后日志窗口不用重开也能看到。"""
        return self._buffer(str(cluster.path)) if cluster is not None else None

    def retry_direct(self, cluster) -> bool:
        """手动重试直连：引擎立即重新检测本机 IPv6，对走中继的好友清掉退避、重新打洞。"""
        run = self._runs.get(str(cluster.path))
        if run is None or run.bridge is None:
            return False
        run.bridge.request_direct_retry()
        self._note(cluster, "手动重试直连：重新检测本机 IPv6、清掉等待时间，重新打洞")
        run.trying_steps.clear()
        run.relay_noted.clear()
        return True

    def bundle_line(self, cluster) -> str:
        """日志包里的一行状态（中文，给群机器人和开发者看）；不写房间码和节点地址。"""
        settings = app_settings.get_netbridge_host(cluster.path)
        if not self._supervise:
            return "好友直连：已在「设置 → 常规」里关闭"
        status = self.status(cluster)
        state = status["state"]
        if state == "off":
            return "好友直连：未开启"
        kind = "不建隧道" if host_setup.is_direct(settings) else f"{settings['provider']} 隧道"
        text = f"好友直连：{kind}，状态 {state}，专服 {status.get('server', '-')}"
        if state == "running" and host_setup.is_direct(settings):
            down = sum(1 for p in status.get("players", []) if not p.get("direct_up"))
            text += f"，好友 {len(status.get('players', []))} 位（直连中断 {down}）"
        elif state == "running":
            text += f"，直连 {status.get('direct', 0)} · 中继 {status.get('relay', 0)}"
            if status.get("v4"):
                v4 = sum(1 for p in status.get("players", []) if p.get("direct_v4"))
                reason = status.get("v4_reason")
                if not status.get("v4_ready"):
                    where = "端口未绑定"
                elif reason:
                    where = f"未告诉好友（{_V4_REASON_LOG.get(reason, reason)}）"
                else:
                    where = "已告诉好友"
                text += f"，公网 IPv4 直连：{where}，走 IPv4 的好友 {v4} 位"
        elif state == "error":
            text += f"（{status.get('error', '')}）"
        return text

    def restart(self, cluster) -> None:
        """设置变了（开启/关闭、换了隧道）：停掉后由下一次检查按新设置重新拉起。"""
        self._stop(str(cluster.path))
        self._tick()

    def kick(self, cluster, player_id: str) -> bool:
        """（界面线程）把好友移出房间：对方收到提示后断开，10 分钟内这个连接不能再进；
        对方重新连接会换新 ID，要彻底不让进得重新生成房间码。"""
        run = self._runs.get(str(cluster.path))
        if run is None or run.bridge is None:
            return False
        who = _who(run, player_id)
        run.bridge.kick(player_id)
        self._mark(run.cluster, f"已把好友 {who} 移出房间", TAG_DOWN)
        return True

    def regenerate_code(self, cluster) -> None:
        """（界面线程）重新生成房间码：换房间密钥，在线好友收到「房间码已重置」后断开，按新密钥重启桥接。
        牵线隧道、节点、端口不变。"""
        run = self._runs.get(str(cluster.path))
        host_setup.regenerate_key(cluster)
        self._note(cluster, "已重新生成房间码，旧房间码立即作废，需要把新房间码发给好友")
        if run is None or run.bridge is None or not run.paths:
            self.restart(cluster)
            return
        # 先经中继告诉在线好友旧码作废，稍等 KICK 发出去再按新密钥重启（停桥接会同时停 frpc）
        run.bridge.kick_all(protocol.KICK_RESET)
        QTimer.singleShot(1000, lambda: self.restart(cluster))

    def release_cluster(self, cluster, remote: bool):
        """存档被删除（或新存档撞上同一路径的旧记录）时：设置立即清掉并停掉桥接，返回在后台删本地 frpc 配置、
        remote 为 True 时再删账号上的桥接隧道的函数，结果是未能删除的隧道说明列表（同 release_cluster_mappings）。"""
        settings = app_settings.get_netbridge_host(cluster.path)
        if settings is None:
            return None
        app_settings.set_netbridge_host(cluster.path, None)
        self._stop(str(cluster.path))
        self._logs.pop(str(cluster.path), None)

        def work() -> list[str]:
            try:
                host_setup.delete_bridge(cluster, settings, remote)
            except (lolia_config.LoliaError, SakuraApiError, ValueError, OSError) as exc:
                return [remote_failure_item(settings["provider"] or "lolia", [t("netbridge.label")], exc)]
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
        if not self._supervise:      # restart() 等会直接调用；不巡检时一律不拉起
            return
        self._watch_frpc()
        enabled = set(app_settings.get_netbridge_enabled_clusters())
        for key in list(self._runs):
            if key not in enabled:
                self._stop(key)
        for key in enabled - set(self._runs):
            cluster = next((c for c in self.ctx.env.clusters if str(c.path) == key), None)
            settings = app_settings.get_netbridge_host(Path(key))
            if cluster is not None and settings and settings["enabled"]:   # 存档已删除、换了 Klei 目录时跳过
                self._start(cluster, settings)
        self._watch_server()
        now = time.monotonic()
        for run in self._runs.values():
            if run.v4 and run.bridge is not None and run.v4_checked_at and now - run.v4_checked_at >= _PUBLIC_V4_RECHECK:
                self._lookup_public_v4(run)

    def _on_public_host_changed(self) -> None:
        """（界面线程）改了「设置 → 公网直连地址」：开着公网 IPv4 直连的房间立即重查。"""
        for run in self._runs.values():
            if run.v4:
                self._lookup_public_v4(run)

    def _lookup_public_v4(self, run: _Run) -> None:
        """后台查本机公网 IPv4，查到就交给引擎告诉好友；查不到、开着代理 TUN 时撤回并记下原因。"""
        run.v4_checked_at = time.monotonic()
        if not run.v4_reason:
            run.v4_reason = "checking" if run.v4_ip is None else ""
        custom = app_settings.get_public_connect_host()

        def done(result) -> None:
            ip, reason = result
            if self._runs.get(str(run.cluster.path)) is not run or run.bridge is None:
                return                          # 查询期间房间已关闭或重启
            if run.direct and not ip and run.v4_ip:
                # 不建隧道没有中继可退：这次没查到（网络抖动等）就沿用上次的地址，不撤回
                if reason != run.v4_stale:     # 同样的失败只记一次；状态行照常显示已告诉好友的地址
                    self._note(run.cluster, f"公网 IPv4 直连：重新查询失败（{_V4_REASON_LOG.get(reason, reason)}），"
                                            f"沿用上次的地址")
                    run.v4_stale = reason
                return
            run.v4_stale = ""
            if (ip, reason) != (run.v4_ip, run.v4_reason):
                if ip:
                    self._note(run.cluster, f"公网 IPv4 直连：已把 {mask_ip(ip)}:{run.bridge.v4_port} 告诉好友"
                                            f"（需要路由器把这个 UDP 端口转发到本机）")
                else:
                    self._note(run.cluster, f"公网 IPv4 直连：没有告诉好友（{_V4_REASON_LOG.get(reason, reason)}）")
            run.v4_ip, run.v4_reason = ip, reason
            # 房间码里写 DDNS 域名（公网 IP 变了房间码不失效），没填或填的是 IP 时写查到的 IP
            run.v4_host = (custom if custom and not _is_ip(custom) else ip) if ip else ""
            run.bridge.set_public_v4(ip)
            if run.direct:
                self._check_direct_addrs(run, run.snapshot)
            self.changed.emit(str(run.cluster.path))

        def error(exc: Exception) -> None:
            done((None, "unavailable"))

        run_async(lambda: public_ipv4.resolve_public_ipv4(custom), done, error)

    def _watch_server(self) -> None:
        """专服状态：主世界加载完成=可以进游戏；有世界进程在跑=开服中；否则未开服。变了告诉引擎（随名单发给好友）。"""
        running = {str(p.cluster_path) for p in self.ctx.manager.running()}
        for key, run in self._runs.items():
            proc = self.ctx.manager.get(run.cluster.path, run.master) if run.master else None
            ready = bool(proc is not None and getattr(proc, "world_ready", False))
            server = protocol.SERVER_READY if ready else \
                protocol.SERVER_STARTING if key in running else protocol.SERVER_OFFLINE
            if ready != run.world_ready:
                run.world_ready = ready
                if ready and run.bridge is not None:
                    # 专服开服时重读配置：密码、世界端口、房间名以这一刻为准，变了引擎会给在线玩家补发
                    run.bridge.set_password(host_setup.server_password(run.cluster))
                    run.bridge.set_world_ports(host_setup.world_ports(run.cluster))
                    run.bridge.set_room_info(host_setup.room_name(run.cluster), self.host_name()[0])
            if server != run.server:
                run.server = server
                if run.bridge is not None:
                    run.bridge.set_server_state(server)
                self.changed.emit(key)

    def _buffer(self, key: str) -> LogBuffer:
        return self._logs.setdefault(key, LogBuffer())

    def note(self, cluster, text: str) -> None:
        """（界面线程）给这个存档的连接日志记一行（同时落盘），如房间码变了。"""
        self._note(cluster, text)

    def _note(self, cluster, text: str) -> None:
        """写一行日志：落盘（日志包收录）并记进内存日志（连接日志窗口）。引擎线程也会调用。"""
        FrpcOutputLog(cluster.path, _LOG_SOURCE).note(text)
        self._buffer(str(cluster.path)).append(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}")

    def _mark(self, cluster, text: str, tag: str) -> None:
        """醒目的状态标记行（好友连上、切换路径、断开）：落盘并记进内存日志。"""
        FrpcOutputLog(cluster.path, _LOG_SOURCE).note(text)   # 落盘时 note 自带「==== [好友直连]」前缀，不再包一层
        self._buffer(str(cluster.path)).mark(text, tag)

    def _mark_paths(self, run: _Run, snap: dict) -> None:
        players = snap.get("players") or []
        paths = {p["id"]: p.get("path") for p in players}
        v4 = {p["id"] for p in players if p.get("direct_v4")}
        for player in players:
            if player.get("name"):
                run.names[player["id"]] = player["name"]
        for pid, path in paths.items():
            old = run.paths.get(pid)
            who = _who(run, pid)
            if old is None:
                self._mark(run.cluster, f"好友 {who} 已连上，当前连接：{log_path_name(path, pid in v4)}", path_tag(path))
                self.notify.emit(t("netbridge.tray_friend_joined", who=run.names.get(pid) or pid,
                                   room=host_setup.room_name(run.cluster)))
            elif old != path:
                switches = next((p.get("switches", 0) for p in players if p["id"] == pid), 0)
                self._mark(run.cluster, f"好友 {who} 切换为：{log_path_name(path, pid in v4)}（第 {switches} 次切换）",
                           path_tag(path))
                run.trying_steps.pop(pid, None)    # 每次回到中继重新计「仍在尝试」
        for pid in run.paths.keys() - paths.keys():
            self._mark(run.cluster, f"好友 {_who(run, pid)} 已断开", TAG_DOWN)
            self.notify.emit(t("netbridge.tray_friend_left", who=run.names.get(pid) or pid,
                               room=host_setup.room_name(run.cluster)))
            run.names.pop(pid, None)
            run.trying_steps.pop(pid, None)
            run.relay_noted.discard(pid)
            run.traffic_steps.pop(pid, None)
            run.down.discard(pid)
        run.paths = paths
        if run.direct:
            self._mark_direct_down(run, players)
            return
        for player in players:
            if player.get("path") == path_state.RELAY:
                self._note_relay_progress(run, snap, player)
            self._note_relay_traffic(run, player)

    def _mark_direct_down(self, run: _Run, players: list) -> None:
        """仅 IPv6 没有中继兜底：好友的直连往返断了、又恢复了都写一行（好友在游戏里会卡顿或掉线）。
        刚连上那一刻往返还没确认，不算中断。"""
        for player in players:
            pid, up = player["id"], player.get("direct_up")
            if not up and pid not in run.down and player.get("direct_rtt_ms") is not None:
                run.down.add(pid)
                self._mark(run.cluster, f"好友 {_who(run, pid)} 直连中断（没有中继兜底，游戏里会卡顿），"
                                        f"正在等待恢复", TAG_DOWN)
            elif up and pid in run.down:
                run.down.discard(pid)
                self._mark(run.cluster, f"好友 {_who(run, pid)} 直连已恢复", path_tag(path_state.DIRECT))

    def _note_relay_traffic(self, run: _Run, player: dict) -> None:
        """好友走中继的流量算在牵线隧道账号上：这次连接用到 200 MB、1 GB、之后每多 1 GB 时，日志写一行提醒，
        窗口不在前台时发托盘通知，建议好友开启 IPv6 直连。"""
        pid = player["id"]
        step = run.traffic_steps.get(pid, 0)
        if step < len(_RELAY_TRAFFIC_NOTICES):
            due = _RELAY_TRAFFIC_NOTICES[step]
        else:
            due = _RELAY_TRAFFIC_NOTICES[-1] + (step - len(_RELAY_TRAFFIC_NOTICES) + 1) * _RELAY_TRAFFIC_EVERY
        used = player.get("relay_bytes") or 0
        if used < due:
            return
        run.traffic_steps[pid] = step + 1
        self._mark(run.cluster, f"好友 {_who(run, pid)} 这次走中继已用 {fmt_bytes(used)} 流量（算在你的牵线隧道账号上）；"
                                f"好友开启 IPv6 后可以直连，不再消耗流量", TAG_RELAY)
        self.notify.emit(t("netbridge.tray_relay_traffic", who=run.names.get(pid) or pid, size=fmt_bytes(used)))

    def _note_relay_progress(self, run: _Run, snap: dict, player: dict) -> None:
        """好友走中继时让日志看得出在干什么：只能走中继就写一次原因，否则隔一段时间提示仍在尝试直连。"""
        pid = player["id"]
        # 告诉了好友公网 IPv4 时，没有 IPv6 的一方仍会经 IPv4 尝试直连：不说「只能走中继」，改由「仍在尝试」提示
        v4 = bool(snap.get("public_v4"))
        if not snap.get("direct_ready") and not v4:
            if "*" not in run.relay_noted:
                run.relay_noted.add("*")
                self._mark(run.cluster, "本机没有可用的公网 IPv6，好友只能走中继（网络恢复后可点「重试直连」）",
                           TAG_RELAY)
        elif not player.get("peer_ipv6"):
            if pid not in run.relay_noted:
                run.relay_noted.add(pid)
                self._mark(run.cluster, f"好友 {_who(run, pid)} 没有可用的公网 IPv6，正在经你的公网 IPv4 尝试直连；"
                                        f"一直走中继多半是路由器端口转发没生效，或本机不是真公网 IP" if v4 else
                           f"好友 {_who(run, pid)} 没有可用的公网 IPv6，只能走中继", TAG_RELAY)
        elif trying_notice_due(player.get("trying_s"), run.trying_steps.get(pid, 0)):
            run.trying_steps[pid] = run.trying_steps.get(pid, 0) + 1
            self._mark(run.cluster, f"好友 {_who(run, pid)} 仍在尝试{'' if v4 else ' IPv6 '}直连（已 {trying_text(player['trying_s'])}），暂走中继",
                       TAG_RELAY)

    def _fail(self, run: _Run, message: str) -> None:
        run.error = message
        self._note(run.cluster, f"启动失败：{message}")
        self.changed.emit(str(run.cluster.path))

    def _make_bridge(self, run: _Run, settings: dict, relay_port: int | None) -> None:
        """建房主桥接并在后台线程跑起来；relay_port 为 None 是仅 IPv6。中继口被占用时抛 OSError。"""
        cluster, key = run.cluster, str(run.cluster.path)
        # 公网 IPv4 直连口与 IPv6 直连口同号（不同协议族不冲突），房主只需记一个端口去路由器转发
        run.v4 = bool(settings.get("public_v4"))
        run.bridge = HostBridge(bytes.fromhex(settings["key"]), relay_port,
                                host_setup.world_ports(cluster), direct_port=settings["direct_port"],
                                password=host_setup.server_password(cluster),
                                room=host_setup.room_name(cluster), host_name=self.host_name()[0],
                                log=self._log_func(cluster),
                                on_status=lambda snap, k=key: post_to_ui(self._on_snapshot, (k, snap)),
                                v4_port=settings["direct_port"] if run.v4 else None)
        run.thread = threading.Thread(target=run.bridge.run, name=f"netbridge-{cluster.path.name}", daemon=True)
        run.thread.start()
        if run.v4:
            self._lookup_public_v4(run)

    def _start(self, cluster, settings: dict) -> None:
        key = str(cluster.path)
        run = self._runs[key] = _Run(cluster)
        if host_setup.is_direct(settings):
            # 不建隧道、不起 frpc，只起桥接的直连口；本机有没有 IPv6、公网 IPv4 看桥接状态（status() 里报错）
            run.direct = True
            v4 = "，公网 IPv4 直连已开" if settings.get("public_v4") else ""
            self._note(cluster, f"开始启动：不建隧道，直连端口 {settings['direct_port']}{v4}")
            self._make_bridge(run, settings, None)
            self.changed.emit(key)
            return
        provider = _PROVIDER_LOG_NAMES.get(settings["provider"], settings["provider"] or "-")
        self._note(cluster, f"开始启动：{provider} 隧道，中继端口 {settings['relay_port'] or '-'}")
        if settings["provider"] not in host_setup.PROVIDERS or not settings["relay_port"]:
            self._fail(run, t("netbridge.err_no_tunnel"))
            return
        sakura = settings["provider"] == host_setup.PROVIDER_SAKURA
        config_path = host_setup.bridge_frpc_config_path(cluster)
        if sakura:
            token, health = app_settings.get_sakura_token(), inspect_sakura_frpc()
            if not token:
                self._fail(run, t("sakura.token_missing"))
                return
            if not health.ready:                # 樱花 frpc 下载、恢复都要用户在樱花页操作，这里只报原因
                # 带上具体原因（缺文件 / 被拦截 / 读不了 + 系统报错）：只写「不可用」时日志里查不出为什么
                status = t(f"netbridge.sakura_frpc_{health.status}")
                reason = f"{status}：{health.detail}" if health.detail else status
                self._fail(run, f"{t('netbridge.err_sakura_frpc')}（{reason}）")
                return
        else:
            if not config_path.exists():
                self._fail(run, t("netbridge.err_config_missing"))
                return
            exe = frpc_tool.frpc_exe_path()
            if not frpc_tool.ensure(exe, lambda: self.restart(cluster)):
                run.preparing = True               # 发布版不打包 frpc：后台下载完成后再拉起
                return
        try:
            self._make_bridge(run, settings, settings["relay_port"])
        except OSError as e:
            self._fail(run, t("netbridge.err_relay_port", port=settings["relay_port"], detail=e))
            return
        if sakura:
            proc = SakuraFrpcProcess(cluster.path, _SAKURA_SHARD, health.path, token, settings["tunnel"])
            proc.start()
            self._sakura[key] = proc
            self.changed.emit(key)
            return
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
        procs = [(proc, str(proc.cluster_path.parent), FrpcStatus) for proc in self.frpc.processes()]
        procs += [(proc, key, SakuraStatus) for key, proc in self._sakura.items()]
        for proc, key, status in procs:
            tail = self._tails.setdefault(key, deque(maxlen=30))
            lines = proc.read_available_lines()
            tail.extend(lines)
            token = getattr(proc, "token", "")      # 樱花 frpc 的 Token 不进日志窗口（复制后可能发到群里）
            buffer = self._buffer(key)
            for line in lines:
                line = frpc_diagnosis.strip_ansi(line)  # frpc 带终端颜色代码，日志框里会显示成「□[0m」
                if not line.strip():               # frpc 退出时的空行，显示成孤零零的「frpc |」
                    continue
                # 普通输出算明细（默认折叠），警告、错误照常显示；连上节点时补一句简单的中文
                problem = "[W]" in line or "[E]" in line
                buffer.append(f"frpc | {line.replace(token, '<Token>') if token else line}",
                              None if problem else TAG_DETAIL)
                if "start proxy success" in line or "启动成功" in line:
                    buffer.append(f"{time.strftime('%Y-%m-%d %H:%M:%S')} 牵线隧道已连上节点，好友可以进房间了")
            if proc.proc is not None and proc.status == status.RUNNING \
                    and (code := proc.poll_exit_code()) is not None:
                proc.status = status.CRASHED
                reason = lolia_config.frpc_failure_reason(list(tail)) or frpc_diagnosis.tunnel_hint(tail, exited=True)
                proc.error = t("sakura.frpc_exited", code=code) + (f"：{reason}" if reason else "")
                self._buffer(key).append(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {proc.error}")
                run = self._runs.get(key)
                if run is not None:
                    run.crashed_at = now
                    self.changed.emit(str(run.cluster.path))
        for run in list(self._runs.values()):
            if run.crashed_at and now - run.crashed_at > _FRPC_RETRY_SECONDS:
                self._note(run.cluster, "frpc 意外退出，自动重试")
                self.restart(run.cluster)

    def _log_func(self, cluster):
        log, buffer = FrpcOutputLog(cluster.path, _LOG_SOURCE), self._buffer(str(cluster.path))

        def note(text: str) -> None:              # 引擎线程调用；FrpcOutputLog、LogBuffer 都有锁
            log.note(text)
            buffer.append(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}", TAG_DETAIL)   # 英文调试行，默认折叠
        return note

    def _on_snapshot(self, arg) -> None:
        key, snap = arg
        run = self._runs.get(key)
        if run is None:
            return
        changed = (run.snapshot.get("direct"), run.snapshot.get("relay"), len(run.snapshot.get("players", [])),
                   run.snapshot.get("direct_ready"), run.snapshot.get("v4_ready")) != \
                  (snap.get("direct"), snap.get("relay"), len(snap.get("players", [])), snap.get("direct_ready"),
                   snap.get("v4_ready"))
        run.snapshot = snap
        self._mark_paths(run, snap)
        if run.direct:
            changed = self._check_direct_addrs(run, snap) or changed
        if changed:
            self.changed.emit(key)

    def _check_direct_addrs(self, run: _Run, snap: dict) -> bool:
        """不建隧道：房间码里的地址（本机 IPv6 与直连端口、公网 IPv4 或域名与端口）变了就提醒重新复制房间码。
        IPv6 和公网 IPv4 分开看：第一次拿到、暂时没了（又回到原来的）都不提醒，只有换成了另一个地址，
        旧房间码里那条路才真的失效。返回房间码是否变了。"""
        changed = False
        addrs = (tuple(snap.get("local_addrs") or ()), snap.get("direct_port"))
        if addrs[0] and addrs != run.addrs:
            old, run.addrs, changed = run.addrs, addrs, True
            if old:
                self._code_invalid(run, f"本机 IPv6 或直连端口变了（{[mask_ipv6(a) for a in old[0]]}:{old[1]} → "
                                        f"{[mask_ipv6(a) for a in addrs[0]]}:{addrs[1]}）")
        v4 = self._v4_code(run)
        if v4 and v4 != run.v4_code:
            old, run.v4_code, changed = run.v4_code, v4, True
            if old:
                self._code_invalid(run, f"公网 IPv4 变了（{mask_ip(old[0])}:{old[1]} → {mask_ip(v4[0])}:{v4[1]}）")
        return changed

    def _code_invalid(self, run: _Run, why: str) -> None:
        self._mark(run.cluster, f"{why}，旧房间码已失效，请重新复制房间码发给好友", TAG_DOWN)
        self.notify.emit(t("netbridge.tray_code_invalid", room=host_setup.room_name(run.cluster)))

    def _stop(self, key: str, blocking: bool = False) -> None:
        run = self._runs.pop(key, None)
        if run is None:
            return
        if run.paths:
            self._mark(run.cluster, f"桥接已停止，{len(run.paths)} 位好友断开", TAG_DOWN)
        if run.bridge is not None:
            run.bridge.stop()                   # 引擎线程退出时给玩家发 BYE
        frpc_key = self._frpc_key(run.cluster)
        sakura = self._sakura.pop(key, None)
        if blocking:
            if run.thread is not None:
                run.thread.join(2)
            self.frpc.stop_blocking(frpc_key)
            if sakura is not None:
                sakura.stop_blocking()
        else:
            self.frpc.stop(frpc_key)
            if sakura is not None:
                threading.Thread(target=sakura.stop_blocking, daemon=True).start()
        self.changed.emit(key)
