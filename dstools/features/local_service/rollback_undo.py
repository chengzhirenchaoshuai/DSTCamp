"""回档留底、撤销回档与停服回档（不依赖界面）。

回档会删掉比目标更新的快照：每个世界 ``save/session/<会话ID>/`` 下的世界快照及 .meta，和各玩家目录
（会话目录下的子目录）里同编号的玩家快照（游戏读档时按编号截掉，见 save_integrity）。这里在回档前把它们存到
``<备份目录>/rollback_undo/<时间>_<目标编号>/<世界>/<会话>/...``，附清单 ``dstcamp_rollback.json``：

- 运行中回档：先复制，再让专服回滚（专服自己删原文件）；没发出去就删掉这份留底。
- 停服回档：直接把更新的快照移进留底，下次开服游戏读剩下最新的那份（2026-12-23 离线专服实测，洞穴同样）。
- 撤销：先把当前比目标更新的快照（回档后又存的、关服时存的）移成一份新的留底，再把要撤销的那份放回去。
  撤销本身也能再撤销，任何一步都不丢文件。

每个世界各有会话号，清单按世界记下；会话号与当前 shardindex 对不上（世界被重置/切换过）的留底不再提供撤销。
删除只删清单里登记的文件，不按目录整删（备份目录可能在用户自选位置）。
"""

from __future__ import annotations

import json
import os
import shutil
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from dstools.features.local_service.backup_manager import backup_dir
from dstools.features.local_service.save_integrity import read_session_id
from dstools.features.local_service.save_snapshots import read_snapshot
from dstools.shared.shard_roles import find_master_dir

UNDO_DIR_NAME = "rollback_undo"
MANIFEST_NAME = "dstcamp_rollback.json"
KEEP_SETS = 3        # 只留最近几次回档的留底，更早的删掉（每份约几 MB × 世界数）
_FORMAT = 1


@dataclass(frozen=True)
class UndoSet:
    path: Path
    created: float
    target: int                     # 回到的快照编号；留底里是比它新的快照
    sessions: dict                  # 世界目录名 -> 会话号
    files: tuple[str, ...]          # 相对 path 的文件，"/" 分隔
    newest_slot: int                # 留底里最新一份世界快照的编号（主世界）
    newest_day: int | None          # 它的天数（游戏显示的第几天）
    newest_saved_at: float          # 它的保存时刻
    world_slots: tuple[int, ...] = ()  # 留底里主世界的快照编号（界面显示"共几份"）
    copied: bool = False            # 运行中回档复制出来的（原文件交给专服删）；移动出来的为 False


def _shard_dirs(cluster_path: Path) -> list[Path]:
    """存档下的世界目录（有 server.ini 或 save 目录的子目录）。"""
    try:
        return sorted(p for p in Path(cluster_path).iterdir()
                      if p.is_dir() and ((p / "server.ini").is_file() or (p / "save").is_dir()))
    except OSError:
        return []


def current_sessions(cluster_path: Path) -> dict[str, str]:
    """各世界当前会话号（save/shardindex 里的 session_id）；读不出的世界不列。"""
    result = {}
    for shard in _shard_dirs(cluster_path):
        session_id = read_session_id(shard)
        if session_id:
            result[shard.name] = session_id
    return result


def _slot_of(name: str) -> int | None:
    stem = name[:-5] if name.endswith(".meta") else name
    return int(stem) if stem.isdigit() and len(stem) == 10 else None


def _newer_files(session_dir: Path, target: int) -> list[Path]:
    """会话目录（含玩家子目录）里编号比 target 新的快照文件和 .meta。"""
    if not session_dir.is_dir():
        return []
    files = []
    for path in session_dir.rglob("*"):
        slot = _slot_of(path.name)
        if slot is not None and slot > target and path.is_file():
            files.append(path)
    return sorted(files)


def _master_name(cluster_path: Path, sessions: dict[str, str]) -> str:
    master = find_master_dir(Path(cluster_path) / name for name in sessions)
    return master.name if master is not None else next(iter(sessions), "")


def _new_set_dir(cluster_path: Path, target: int) -> Path:
    root = backup_dir(Path(cluster_path)) / UNDO_DIR_NAME
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    for index in range(100):
        path = root / (f"{stamp}_{target}" if index == 0 else f"{stamp}_{target}_{index}")
        try:
            path.mkdir(parents=True)
            return path
        except FileExistsError:
            continue
    raise FileExistsError(root)


def _write_manifest(path: Path, data: dict) -> None:
    tmp = path / (MANIFEST_NAME + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path / MANIFEST_NAME)


def save_newer(cluster_path: Path, target: int, *, move: bool, prune: bool = True) -> UndoSet | None:
    """把各世界编号比 target 新的快照复制（move=False）或移动到一份新留底；没有这样的文件返回 None。

    移动中途出错时把已移走的放回原处再抛出，存档保持原样。prune=False 时先不清理更早的留底：
    运行中回档要等专服确认执行后再调 prune_sets()，命令没发出去时不白白删掉最老的一份。"""
    cluster_path = Path(cluster_path)
    sessions = current_sessions(cluster_path)
    sources = []
    for shard_name, session_id in sessions.items():
        session_dir = cluster_path / shard_name / "save" / "session" / session_id
        for path in _newer_files(session_dir, target):
            sources.append((path, f"{shard_name}/{session_id}/{path.relative_to(session_dir).as_posix()}"))
    if not sources:
        return None
    master = _master_name(cluster_path, sessions)
    master_dir = cluster_path / master / "save" / "session" / sessions.get(master, "")
    world_slots = sorted({_slot_of(p.name) for p, _rel in sources if p.parent == master_dir})
    newest = read_snapshot(master_dir, world_slots[-1]) if world_slots else None

    set_dir = _new_set_dir(cluster_path, target)
    done: list[tuple[Path, Path]] = []
    try:
        for source, rel in sources:
            dest = set_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if move:
                shutil.move(str(source), str(dest))
            else:
                shutil.copy2(source, dest)
            done.append((source, dest))
        data = {
            "format": _FORMAT, "created": time.time(), "target": target, "sessions": sessions,
            "files": [rel for _source, rel in sources],
            "newest_slot": newest.slot if newest else 0,
            "newest_day": newest.day if newest else None,
            "newest_saved_at": newest.saved_at if newest else 0.0,
            "world_slots": world_slots,
            "copied": not move,
        }
        _write_manifest(set_dir, data)
    except Exception:
        for source, dest in reversed(done):
            try:
                if move:
                    source.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(dest), str(source))
                else:
                    dest.unlink()
            except OSError:
                pass
        _remove_empty_dirs(set_dir)
        raise
    if prune:
        prune_sets(cluster_path)
    return _load(set_dir)


def _load(set_dir: Path) -> UndoSet | None:
    try:
        data = json.loads((set_dir / MANIFEST_NAME).read_text(encoding="utf-8"))
        if data.get("format") != _FORMAT:
            return None
        return UndoSet(
            set_dir, float(data["created"]), int(data["target"]), dict(data["sessions"]),
            tuple(str(f) for f in data["files"]), int(data.get("newest_slot") or 0),
            data.get("newest_day"), float(data.get("newest_saved_at") or 0.0),
            tuple(int(s) for s in data.get("world_slots") or ()),
            data.get("copied") is True,
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def list_sets(cluster_path: Path) -> list[UndoSet]:
    """这个存档的全部留底，从新到旧；没有清单或清单读不出的目录不算。"""
    root = backup_dir(Path(cluster_path)) / UNDO_DIR_NAME
    try:
        dirs = [p for p in root.iterdir() if p.is_dir()]
    except OSError:
        return []
    sets = [s for s in (_load(p) for p in dirs) if s is not None]
    return sorted(sets, key=lambda s: s.created, reverse=True)


def _original_path(cluster_path: Path, rel: str) -> Path:
    shard, session_id, *rest = rel.split("/")
    return Path(cluster_path) / shard / "save" / "session" / session_id / Path(*rest)


def _unchanged(cluster_path: Path, undo: UndoSet) -> bool:
    """复制出来的留底在存档里原样都还在（运行中回档没真正执行）：这时撤销什么也不会改变。
    copy2 保留修改时间，按大小与修改时间（纳秒）都相同判断；备份目录所在盘时间精度不够时判为已变，照常提供撤销。"""
    if not undo.copied:
        return False
    for rel in undo.files:
        try:
            saved = (undo.path / rel).stat()
            current = _original_path(cluster_path, rel).stat()
        except OSError:
            return False
        if saved.st_size != current.st_size or saved.st_mtime_ns != current.st_mtime_ns:
            return False
    return True


def latest_usable(cluster_path: Path) -> UndoSet | None:
    """最近一份能撤销的留底：各世界会话号都与当前一致，留底文件都还在，且存档已不是留底时的样子
    （运行中回档没收到专服回音时留底会保留，若其实没执行，原文件都还在，不提供撤销）。"""
    sets = list_sets(cluster_path)
    if not sets:
        return None
    newest = sets[0]
    current = current_sessions(Path(cluster_path))
    if any(current.get(shard) != sid for shard, sid in newest.sessions.items()):
        return None
    if not all((newest.path / rel).is_file() for rel in newest.files):
        return None
    if _unchanged(Path(cluster_path), newest):
        return None
    return newest


def discard(undo: UndoSet) -> None:
    """删掉一份留底：只删清单登记的文件和清单本身，再清掉空目录。"""
    for rel in undo.files:
        try:
            (undo.path / rel).unlink()
        except FileNotFoundError:
            pass
    try:
        (undo.path / MANIFEST_NAME).unlink()
    except FileNotFoundError:
        pass
    _remove_empty_dirs(undo.path)


def _remove_empty_dirs(root: Path) -> None:
    if not root.is_dir():
        return
    for path in sorted((p for p in root.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
        try:
            path.rmdir()
        except OSError:
            pass
    try:
        root.rmdir()
    except OSError:
        pass


def prune_sets(cluster_path: Path) -> None:
    """只留最近 KEEP_SETS 份留底，更早的删掉。"""
    for old in list_sets(cluster_path)[KEEP_SETS:]:
        discard(old)


def rollback_offline(cluster_path: Path, target: int) -> UndoSet | None:
    """停服回档：把比 target 新的快照移进留底。调用方须确认这个存档的所有世界都没在运行。"""
    return save_newer(cluster_path, target, move=True)


def restore(cluster_path: Path, undo: UndoSet) -> UndoSet | None:
    """撤销回档：当前比 undo.target 新的快照先移成一份新留底（返回它，可用来再撤销），再把 undo 的文件放回。

    调用方须确认所有世界都没在运行、undo 来自 latest_usable()。放回中途出错时按原样撤回再抛出。"""
    cluster_path = Path(cluster_path)
    swapped = save_newer(cluster_path, undo.target, move=True)
    moved: list[tuple[Path, Path]] = []
    try:
        for rel in undo.files:
            dest = _original_path(cluster_path, rel)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(undo.path / rel), str(dest))
            moved.append((undo.path / rel, dest))
    except Exception:
        for source, dest in reversed(moved):
            try:
                shutil.move(str(dest), str(source))
            except OSError:
                pass
        if swapped is not None:
            for rel in swapped.files:
                try:
                    shutil.move(str(swapped.path / rel), str(_original_path(cluster_path, rel)))
                except OSError:
                    pass
            discard(swapped)
        raise
    discard(undo)
    return swapped
