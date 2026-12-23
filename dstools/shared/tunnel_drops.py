"""把 frpc 运行中重连节点和专服里经穿透的玩家掉线对上，供穿透面板提醒房主、统计重连次数。

12-22 日志包实测：frpc 进程不退出，只是和节点的连接断开后自动重连，同一秒经它进来的玩家全部掉线
（专服日志 ``Connection lost to 127.0.0.1|端口``），局域网进来的房主不受影响；界面一直显示「运行中」，
用户只知道"隔段时间全部退出"。

重连的认法：
- 樱花 frpc（闭源改版，中文输出）：``正在重试连接节点...``，连上后 ``连接节点成功``（日志实见）。
- 原版 frp（Lolia、自建）：控制连接断开后重新进入登录循环，打印 ``try to connect to server...``，
  连上后 ``login to server success``（v0.72.0 client/service.go）。首次启动也打印这两行，
  所以要在登录成功过之后再出现才算重连。
断网期间会反复打印重试，连上之前只算一次。

专服读到的行和 frpc 读到的行都按读到的时刻对时，前后 ``MATCH_WINDOW`` 秒内的掉线算作这次重连造成的。
"""

from __future__ import annotations

import re
import time
import weakref
from collections import deque
from dataclasses import dataclass
from typing import Iterable

from dstools.shared.frpc_diagnosis import strip_ansi

MATCH_WINDOW = 15.0  # 秒；专服输出在窗口最小化时轮询变慢，留足余量
HISTORY_SECONDS = 3600.0  # 重连历史保留多久（状态行统计近 1 小时）

_RECONNECT_MARKERS = ("正在重试连接节点", "try to connect to server")
_CONNECTED_MARKERS = ("连接节点成功", "login to server success")
# 经本机 frpc 转发进来的玩家，专服看到的对端都是 127.0.0.1；Steam P2P 进来的是伪地址（端口恒为 1）
_LOST_RE = re.compile(r"Connection lost to 127\.0\.0\.1\|\d+")


@dataclass
class Reconnect:
    tunnel: str  # 文案键，如 "frpc_restart.sakura"
    cluster_path: str
    shard: str  # 一个存档只有一个 frpc（自建）时为空，表示整个存档
    wall: float  # time.time()，显示用
    mono: float  # time.monotonic()，对时用
    proc: object  # 重连的 frpc 进程，用来往它的日志里记一笔
    dropped: int = 0


class TunnelDropWatch:
    """只在界面线程调用。"""

    def __init__(self) -> None:
        self._connected: "weakref.WeakKeyDictionary[object, bool]" = weakref.WeakKeyDictionary()
        self._pending: list[Reconnect] = []  # 还在等窗口结束、看有没有人掉线的重连
        self._lost: dict[tuple[str, str], deque] = {}  # (存档, 世界) → 最近掉线时刻（monotonic）
        self._history: dict[tuple[str, str], deque] = {}  # (存档, 世界) → 已结算的重连

    def feed_frpc(self, proc, tunnel: str, cluster_path, shard: str, lines: Iterable[str],
                  now: float | None = None) -> int:
        """喂入一个 frpc 进程新读到的输出；返回其中认出的重连次数。"""
        found = 0
        for raw in lines:
            line = strip_ansi(raw)
            if any(marker in line for marker in _CONNECTED_MARKERS):
                self._connected[proc] = True
            elif self._connected.get(proc) and any(marker in line for marker in _RECONNECT_MARKERS):
                self._connected[proc] = False
                mono = time.monotonic() if now is None else now
                self._pending.append(Reconnect(tunnel, str(cluster_path), shard,
                                               time.time() - (time.monotonic() - mono), mono, proc))
                found += 1
        return found

    def feed_server(self, cluster_path, shard: str, lines: Iterable[str], now: float | None = None) -> None:
        """喂入一个世界的专服输出，记下经穿透进来的玩家掉线。"""
        count = sum(1 for line in lines if _LOST_RE.search(line))
        if not count:
            return
        mono = time.monotonic() if now is None else now
        lost = self._lost.setdefault((str(cluster_path), shard), deque(maxlen=200))
        lost.extend([mono] * count)

    def pop_settled(self, tunnel: str, now: float | None = None) -> list[Reconnect]:
        """这种穿透里窗口已结束的重连：数好同时掉线的人数，记入历史后返回（掉线 0 人的也返回）。"""
        now = time.monotonic() if now is None else now
        settled, keep = [], []
        for item in self._pending:
            if item.tunnel != tunnel or now < item.mono + MATCH_WINDOW:
                keep.append(item)
                continue
            item.dropped = sum(1 for (path, shard), times in self._lost.items()
                               if path == item.cluster_path and (not item.shard or shard == item.shard)
                               for at in times if abs(at - item.mono) <= MATCH_WINDOW)
            history = self._history.setdefault((item.cluster_path, item.shard), deque())
            history.append(item)
            settled.append(item)
        self._pending = keep
        self._prune(now)
        return settled

    def recent(self, cluster_path, shard: str, now: float | None = None) -> list[Reconnect]:
        """近 ``HISTORY_SECONDS`` 秒内已结算的重连（旧的在前）。"""
        now = time.monotonic() if now is None else now
        return [item for item in self._history.get((str(cluster_path), shard), ())
                if now - item.mono <= HISTORY_SECONDS]

    def _prune(self, now: float) -> None:
        # 还没结算的重连要用到它窗口内的掉线，按最早的那条留
        oldest = min((item.mono for item in self._pending), default=now)
        cutoff = min(now, oldest) - MATCH_WINDOW - 60
        for times in self._lost.values():
            while times and times[0] < cutoff:
                times.popleft()
        for history in self._history.values():
            while history and now - history[0].mono > HISTORY_SECONDS:
                history.popleft()
