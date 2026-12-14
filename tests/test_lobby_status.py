"""大厅加速常驻状态：流量累计与玩家进服路线。"""

from _harness import run

from dstools.features.frp_selfhost.lobby_diagnostics import ConnectionKind
from dstools.features.frp_selfhost.lobby_status import (
    PlayerRouteLog,
    TunnelHealth,
    TunnelTrafficMeter,
    tunnel_health,
)
from dstools.features.frp_selfhost.mihomo_api import MihomoConnection

_SERVER = "C:\\DST\\bin64\\dontstarve_dedicated_server_nullrenderer_x64.exe"


def _conn(cid, up, down, *, port=10999, chains=("DST-WG",), process=_SERVER):
    return MihomoConnection(cid, process, "udp", "1.2.3.4", port, chains, up, down)


def test_meter_keeps_closed_connections_and_judges_health():
    meter = TunnelTrafficMeter()
    # 只发不收：发够阈值才判定 VPS 没回包
    meter.feed([_conn("a", 5000, 0, port=3478)])
    assert tunnel_health(meter.snapshot(), True) == TunnelHealth.NO_REPLY
    assert tunnel_health(meter.snapshot(), False) == TunnelHealth.IDLE
    # 非专服进程、没走 DST-WG 的连接都不算
    meter.feed([
        _conn("a", 6000, 800, port=3478),
        _conn("b", 100, 200),
        _conn("x", 9999, 9999, chains=("DIRECT",)),
        _conn("y", 9999, 9999, process="C:\\game\\dontstarve_steam_x64.exe"),
    ])
    # a 关闭后计数仍在
    meter.feed([_conn("b", 300, 400)])
    traffic = meter.snapshot()
    assert (traffic.connections, traffic.upload, traffic.download) == (2, 6300, 1200)
    assert traffic.game_bytes == 700  # STUN 的 a 不算游戏数据
    assert tunnel_health(traffic, True) == TunnelHealth.FLOWING


def test_player_routes_reset_only_when_master_restarts():
    log = PlayerRouteLog()
    master, caves = object(), object()
    frp = ["Client connected from [LAN] 127.0.0.1|53875 <1>", "Client authenticated: (KU_a) 玩家甲"]
    p2p = ["[P2P] Create session: 245.123.0.7|1 '76561198000000001'",
           "Client connected from 245.123.0.7|1 <2>", "Client authenticated: (KU_b) 玩家乙"]
    assert log.feed("C:/c", "Master", master, frp + p2p, is_master=True)
    # 玩家甲跳到洞穴：以最新一次为准并排到最前
    log.feed("C:/c", "Caves", caves, ["Client connected from 245.0.0.1|1 <3>", "Client authenticated: (KU_a) 玩家甲"],
             is_master=False)
    routes = log.routes("C:/c")
    assert [(r.player, r.shard, r.kind) for r in routes] == [
        ("玩家甲", "Caves", ConnectionKind.STEAM_P2P), ("玩家乙", "Master", ConnectionKind.STEAM_P2P)]
    # 洞穴单独重启不清空；主世界重启清空
    log.feed("C:/c", "Caves", object(), [], is_master=False)
    assert len(log.routes("C:/c")) == 2
    assert log.feed("C:/c", "Master", object(), [], is_master=True)
    assert log.routes("C:/c") == []


if __name__ == "__main__":
    run(globals())
