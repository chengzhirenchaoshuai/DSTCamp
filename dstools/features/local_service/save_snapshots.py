"""列出主世界保留的存档快照，生成"回到指定快照"的回档命令并解析结果（不依赖界面）。

依据本机游戏脚本（networking.lua 的 WorldRollbackFromSim、components/autosaver.lua）与 2026-12-23 离线专服实测：
- 每次存档（每天天亮自动保存、c_save()、任一世界控制台的 c_save()）在 ``save/session/<会话ID>/`` 写一份
  编号递增的快照，森林与洞穴编号一致。``.meta`` 里有天数、时段与季节；新世界生成时的首份快照编号为 2，
  ``.meta`` 是 ``{clock={},seasons={}}``。
- ``c_rollback(n)`` 在主世界执行：距上次存档不足 30 秒时游戏自动多退一份（count + 1），所以存完档马上回滚
  1 次会越过刚存的那份；回滚/开服载入的时刻也算"上次存档"。距存档 ≥30 秒时删掉最新的 n-1 份，
  否则删 n 份，再载入剩下最新的；``c_rollback(0)`` 不删，只重新载入最新一份。
- 洞穴等从世界跟着主世界的快照编号回退（日志 "Synchronizing backward to master snapshot N"），
  在洞穴控制台执行回滚也会转交主世界，结果相同。
- ``TheNet:GetCurrentSnapshot()`` 恒等于磁盘上最新快照编号 + 1（开服、自动保存、c_save、重新载入后均实测）；
  ``TheWorld.meta.session_identifier`` 就是会话目录名（森林与洞穴各有各的会话号）。

所以这里不让用户选"回退几次"，而是选要回到的那份快照：由专服当场按距上次存档的时间算出该传的次数，
并先核对会话号和最新快照编号，列表过期（期间又存了档）时拒绝执行。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from dstools.features.local_service.save_integrity import _blank, _slot_path, _slots, read_session_id
from dstools.shared.lua_parser import parse_lua_file

# 游戏判断"刚存过档"的阈值（networking.lua：GetTime() - GetLastSaveTime() < 30）
RECENT_SAVE_SECONDS = 30

# 输出行标记：Lua 里拼接生成，命令回显不含完整标记（与 player_commands 的约定一致）
ROLLBACK_MARK_PREFIX = "DSTCampR:"
_NONCE_RE = re.compile(r"^[0-9a-f]{4,32}$")
_SESSION_RE = re.compile(r"^[0-9A-Fa-f]{8,32}$")

REPLY_OK = "ok"              # 已发出回滚请求
REPLY_STALE = "stale"        # 会话号或最新快照编号对不上：列表过期
REPLY_NOT_MASTER = "notmaster"


@dataclass(frozen=True)
class Snapshot:
    slot: int                 # 快照编号（文件名）
    saved_at: float           # 文件修改时间（存档的实际时刻）
    day: int | None           # 游戏里显示的第几天（cycles + 1）；新世界首份快照为 1，读不到为 None
    phase: str = ""           # day / dusk / night；读不到为空
    season: str = ""          # autumn / winter / spring / summer；读不到为空
    season_day: int | None = None  # 本季第几天（elapseddaysinseason + 1）
    fresh: bool = False       # 世界刚生成时的那份（.meta 里 clock 为空）
    damaged: bool = False     # 文件为空或全是 NUL（断电写坏），不能回到这份


@dataclass(frozen=True)
class SnapshotList:
    session_id: str
    snapshots: tuple[Snapshot, ...]  # 从新到旧

    @property
    def latest(self) -> Snapshot | None:
        return self.snapshots[0] if self.snapshots else None


@dataclass(frozen=True)
class RollbackReply:
    status: str               # REPLY_* 之一
    count: int = 0            # REPLY_OK：实际传给游戏的回滚次数
    since_save: float = 0.0   # REPLY_OK：距上次存档的秒数


def _int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def read_snapshot(session_dir: Path, slot: int) -> Snapshot:
    path = _slot_path(session_dir, slot)
    try:
        saved_at = path.stat().st_mtime
    except OSError:
        saved_at = 0.0
    damaged = _blank(path)
    try:
        meta = parse_lua_file(session_dir / f"{slot:010d}.meta")
    except Exception:
        return Snapshot(slot, saved_at, None, damaged=damaged)
    clock = meta.get("clock") if isinstance(meta.get("clock"), dict) else {}
    seasons = meta.get("seasons") if isinstance(meta.get("seasons"), dict) else {}
    if not clock:
        # 世界刚生成：游戏还没开始计时，这时是第 1 天
        return Snapshot(slot, saved_at, 1, fresh=True, damaged=damaged)
    cycles = _int(clock.get("cycles"))
    elapsed = _int(seasons.get("elapseddaysinseason"))
    return Snapshot(
        slot, saved_at,
        cycles + 1 if cycles is not None else None,
        phase=str(clock.get("phase") or ""),
        season=str(seasons.get("season") or ""),
        season_day=elapsed + 1 if elapsed is not None else None,
        damaged=damaged,
    )


def list_snapshots(shard_dir: Path) -> SnapshotList | None:
    """主世界当前会话（save/shardindex 里的 session_id）的全部快照，从新到旧；读不出会话返回 None。"""
    session_id = read_session_id(Path(shard_dir))
    if not session_id:
        return None
    session_dir = Path(shard_dir) / "save" / "session" / session_id
    return SnapshotList(session_id, tuple(read_snapshot(session_dir, slot) for slot in _slots(session_dir)))


def newer_count(listing: SnapshotList, slot: int) -> int:
    """比 slot 更新的快照有几份（回到 slot 要丢弃的份数）。"""
    return sum(1 for snap in listing.snapshots if snap.slot > slot)


def rollback_command(nonce: str, listing: SnapshotList, slot: int) -> str:
    """发给主世界的一行 Lua：核对列表仍是最新后，按距上次存档的时间换算次数，回到快照 slot。

    游戏在距存档不足 30 秒时会自动多退一份，所以：要丢弃 k 份时，≥30 秒传 k+1，否则传 k；
    k 为 0（回到最新一份）传 0，即重新载入最新存档。比较在专服同一帧内完成，不受我们这边的延迟影响。"""
    if not _NONCE_RE.fullmatch(nonce):
        raise ValueError(f"非法的标记：{nonce!r}")
    if not _SESSION_RE.fullmatch(listing.session_id):
        raise ValueError(f"非法的会话号：{listing.session_id!r}")
    latest = listing.latest
    if latest is None or all(snap.slot != slot for snap in listing.snapshots):
        raise ValueError(f"快照 {slot} 不在列表里")
    k = newer_count(listing, slot)
    return (
        f'local m="DSTCamp".."R:{nonce}" local w=TheWorld '
        "if not (w and w.ismastershard and w.net and w.net.components.autosaver) then "
        'print(m.."\\tnotmaster") else '
        "local s=TheNet:GetCurrentSnapshot() local id=w.meta and w.meta.session_identifier or \"\" "
        f'if s~={latest.slot + 1} or id~="{listing.session_id}" then '
        'print(m.."\\tstale\\t"..tostring(s).."\\t"..tostring(id)) else '
        "local a=GetTime()-w.net.components.autosaver:GetLastSaveTime() "
        f"local n={k} if n>0 and a>={RECENT_SAVE_SECONDS} then n=n+1 end "
        'print(m.."\\tok\\t"..n.."\\t"..string.format("%.1f",a)) '
        "TheNet:SendWorldRollbackRequestToServer(n) end end"
    )


def parse_rollback_reply(lines, nonce: str) -> RollbackReply | None:
    """取出 rollback_command(nonce, ...) 打印的结果；还没读到时返回 None。"""
    marker = f"{ROLLBACK_MARK_PREFIX}{nonce}\t"
    for line in lines:
        index = line.find(marker)
        if index < 0:
            continue
        fields = line[index + len(marker):].split("\t")
        status = fields[0].strip()
        if status == REPLY_OK:
            try:
                return RollbackReply(REPLY_OK, int(fields[1]), float(fields[2]))
            except (IndexError, ValueError):
                return RollbackReply(REPLY_OK)
        if status in (REPLY_STALE, REPLY_NOT_MASTER):
            return RollbackReply(status)
    return None
