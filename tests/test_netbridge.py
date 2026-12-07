"""好友直连桥接（dstools.features.netbridge）：协议认证与畸形包处理。"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from _harness import run  # noqa: E402

from dstools.features.netbridge import protocol as p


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


if __name__ == "__main__":
    run(globals())
