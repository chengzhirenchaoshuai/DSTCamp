"""回码：仅 IPv6 房间里，房主那边拦了连入时，玩家发给房主的一串字符（设计见 reference/ipv6直连实施方案.md 第十三节）。

房主粘贴后按里面的地址往玩家打洞（HostBridge.punch），打开房主这边的防火墙；玩家那边一直在往房主发包，
早已放行房主的地址，所以不要求两边同时操作。

内容：``标记 0x81 | 玩家 ID(4) | 地址数 | 玩家 IPv6（各 16 字节）| 玩家直连端口(2) | 认证标签(8)``，末尾 2 字节校验，
Base32 编码后加 ``DSR-`` 前缀。认证标签 = HMAC-SHA256(房间密钥, 前面全部字段) 的前 8 字节：只有拿到这个
房间码的人生成的回码才有效，房主粘贴了别的房间的回码能当场提示（校验位先区分"抄错了"）。
回码只换地址，不含名字和密码：名字仍由 JOIN 带，密码仍由 ACK 加密下发。玩家 IPv6 变了旧回码就失效。

标记字节与房间码的版本号（1～3）错开，互相粘错框时能说清楚："这是房间码"/"这是回码"。
解析时忽略大小写、空格、换行与连字符（从聊天软件复制常会夹带）。
"""

import base64
import hashlib
import hmac
import ipaddress
import re
import struct
from dataclasses import dataclass

PREFIX = "DSR-"
MARK = 0x81                  # 回码第一个字节；房间码第一个字节是版本号（1～3），不会撞
MAX_ADDRS = 2
_TAG_SIZE = 8
_CHECK_SIZE = 2


class ReplyCodeError(ValueError):
    """reason：format（不是回码或已损坏）、checksum（抄错或复制不全）、room_code（粘贴的是房间码）、
    room（不是这个房间的回码，或房主重新生成过房间码）。"""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class ReplyCode:
    player_id: int
    addrs: tuple[str, ...]       # 玩家的稳定 IPv6（压缩写法）
    port: int                    # 玩家直连端口


def _check(payload: bytes) -> bytes:
    return hashlib.sha256(payload).digest()[:_CHECK_SIZE]


def _tag(key: bytes, body: bytes) -> bytes:
    return hmac.new(key, body, hashlib.sha256).digest()[:_TAG_SIZE]


def encode(key: bytes, player_id: int, addrs, port: int) -> str:
    """生成回码；地址统一成压缩写法并去重。没有地址、地址不是 IPv6、端口不对时抛 ValueError。"""
    norm = []
    for addr in addrs:
        text = str(ipaddress.IPv6Address(str(addr).split("%")[0]))
        if text not in norm:
            norm.append(text)
    if not 1 <= len(norm) <= MAX_ADDRS:
        raise ValueError(f"reply code needs 1..{MAX_ADDRS} IPv6 addresses: {addrs!r}")
    if not 0 < int(port) < 65536:
        raise ValueError(f"invalid port: {port!r}")
    body = (bytes([MARK]) + struct.pack("!I", player_id & 0xFFFFFFFF) + bytes([len(norm)])
            + b"".join(ipaddress.IPv6Address(a).packed for a in norm) + struct.pack("!H", int(port)))
    payload = body + _tag(key, body)
    return PREFIX + base64.b32encode(payload + _check(payload)).decode("ascii").rstrip("=")


def decode(text: str, key: bytes) -> ReplyCode:
    cleaned = re.sub(r"[\s\-]", "", text or "").upper()
    for prefix in (PREFIX, "DST-"):              # 房间码的前缀也去掉，好认出"粘贴的是房间码"
        if cleaned.startswith(prefix.rstrip("-")):
            cleaned = cleaned[len(prefix) - 1:]
            break
    if not cleaned or not re.fullmatch(r"[A-Z2-7]+", cleaned):
        raise ReplyCodeError("format")
    try:
        raw = base64.b32decode(cleaned + "=" * (-len(cleaned) % 8))
    except ValueError:
        raise ReplyCodeError("format") from None
    if len(raw) <= _CHECK_SIZE:
        raise ReplyCodeError("format")
    payload, check = raw[:-_CHECK_SIZE], raw[-_CHECK_SIZE:]
    if _check(payload) != check:
        raise ReplyCodeError("checksum")
    if payload[0] != MARK:
        if 1 <= payload[0] <= 3:
            raise ReplyCodeError("room_code")
        raise ReplyCodeError("format")
    body, tag = payload[:-_TAG_SIZE], payload[-_TAG_SIZE:]
    try:
        player_id = struct.unpack_from("!I", body, 1)[0]
        count = body[5]
        if not 1 <= count <= MAX_ADDRS or len(body) != 6 + 16 * count + 2 or len(tag) != _TAG_SIZE:
            raise ValueError
        addrs = tuple(str(ipaddress.IPv6Address(body[6 + 16 * i:22 + 16 * i])) for i in range(count))
        port = struct.unpack_from("!H", body, 6 + 16 * count)[0]
        if port == 0:
            raise ValueError
    except (IndexError, ValueError, struct.error):
        raise ReplyCodeError("format") from None
    if not hmac.compare_digest(_tag(key, body), tag):
        raise ReplyCodeError("room")
    return ReplyCode(player_id, addrs, port)
