"""DST 服务器 adminlist.txt / blocklist.txt 名单的读写。

每行一个 KU_/OU_ 用户 ID。游戏内封禁（/ban、TheNet:Ban）会把整份 blocklist.txt 重写成
"ID\\xba\\xba时间戳\\xba\\xba名字\\xba"，分隔符 0xBA 不是 UTF-8（2026-12 离线专服实测），
所以按字节读：每行取第一个 0xBA 之前的部分当 ID，改名单时其余行原样保留。
"""

from pathlib import Path

_FIELD_SEP = b"\xba"


def _read_lines(path: Path) -> list[bytes]:
    """名单文件的非空行（去掉行尾），不存在返回空列表。"""
    if not path.exists():
        return []
    return [line.rstrip(b"\r") for line in path.read_bytes().split(b"\n") if line.strip()]


def _line_id(line: bytes) -> str:
    # 手工用记事本存的文件可能带 UTF-8 BOM，一并去掉
    return line.split(_FIELD_SEP, 1)[0].decode("utf-8", "replace").strip().lstrip("﻿")


def _write_lines(path: Path, lines: list[bytes]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"".join(line + b"\n" for line in lines))


def read_adminlist(path: Path) -> list[str]:
    """读取名单文件里的用户 ID（兼容游戏写入的带时间戳格式），不存在返回空列表。"""
    return [kid for kid in (_line_id(line) for line in _read_lines(path)) if kid]


def write_adminlist(path: Path, admins: list[str]) -> None:
    """把用户 ID 列表写入名单文件。"""
    _write_lines(path, [admin.encode("utf-8") for admin in admins])


def add_admin(path: Path, admin_id: str) -> bool:
    """添加一个 ID，已存在返回 False。"""
    lines = _read_lines(path)
    if any(_line_id(line) == admin_id for line in lines):
        return False
    _write_lines(path, lines + [admin_id.encode("utf-8")])
    return True


def remove_admin(path: Path, admin_id: str) -> bool:
    """移除一个 ID（其余行原样保留），未找到返回 False。"""
    lines = _read_lines(path)
    kept = [line for line in lines if _line_id(line) != admin_id]
    if len(kept) == len(lines):
        return False
    _write_lines(path, kept)
    return True
