"""留存世界的初始快照，供「离线重置世界」保留地图时放回。

游戏生成世界后先存一份全新的快照（session/<会话ID>/0000000002，.meta 里 clock 为空），之后随 max_snapshots
滚动删掉。这里在它还在时另存一份；重置时按原会话 ID 放回，shardindex 不用改，开服读到的就是刚生成的地图。
不用固定种子重新生成：大型地图 Mod（猪镇、海难、火山、热带冒险等）同种子每次生成的地图都不同（已实测）。

存在 <世界>/save/dstcamp_initial_map/<会话ID>.zip：save/ 会随备份、恢复、打包和复制存档一起走，不用另外处理。
"""

from __future__ import annotations

import io
import os
import re
import secrets
import zipfile
from pathlib import Path

from dstools.features.local_service.backup_manager import list_backups
from dstools.features.local_service.save_integrity import read_session_id
from dstools.features.save_browser.save_bundle import default_save_bundle_output_dir

_DIR_NAME = "dstcamp_initial_map"
_SESSION_NAME_RE = re.compile(r"[0-9A-Fa-f]{16}")
# 只有刚生成的快照 clock 是空表；玩过之后存的都带天数、时段等
_EMPTY_CLOCK_RE = re.compile(rb"\bclock\s*=\s*\{\s*\}")
_SLOT_RE = re.compile(r"\d{10}")

# 专服每次载入世界（含控制台重置后重新生成）都会打印这一行，此时会话与 shardindex 都已写好
WORLD_LOADED_MARK = "World generated on build "


def _archive_path(shard_dir: Path, session_id: str) -> Path:
    return Path(shard_dir) / "save" / _DIR_NAME / f"{session_id}.zip"


def _active_session(shard_dir: Path) -> str | None:
    session_id = read_session_id(shard_dir)
    return session_id if session_id and _SESSION_NAME_RE.fullmatch(session_id) else None


def _find_pristine(shard_dir: Path, session_id: str) -> Path | None:
    """会话目录里还没被游戏清掉的初始快照；只可能是编号最小的那份。"""
    session_dir = Path(shard_dir) / "save" / "session" / session_id
    try:
        slots = [p for p in session_dir.iterdir() if _SLOT_RE.fullmatch(p.name) and p.is_file()]
        first = min(slots, key=lambda p: p.name, default=None)
        if first is None or not _EMPTY_CLOCK_RE.search(first.with_name(first.name + ".meta").read_bytes()):
            return None
    except OSError:
        return None
    return first


def _read_archive(path) -> dict[str, bytes] | None:
    """读出留存的快照与 .meta（path 为路径或文件对象）；文件不在或已损坏返回 None（zip 自带 CRC 校验）。"""
    try:
        with zipfile.ZipFile(path) as archive:
            files = {name: archive.read(name) for name in archive.namelist()}
    except (OSError, zipfile.BadZipFile):
        return None
    slots = [name for name in files if _SLOT_RE.fullmatch(name)]
    if len(slots) != 1 or set(files) != {slots[0], slots[0] + ".meta"}:
        return None
    return files


def capture(shard_dir: Path) -> bool:
    """当前会话还没留存、且初始快照还在时存一份；返回这次有没有新存。"""
    session_id = _active_session(shard_dir)
    if session_id is None:
        return False
    target = _archive_path(shard_dir, session_id)
    if target.exists() and _read_archive(target) is not None:
        return False
    slot = _find_pristine(shard_dir, session_id)
    if slot is None:
        return False
    return _store(shard_dir, session_id, {
        slot.name: slot.read_bytes(),
        slot.name + ".meta": slot.with_name(slot.name + ".meta").read_bytes(),
    })


def _store(shard_dir: Path, session_id: str, files: dict[str, bytes]) -> bool:
    """写入留存文件；快照内容是断电写坏的（全 NUL）时不写，返回 False。"""
    if not all(data.strip(b"\0") for data in files.values()):
        return False
    target = _archive_path(shard_dir, session_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f"{target.name}.{secrets.token_hex(4)}.tmp")
    try:
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, data in files.items():
                archive.writestr(name, data)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    _prune(shard_dir)
    return True


def _prune(shard_dir: Path) -> None:
    """删掉会话已不存在的旧留存（重置前的世界）；会话还在的保留，切回旧会话后仍可用。"""
    session_root = Path(shard_dir) / "save" / "session"
    for path in (Path(shard_dir) / "save" / _DIR_NAME).glob("*.zip"):
        if _SESSION_NAME_RE.fullmatch(path.stem) and not (session_root / path.stem).is_dir():
            path.unlink(missing_ok=True)


def capture_or_recover(shard_dir: Path) -> bool:
    """同 capture；初始快照已被游戏清掉时，再从这个存档的备份和打包分享的 ZIP 里找。返回这次有没有新存。

    按会话 ID 认：同一会话就是同一张地图，世界文件夹改过名也能找到。要逐个打开 ZIP，只在后台线程调用。"""
    if capture(shard_dir):
        return True
    session_id = _active_session(shard_dir)
    if session_id is None or has_initial_map(shard_dir):
        return False
    for path in _backup_zips(Path(shard_dir).parent):
        files = _find_in_backup(path, session_id)
        if files is not None and _store(shard_dir, session_id, files):
            return True
    return False


def _backup_zips(cluster_path: Path) -> list[Path]:
    """可能含有初始快照的 ZIP，旧的在前（越早越可能还留着）。"""
    paths = list_backups(cluster_path)
    try:
        paths += default_save_bundle_output_dir().glob("DSTCamp_存档_*.zip")
        return sorted(paths, key=lambda p: p.stat().st_mtime)
    except OSError:
        return paths


def _find_in_backup(path: Path, session_id: str) -> dict[str, bytes] | None:
    """在一个备份 ZIP 里找这个会话的初始快照：先看备份时已留存的，再看会话目录里编号最小的快照。"""
    kept_suffix = f"/save/{_DIR_NAME}/{session_id}.zip"
    session_part = f"/save/session/{session_id}/"
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            for name in names:
                if name.endswith(kept_suffix):
                    files = _read_archive(io.BytesIO(archive.read(name)))
                    if files is not None:
                        return files
            slots = [name for name in names if session_part in name
                     and _SLOT_RE.fullmatch(name.split(session_part, 1)[1])]
            first = min(slots, key=lambda name: name.rsplit("/", 1)[1], default=None)
            if first is None or first + ".meta" not in names:
                return None
            meta = archive.read(first + ".meta")
            if not _EMPTY_CLOCK_RE.search(meta):
                return None
            slot = first.rsplit("/", 1)[1]
            return {slot: archive.read(first), slot + ".meta": meta}
    except (OSError, zipfile.BadZipFile):
        return None


def has_initial_map(shard_dir: Path) -> bool:
    """这个世界当前的地图能不能在重置时保留。"""
    session_id = _active_session(shard_dir)
    if session_id is None:
        return False
    return (_read_archive(_archive_path(shard_dir, session_id)) is not None
            or _find_pristine(shard_dir, session_id) is not None)


def load(shard_dir: Path) -> tuple[str, dict[str, bytes]] | None:
    """取出当前会话的初始快照：(会话 ID, {文件名: 内容})；没有或损坏返回 None。"""
    capture(shard_dir)
    session_id = _active_session(shard_dir)
    files = _read_archive(_archive_path(shard_dir, session_id)) if session_id else None
    return (session_id, files) if files is not None else None


def put_back(shard_dir: Path, session_id: str, files: dict[str, bytes]) -> None:
    """把初始快照写回会话目录（调用方已删掉原会话）。"""
    session_dir = Path(shard_dir) / "save" / "session" / session_id
    session_dir.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (session_dir / name).write_bytes(data)
