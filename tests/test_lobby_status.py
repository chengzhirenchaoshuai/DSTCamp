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


def test_registration_log_and_listing_match_by_session():
    from dstools.features.frp_selfhost import lobby_listing
    from dstools.features.frp_selfhost.lobby_listing import Registration, RegistrationLog, check_listing

    log = RegistrationLog()
    master = object()
    # 真机日志原文（2026-12-14）；从世界的行不参与
    log.feed("C:/c", object(), ["[00:00:33]: Begin Session: AAAA"], is_master=False)
    assert log.get("C:/c") is None
    log.feed("C:/c", master, ["[00:00:32]: Begin Session: 1641593A891FA202"], is_master=True)
    assert log.get("C:/c") == Registration("1641593A891FA202")
    log.feed("C:/c", master, ["[00:00:36]: Server registered via geo DNS in ap-southeast-1"], is_master=True)
    registration = log.get("C:/c")
    assert registration == Registration("1641593A891FA202", "ap-southeast-1")
    # 主世界换新进程：清空，等新的日志
    log.feed("C:/c", object(), [], is_master=True)
    assert log.get("C:/c") is None

    servers = [{"session": "OTHER", "__addr": "1.1.1.1", "port": 10999},
               {"session": "1641593A891FA202", "__addr": "193.112.19.137", "port": 11011}]
    original = lobby_listing._download
    lobby_listing._download = lambda region, timeout: servers
    try:
        result = check_listing(registration, "193.112.19.137")
        assert result.found and result.via_vps and result.port == 11011
        servers[1]["__addr"] = "166.1.246.46"   # 走了本机代理时登记的是代理出口
        assert not check_listing(registration, "193.112.19.137").via_vps
        servers.pop()
        assert not check_listing(registration, "193.112.19.137").found
    finally:
        lobby_listing._download = original


if __name__ == "__main__":
    run(globals())
