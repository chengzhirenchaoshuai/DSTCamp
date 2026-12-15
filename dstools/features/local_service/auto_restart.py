"""专服崩溃自动重启的判定规则（纯逻辑）。

坑：新令牌在异常断开后 Klei 端不会立即释放，马上重启会注册冲突（E_ROWID_EXIST）。2026-10-05 实测
强杀后约 25～30 多分钟才释放，期间专服每 5 秒左右自动重试，释放后自行注册成功（"Server registered
via geo DNS"）。因此：
- 开启"崩溃后换用空闲令牌"（默认，等待 0 分钟）时，原令牌仍在等待期且池中有空闲令牌，拉起前直接换用，
  马上上线；换下的令牌等待标记到期后自动恢复可用；
- 没有空闲令牌（或设定了等待分钟数、尚未到时）时用原令牌拉起，冲突时不停服，让专服自己重试；
- 超过 TOKEN_WAIT_LIMIT 不再管理；结果都写日志，便于按真实释放时长调整。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

# 不会因为重启而自愈的失败：重启只会原样再失败一次
NON_RECOVERABLE_CATEGORIES = frozenset({"runtime", "permission", "port", "world_generation", "luajit_boot_crash",
                                        "token_invalid", "luajit_reload_loop", "save_corrupt",
                                        "save_dir_blocked"})

CRASH_RESTART_DELAY = 15.0        # 崩溃后稍等再拉起，让旧进程、frpc 与日志收尾
CRASH_WINDOW = 30 * 60            # 统计崩溃次数的时间窗
MAX_CRASH_RESTARTS = 3            # 时间窗内最多自动重启几次，防止 Mod 报错导致无限循环
TOKEN_HOLD_DURATION = 30 * 60     # 崩溃/冲突后令牌按"未释放"处理的时长（实测强杀后约 25 分钟释放）
TOKEN_WAIT_LIMIT = 2 * 60 * 60    # 从崩溃起最多等待 Klei 释放令牌的总时长
TOKEN_BUSY_RECHECK = 5 * 60       # 令牌正被别的存档使用、暂时拉不起时，多久再查一次

# 有更新时自动重启（计划重启）：一律正常关服（c_shutdown 会先存档）。历史日志统计：正常关服后 5 分钟内重开，
# 119 次里 116 次直接注册成功，不像强杀那样要等约 25 分钟释放令牌
UPDATE_MERGE_DELAY = 150          # 发现第一个更新后等一会儿，把同一时段的其它更新并进同一轮（专服约 120 秒报一次）
UPDATE_RESTART_WINDOW = 60 * 60   # 统计计划重启次数的时间窗
MAX_UPDATE_RESTARTS = 2           # 时间窗内最多计划重启几次，防止作者连发更新时反复重启
UPDATE_RETRY_COOLDOWN = 30 * 60   # 下载更新失败或超出次数后，多久内不再尝试
COUNTDOWN_MARKS = (300, 60, 30, 10)  # 倒计时中在游戏内再提醒一次的剩余秒数


def is_restartable(category: str, world_ready: bool, auto_attempt: bool) -> bool:
    """这次失败是否触发自动重启：只重启"跑起来之后崩溃"的世界（从未就绪的多半是配置/Mod 问题）；
    自动拉起的那一轮在就绪前又失败计入崩溃次数（CrashBudget 限流）。令牌冲突由重试流程单独处理。"""
    if category == "token_conflict" or category in NON_RECOVERABLE_CATEGORIES:
        return False
    return world_ready or auto_attempt


@dataclass
class CrashBudget:
    """时间窗内的自动重启次数限制（默认按崩溃重启的窗口与上限）。"""

    times: list[float] = field(default_factory=list)
    window: float = CRASH_WINDOW
    limit: int = MAX_CRASH_RESTARTS

    def allow(self, now: float) -> bool:
        """记一次；超出次数上限返回 False（不再自动重启）。"""
        self.times = [moment for moment in self.times if now - moment < self.window]
        if len(self.times) >= self.limit:
            return False
        self.times.append(now)
        return True

    def full(self, now: float) -> bool:
        """时间窗内次数已用完（只查看，不记一次）。"""
        return sum(1 for moment in self.times if now - moment < self.window) >= self.limit

    def reset(self) -> None:
        self.times.clear()


def countdown_marks(total_seconds: int) -> list[int]:
    """倒计时 total_seconds 秒重启时，在游戏内提醒的各个剩余秒数（从大到小，含开始那一次）。"""
    total = max(0, int(total_seconds))
    if total <= 0:
        return []
    return [total] + [mark for mark in COUNTDOWN_MARKS if mark < total]


def auto_restart_log_path() -> Path:
    """无人值守（崩溃/更新重启、开机恢复开服）日志的位置；日志包也收录它。"""
    from dstools.shared.resource_paths import data_dir

    return data_dir("auto_restart") / "auto_restart.log"


def append_log(log_path: Path, cluster_name: str, message: str) -> None:
    """每次自动重启的动作与结果追加到日志，用于统计 Klei 实际的令牌释放时长。"""
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as stream:
            stream.write(f"{stamp} [{cluster_name}] {message}\n")
    except OSError:
        pass  # 写日志失败不能影响重启本身
