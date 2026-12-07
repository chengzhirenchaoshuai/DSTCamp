"""房间码：房主一键复制、玩家粘贴即可加入的连接凭证。

内容为 ``版本 | 中继主机 | 中继端口 | 房间密钥 | 世界端口列表 | 服务器密码（可选）``，末尾 2 字节校验，
Base32 编码后加 ``DST-`` 前缀。不含房主 IPv6：握手时经中继再获取，房主前缀变了房间码依然有效。

房间码等同于"能连进房间的凭证"（含密钥与服务器密码），界面要提示不要公开发。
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
VERSION = 1
KEY_SIZE = 16
_CHECK_SIZE = 2
_HOST_NAME, _HOST_V4, _HOST_V6 = 0, 4, 6


class RoomCodeError(ValueError):
    """reason：format（不是房间码或已损坏）、checksum（抄错或复制不全）、version（版本不认识，需更新）。"""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class RoomCode:
    relay_host: str
    relay_port: int
    key: bytes
    world_ports: tuple[int, ...]
    password: str = ""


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


def encode(code: RoomCode) -> str:
    if len(code.key) != KEY_SIZE:
        raise ValueError("room key must be 16 bytes")
    password = code.password.encode("utf-8")
    if len(password) > 255 or len(code.world_ports) > 255:
        raise ValueError("password or port list too long")
    payload = (bytes([VERSION]) + _pack_host(code.relay_host) + struct.pack("!H", code.relay_port) + code.key
               + bytes([len(code.world_ports)]) + b"".join(struct.pack("!H", p) for p in code.world_ports)
               + bytes([len(password)]) + password)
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
    if payload[0] != VERSION:
        raise RoomCodeError("version")
    try:
        host, pos = _unpack_host(payload, 1)
        port = struct.unpack_from("!H", payload, pos)[0]
        pos += 2
        key = payload[pos:pos + KEY_SIZE]
        pos += KEY_SIZE
        count = payload[pos]
        ports = tuple(struct.unpack_from("!H", payload, pos + 1 + 2 * i)[0] for i in range(count))
        pos += 1 + 2 * count
        size = payload[pos]
        password = payload[pos + 1:pos + 1 + size].decode("utf-8")
        if len(key) != KEY_SIZE or pos + 1 + size != len(payload):
            raise ValueError
    except (IndexError, ValueError, struct.error, UnicodeError):
        raise RoomCodeError("format") from None
    return RoomCode(host, port, key, ports, password)
