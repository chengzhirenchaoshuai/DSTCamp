"""桥接协议：包的编码、解码与 HMAC 认证。

包格式：``魔数 "D7"(2) | 类型(1) | 玩家ID(4) | 认证标签(8) | 载荷``。
认证标签 = HMAC-SHA256(房间密钥, 类型 + 玩家ID + 载荷) 的前 8 字节；房主丢弃认证失败的包。
经中继到达房主的包源地址都是本机 frpc，所以只能靠玩家 ID 区分玩家。

各类型的载荷：
- JOIN（玩家→房主，只走中继）：版本 | 玩家 IPv6 列表 | 玩家直连端口
- ACK（房主→玩家，走中继）：版本 | 房主 IPv6 列表 | 房主直连端口 | 世界端口列表。
  房主 IPv6 变化时也主动补发一次，玩家据此重新打洞。
- HELLO（双向，直连）：无载荷，打洞用
- PING / PONG（双向，两条路径都发）：路径标记 | 发送方时间戳；PONG 原样带回
- DATA（双向，走当前首选路径）：游戏端口 | 客户端源端口 | 游戏原始包
- BYE（双向）：无载荷，正常退出时通知对方；房主收到不认识的玩家 ID 时也回 BYE，让玩家立即重新 JOIN
"""

import hashlib
import hmac
import ipaddress
import struct
from dataclasses import dataclass

MAGIC = b"D7"
VERSION = 1

JOIN, ACK, HELLO, PING, PONG, DATA, BYE = range(1, 8)
TYPE_NAMES = {JOIN: "JOIN", ACK: "ACK", HELLO: "HELLO", PING: "PING", PONG: "PONG", DATA: "DATA", BYE: "BYE"}

PATH_DIRECT, PATH_RELAY = 0, 1

_HEADER = struct.Struct("!2sBI8s")
HEADER_SIZE = _HEADER.size              # 15
DATA_PREFIX_SIZE = 4                    # 游戏端口(2) + 客户端源端口(2)
IP_UDP_OVERHEAD = 48                    # IPv6 头 40 + UDP 头 8
IPV6_MIN_MTU = 1280                     # 封装后超过它就可能被分片或丢弃，引擎统计超长包次数
MAX_ADDRS = 8                           # 一个包里最多带的 IPv6 地址数

_PING = struct.Struct("!Bd")
_PORT = struct.Struct("!H")


@dataclass(frozen=True)
class Packet:
    ptype: int
    player_id: int
    body: bytes


@dataclass(frozen=True)
class Endpoint:
    """JOIN / ACK 里报告的直连信息；ACK 额外带世界端口列表。"""
    version: int
    addrs: tuple[str, ...]
    direct_port: int
    world_ports: tuple[int, ...] = ()


def _tag(key: bytes, ptype: int, player_id: int, body: bytes) -> bytes:
    return hmac.new(key, bytes([ptype]) + struct.pack("!I", player_id) + body, hashlib.sha256).digest()[:8]


def seal(key: bytes, ptype: int, player_id: int, body: bytes = b"") -> bytes:
    return _HEADER.pack(MAGIC, ptype, player_id, _tag(key, ptype, player_id, body)) + body


def open_packet(key: bytes, data: bytes) -> Packet | None:
    """格式不对、类型未知或认证失败都返回 None（收到的包一律不可信，不抛异常）。"""
    if len(data) < HEADER_SIZE or data[:2] != MAGIC:
        return None
    _, ptype, player_id, tag = _HEADER.unpack_from(data)
    if ptype not in TYPE_NAMES:
        return None
    body = data[HEADER_SIZE:]
    if not hmac.compare_digest(tag, _tag(key, ptype, player_id, body)):
        return None
    return Packet(ptype, player_id, body)


def encode_endpoint(addrs, direct_port: int, world_ports=()) -> bytes:
    """``版本(1) | 地址数(1) | 每个 16 字节 | 直连端口(2) | 世界端口(各 2 字节)``。"""
    addrs = list(addrs)[:MAX_ADDRS]
    packed = b"".join(ipaddress.IPv6Address(a).packed for a in addrs)
    ports = b"".join(_PORT.pack(p) for p in world_ports)
    return bytes([VERSION, len(addrs)]) + packed + _PORT.pack(direct_port) + ports


def decode_endpoint(body: bytes) -> Endpoint | None:
    if len(body) < 4:
        return None
    version, count = body[0], body[1]
    end = 2 + 16 * count
    if count > MAX_ADDRS or len(body) < end + 2 or (len(body) - end - 2) % 2:
        return None
    addrs = tuple(str(ipaddress.IPv6Address(body[2 + 16 * i:18 + 16 * i])) for i in range(count))
    direct_port = _PORT.unpack_from(body, end)[0]
    world_ports = tuple(_PORT.unpack_from(body, i)[0] for i in range(end + 2, len(body), 2))
    return Endpoint(version, addrs, direct_port, world_ports)


def encode_ping(path: int, timestamp: float) -> bytes:
    return _PING.pack(path, timestamp)


def decode_ping(body: bytes) -> tuple[int, float] | None:
    if len(body) < _PING.size:
        return None
    return _PING.unpack_from(body)


def encode_data(game_port: int, client_port: int, payload: bytes) -> bytes:
    return struct.pack("!HH", game_port, client_port) + payload


def decode_data(body: bytes) -> tuple[int, int, bytes] | None:
    if len(body) < DATA_PREFIX_SIZE:
        return None
    game_port, client_port = struct.unpack_from("!HH", body)
    return game_port, client_port, body[DATA_PREFIX_SIZE:]


def wire_size(payload_len: int) -> int:
    """一个 DATA 包上线后的总大小（含 IPv6/UDP 头），用于统计超过 IPv6 最小 MTU 的包。"""
    return HEADER_SIZE + DATA_PREFIX_SIZE + payload_len + IP_UDP_OVERHEAD
