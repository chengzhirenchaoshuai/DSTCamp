"""专服卡死判定（不依赖界面）：进程还在、却不再执行控制台命令时，DSTCamp 原先认为一切正常。

做法：世界就绪后每 HEARTBEAT_INTERVAL 秒发一条无副作用的 print（结果行带 HEART_MARK，控制台不显示），
连续 HANG_MIN_UNANSWERED 次没有回音且距上次回音超过 HANG_TIMEOUT 秒，判定卡死。

依据（2026-12-10 离线专服实测）：空服暂停（Sim paused）时控制台命令照常执行，0.1 秒内回显，
所以没人在线也能探测；Lua 死循环等卡住主线程时命令不执行。
两次检查间隔过长（电脑睡眠后唤醒、界面线程被别的事卡住）时重新计时，不拿这段时间算无响应。
"""

from __future__ import annotations

import re

HEARTBEAT_INTERVAL = 60.0
HANG_TIMEOUT = 300.0
HANG_MIN_UNANSWERED = 3
_GAP_RESET = 180.0  # 两次检查间隔超过它就重新计时
HEART_MARK = "DSTCampH:"
_HEART_RE = re.compile(r"DSTCampH:(\d+)")


def heartbeat_command(seq: int) -> str:
    # 标记在 Lua 里拼接，命令回显（RemoteCommandInput）不含完整标记，不会被当成回音
    return f'print("DSTCamp".."H:{int(seq)}")'


def parse_heartbeat(line: str) -> int | None:
    match = _HEART_RE.search(line)
    return int(match.group(1)) if match else None


class HangDetector:
    """一个专服进程的心跳状态。时间一律用 time.monotonic()。"""

    def __init__(self, now: float):
        self.last_reply = now
        self.last_sent = 0.0
        self.last_check = now
        self.seq = 0
        self.unanswered = 0

    def check(self, now: float, *, interval: float = HEARTBEAT_INTERVAL,
              timeout: float = HANG_TIMEOUT) -> tuple[bool, bool]:
        """返回（这次该不该发心跳, 是否判定卡死）。"""
        if now - self.last_check > max(_GAP_RESET, interval * 3):
            self.last_reply, self.unanswered = now, 0
        self.last_check = now
        hung = self.unanswered >= HANG_MIN_UNANSWERED and now - self.last_reply >= timeout
        return now - self.last_sent >= interval, hung

    def sent(self, now: float) -> int:
        self.last_sent = now
        self.seq += 1
        self.unanswered += 1
        return self.seq

    def replied(self, at: float) -> None:
        if at > self.last_reply:
            self.last_reply = at
            self.unanswered = 0
