"""桥接协议：包的编码、解码与 HMAC 认证。

包格式：``魔数 "D7"(2) | 类型(1) | 玩家ID(4) | 认证标签(8) | 载荷``。
认证标签 = HMAC-SHA256(房间密钥, 类型 + 玩家ID + 载荷) 的前 8 字节；房主丢弃认证失败的包。
经中继到达房主的包源地址都是本机 frpc，所以只能靠玩家 ID 区分玩家。

各类型的载荷：
- JOIN（玩家→房主，只走中继）：版本 | 玩家 IPv6 列表 | 玩家直连端口 | 加密的玩家名字
- ACK（房主→玩家，走中继）：版本 | 房主 IPv6 列表 | 房主直连端口 | 世界端口数 | 世界端口 |
  加密的服务器密码 | 加密的房间名 | 加密的房主名字。房间码里不放世界端口和密码（改了也不用重发房间码），由 ACK 下发。
  包本身只有 HMAC 认证、不加密，文字字段要另用房间密钥加密（中继节点能看到载荷）：每个字段是
  ``随机数(8) | 长度(1) | 密文``，密钥流为 HMAC-SHA256(房间密钥, 用途标签 | 随机数 | 块序号) 逐块拼接，
  与 UTF-8 文字逐字节异或；每个字段每次都换随机数。
  房主 IPv6 变化、开服后密码或房间名可能变了时也主动补发，玩家据此重新打洞、更新密码。
  玩家改名后重新发 JOIN，房主据此更新名字。
- HELLO（双向，直连）：无载荷，打洞用
- PING / PONG（双向，两条路径都发）：路径标记 | 发送方时间戳；PONG 原样带回
- DATA（双向，走当前首选路径）：游戏端口 | 客户端源端口 | 游戏原始包
- BYE（双向）：无载荷，正常退出时通知对方；房主收到不认识的玩家 ID 时也回 BYE，让玩家立即重新 JOIN
- KICK（房主→玩家，走中继）：原因(1)。房主把玩家移出房间、或重新生成房间码前发出，玩家据此停止重连并说明原因；
  旧版玩家不认识这个类型会丢弃（之后房主不再回 ACK，表现为连不上）。
- ROSTER（房主→玩家，走中继）：版本 | 随机数(8) | 长度(2) | 加密的 JSON。房间名单：服务器状态、房主名字、
  在线成员（ID、名字、直连/中继、到房主的延迟），让好友之间也能看到房间情况。名单变了立即发，平时定时补发（防丢包）。
  为了不超过中继 UDP 包大小，成员最多 MAX_ROSTER 个、名字按 ROSTER_NAME_BYTES 截断，多出的只报人数。
  还带当前服务器密码的指纹（password_fingerprint，不含密码本身）：改密码后补发的 ACK 丢了时，玩家对比自己
  手上密码的指纹发现不一致，重发 JOIN 拿最新的 ACK。旧版玩家忽略这个字段，没有这个字段（旧版房主）就不比对。
- ADDR4（房主→玩家，走中继，紧跟 ACK 发）：房主公网 IPv4(4) | 端口(2)；空载荷表示撤回。房主有公网 IPv4 并转发了
  端口时，玩家据此主动连过去（作为又一个直连候选，不用打洞）。单独成一个类型而不是加进 ACK：旧版玩家解析 ACK
  要求长度恰好吻合，多出字段会整包丢弃；不认识的类型则直接忽略，新旧版本互不影响。
"""

import hashlib
import hmac
import ipaddress
import json
import secrets
import struct
from dataclasses import dataclass

MAGIC = b"D7"
VERSION = 3                             # 3：JOIN 带玩家名字、ACK 带房间名与房主名；2：ACK 带世界端口与密码（都只在测试版）
_NONCE_SIZE = 8
MAX_TEXT_BYTES = 64                     # 名字、房间名最多这么多 UTF-8 字节（超出按字符边界截断）
_LABEL_PASSWORD, _LABEL_NAME, _LABEL_ROOM, _LABEL_HOST = b"DST-pw", b"DST-nm", b"DST-rm", b"DST-hs"

JOIN, ACK, HELLO, PING, PONG, DATA, BYE, ROSTER, KICK, ADDR4 = range(1, 11)
TYPE_NAMES = {JOIN: "JOIN", ACK: "ACK", HELLO: "HELLO", PING: "PING", PONG: "PONG", DATA: "DATA", BYE: "BYE",
              ROSTER: "ROSTER", KICK: "KICK", ADDR4: "ADDR4"}
# KICK 的原因：被房主移出房间 / 房主重新生成了房间码（旧码作废）
KICK_REMOVED, KICK_RESET = 1, 2
MAX_ROSTER = 16                         # 名单里最多列出的成员数（再多只报总人数）
ROSTER_NAME_BYTES = 32
_LABEL_ROSTER = b"DST-rs"

# 房主的服务器状态（名单里带给好友）
SERVER_OFFLINE, SERVER_STARTING, SERVER_READY = "offline", "starting", "ready"

PATH_DIRECT, PATH_RELAY = 0, 1

_HEADER = struct.Struct("!2sBI8s")
HEADER_SIZE = _HEADER.size              # 15
DATA_PREFIX_SIZE = 4                    # 游戏端口(2) + 客户端源端口(2)
IP_UDP_OVERHEAD = 48                    # IPv6 头 40 + UDP 头 8
IPV6_MIN_MTU = 1280                     # 封装后超过它就可能被分片或丢弃，引擎统计超长包次数
MAX_ADDRS = 8                           # 一个包里最多带的 IPv6 地址数

_PING = struct.Struct("!Bd")
_PORT = struct.Struct("!H")
_ADDR4 = struct.Struct("!4sH")


@dataclass(frozen=True)
class Packet:
    ptype: int
    player_id: int
    body: bytes


@dataclass(frozen=True)
class Endpoint:
    """JOIN / ACK 里报告的直连信息（已解密）。JOIN 额外带玩家名字；ACK 额外带世界端口、服务器密码、房间名和房主名字。"""
    version: int
    addrs: tuple[str, ...]
    direct_port: int
    world_ports: tuple[int, ...] = ()
    password: str = ""
    name: str = ""
    room: str = ""
    host: str = ""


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


def _encode_base(addrs, direct_port: int) -> bytes:
    """JOIN、ACK 共同的开头：``版本(1) | 地址数(1) | 每个 16 字节 | 直连端口(2)``。"""
    addrs = list(addrs)[:MAX_ADDRS]
    packed = b"".join(ipaddress.IPv6Address(a).packed for a in addrs)
    return bytes([VERSION, len(addrs)]) + packed + _PORT.pack(direct_port)


def _decode_base(body: bytes) -> tuple[int, tuple[str, ...], int, int] | None:
    """返回 (版本, 地址, 直连端口, 下一个字段的位置)；长度不对、版本不认识返回 None。"""
    if len(body) < 4:
        return None
    version, count = body[0], body[1]
    end = 2 + 16 * count
    if version != VERSION or count > MAX_ADDRS or len(body) < end + 2:
        return None
    addrs = tuple(str(ipaddress.IPv6Address(body[2 + 16 * i:18 + 16 * i])) for i in range(count))
    return version, addrs, _PORT.unpack_from(body, end)[0], end + 2


def _keystream(key: bytes, label: bytes, nonce: bytes, size: int) -> bytes:
    out = b""
    block = 0
    while len(out) < size:
        out += hmac.new(key, label + nonce + struct.pack("!I", block), hashlib.sha256).digest()
        block += 1
    return out[:size]


def clip_text(text: str, limit: int = MAX_TEXT_BYTES) -> str:
    """按 UTF-8 字节数截断，不切开多字节字符。"""
    raw = str(text or "").encode("utf-8")[:limit]
    return raw.decode("utf-8", "ignore")


def _seal_text(key: bytes, label: bytes, text: str, limit: int = 255) -> bytes:
    """一个加密的文字字段：``随机数(8) | 长度(1) | 密文``。"""
    secret = text.encode("utf-8")
    if len(secret) > limit:
        raise ValueError("text too long")
    nonce = secrets.token_bytes(_NONCE_SIZE)
    return nonce + bytes([len(secret)]) + bytes(a ^ b for a, b in zip(secret, _keystream(key, label, nonce, len(secret))))


def _open_text(key: bytes, label: bytes, body: bytes, pos: int) -> tuple[str, int]:
    """解一个加密的文字字段，返回 (文字, 下一个字段的位置)；截断或不是 UTF-8 时抛 ValueError。"""
    nonce = body[pos:pos + _NONCE_SIZE]
    if len(nonce) != _NONCE_SIZE or len(body) <= pos + _NONCE_SIZE:
        raise ValueError("truncated")
    size = body[pos + _NONCE_SIZE]
    start = pos + _NONCE_SIZE + 1
    sealed = body[start:start + size]
    if len(sealed) != size:
        raise ValueError("truncated")
    return bytes(a ^ b for a, b in zip(sealed, _keystream(key, label, nonce, size))).decode("utf-8"), start + size


def encode_join(key: bytes, addrs, direct_port: int, name: str = "") -> bytes:
    """JOIN：开头之后接加密的玩家名字。"""
    return _encode_base(addrs, direct_port) + _seal_text(key, _LABEL_NAME, clip_text(name))


def decode_join(body: bytes, key: bytes) -> Endpoint | None:
    base = _decode_base(body)
    if base is None:
        return None
    version, addrs, direct_port, pos = base
    try:
        name, pos = _open_text(key, _LABEL_NAME, body, pos)
    except (ValueError, UnicodeDecodeError):
        return None
    return Endpoint(version, addrs, direct_port, name=name) if pos == len(body) else None


def encode_ack(key: bytes, addrs, direct_port: int, world_ports, password: str, room: str = "",
               host: str = "") -> bytes:
    """ACK：开头之后接 ``世界端口数(1) | 世界端口(各 2) | 加密的密码 | 加密的房间名 | 加密的房主名字``。"""
    ports = list(world_ports)
    if len(ports) > 255:
        raise ValueError("too many world ports")
    return (_encode_base(addrs, direct_port) + bytes([len(ports)]) + b"".join(_PORT.pack(p) for p in ports)
            + _seal_text(key, _LABEL_PASSWORD, password) + _seal_text(key, _LABEL_ROOM, clip_text(room))
            + _seal_text(key, _LABEL_HOST, clip_text(host)))


def decode_ack(body: bytes, key: bytes) -> Endpoint | None:
    base = _decode_base(body)
    if base is None:
        return None
    version, addrs, direct_port, pos = base
    try:
        n_ports = body[pos]
        world_ports = tuple(_PORT.unpack_from(body, pos + 1 + 2 * i)[0] for i in range(n_ports))
        pos += 1 + 2 * n_ports
        password, pos = _open_text(key, _LABEL_PASSWORD, body, pos)
        room, pos = _open_text(key, _LABEL_ROOM, body, pos)
        host, pos = _open_text(key, _LABEL_HOST, body, pos)
    except (IndexError, struct.error, ValueError, UnicodeDecodeError):
        return None
    if pos != len(body):
        return None
    return Endpoint(version, addrs, direct_port, world_ports, password, room=room, host=host)


def password_fingerprint(key: bytes, password: str) -> str:
    """服务器密码的短指纹（房间密钥参与计算，8 个十六进制字符）：随名单下发，玩家用来核对自己的密码是不是最新的。"""
    return hmac.new(key, b"DST-pw" + password.encode("utf-8"), hashlib.sha256).hexdigest()[:8]


def encode_roster(key: bytes, server: str, members, total: int | None = None, password_fp: str | None = None) -> bytes:
    """ROSTER：members 是 [(ID 十六进制, 名字, 路径, 延迟毫秒或 None), ...]（不含房主，房主名字在 ACK 里）；
    password_fp 是当前服务器密码的指纹（password_fingerprint）。"""
    members = list(members)
    rows = [[str(pid), clip_text(name, ROSTER_NAME_BYTES), str(path), rtt if isinstance(rtt, int) else None]
            for pid, name, path, rtt in members[:MAX_ROSTER]]
    data = {"s": server, "n": len(members) if total is None else total, "m": rows}
    if password_fp is not None:
        data["pf"] = password_fp
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    nonce = secrets.token_bytes(_NONCE_SIZE)
    sealed = bytes(a ^ b for a, b in zip(raw, _keystream(key, _LABEL_ROSTER, nonce, len(raw))))
    return bytes([VERSION]) + nonce + struct.pack("!H", len(raw)) + sealed


def decode_roster(body: bytes, key: bytes) -> dict | None:
    """返回 {"server": 状态, "total": 总人数, "members": [{"id", "name", "path", "rtt"}],
    "password_fp": 密码指纹或 None（旧版房主不带）}；格式不对返回 None。"""
    if len(body) < 1 + _NONCE_SIZE + 2 or body[0] != VERSION:
        return None
    nonce = body[1:1 + _NONCE_SIZE]
    size = struct.unpack_from("!H", body, 1 + _NONCE_SIZE)[0]
    sealed = body[3 + _NONCE_SIZE:]
    if len(sealed) != size:
        return None
    try:
        data = json.loads(bytes(a ^ b for a, b in zip(sealed, _keystream(key, _LABEL_ROSTER, nonce, size))))
        members = [{"id": str(m[0]), "name": str(m[1]), "path": str(m[2]),
                    "rtt": m[3] if isinstance(m[3], int) else None} for m in data["m"]][:MAX_ROSTER]
        fp = data.get("pf")
        return {"server": str(data["s"]), "total": int(data["n"]), "members": members,
                "password_fp": fp if isinstance(fp, str) else None}
    except (ValueError, KeyError, TypeError, IndexError):
        return None


def encode_kick(reason: int) -> bytes:
    return bytes([reason])


def decode_kick(body: bytes) -> int | None:
    """KICK 的原因；不认识的原因当作被移出。"""
    if len(body) != 1:
        return None
    return body[0] if body[0] in (KICK_REMOVED, KICK_RESET) else KICK_REMOVED


def encode_addr4(ip: str | None, port: int = 0) -> bytes:
    """ADDR4：房主公网 IPv4 与端口；ip 为空表示撤回（房主关掉了公网 IPv4 直连）。"""
    if not ip:
        return b""
    return _ADDR4.pack(ipaddress.IPv4Address(ip).packed, port)


def decode_addr4(body: bytes) -> tuple[str, int] | None:
    """返回 (IPv4, 端口)；撤回返回 ("", 0)；格式不对、地址或端口不可用返回 None。"""
    if not body:
        return "", 0
    if len(body) != _ADDR4.size:
        return None
    raw, port = _ADDR4.unpack(body)
    ip = ipaddress.IPv4Address(raw)
    if port == 0 or ip.is_unspecified or ip.is_multicast or ip == ipaddress.IPv4Address("255.255.255.255"):
        return None
    return str(ip), port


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
