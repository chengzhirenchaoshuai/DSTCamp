"""frpc 运行中意外退出后的自动重启节奏，樱花、Lolia、自建三种穿透共用。

开服常常是无人值守的：frpc 中途退出后，朋友进不来，房主却可能几个小时都不知道。
樱花服务端故障时 frpc 启动即退出（实测 2026-11-04 持续约半小时），所以不能只试一两次就放弃：
等待时间逐次拉长，最后每 5 分钟试一次，累计约 40 分钟仍起不来才放弃。
连续正常运行一段时间后再退出，算新的一次故障，重新计数。
"""

from __future__ import annotations

import time
from typing import Callable, Hashable, Iterable

from dstools.shared import frpc_diagnosis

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


def _crashed(proc) -> bool:
    # 樱花与 Lolia/自建各有一个 FrpcStatus 枚举，取值相同，按值判断
    return getattr(proc.status, "value", None) == "crashed"


def _running(proc) -> bool:
    return getattr(proc.status, "value", None) == "running"


class FrpcAutoRestarter:
    """一个穿透面板的 frpc 自动重启调度，由面板的每秒定时器驱动（只在界面线程调用）。

    面板发现 frpc 运行中退出时调 ``exited``；``tick`` 到点后调 ``restart`` 重新拉起。
    ``restart`` 可以是异步的（Lolia 先解析节点地址再启动），所以不当场看结果，之后几次 ``tick`` 里
    等 ``current`` 换成新进程：新进程在跑就记一笔，启动即失败（如被杀软拦截）按同样节奏再排。
    停服流程或用户停掉、手动重启、换节点重启后，``current`` 不再是那个已退出的进程，待办自动撤销。

    回调：``current(key)`` 当前跟踪的进程；``restart(key)`` 重新拉起；``describe(key)`` 返回
    (存档名, 世界名)，一个存档只有一个 frpc 时世界名为空；``tail(proc)`` 最近输出；``notify(text)`` 托盘通知。
    进程对象要有 ``status``、``error``、``started_at``（time.monotonic()）和 ``note(message)``。
    """

    def __init__(self, tunnel: str, *, current: Callable, restart: Callable[[Hashable], None],
                 describe: Callable[[Hashable], tuple[str, str]], tail: Callable[[object], Iterable[str]],
                 notify: Callable[[str], None]):
        self._tunnel = tunnel
        self._current, self._restart, self._describe = current, restart, describe
        self._tail, self._notify = tail, notify
        self._policies: dict[Hashable, FrpcRestartPolicy] = {}
        self._due: dict[Hashable, tuple[float, object]] = {}
        self._awaiting: dict[Hashable, object] = {}  # 已调 restart、等新进程出现：key → 退出的那个进程

    def exited(self, key: Hashable, proc) -> None:
        """frpc 运行中退出（或重启时启动即失败）：按退避节奏安排重启。"""
        if (entry := self._due.get(key)) is not None and entry[1] is proc:
            return  # 同一个进程已经安排过
        self._awaiting.pop(key, None)
        policy = self._policies.setdefault(key, FrpcRestartPolicy())
        ran = time.monotonic() - proc.started_at if getattr(proc, "started_at", None) is not None else None
        delay = policy.next_delay(ran)
        if delay is None:
            self._give_up(key, proc)
            return
        self._due[key] = (time.monotonic() + delay, proc)
        proc.note(f"frpc 意外退出，{delay} 秒后自动重启（第 {policy.attempts} 次）")
        if policy.attempts == 1:  # 同一轮故障只提醒一次，服务端故障期间反复重启不刷屏
            self._notify(self._text("frpc_restart.tray_restarting", key))

    def forget(self, key: Hashable) -> None:
        """用户手动启动：清掉计数和待办，之后再退出重新计数。"""
        self._policies.pop(key, None)
        self._due.pop(key, None)
        self._awaiting.pop(key, None)

    def tick(self) -> bool:
        """处理到点的重启和等待中的新进程；返回状态是否有变化（面板据此刷新状态行）。"""
        changed = False
        now = time.monotonic()
        for key, (due, proc) in list(self._due.items()):
            if self._current(key) is not proc or not _crashed(proc):
                self.forget(key)  # 已被停服流程停掉、用户手动重启或换节点重启
                changed = True
            elif now >= due:
                del self._due[key]
                changed = True
                # 退出原因要改设置才能好（凭据失效、远程端口问题、樱花明确拒绝）时不再重启
                if frpc_diagnosis.restart_futile(self._tail(proc) or ()):
                    self._give_up(key, proc)
                else:
                    self._awaiting[key] = proc
                    self._restart(key)
        for key, old in list(self._awaiting.items()):
            proc = self._current(key)
            if proc is None or proc is old:
                continue  # 还在异步启动；映射已关闭等不再启动的情况，状态行照常显示原因
            del self._awaiting[key]
            changed = True
            if _running(proc):
                proc.note("已自动重启 frpc")
            elif _crashed(proc):
                self.exited(key, proc)
        return changed

    def pending_text(self, key: Hashable) -> str:
        """状态行附加的「将在 HH:MM:SS 自动重启」；状态行只在状态变化时刷新，所以给时刻不给倒计时。"""
        entry = self._due.get(key)
        if entry is None:
            return ""
        from dstools.i18n import t

        at = time.strftime("%H:%M:%S", time.localtime(time.time() + max(0.0, entry[0] - time.monotonic())))
        policy = self._policies.get(key)
        return t("frpc_restart.pending", time=at, attempt=policy.attempts if policy else 1)

    def _give_up(self, key: Hashable, proc) -> None:
        self._policies.pop(key, None)
        reason = frpc_diagnosis.tunnel_hint(self._tail(proc) or (), exited=True) or proc.error or ""
        proc.note(f"不再自动重启 frpc：{reason}")
        self._notify(self._text("frpc_restart.tray_gave_up", key, reason=reason))

    def _text(self, text_key: str, key: Hashable, **extra) -> str:
        from dstools.i18n import t

        return t(text_key, where=where_text(*self._describe(key)), tunnel=t(self._tunnel), **extra)


def where_text(cluster: str, shard: str) -> str:
    """通知里的位置：「存档」世界；一个存档只有一个 frpc（自建）时世界为空，只写存档。"""
    from dstools.i18n import t

    if shard:
        return t("frpc_restart.where_shard", cluster=cluster, shard=shard)
    return t("frpc_restart.where_cluster", cluster=cluster)
