"""房间码：房主一键复制、玩家粘贴即可加入的连接凭证。

v2 内容为 ``版本 | 中继主机 | 兜底 IPv4（可选）| 中继端口 | 房间密钥``，末尾 2 字节校验，
Base32 编码后加 ``DST-`` 前缀。为了让房间码尽量不变，只放连上房主必需的东西：

- 不含房主 IPv6：握手时经中继再获取，房主前缀变了房间码依然有效。
- 不含世界端口和服务器密码：玩家连上后由房主经中继下发（ACK，密码用房间密钥加密），房主改密码、
  改世界端口后旧房间码照用。
- 中继主机存域名，另带复制时解析出的 IPv4 兜底：玩家先解析域名（节点换 IP 也不失效），
  解析不了再用兜底 IP（很多玩家电脑解析不了节点域名）。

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

PREFIX = "DST-"
VERSION = 2
_OLD_VERSIONS = (1,)
KEY_SIZE = 16
_CHECK_SIZE = 2
_HOST_NAME, _HOST_V4, _HOST_V6 = 0, 4, 6


class RoomCodeError(ValueError):
    """reason：format（不是房间码或已损坏）、checksum（抄错或复制不全）、version（版本不认识，需更新）、
    old（测试版的旧格式房间码，要房主重新复制）。"""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class RoomCode:
    relay_host: str          # 中继节点域名（或本来就是 IP）
    relay_port: int
    key: bytes
    relay_ip: str = ""       # 复制时解析出的 IPv4，域名解析不了时兜底；relay_host 本身是 IP 时为空

    def same_room(self, other: "RoomCode") -> bool:
        """是不是同一个房间（好友手里的旧房间码还能不能用）：兜底 IP 不同不算，玩家会先解析域名。"""
        return (self.relay_host, self.relay_port, self.key) == (other.relay_host, other.relay_port, other.key)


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


def encode(code: RoomCode) -> str:
    if len(code.key) != KEY_SIZE:
        raise ValueError("room key must be 16 bytes")
    payload = (bytes([VERSION]) + _pack_host(code.relay_host) + _pack_fallback(code.relay_ip)
               + struct.pack("!H", code.relay_port) + code.key)
    text = base64.b32encode(payload + _check(payload)).decode("ascii").rstrip("=")
    return PREFIX + text


def decode(text: str) -> RoomCode:
    cleaned = re.sub(r"[\s\-]", "", text or "").upper()
    if cleaned.startswith(PREFIX.rstrip("-")):
        cleaned = cleaned[len(PREFIX) - 1:]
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
    if payload[0] in _OLD_VERSIONS:
        raise RoomCodeError("old")
    if payload[0] != VERSION:
        raise RoomCodeError("version")
    try:
        host, pos = _unpack_host(payload, 1)
        fallback = ""
        if payload[pos] == _HOST_V4:
            fallback = str(ipaddress.IPv4Address(payload[pos + 1:pos + 5]))
            pos += 5
        elif payload[pos] == 0:
            pos += 1
        else:
            raise ValueError
        port = struct.unpack_from("!H", payload, pos)[0]
        pos += 2
        key = payload[pos:pos + KEY_SIZE]
        if len(key) != KEY_SIZE or pos + KEY_SIZE != len(payload):
            raise ValueError
    except (IndexError, ValueError, struct.error, UnicodeError):
        raise RoomCodeError("format") from None
    return RoomCode(host, port, key, fallback)
