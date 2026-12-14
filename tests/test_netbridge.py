"""好友直连桥接（dstools.features.netbridge）：协议认证与畸形包处理。"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from _harness import run  # noqa: E402

from dstools.features.netbridge import protocol as p
import socket
import threading
import time

from dstools.features.netbridge import engine as eng
from dstools.features.netbridge import ipv6_addr as ip6
from dstools.features.netbridge import path_state as ps
from dstools.features.netbridge import room_code as rc


KEY = bytes(range(16))


def test_auth_rejects_forged_and_tampered_packets():
    """密钥不对、载荷/类型/玩家 ID 被改、截断、类型未知的包一律丢弃；原包能通过。"""
    good = p.seal(KEY, p.DATA, 0x12345678, p.encode_data(10999, 50000, b"game"))
    assert p.open_packet(KEY, good) == p.Packet(p.DATA, 0x12345678, p.encode_data(10999, 50000, b"game"))

    assert p.open_packet(bytes(16), good) is None
    tampered_body = good[:-1] + bytes([good[-1] ^ 1])
    assert p.open_packet(KEY, tampered_body) is None
    tampered_type = good[:2] + bytes([p.HELLO]) + good[3:]
    assert p.open_packet(KEY, tampered_type) is None
    tampered_pid = good[:3] + bytes([good[3] ^ 1]) + good[4:]
    assert p.open_packet(KEY, tampered_pid) is None
    assert p.open_packet(KEY, good[:p.HEADER_SIZE - 1]) is None
    assert p.open_packet(KEY, p.seal(KEY, 99, 1)) is None


def test_malformed_payloads_return_none():
    """截断或长度不合法的 JOIN/ACK、PING、DATA 载荷返回 None，不抛异常。"""
    body = p.encode_ack(KEY, ["2408:8256::1", "2408:8459::2"], 11010, [10999, 10998], "饥荒123", "房间", "房主")
    assert p.decode_ack(body, KEY).world_ports == (10999, 10998)
    for cut in range(len(body)):              # 截在地址、端口、随机数、密码、房间名中间
        assert p.decode_ack(body[:cut], KEY) is None, cut
    join = p.encode_join(KEY, ["2408:8256::1"], 11010, "小明")
    for cut in range(len(join)):
        assert p.decode_join(join[:cut], KEY) is None, cut
    too_many = bytes([p.VERSION, p.MAX_ADDRS + 1]) + bytes(16 * (p.MAX_ADDRS + 1)) + bytes(2)
    assert p.decode_join(too_many, KEY) is None
    assert p.decode_ping(b"\x00" * 3) is None
    assert p.decode_data(b"\x00") is None


def test_ack_and_join_text_is_encrypted_per_packet():
    """密码、房间名、名字经中继传：载荷里看不到明文、每次密文不同；密钥不对解不出原文；超长名字按字符截断。"""
    password = '饥荒"pw\\x'
    body = p.encode_ack(KEY, [], 11010, [10999], password, "橙之刃的世界", "橙之刃")
    ep = p.decode_ack(body, KEY)
    assert (ep.password, ep.room, ep.host) == (password, "橙之刃的世界", "橙之刃")
    assert "饥荒".encode() not in body and b"pw" not in body and "橙之刃".encode() not in body
    assert body != p.encode_ack(KEY, [], 11010, [10999], password, "橙之刃的世界", "橙之刃")
    wrong = p.decode_ack(body, bytes(16))
    assert wrong is None or wrong.password != password
    assert p.decode_join(body, KEY) is None               # ACK 不能当 JOIN 解
    join = p.encode_join(KEY, [], 11010, "测" * 40)        # 120 字节，截到 64 字节以内、不切开字符
    name = p.decode_join(join, KEY).name
    assert name == "测" * 21 and "测".encode() not in join


def _reason(text):
    try:
        rc.decode(text)
    except rc.RoomCodeError as e:
        return e.reason
    return None


def test_room_code_tolerates_chat_formatting_and_catches_typos():
    """从聊天软件复制夹带的小写、空格、换行、连字符都能解析；抄错一个字符或复制不全能发现。"""
    code = rc.RoomCode("frp-use.com", 22351, bytes(range(16)), "120.253.251.144")
    text = rc.encode(code)
    messy = "  " + text.lower()[:20] + "\n" + text.lower()[20:40] + " - " + text.lower()[40:] + "\r\n"
    assert rc.decode(messy) == code
    assert rc.decode(text[len(rc.PREFIX):]) == code          # 漏了前缀也能认
    ip_code = rc.RoomCode("120.253.251.144", 15266, bytes(16))
    assert rc.decode(rc.encode(ip_code)) == ip_code
    # 兜底 IP 不同仍是同一个房间（节点换 IP 后重新复制的房间码与旧的等价）
    assert code.same_room(rc.RoomCode("frp-use.com", 22351, bytes(range(16)), "1.2.3.4"))
    assert not code.same_room(rc.RoomCode("frp-use.com", 22352, bytes(range(16))))

    pos = len(rc.PREFIX) + 10
    typo = text[:pos] + ("B" if text[pos] != "B" else "C") + text[pos + 1:]
    assert _reason(typo) == "checksum"
    assert _reason(text[:-5]) in ("checksum", "format")
    assert _reason("你好") == "format"
    assert _reason("") == "format"


def test_room_code_from_newer_version_reports_version():
    """新版本房主生成的房间码提示"版本"（让用户更新），测试版 v1 旧码提示"旧码"（让房主重新复制）。"""
    for version, reason in ((rc.VERSION + 1, "version"), (1, "old")):
        raw = bytes([version]) + b"whatever"
        text = rc.PREFIX + rc.base64.b32encode(raw + rc._check(raw)).decode().rstrip("=")
        assert _reason(text) == reason, version


def test_direct_room_code_and_tunnel_code_compat():
    """仅 IPv6 房间码往返；房主换地址重新复制仍是同一个房间，与同密钥的隧道房间码不混；
    隧道房间码仍写 v2（没更新的玩家照样能解析），v3 模式 0 也认，不认识的模式提示更新。
    带房主公网 IPv4 或域名的（模式 2）往返；没开公网 IPv4 时仍写模式 1，没更新的玩家照样能用。"""
    key = bytes(range(16))
    code = rc.direct(["2408:8207:1:2::a%12", "2408:8207:1:2:0:0:0:a"], 11010, key)
    assert code.direct_addrs == ("2408:8207:1:2::a",) and code.is_direct     # 去掉网卡号、去重
    text = rc.encode(code)
    assert rc.decode(text) == code and len(text) < 80
    moved = rc.decode(rc.encode(rc.direct(["240e:1::5", "240e:1::6"], 11011, key)))
    assert moved.same_room(code) and len(moved.direct_addrs) == 2
    tunnel = rc.RoomCode("frp-use.com", 22351, key)
    assert not tunnel.same_room(code) and not code.same_room(tunnel)
    body = rc.encode(tunnel)[len(rc.PREFIX):]
    raw = rc.base64.b32decode(body + "=" * (-len(body) % 8))
    assert raw[0] == 2
    for mode, expect in ((0, tunnel), (9, "version")):
        payload = bytes([rc.VERSION, mode]) + raw[1:-2]
        v3 = rc.PREFIX + rc.base64.b32encode(payload + rc._check(payload)).decode().rstrip("=")
        assert (rc.decode(v3) if expect != "version" else _reason(v3)) == expect, mode
    for bad in ([], ["1.2.3.4"], ["::1", "::2", "::3"]):
        try:
            rc.direct(bad, 11010, key)
        except ValueError:
            continue
        raise AssertionError(bad)
    body = text[len(rc.PREFIX):]
    assert rc.base64.b32decode(body + "=" * (-len(body) % 8))[1] == 1        # 没有公网 IPv4：模式 1
    for addrs, v4 in ((["2408::1"], "1.2.3.4"), ([], "My.DDNS.net")):
        with_v4 = rc.direct(addrs, 11010 if addrs else 0, key, v4, 11010)
        back = rc.decode(rc.encode(with_v4))
        assert back == with_v4 and back.is_direct and back.same_room(code) and back.direct_v4 == v4.lower()
    for v4 in ("2408::1", "bad host!"):
        try:
            rc.direct([], 0, key, v4, 11010)
        except ValueError:
            continue
        raise AssertionError(v4)


def test_reply_code_bound_to_room_and_not_confused_with_room_code():
    """回码往返（夹带聊天格式也能认）；别的房间的回码、抄错的回码分别报出；
    回码和房间码互相粘错框时说清楚是哪一种。"""
    from dstools.features.netbridge import reply_code as rp
    key = bytes(range(16))
    text = rp.encode(key, 0xDEADBEEF, ["2408:8207:1:2:0:0:0:a%7"], 11012)
    assert text.startswith(rp.PREFIX) and len(text) < 70
    messy = " " + text.lower()[:15] + "\n" + text.lower()[15:] + " "
    assert rp.decode(messy, key) == rp.ReplyCode(0xDEADBEEF, ("2408:8207:1:2::a",), 11012)

    def reason(fn):
        try:
            fn()
        except (rp.ReplyCodeError, rc.RoomCodeError) as e:
            return e.reason
        return None

    assert reason(lambda: rp.decode(text, rc.new_key())) == "room"        # 别的房间（或房主重新生成过房间码）
    pos = len(rp.PREFIX) + 8
    typo = text[:pos] + ("B" if text[pos] != "B" else "C") + text[pos + 1:]
    assert reason(lambda: rp.decode(typo, key)) == "checksum"
    room = rc.encode(rc.direct(["240e:1::5"], 11010, key))
    assert reason(lambda: rp.decode(room, key)) == "room_code"
    assert reason(lambda: rc.decode(text)) == "reply"


def test_roster_is_encrypted_and_capped():
    """房间名单加密传输、成员超过上限只报总人数、长名字截断后包仍在中继 UDP 包大小以内；截断的包解不出。"""
    members = [(f"{i:08x}", "测" * 40, "relay", 100 + i) for i in range(30)]
    body = p.encode_roster(KEY, p.SERVER_STARTING, members)
    roster = p.decode_roster(body, KEY)
    assert roster["server"] == p.SERVER_STARTING and roster["total"] == 30
    assert len(roster["members"]) == p.MAX_ROSTER and roster["members"][0]["rtt"] == 100
    assert "测".encode() not in body and p.HEADER_SIZE + len(body) < 1200
    assert p.decode_roster(body[:-1], KEY) is None and p.decode_roster(body, bytes(16)) is None
    assert roster["password_fp"] is None                       # 旧版房主不带密码指纹：玩家不比对
    fp = p.password_fingerprint(KEY, "pw")
    with_fp = p.decode_roster(p.encode_roster(KEY, p.SERVER_READY, [], password_fp=fp), KEY)
    assert with_fp["password_fp"] == fp != p.password_fingerprint(KEY, "pw2") and "pw" not in fp


def test_recent_rooms_merge_same_room_and_limit():
    from dstools.features.netbridge import recent_rooms as rr
    key = rc.new_key()
    old = rc.encode(rc.RoomCode("node.example.com", 16000, key, "1.2.3.4"))
    new = rc.encode(rc.RoomCode("node.example.com", 16000, key, "5.6.7.8"))   # 房主重新复制：兜底 IP 变了
    rooms = rr.remember([], old, "老王的档", 100)
    rooms = rr.remember(rooms, new, "", 200)
    assert len(rooms) == 1 and rooms[0]["code"] == new and rooms[0]["alias"] == "老王的档"
    failed = rr.mark_failed(rooms, rc.decode(old))                              # 没连上：标记，读回来还在
    assert rr.load(failed)[0]["fail"] and rr.mark_failed(failed, rc.decode(old)) is None
    assert not rr.remember(failed, new, "", 250)[0]["fail"]                      # 再连上：清掉
    # 自己填的备注优先，房主改名不影响；自动取的房主房间名跟着房主改名
    assert rr.follow_room_name(rooms, rc.decode(new), "新房名") is None
    auto = rr.remember([], new, "橙之刃的世界", 100, custom=False)
    assert rr.follow_room_name(auto, rc.decode(new), "新房名")[0]["alias"] == "新房名"
    assert rr.load(auto)[0]["custom"] is False and rr.load([{"code": new, "alias": "旧", "last": 1}])[0]["custom"]
    for i in range(rr.MAX_ROOMS + 2):
        rooms = rr.remember(rooms, rc.encode(rc.RoomCode("node.example.com", 17000 + i, rc.new_key())), "", 300 + i)
    assert len(rooms) == rr.MAX_ROOMS and rr.find(rooms, rc.decode(new)) == -1   # 最旧的被挤掉
    assert len({r["alias"] for r in rooms}) == rr.MAX_ROOMS                     # 默认备注不重名
    junk = [{"code": "DST-坏的", "alias": "x", "last": 1}, rooms[1], rooms[0], dict(rooms[0], last=0)]
    loaded = rr.load(junk)
    assert [r["code"] for r in loaded] == [rooms[0]["code"], rooms[1]["code"]]   # 去掉坏码和重复，按时间排


def test_direct_room_settings_touch_no_tunnel():
    """仅 IPv6 的房主设置：房间码按运行中桥接的本机地址和实际端口生成（还没地址时生成不了）；
    删除存档、关房间时不去任何穿透平台删隧道，也不动共用的 frpc 配置。"""
    from types import SimpleNamespace
    from dstools.features.netbridge import host_setup as hs

    settings = {"enabled": True, "key": KEY.hex(), "direct_port": 11010, "provider": hs.PROVIDER_DIRECT,
                "tunnel": None, "host": "", "relay_port": None, "node": None, "nodes": {}}
    code = rc.decode(hs.build_room_code(settings, direct_addrs=["240e:1::5"], direct_port=11011))
    assert code.is_direct and code.direct_addrs == ("240e:1::5",) and code.direct_port == 11011 and code.key == KEY
    try:
        hs.room_code_of(settings)
    except ValueError:
        pass
    else:
        raise AssertionError("no address yet")

    def forbidden(*_a, **_k):
        raise AssertionError("must not touch tunnels or frpc config")

    saved = hs.delete_lolia_bridge, hs.delete_sakura_bridge, hs.bridge_frpc_config_path
    hs.delete_lolia_bridge = hs.delete_sakura_bridge = hs.bridge_frpc_config_path = forbidden
    try:
        hs.delete_bridge(SimpleNamespace(path=None), settings, remote=True)
    finally:
        hs.delete_lolia_bridge, hs.delete_sakura_bridge, hs.bridge_frpc_config_path = saved


def test_find_bridges_only_matches_this_saves_bridge_tunnels():
    """「删除隧道」要一起删的牵线隧道：Lolia、樱花上只认这个存档的牵线隧道（含换节点留下的多条），
    不碰别的存档的牵线隧道和这个存档的游戏映射隧道；自建节点按记账的端口。"""
    import tempfile
    from pathlib import Path
    from types import SimpleNamespace
    from dstools.features.lolia import api as lolia_api
    from dstools.features.netbridge import host_setup as hs
    from dstools.features.sakura import api as sakura_api
    from dstools.models import Platform, SaveSource

    root = Path(tempfile.mkdtemp())
    mine, other = (SimpleNamespace(path=root / name, source=SaveSource.SERVER, platform=Platform.STEAM)
                   for name in ("Cluster_1", "Cluster_2"))

    def sakura_name(cluster, shard):
        return sakura_api.sanitize_tunnel_name(cluster.path.name, shard, cluster.source.value, cluster.platform.value,
                                               cluster_identity=hs.stable_path_key(cluster.path))

    lolia = [{"name": "a", "remark": hs.lolia_bridge_remark(mine)}, {"name": "b", "remark": hs.lolia_bridge_remark(mine)},
             {"name": "c", "remark": hs.lolia_bridge_remark(other)},
             {"name": "d", "remark": lolia_api.make_remark("Cluster_1", "Master", "server", "steam",
                                                           hs.stable_path_key(mine.path))}]
    sakura = [{"id": 1, "name": sakura_name(mine, hs._BRIDGE_SHARD)}, {"id": 2, "name": sakura_name(other, hs._BRIDGE_SHARD)},
              {"id": 3, "name": sakura_name(mine, "Master")}]
    saved = (lolia_api.is_logged_in, lolia_api.list_tunnels, sakura_api.list_tunnels,
             hs.app_settings.get_sakura_token, hs.selfhost_bridge_port)
    lolia_api.is_logged_in, lolia_api.list_tunnels = lambda: True, lambda: lolia
    sakura_api.list_tunnels, hs.app_settings.get_sakura_token = lambda token: sakura, lambda: "token"
    hs.selfhost_bridge_port = lambda path: 7001 if path == mine.path else None
    try:
        found, errors = hs.find_bridges(mine)
    finally:
        (lolia_api.is_logged_in, lolia_api.list_tunnels, sakura_api.list_tunnels,
         hs.app_settings.get_sakura_token, hs.selfhost_bridge_port) = saved
    assert errors == []
    assert found == [{"provider": "lolia", "tunnel": "a"}, {"provider": "lolia", "tunnel": "b"},
                     {"provider": "sakura", "tunnel": 1}, {"provider": "selfhost", "tunnel": 7001}], found


def test_stable_ipv6_selection():
    """只留稳定全局地址；默认出口网卡优先，同网卡内路由通告地址排在 DHCPv6 前（数据仿照实测）。"""
    RA, DHCP, LINK, RAND = ip6.PREFIX_ROUTER_ADVERTISEMENT, ip6.PREFIX_DHCP, ip6.SUFFIX_LINK_LAYER, ip6.SUFFIX_RANDOM
    eth, wlan, ts = 5, 9, 20
    cands = [
        ip6.Candidate("fd7a:115c:a1e0::1", ts, "Tailscale", 1, 1),                 # ULA
        ip6.Candidate("2408:8256:4e86:1c6c::998", eth, "以太网", DHCP, ip6.SUFFIX_DHCP),
        ip6.Candidate("2408:8256:4e86:1c6c:2f00:ebb1:ca1f:a263", eth, "以太网", RA, LINK),
        ip6.Candidate("2408:8256:4e86:1c6c:75c8:61df:ace8:d130", eth, "以太网", RA, RAND),   # 临时地址
        ip6.Candidate("fe80::1", eth, "以太网", 2, LINK),
        ip6.Candidate("2001:0:2851:782c::1", 30, "Teredo", RA, LINK),
        ip6.Candidate("2408:8459:4ee0:d044:59:8d6f:44f5:77be", wlan, "WLAN", RA, LINK),
        ip6.Candidate("2408:8459:4ee0:d044::5", wlan, "WLAN", RA, LINK, dad_state=3),       # 已弃用
        ip6.Candidate("2408:8459:4ee0:d044::6", 40, "断开的网卡", RA, LINK, adapter_up=False),
    ]
    assert ip6.pick_stable(cands, eth) == [
        "2408:8256:4e86:1c6c:2f00:ebb1:ca1f:a263", "2408:8256:4e86:1c6c::998",
        "2408:8459:4ee0:d044:59:8d6f:44f5:77be"]
    assert ip6.pick_stable(cands, wlan)[0] == "2408:8459:4ee0:d044:59:8d6f:44f5:77be"
    assert ip6.pick_stable(cands[:1] + cands[3:6]) == []


def _both_alive(link, t):
    for path in (link.direct, link.relay):
        link.on_rx(path, t, 40)
        link.on_pong(path, t, 20)


def _run(link, start, end, step=0.25, each=None):
    t = start
    while t <= end + 1e-9:
        if each:
            each(t)
        link.update(t)
        t += step


def test_path_switching_rules_from_field_tests():
    """P0 实测出的规则：游戏自己安静不算劣化；真断了约 1.5 秒退回中继；只认 PONG 恢复、
    单向收得到不切回；稳定窗口按劣化次数翻倍。"""
    link = ps.Link()
    link.candidates = ("2408::1",)
    _run(link, 0, 3.5, each=lambda t: _both_alive(link, t))
    assert link.current == ps.DIRECT

    # 下洞穴那一刻：我们在发，专服暂停不回包；补发的确认 PING 有 PONG → 不劣化
    for _ in range(20):
        link.on_data_sent(100, 1280)
    assert link.update(4.8) is True                       # 要求补发确认 PING
    link.on_rx(link.direct, 4.85, 40)
    link.on_pong(link.direct, 4.85, 30)
    _run(link, 5.0, 6.0)
    assert link.current == ps.DIRECT and not link.direct.degraded

    # 真断了：确认 PING 也没回音 → 退回中继
    for _ in range(20):
        link.on_data_sent(100, 1280)
    _run(link, 6.25, 7.5, each=lambda t: (link.on_rx(link.relay, t, 40), link.on_pong(link.relay, t, 20)))
    assert link.current == ps.RELAY and link.direct.degraded

    # 单向：对方的包收得到，我们的 PING 没有 PONG → 一直不切回直连
    _run(link, 7.75, 15, each=lambda t: (link.on_rx(link.direct, t, 40), link.on_rx(link.relay, t, 40),
                                         link.on_pong(link.relay, t, 20)))
    assert link.current == ps.RELAY

    # PONG 回来：满 3 秒稳定窗口才切回
    _run(link, 15.25, 18, each=lambda t: _both_alive(link, t))
    assert link.current == ps.RELAY
    _run(link, 18.25, 18.5, each=lambda t: _both_alive(link, t))
    assert link.current == ps.DIRECT

    # 60 秒内第二次劣化：稳定窗口翻倍到 6 秒
    for _ in range(20):
        link.on_data_sent(100, 1280)
    _run(link, 19.75, 21.5, each=lambda t: link.on_rx(link.relay, t, 40))
    assert link.current == ps.RELAY
    assert link.direct.stable_window(21.5) == 6


def test_follow_peer_switch_and_ignore_late_relay_packets():
    """对方游戏包从直连改回中继时跟着切；对方刚改走直连时中继上迟到的包不算。"""
    link = ps.Link()
    link.candidates = ("2408::1",)
    _run(link, 0, 3.5, each=lambda t: _both_alive(link, t))
    link.on_peer_data(4.0, via_relay=True)                 # 对方还在中继上（两端切换时刻有先后）
    link.on_peer_data(4.2, via_relay=False)                # 对方切到直连
    link.on_peer_data(4.5, via_relay=True)                 # 中继上迟到的包
    link.update(4.5)
    assert link.current == ps.DIRECT and not link.direct.degraded
    link.on_peer_data(6.0, via_relay=True)                 # 对方判直连坏了，改回中继
    assert link.current == ps.RELAY and link.direct.degraded


def _replay_from_elsewhere(lb, family, host_addr, ptype, body):
    """假扮重放者：从另一个地址发一个认证正确的旧包。房主只能回它挑战（PING），不能采用这个地址、不回别的。"""
    link = next(iter(lb.host.players.values()))
    real = link.direct.addr
    fake = socket.socket(family, socket.SOCK_DGRAM)
    fake.bind((host_addr[0], 0))
    fake.settimeout(2)
    try:
        fake.sendto(p.seal(bytes(16), ptype, lb.player.player_id, body), host_addr)
        pkt = p.open_packet(bytes(16), fake.recvfrom(2048)[0])
        assert pkt and pkt.ptype == p.PING          # 挑战：重放者做不出带新随机数的 PONG
        assert link.direct.addr == real and all(lb.echo_ok(f"k{i}".encode()) for i in range(5))
    finally:
        fake.close()


def _replay_new_player(lb, family, host_addr):
    """重放一个不在房间里的玩家的旧 JOIN：房主只回挑战，不登记成员（不出幽灵成员）。"""
    ghost = 0x0BADBEEF
    fake = socket.socket(family, socket.SOCK_DGRAM)
    fake.bind((host_addr[0], 0))
    fake.settimeout(2)
    try:
        fake.sendto(p.seal(bytes(16), p.JOIN, ghost, p.encode_join(bytes(16), [], 1, "幽灵")), host_addr)
        pkt = p.open_packet(bytes(16), fake.recvfrom(2048)[0])
        assert pkt and (pkt.ptype, pkt.player_id) == (p.PING, ghost)
        time.sleep(0.3)
        assert ghost not in lb.host.players and "幽灵" not in lb.host.names.values()
    finally:
        fake.close()


def _free_udp_port(ip="127.0.0.1"):
    with socket.socket(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind((ip, 0))
        return s.getsockname()[1]


class _Loopback:
    """本机回环：回显服务假扮专服（127.0.0.1），玩家监听 127.0.0.2 同号端口，双方直连口都用 ::1。"""

    def __init__(self, player_addrs, resolve=None, direct_only=False, v4=False, host_ipv6=True):
        self.saved = eng.ADDR_CHECK_INTERVAL, ps.STABLE_WINDOW, eng.RESOLVE_RETRY
        eng.ADDR_CHECK_INTERVAL, ps.STABLE_WINDOW, eng.RESOLVE_RETRY = 0.2, 0.5, 0.3
        self.world = _free_udp_port()
        self.echo = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.echo.bind(("127.0.0.1", self.world))
        self.echo.settimeout(0.2)
        self.stop = False
        threading.Thread(target=self._echo_loop, daemon=True).start()
        key, relay_port = bytes(16), None if direct_only else _free_udp_port()
        host_port = _free_udp_port("::1") if direct_only else _free_udp_port()
        # v4：房主另开公网 IPv4 直连口（本机回环假扮公网地址）
        self.v4_port = _free_udp_port() if v4 else None
        v4_args = dict(v4_port=self.v4_port, public_v4="127.0.0.1", bind4="127.0.0.1") if v4 else {}
        # host_ipv6=False：房主没有 IPv6（只能靠公网 IPv4）
        self.host = eng.HostBridge(key, relay_port, [self.world], direct_port=host_port,
                                   bind="::1" if host_ipv6 else "none",
                                   password="pw1", room="世界", host_name="房主", **v4_args)
        # 不建隧道：玩家只知道房间码里的房主地址和直连端口（不经中继）
        extra = {}
        if direct_only:
            extra = dict(host_addrs=["::1"], host_port=host_port) if host_ipv6 else {}
            if v4:
                extra.update(host_v4="127.0.0.1", host_v4_port=self.v4_port)
        self.player = eng.PlayerBridge(key, "" if direct_only else "127.0.0.1", relay_port or 0, listen_ip="127.0.0.2",
                                       direct_port=_free_udp_port(), detect=lambda: list(player_addrs), name="小明",
                                       resolve=resolve, **extra)
        self.threads = [threading.Thread(target=b.run, daemon=True) for b in (self.host, self.player)]
        for t in self.threads:
            t.start()
        self.client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.client.settimeout(0.3)

    def _echo_loop(self):
        while not self.stop:
            try:
                data, addr = self.echo.recvfrom(2048)
                self.echo.sendto(data, addr)
            except OSError:
                pass

    def echo_ok(self, payload: bytes) -> bool:
        self.client.sendto(payload, ("127.0.0.2", self.world))
        try:
            return self.client.recvfrom(2048)[0] == payload
        except OSError:
            return False

    def wait(self, cond, timeout):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if cond():
                return True
            self.echo_ok(b"keep")              # 带着游戏流量等
        return cond()

    def close(self):
        for b in (self.player, self.host):
            b.stop()
        for t in self.threads:
            t.join(3)
        self.stop = True
        self.client.close()
        self.echo.close()
        eng.ADDR_CHECK_INTERVAL, ps.STABLE_WINDOW, eng.RESOLVE_RETRY = self.saved


def test_engine_relay_join_upgrades_to_direct_and_bye_drops_player():
    """经中继 JOIN → 世界端口和密码经 ACK 下发 → 升级直连、游戏包往返正常；房主改密码后在线玩家收到新密码，
    补发的 ACK 丢了也能靠名单里的密码指纹重新拿到；改了世界端口玩家跟着增减本机监听；
    玩家退出时房主收到 BYE 清掉它。"""
    lb = _Loopback(["::1"])
    try:
        assert lb.wait(lambda: lb.player.joined, 5)
        assert lb.player.world_ports == (lb.world,) and lb.player.password == "pw1"
        assert (lb.player.room, lb.player.host_name) == ("世界", "房主")
        assert list(lb.host.names.values()) == ["小明"]
        lb.host.set_password("pw2")
        assert lb.wait(lambda: lb.player.password == "pw2", 3)
        lb.host.set_room_info("新世界", "房主")
        lb.player.set_name("小红")                       # 改名重发 JOIN，连接不断
        assert lb.wait(lambda: lb.player.room == "新世界" and list(lb.host.names.values()) == ["小红"], 3)
        assert lb.player.joined and len(lb.host.players) == 1
        lb.host.set_server_state(p.SERVER_READY)          # 名单：服务器状态和成员（含自己）发给玩家
        me = f"{lb.player.player_id:08x}"
        assert lb.wait(lambda: (lb.player.roster or {}).get("server") == p.SERVER_READY, 3)
        assert [(m["id"], m["name"]) for m in lb.player.roster["members"]] == [(me, "小红")]
        lb.host.password = "pw3"                          # 模拟改密码后补发的 ACK 丢了：只有名单里的指纹变了
        assert lb.wait(lambda: lb.player.password == "pw3", 5)
        caves = _free_udp_port()                          # 房主加了洞穴：玩家多监听一个端口；去掉后关掉它
        lb.host.set_world_ports([lb.world, caves])
        assert lb.wait(lambda: lb.player.world_ports == (lb.world, caves) and caves in lb.player.listeners, 3)
        lb.host.set_world_ports([lb.world])
        assert lb.wait(lambda: lb.player.world_ports == (lb.world,) and caves not in lb.player.listeners, 3)
        assert lb.wait(lambda: lb.player.link.current == ps.DIRECT, 6)
        assert all(lb.echo_ok(f"x{i}".encode()) for i in range(5))
        host_link = next(iter(lb.host.players.values()))
        assert host_link.current == ps.DIRECT and host_link.direct.rx > 0
        lb.player.stop()
        lb.threads[1].join(3)
        assert lb.wait(lambda: not lb.host.players, 3)
    finally:
        lb.close()


def test_engine_direct_only_room_without_relay():
    """仅 IPv6（不建隧道）：玩家凭房间码里的房主地址直接 JOIN，ACK、名单、游戏包都走直连；
    房主按回码往玩家地址打洞（发 HELLO）；移出玩家的 KICK 也经直连送达。
    别人从另一个地址重放这个玩家的旧 JOIN：房主只回挑战，不改玩家的直连地址。"""
    lb = _Loopback(["::1"], direct_only=True)
    try:
        assert lb.host.relay_sock is None and lb.player.relay_sock is None
        assert lb.wait(lambda: lb.player.joined, 5)
        assert lb.player.password == "pw1" and lb.player.world_ports == (lb.world,)
        lb.host.set_server_state(p.SERVER_READY)
        assert lb.wait(lambda: (lb.player.roster or {}).get("server") == p.SERVER_READY, 3)
        assert all(lb.echo_ok(f"x{i}".encode()) for i in range(5))
        st = lb.host.status()
        assert st["direct_only"] and st["local_addrs"] == ["::1"] and st["players"][0]["direct_up"]
        assert lb.player.link.current == ps.DIRECT and lb.player.link.switches == 0

        target = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)   # 假扮回码里的另一个好友
        target.bind(("::1", 0))
        target.settimeout(2)
        try:
            lb.host.punch(0x12345678, ["::1"], target.getsockname()[1])
            pkt = p.open_packet(bytes(16), target.recvfrom(2048)[0])
            assert pkt and (pkt.ptype, pkt.player_id) == (p.HELLO, 0x12345678)
        finally:
            target.close()

        _replay_new_player(lb, socket.AF_INET6, ("::1", lb.host.direct_port, 0, 0))
        # 别人重放这个玩家的旧 JOIN：房主先挑战新地址，不把玩家的直连地址改过去
        _replay_from_elsewhere(lb, socket.AF_INET6, ("::1", lb.host.direct_port, 0, 0), p.JOIN,
                               p.encode_join(bytes(16), ["::1"], 1, "小明"))
        lb.host.kick(f"{lb.player.player_id:08x}")
        assert lb.wait(lambda: lb.player.kicked == p.KICK_REMOVED, 3)
    finally:
        lb.close()


def test_engine_retries_relay_resolution_until_network_is_back():
    """一开始解析不了中继节点（断网、DNS 故障）：状态报告解析失败，定时重新解析，网络恢复后自己连上。"""
    calls = []

    def resolve(host):
        calls.append(host)
        return None if len(calls) < 3 else "127.0.0.1"

    lb = _Loopback([], resolve=resolve)
    try:
        assert lb.wait(lambda: lb.player.status()["relay_resolved"] is False or lb.player.joined, 2)
        assert lb.wait(lambda: lb.player.joined, 5) and len(calls) >= 3
    finally:
        lb.close()


def test_engine_kick_and_room_code_reset():
    """房主移出玩家：玩家收到 KICK 后停止、不再重连，房主一段时间内不收这个 ID；
    重新生成房间码前 kick_all：在线玩家收到「房间码已重置」后停止。"""
    lb = _Loopback([])
    try:
        assert lb.wait(lambda: lb.player.joined, 5)
        pid = lb.player.player_id
        lb.host.kick(f"{pid:08x}")
        assert lb.wait(lambda: lb.player.kicked == p.KICK_REMOVED and not lb.threads[1].is_alive(), 3)
        assert not lb.host.players and pid in lb.host.blocked
    finally:
        lb.close()
    lb = _Loopback([])
    try:
        assert lb.wait(lambda: lb.player.joined, 5)
        lb.host.kick_all(p.KICK_RESET)
        assert lb.wait(lambda: lb.player.kicked == p.KICK_RESET and not lb.threads[1].is_alive(), 3)
        assert not lb.host.players
    finally:
        lb.close()


def test_engine_falls_back_to_relay_when_local_ipv6_disappears():
    """换网：玩家 IPv6 消失 → 退回中继，游戏包照常送达；地址恢复 → 回到直连。"""
    addrs = ["::1"]
    lb = _Loopback(addrs)
    try:
        assert lb.wait(lambda: lb.player.link.current == ps.DIRECT, 8)
        addrs.clear()
        assert lb.wait(lambda: lb.player.direct_sock is None and lb.player.link.current == ps.RELAY, 3)
        assert all(lb.echo_ok(f"r{i}".encode()) for i in range(5))
        addrs.append("::1")
        assert lb.wait(lambda: lb.player.link.current == ps.DIRECT, 8)
        assert all(lb.echo_ok(f"d{i}".encode()) for i in range(5))
    finally:
        lb.close()


def test_manual_retry_clears_backoff_and_tracks_trying_time():
    """走中继且对方有 IPv6 时记下开始尝试直连的时间；手动重试清掉翻倍的稳定窗口，在走直连时不动。"""
    link = ps.Link()
    link.candidates = ("2408::1",)
    link.update(1.0)
    assert link.current == ps.RELAY and link.trying_since == 1.0
    link.direct.fail_times = [1.0, 2.0, 3.0]
    assert link.direct.stable_window(3.0) == 12
    assert link.retry_direct(3.0) is True
    assert link.direct.stable_window(3.0) == ps.STABLE_WINDOW and link.trying_since is None
    _run(link, 3.25, 7, each=lambda t: _both_alive(link, t))
    assert link.current == ps.DIRECT and link.trying_since is None
    assert link.retry_direct(7.0) is False and link.current == ps.DIRECT


def test_engine_manual_retry_redetects_address_immediately():
    """玩家起初没有 IPv6 只能走中继；地址恢复后不等检测线程，点「重试直连」立即重新检测并升级直连。"""
    addrs = []
    lb = _Loopback(addrs)
    try:
        assert lb.wait(lambda: lb.player.joined, 5)
        eng.ADDR_CHECK_INTERVAL = 60                  # 检测线程这段时间不会自己发现新地址
        time.sleep(0.5)
        status = lb.player.status()
        assert status["path"] == ps.RELAY and not status["direct_ready"] and status["peer_ipv6"]
        assert not lb.host.status()["players"][0]["peer_ipv6"]   # 玩家没报 IPv6，房主不尝试
        addrs.append("::1")
        lb.player.request_direct_retry()
        assert lb.wait(lambda: lb.player.link.current == ps.DIRECT, 6)
        assert lb.player.status()["trying_s"] is None
    finally:
        lb.close()


def test_engine_upgrades_to_direct_via_host_public_ipv4():
    """玩家没有 IPv6：房主经中继告诉它公网 IPv4 后，玩家主动连过去升级为直连（房主按来包地址回）；
    房主撤回公网 IPv4 后退回中继，游戏包照常送达。ADDR4 格式不对的一律不认。
    别人从另一个地址重放这个玩家的包：房主只回挑战，不改回包地址。"""
    assert p.decode_addr4(p.encode_addr4("1.2.3.4", 11010)) == ("1.2.3.4", 11010)
    assert p.decode_addr4(b"") == ("", 0)
    assert p.decode_addr4(b"") is None and p.decode_addr4(p.encode_addr4("0.0.0.0", 1)) is None
    lb = _Loopback([], v4=True)
    try:
        assert lb.wait(lambda: lb.player.link.v4_peer == ("127.0.0.1", lb.v4_port), 5)
        assert lb.wait(lambda: lb.player.link.current == ps.DIRECT, 6)
        assert all(lb.echo_ok(f"v{i}".encode()) for i in range(5))
        assert lb.player.status()["direct_v4"] and not lb.player.status()["direct_ready"]
        host = lb.host.status()
        assert host["v4_ready"] and host["public_v4"] == "127.0.0.1" and host["players"][0]["direct_v4"]
        _replay_from_elsewhere(lb, socket.AF_INET, ("127.0.0.1", lb.v4_port), p.PING,
                               p.encode_ping(p.PATH_DIRECT, 0.0))
        lb.host.set_public_v4(None)
        assert lb.wait(lambda: lb.player.link.v4_peer is None and lb.player.link.current == ps.RELAY, 8)
        assert all(lb.echo_ok(f"r{i}".encode()) for i in range(5))
    finally:
        lb.close()


def test_engine_direct_room_via_public_ipv4_only():
    """不建隧道、房主没有 IPv6，只有公网 IPv4（房间码带地址和端口）：玩家直接往那里 JOIN，房主验证来源后登记；
    密码、名单、游戏包、KICK 都走这条 IPv4 直连；重放不在房间里的玩家的 JOIN 只换来挑战。"""
    lb = _Loopback([], direct_only=True, v4=True, host_ipv6=False)
    try:
        assert lb.host.relay_sock is None and lb.player.relay_sock is None and lb.host.direct_sock is None
        assert lb.wait(lambda: lb.player.joined, 5)
        assert lb.player.password == "pw1" and lb.player.world_ports == (lb.world,)
        assert all(lb.echo_ok(f"v{i}".encode()) for i in range(5))
        assert lb.player.status()["direct_v4"] and lb.host.status()["players"][0]["direct_v4"]
        lb.host.set_server_state(p.SERVER_READY)
        assert lb.wait(lambda: (lb.player.roster or {}).get("server") == p.SERVER_READY, 3)
        _replay_new_player(lb, socket.AF_INET, ("127.0.0.1", lb.v4_port))
        lb.host.kick(f"{lb.player.player_id:08x}")
        assert lb.wait(lambda: lb.player.kicked == p.KICK_REMOVED, 3)
    finally:
        lb.close()


def test_engine_no_ghost_members_from_replayed_packets():
    """防幽灵成员（隧道牵线）：重放不在房间里的玩家的旧 JOIN 只换来挑战，不登记；
    玩家掉线（没发 BYE）后，有人继续经中继重放它的保活包和旧 PONG，房主仍按新鲜往返判它超时移出。"""
    saved = ps.RELAY_TIMEOUT
    lb = _Loopback([])
    try:
        assert lb.wait(lambda: lb.player.joined, 5)
        relay = ("127.0.0.1", lb.host.relay_sock.getsockname()[1])
        _replay_new_player(lb, socket.AF_INET, relay)
        pid = lb.player.player_id
        lb.player._shutdown = lambda: None              # 模拟掉线：退出时不发 BYE
        lb.player.stop()
        lb.threads[1].join(3)
        ps.RELAY_TIMEOUT = 2.0
        fake = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        fake.bind(("127.0.0.1", 0))
        try:
            end = time.monotonic() + 6
            while pid in lb.host.players and time.monotonic() < end:
                old = p.encode_ping(p.PATH_RELAY, time.perf_counter() - 10)
                for ptype in (p.PING, p.PONG, p.HELLO):
                    fake.sendto(p.seal(bytes(16), ptype, pid, old if ptype != p.HELLO else b""), relay)
                time.sleep(0.2)
            assert pid not in lb.host.players
        finally:
            fake.close()
    finally:
        ps.RELAY_TIMEOUT = saved
        lb.close()


if __name__ == "__main__":
    run(globals())
