"""房间码：房主一键复制、玩家粘贴即可加入的连接凭证。

末尾 2 字节校验，Base32 编码后加 ``DST-`` 前缀。有两种：

- 隧道牵线（档 A）：v2，``版本 2 | 中继主机 | 兜底 IPv4（可选）| 中继端口 | 房间密钥``。
  为了让房间码尽量不变，只放连上房主必需的东西：
  - 不含房主 IPv6：握手时经中继再获取，房主前缀变了房间码依然有效。
  - 不含世界端口和服务器密码：玩家连上后由房主经中继下发（ACK，密码用房间密钥加密），房主改密码、
    改世界端口后旧房间码照用。
  - 中继主机存域名，另带复制时解析出的 IPv4 兜底：玩家先解析域名（节点换 IP 也不失效），
    解析不了再用兜底 IP（很多玩家电脑解析不了节点域名）。
  隧道牵线照旧写 v2，已发出的房间码和没更新的玩家都不受影响。
- 仅 IPv6（档 B，不建隧道）：v3，``版本 3 | 模式 1 | 地址数 | 房主 IPv6（各 16 字节）| 直连端口 | 房间密钥``。
  没有中继，房主地址只能写进房间码，所以房主 IPv6 前缀一变房间码就失效，要重新复制。
  v3 的模式 0 是隧道牵线（其后与 v2 相同），解析时认，复制时不写；不认识的模式按版本不认识处理。
  设计见 reference/ipv6直连实施方案.md 第十三节。
- 不建隧道带公网 IPv4（模式 2）：``版本 3 | 模式 2 | IPv6 数(0~2) | 房主 IPv6 | IPv6 直连端口（没有 IPv6 时为 0）|
  公网 IPv4 或域名（同中继主机的写法）| 公网端口 | 房间密钥``。房主开了公网 IPv4 才写模式 2，否则仍写模式 1，
  没更新的玩家照常能用；他们粘贴模式 2 会提示更新。填了 DDNS 域名时写域名，公网 IP 变了房间码也不失效。

v1（还带世界端口和密码、只存 IP）只在测试版出现过，解析时报 ``old``，提示让房主重新复制。
房间码等同于"能连进房间的凭证"（凭它就能拿到服务器密码），界面要提示不要公开发。
解析时忽略大小写、空格、换行与连字符（从聊天软件复制常会夹带）。
"""

import base64
import hashlib
import ipaddress
import re
import secrets
import struct
from dataclasses import dataclass

from dstools.features.local_service.connect_address import check_public_host

PREFIX = "DST-"
VERSION = 3                  # 能解析的最高版本
_TUNNEL_VERSION = 2          # 隧道牵线房间码写的版本
_OLD_VERSIONS = (1,)
_MODE_TUNNEL, _MODE_DIRECT, _MODE_DIRECT_V4 = 0, 1, 2
MAX_DIRECT_ADDRS = 2         # 仅 IPv6 房间码最多带几个房主地址（一般只有 1 个稳定地址）
KEY_SIZE = 16
_CHECK_SIZE = 2
_HOST_NAME, _HOST_V4, _HOST_V6 = 0, 4, 6
# 回码（reply_code.py）的前缀与第一个字节：玩家把回码粘贴到房间码框时说清楚
_REPLY_PREFIX, _REPLY_MARK = "DSR-", 0x81


class RoomCodeError(ValueError):
    """reason：format（不是房间码或已损坏）、checksum（抄错或复制不全）、version（版本不认识，需更新）、
    old（测试版的旧格式房间码，要房主重新复制）、reply（粘贴的是回码，回码是发给房主的）。"""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class RoomCode:
    relay_host: str          # 中继节点域名（或本来就是 IP）；仅 IPv6 房间码为空
    relay_port: int          # 仅 IPv6 房间码为 0
    key: bytes
    relay_ip: str = ""       # 复制时解析出的 IPv4，域名解析不了时兜底；relay_host 本身是 IP 时为空
    direct_addrs: tuple[str, ...] = ()   # 不建隧道：房主的稳定 IPv6（压缩写法）
    direct_port: int = 0                 # 不建隧道：房主 IPv6 直连端口（没有 IPv6 时为 0）
    direct_v4: str = ""                  # 不建隧道：房主公网 IPv4 或域名（没开公网 IPv4 时为空）
    direct_v4_port: int = 0              # 不建隧道：公网 IPv4 端口（路由器转发到房主的那个）

    @property
    def is_direct(self) -> bool:
        """是不是不建隧道（IPv6 / 公网 IPv4）的房间码。"""
        return bool(self.direct_addrs or self.direct_v4)

    def same_room(self, other: "RoomCode") -> bool:
        """是不是同一个房间（好友手里的旧房间码还能不能用）：兜底 IP 不同不算，玩家会先解析域名。
        仅 IPv6 房间码只比房间密钥：房主地址变了重新复制的仍是同一个房间（最近房间里只更新房间码）。"""
        if self.is_direct or other.is_direct:
            return self.is_direct == other.is_direct and self.key == other.key
        return (self.relay_host, self.relay_port, self.key) == (other.relay_host, other.relay_port, other.key)


def direct(addrs, port: int, key: bytes, v4: str = "", v4_port: int = 0) -> RoomCode:
    """构造不建隧道的房间码：IPv6 统一成压缩写法并去重（保持顺序）；v4 是公网 IPv4 或域名（可空）。
    IPv6 和公网 IPv4 至少要有一个；地址或端口不合法时抛 ValueError。"""
    norm = []
    for addr in addrs:
        text = str(ipaddress.IPv6Address(str(addr).split("%")[0]))
        if text not in norm:
            norm.append(text)
    if len(norm) > MAX_DIRECT_ADDRS or not (norm or v4):
        raise ValueError(f"direct room code needs 1..{MAX_DIRECT_ADDRS} IPv6 addresses or a public IPv4: {addrs!r}")
    if norm and not 0 < int(port) < 65536:
        raise ValueError(f"invalid direct port: {port!r}")
    v4 = str(v4 or "").strip().lower()
    if v4:
        try:
            literal = ipaddress.ip_address(v4)
        except ValueError:
            literal = None
            # 域名：与「设置 → 公网直连地址」同一套校验
            if check_public_host(v4) is not None:
                raise ValueError(f"invalid public address: {v4!r}") from None
        if literal is not None and literal.version != 4:
            raise ValueError(f"public address must be IPv4 or a domain: {v4!r}")
        if not 0 < int(v4_port) < 65536:
            raise ValueError(f"invalid public IPv4 port: {v4_port!r}")
    return RoomCode("", 0, key, direct_addrs=tuple(norm), direct_port=int(port) if norm else 0,
                    direct_v4=v4, direct_v4_port=int(v4_port) if v4 else 0)


def new_key() -> bytes:
    return secrets.token_bytes(KEY_SIZE)


def _pack_host(host: str) -> bytes:
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        raw = host.strip().lower().encode("idna")
        if not raw or len(raw) > 255:
            raise ValueError(f"invalid relay host: {host!r}")
        return bytes([_HOST_NAME, len(raw)]) + raw
    return bytes([_HOST_V4 if ip.version == 4 else _HOST_V6]) + ip.packed


def _unpack_host(raw: bytes, pos: int) -> tuple[str, int]:
    kind = raw[pos]
    if kind == _HOST_V4:
        return str(ipaddress.IPv4Address(raw[pos + 1:pos + 5])), pos + 5
    if kind == _HOST_V6:
        return str(ipaddress.IPv6Address(raw[pos + 1:pos + 17])), pos + 17
    if kind == _HOST_NAME:
        size = raw[pos + 1]
        name = raw[pos + 2:pos + 2 + size]
        if len(name) != size:
            raise IndexError
        return name.decode("idna"), pos + 2 + size
    raise ValueError(kind)


def _check(payload: bytes) -> bytes:
    return hashlib.sha256(payload).digest()[:_CHECK_SIZE]


def _pack_fallback(ip: str) -> bytes:
    if not ip:
        return b"\x00"
    addr = ipaddress.ip_address(ip)
    if addr.version != 4:
        raise ValueError(f"fallback must be IPv4: {ip!r}")
    return bytes([_HOST_V4]) + addr.packed


def _read_key(payload: bytes, pos: int) -> bytes:
    """读末尾的房间密钥，长度不对或后面还有多余字节都算损坏。"""
    key = payload[pos:pos + KEY_SIZE]
    if len(key) != KEY_SIZE or pos + KEY_SIZE != len(payload):
        raise ValueError
    return key


def encode(code: RoomCode) -> str:
    if len(code.key) != KEY_SIZE:
        raise ValueError("room key must be 16 bytes")
    if code.is_direct:
        code = direct(code.direct_addrs, code.direct_port, code.key, code.direct_v4, code.direct_v4_port)
        mode = _MODE_DIRECT_V4 if code.direct_v4 else _MODE_DIRECT     # 没有公网 IPv4 仍写模式 1，旧版玩家能用
        payload = (bytes([VERSION, mode, len(code.direct_addrs)])
                   + b"".join(ipaddress.IPv6Address(a).packed for a in code.direct_addrs)
                   + struct.pack("!H", code.direct_port))
        if code.direct_v4:
            payload += _pack_host(code.direct_v4) + struct.pack("!H", code.direct_v4_port)
        payload += code.key
    else:
        payload = (bytes([_TUNNEL_VERSION]) + _pack_host(code.relay_host) + _pack_fallback(code.relay_ip)
                   + struct.pack("!H", code.relay_port) + code.key)
    text = base64.b32encode(payload + _check(payload)).decode("ascii").rstrip("=")
    return PREFIX + text


def _decode_tunnel(payload: bytes, pos: int) -> RoomCode:
    host, pos = _unpack_host(payload, pos)
    fallback = ""
    if payload[pos] == _HOST_V4:
        fallback = str(ipaddress.IPv4Address(payload[pos + 1:pos + 5]))
        pos += 5
    elif payload[pos] == 0:
        pos += 1
    else:
        raise ValueError
    port = struct.unpack_from("!H", payload, pos)[0]
    return RoomCode(host, port, _read_key(payload, pos + 2), fallback)


def _decode_direct(payload: bytes, pos: int, with_v4: bool = False) -> RoomCode:
    count = payload[pos]
    pos += 1
    if not (0 if with_v4 else 1) <= count <= MAX_DIRECT_ADDRS:
        raise ValueError
    addrs = []
    for _ in range(count):
        packed = payload[pos:pos + 16]
        if len(packed) != 16:
            raise IndexError
        addrs.append(str(ipaddress.IPv6Address(packed)))
        pos += 16
    port = struct.unpack_from("!H", payload, pos)[0]
    pos += 2
    if (port == 0) != (count == 0):
        raise ValueError
    if not with_v4:
        return RoomCode("", 0, _read_key(payload, pos), direct_addrs=tuple(addrs), direct_port=port)
    v4, pos = _unpack_host(payload, pos)
    if ":" in v4:
        raise ValueError                           # 这里只能是 IPv4 或域名
    v4_port = struct.unpack_from("!H", payload, pos)[0]
    if v4_port == 0:
        raise ValueError
    return RoomCode("", 0, _read_key(payload, pos + 2), direct_addrs=tuple(addrs), direct_port=port,
                    direct_v4=v4, direct_v4_port=v4_port)


def decode(text: str) -> RoomCode:
    cleaned = re.sub(r"[\s\-]", "", text or "").upper()
    for prefix in (PREFIX, _REPLY_PREFIX):          # 回码的前缀也去掉，好认出"粘贴的是回码"
        if cleaned.startswith(prefix.rstrip("-")):
            cleaned = cleaned[len(prefix) - 1:]
            break
    if not cleaned or not re.fullmatch(r"[A-Z2-7]+", cleaned):
        raise RoomCodeError("format")
    try:
        raw = base64.b32decode(cleaned + "=" * (-len(cleaned) % 8))
    except ValueError:
        raise RoomCodeError("format") from None
    if len(raw) <= _CHECK_SIZE:
        raise RoomCodeError("format")
    payload, check = raw[:-_CHECK_SIZE], raw[-_CHECK_SIZE:]
    if _check(payload) != check:
        raise RoomCodeError("checksum")
    version = payload[0]
    if version == _REPLY_MARK:
        raise RoomCodeError("reply")
    if version in _OLD_VERSIONS:
        raise RoomCodeError("old")
    if version not in (_TUNNEL_VERSION, VERSION):
        raise RoomCodeError("version")
    if version == VERSION and len(payload) > 1 and payload[1] not in (_MODE_TUNNEL, _MODE_DIRECT, _MODE_DIRECT_V4):
        raise RoomCodeError("version")             # 以后新增的模式：让玩家更新
    try:
        if version == _TUNNEL_VERSION:
            return _decode_tunnel(payload, 1)
        if payload[1] in (_MODE_DIRECT, _MODE_DIRECT_V4):
            return _decode_direct(payload, 2, with_v4=payload[1] == _MODE_DIRECT_V4)
        return _decode_tunnel(payload, 2)
    except (IndexError, ValueError, struct.error, UnicodeError):
        raise RoomCodeError("format") from None
