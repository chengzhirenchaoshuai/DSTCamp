"""桥接协议：包的编码、解码与 HMAC 认证。

包格式：``魔数 "D7"(2) | 类型(1) | 玩家ID(4) | 认证标签(8) | 载荷``。
认证标签 = HMAC-SHA256(房间密钥, 类型 + 玩家ID + 载荷) 的前 8 字节；房主丢弃认证失败的包。
经中继到达房主的包源地址都是本机 frpc，所以只能靠玩家 ID 区分玩家。

各类型的载荷：
- JOIN（玩家→房主，只走中继）：版本 | 玩家 IPv6 列表 | 玩家直连端口
- ACK（房主→玩家，走中继）：版本 | 房主 IPv6 列表 | 房主直连端口 | 世界端口数 | 世界端口 | 随机数(8) |
  密码长度 | 加密的服务器密码。房间码里不放世界端口和密码（改了也不用重发房间码），由 ACK 下发。
  包本身只有 HMAC 认证、不加密，密码要另用房间密钥加密（中继节点能看到载荷）：密钥流为
  HMAC-SHA256(房间密钥, "DST-pw" | 随机数 | 块序号) 逐块拼接，与密码逐字节异或；每次 ACK 换随机数。
  房主 IPv6 变化、开服后密码可能变了时也主动补发，玩家据此重新打洞、更新密码。
- HELLO（双向，直连）：无载荷，打洞用
- PING / PONG（双向，两条路径都发）：路径标记 | 发送方时间戳；PONG 原样带回
- DATA（双向，走当前首选路径）：游戏端口 | 客户端源端口 | 游戏原始包
- BYE（双向）：无载荷，正常退出时通知对方；房主收到不认识的玩家 ID 时也回 BYE，让玩家立即重新 JOIN
"""

import hashlib
import hmac
import ipaddress
import secrets
import struct
from dataclasses import dataclass

MAGIC = b"D7"
VERSION = 2                             # 2：ACK 带世界端口数与加密的服务器密码（测试版之间才有 1）
_NONCE_SIZE = 8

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
    """JOIN / ACK 里报告的直连信息；ACK 额外带世界端口列表和服务器密码（已解密）。"""
    version: int
    addrs: tuple[str, ...]
    direct_port: int
    world_ports: tuple[int, ...] = ()
    password: str = ""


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


def encode_endpoint(addrs, direct_port: int) -> bytes:
    """JOIN：``版本(1) | 地址数(1) | 每个 16 字节 | 直连端口(2)``。"""
    addrs = list(addrs)[:MAX_ADDRS]
    packed = b"".join(ipaddress.IPv6Address(a).packed for a in addrs)
    return bytes([VERSION, len(addrs)]) + packed + _PORT.pack(direct_port)


def _keystream(key: bytes, nonce: bytes, size: int) -> bytes:
    out = b""
    block = 0
    while len(out) < size:
        out += hmac.new(key, b"DST-pw" + nonce + struct.pack("!I", block), hashlib.sha256).digest()
        block += 1
    return out[:size]


def encode_ack(key: bytes, addrs, direct_port: int, world_ports, password: str) -> bytes:
    """ACK：JOIN 的内容之后接 ``世界端口数(1) | 世界端口(各 2) | 随机数(8) | 密码长度(1) | 加密的密码``。"""
    ports = list(world_ports)
    secret = password.encode("utf-8")
    if len(ports) > 255 or len(secret) > 255:
        raise ValueError("too many world ports or password too long")
    nonce = secrets.token_bytes(_NONCE_SIZE)
    sealed = bytes(a ^ b for a, b in zip(secret, _keystream(key, nonce, len(secret))))
    return (encode_endpoint(addrs, direct_port) + bytes([len(ports)]) + b"".join(_PORT.pack(p) for p in ports)
            + nonce + bytes([len(secret)]) + sealed)


def decode_endpoint(body: bytes, key: bytes | None = None) -> Endpoint | None:
    """解 JOIN（只有直连信息）或 ACK（给了 key 时再解世界端口和密码）；长度不对、版本不认识返回 None。"""
    if len(body) < 4:
        return None
    version, count = body[0], body[1]
    end = 2 + 16 * count
    if version != VERSION or count > MAX_ADDRS or len(body) < end + 2:
        return None
    addrs = tuple(str(ipaddress.IPv6Address(body[2 + 16 * i:18 + 16 * i])) for i in range(count))
    direct_port = _PORT.unpack_from(body, end)[0]
    pos = end + 2
    if key is None:
        return Endpoint(version, addrs, direct_port) if pos == len(body) else None
    try:
        n_ports = body[pos]
        world_ports = tuple(_PORT.unpack_from(body, pos + 1 + 2 * i)[0] for i in range(n_ports))
        pos += 1 + 2 * n_ports
        nonce = body[pos:pos + _NONCE_SIZE]
        size = body[pos + _NONCE_SIZE]
        sealed = body[pos + _NONCE_SIZE + 1:]
        if len(nonce) != _NONCE_SIZE or len(sealed) != size:
            return None
        password = bytes(a ^ b for a, b in zip(sealed, _keystream(key, nonce, size))).decode("utf-8")
    except (IndexError, struct.error, UnicodeDecodeError):
        return None
    return Endpoint(version, addrs, direct_port, world_ports, password)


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
