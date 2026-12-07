"""好友直连桥接（dstools.features.netbridge）：协议认证与畸形包处理。"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from _harness import run  # noqa: E402

from dstools.features.netbridge import protocol as p
from dstools.features.netbridge import ipv6_addr as ip6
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
    body = p.encode_endpoint(["2408:8256::1", "2408:8459::2"], 11010, [10999, 10998])
    assert p.decode_endpoint(body).world_ports == (10999, 10998)
    for cut in (0, 3, 20, len(body) - 1):     # 截在地址中间、端口中间
        assert p.decode_endpoint(body[:cut]) is None, cut
    too_many = bytes([p.VERSION, p.MAX_ADDRS + 1]) + bytes(16 * (p.MAX_ADDRS + 1)) + bytes(2)
    assert p.decode_endpoint(too_many) is None
    assert p.decode_ping(b"\x00" * 3) is None
    assert p.decode_data(b"\x00") is None


def _reason(text):
    try:
        rc.decode(text)
    except rc.RoomCodeError as e:
        return e.reason
    return None


def test_room_code_tolerates_chat_formatting_and_catches_typos():
    """从聊天软件复制夹带的小写、空格、换行、连字符都能解析；抄错一个字符或复制不全能发现。"""
    code = rc.RoomCode("frp-use.com", 22351, bytes(range(16)), (10999, 10998), "饥荒123")
    text = rc.encode(code)
    messy = "  " + text.lower()[:20] + "\n" + text.lower()[20:40] + " - " + text.lower()[40:] + "\r\n"
    assert rc.decode(messy) == code
    assert rc.decode(text[len(rc.PREFIX):]) == code          # 漏了前缀也能认
    ip_code = rc.RoomCode("120.253.251.144", 15266, bytes(16), (10999,))
    assert rc.decode(rc.encode(ip_code)) == ip_code

    pos = len(rc.PREFIX) + 10
    typo = text[:pos] + ("B" if text[pos] != "B" else "C") + text[pos + 1:]
    assert _reason(typo) == "checksum"
    assert _reason(text[:-5]) in ("checksum", "format")
    assert _reason("你好") == "format"
    assert _reason("") == "format"


def test_room_code_from_newer_version_reports_version():
    """新版本房主生成的房间码提示"版本"（让用户更新），而不是笼统的"格式不对"。"""
    raw = bytes([rc.VERSION + 1]) + b"whatever"
    text = rc.PREFIX + rc.base64.b32encode(raw + rc._check(raw)).decode().rstrip("=")
    assert _reason(text) == "version"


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


if __name__ == "__main__":
    run(globals())
