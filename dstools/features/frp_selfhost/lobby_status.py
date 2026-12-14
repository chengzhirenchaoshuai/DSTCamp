"""大厅加速的常驻状态：专服经 WireGuard 的流量累计、每个玩家的进服路线。

只用本机证据（Mihomo 本地接口、专服日志），不连 VPS，开服期间持续更新。
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from enum import Enum
from typing import Iterable

from dstools.features.frp_selfhost.lobby_diagnostics import ConnectionKind, ConnectionTracker
from dstools.features.frp_selfhost.mihomo_api import MihomoConnection

# 发出这么多字节仍一个字节都没收到，才判定 VPS 没有回包（刚开服的头几个包不算）
NO_REPLY_UPLOAD_BYTES = 4096
# 每个存档最多记住的玩家数，超出时丢掉最早的
_MAX_PLAYERS = 50


@dataclass(frozen=True)
class TunnelTraffic:
    connections: int = 0   # 累计经 DST-WG 的专服连接数
    upload: int = 0
    download: int = 0
    game_bytes: int = 0    # 其中非 STUN 的 UDP（游戏数据），上下行合计


class TunnelHealth(Enum):
    IDLE = "idle"              # 没有专服在运行
    NO_TRAFFIC = "no_traffic"  # 专服在运行，但还没有连接经过 VPS
    NO_REPLY = "no_reply"      # 发出了数据却收不到 VPS 回包
    FLOWING = "flowing"        # 双向都有流量


def _connection_key(item: MihomoConnection) -> str:
    return item.connection_id or f"{item.process}|{item.network}|{item.destination_ip}|{item.destination_port}"


def _game_bytes(item: MihomoConnection) -> int:
    return item.upload + item.download if item.network == "udp" and not item.is_stun else 0


class TunnelTrafficMeter:
    """累计 Mihomo 里专服走 DST-WG 的流量。

    接口只列出仍活动的连接，连接关闭后就消失；消失时把它最后的计数并入已关闭合计，
    这样长时间开服也只保留当前活动连接。"""

    def __init__(self):
        self._active: dict[str, MihomoConnection] = {}
        self._closed = TunnelTraffic()

    def reset(self) -> None:
        self._active.clear()
        self._closed = TunnelTraffic()

    def feed(self, connections: Iterable[MihomoConnection]) -> None:
        current = {_connection_key(item): item for item in connections if item.is_dst_server and item.uses_wireguard}
        gone = [item for key, item in self._active.items() if key not in current]
        if gone:
            closed = self._closed
            self._closed = TunnelTraffic(
                closed.connections + len(gone),
                closed.upload + sum(item.upload for item in gone),
                closed.download + sum(item.download for item in gone),
                closed.game_bytes + sum(_game_bytes(item) for item in gone),
            )
        self._active = current

    def snapshot(self) -> TunnelTraffic:
        active = self._active.values()
        closed = self._closed
        return TunnelTraffic(
            closed.connections + len(self._active),
            closed.upload + sum(item.upload for item in active),
            closed.download + sum(item.download for item in active),
            closed.game_bytes + sum(_game_bytes(item) for item in active),
        )


def tunnel_health(traffic: TunnelTraffic, server_running: bool) -> TunnelHealth:
    if not server_running:
        return TunnelHealth.IDLE
    if traffic.download > 0:
        return TunnelHealth.FLOWING
    if traffic.upload >= NO_REPLY_UPLOAD_BYTES:
        return TunnelHealth.NO_REPLY
    return TunnelHealth.NO_TRAFFIC


@dataclass(frozen=True)
class PlayerRoute:
    player: str
    shard: str
    kind: ConnectionKind


class PlayerRouteLog:
    """按存档记录本次开服每个玩家最近一次的进服方式（来自专服日志）。

    每个世界一个日志跟踪器，世界换了新进程就重建；主世界换了新进程视为重新开服，清空该存档的记录。"""

    def __init__(self):
        self._trackers: dict[tuple[str, str], tuple[object, ConnectionTracker]] = {}
        self._routes: dict[str, OrderedDict[str, PlayerRoute]] = {}

    def feed(self, cluster_path: str, shard: str, session: object, lines: Iterable[str], *,
             is_master: bool) -> bool:
        """喂入某个世界进程的新日志行；session 是该进程对象，用来认出重新开服。返回记录是否有变化。"""
        cluster_key = str(cluster_path)
        key = (cluster_key, shard)
        entry = self._trackers.get(key)
        changed = False
        if entry is None or entry[0] is not session:
            entry = (session, ConnectionTracker())
            self._trackers[key] = entry
            if is_master and self._routes.pop(cluster_key, None):
                changed = True
        tracker = entry[1]
        routes = self._routes.setdefault(cluster_key, OrderedDict())
        for line in lines:
            found = tracker.feed(line)
            if found is None:
                continue
            # 同一玩家再次进入（重连、跨世界）以最新一次为准，并移到末尾
            routes.pop(found.player, None)
            routes[found.player] = PlayerRoute(found.player, shard, found.kind)
            while len(routes) > _MAX_PLAYERS:
                routes.popitem(last=False)
            changed = True
        return changed

    def routes(self, cluster_path) -> list[PlayerRoute]:
        """按最近进入的顺序（最新在前）返回该存档的玩家路线。"""
        if cluster_path is None:
            return []
        return list(reversed(self._routes.get(str(cluster_path), OrderedDict()).values()))
