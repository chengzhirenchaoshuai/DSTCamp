"""运行中专服的卡死探测（判定规则见 features/local_service/hang_watch.py）。

页面慢轮询时调用 poll()：给每个已就绪的世界定时发心跳，判定卡死后——存档开了崩溃自动重启且
「无人值守设置」里开着卡死处理时，强制结束进程，交给崩溃自动重启拉起；否则只提醒一次。
"""

from __future__ import annotations

import time

from dstools.features.local_service.dedicated_server import ServerStatus
from dstools.features.local_service.hang_watch import HangDetector, heartbeat_command
from dstools.i18n import t
from dstools.shared.app_settings import get_auto_restart_enabled, get_hang_restart_enabled


class HangMonitor:
    def __init__(self, page, controller):
        self._page = page
        self._controller = controller
        self._detectors: dict[object, HangDetector] = {}  # 进程对象 -> 心跳状态（重新开服是新的进程对象）
        self._reported: set[object] = set()                 # 已提醒过卡死、但不处理的进程
        self._unsupported: set[object] = set()              # 已记过"探测不了卡死"的进程

    def poll(self) -> None:
        now = time.monotonic()
        running = [proc for proc in self._page.manager.running()
                   if proc.status == ServerStatus.RUNNING and proc.world_ready
                   and not getattr(proc, "intentional_shutdown", False)]
        alive = set(running)
        for proc in [proc for proc in self._detectors if proc not in alive]:
            del self._detectors[proc]
        self._reported &= alive
        self._unsupported &= alive
        for proc in running:
            detector = self._detectors.get(proc)
            if detector is None:
                detector = self._detectors[proc] = HangDetector(now)
            detector.replied(getattr(proc, "last_heartbeat_at", 0.0))
            send, hung = detector.check(now)
            if hung:
                self._on_hung(proc, detector, now)
                continue
            if detector.unsupported and proc not in self._unsupported:
                self._unsupported.add(proc)
                cluster = self._page._cluster_for_running_process(proc, None)
                if cluster is not None:
                    self._controller._log(cluster, f"{proc.shard_name} 一直没有回应心跳（可能有 Mod 改写了 print，"
                                                   "或专服不执行 DSTCamp 发去的控制台命令），这次运行不做卡死探测")
            if send:
                proc.send_command(heartbeat_command(detector.sent(now)))

    def _on_hung(self, proc, detector: HangDetector, now: float) -> None:
        cluster = self._page._cluster_for_running_process(proc, None)
        if cluster is None:
            return
        minutes = int((now - detector.last_reply) // 60)
        if not (get_hang_restart_enabled() and get_auto_restart_enabled(str(cluster.path))):
            if proc not in self._reported:
                self._reported.add(proc)
                self._controller._log(cluster, f"{proc.shard_name} 已 {minutes} 分钟不响应控制台命令，可能卡死"
                                               "（没开崩溃自动重启或卡死处理，不做处理）")
                self._controller._notify(t("local.hang_tray_detected", cluster=cluster.name, shard=proc.shard_name,
                                           minutes=minutes), title=t("local.unattended_tray_title"))
            return
        self._controller._log(cluster, f"{proc.shard_name} 已 {minutes} 分钟不响应控制台命令（连续 "
                                       f"{detector.unanswered} 次心跳没有回音），判定卡死，强制结束后按崩溃自动重启")
        del self._detectors[proc]
        proc.kill()  # 不是预期关服：控制台轮询会按崩溃诊断并交给崩溃自动重启

