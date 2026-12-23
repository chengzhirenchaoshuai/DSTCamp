"""frpc 运行中意外退出后的自动重启节奏，樱花、Lolia、自建三种穿透共用。

开服常常是无人值守的：frpc 中途退出后，朋友进不来，房主却可能几个小时都不知道。
樱花服务端故障时 frpc 启动即退出（实测 2026-11-04 持续约半小时），所以不能只试一两次就放弃：
等待时间逐次拉长，最后每 5 分钟试一次，累计约 40 分钟仍起不来才放弃。
连续正常运行一段时间后再退出，算新的一次故障，重新计数。
"""

from __future__ import annotations

RESTART_DELAYS = (5, 30, 120, 300)  # 第 n 次重启前等待的秒数，超出后一直按最后一项
MAX_RESTARTS = 10
STABLE_SECONDS = 600  # 连续运行这么久后退出，不再算作上一轮故障的延续


class FrpcRestartPolicy:
    """一条隧道（一个 frpc）的重启计数。"""

    def __init__(self) -> None:
        self.attempts = 0  # 本轮故障已安排的重启次数

    def next_delay(self, ran_seconds: float | None) -> float | None:
        """frpc 刚退出时调用：返回多少秒后重启；次数用完返回 None。
        ``ran_seconds`` 是这次运行了多久，不知道时传 None（按没跑稳处理）。"""
        if ran_seconds is not None and ran_seconds >= STABLE_SECONDS:
            self.attempts = 0
        if self.attempts >= MAX_RESTARTS:
            return None
        delay = RESTART_DELAYS[min(self.attempts, len(RESTART_DELAYS) - 1)]
        self.attempts += 1
        return delay
