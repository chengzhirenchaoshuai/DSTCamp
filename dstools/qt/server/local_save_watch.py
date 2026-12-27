"""游戏客户端正在开的本地存档（「创建游戏」）的实时诊断与只读日志：由本地服务器页的慢轮询驱动，后台读进程快照和日志。

事件都交给本地服务器页（只读日志页、横幅、详情窗，做法与 DSTCamp 开服的世界控制台一致），这里只负责轮询和托盘通知。
云服务器场景和客户端模式都没有本地存档列表（前者 ctx.clusters() 不含本地存档，后者不建本地服务器页），不会轮询。
"""

from __future__ import annotations

import time

from dstools.features.local_service.local_save_diagnostics import LocalSaveWatcher
from dstools.i18n import t
from dstools.models import SaveSource
from dstools.qt.threads import run_async

# 有世界在监视时每秒读一次新日志（游戏逐行实时落盘，已实测），只读日志页才跟得上；
# 找新开的存档 3 秒一次（进程快照约 6 毫秒，日志没变的存档不再读开头）
_READ_INTERVAL_S = 1.0
_DISCOVER_INTERVAL_S = 3.0


def finding_title(run) -> str:
    """一条发现的标题：有诊断用诊断标题，否则是没加载上的 Mod 数。"""
    if run.report is not None:
        return run.report.title
    return t("local.live_diag_mods_failed", count=len(run.failed_mods))


class LocalSaveWatch:
    def __init__(self, page, on_event):
        self._page = page
        self._on_event = on_event  # 每个 LiveEvent 交给本地服务器页
        self._watcher = LocalSaveWatcher()
        self._busy = False
        self._last = 0.0
        self._last_discover = 0.0

    def poll(self) -> None:
        now = time.monotonic()
        watching = self._watcher.watching
        interval = _READ_INTERVAL_S if watching else _DISCOVER_INTERVAL_S
        if self._busy or now - self._last < interval:
            return
        clusters = [c for c in self._page.ctx.clusters() if c.source == SaveSource.LOCAL]
        if not clusters and not watching:
            return
        discover = now - self._last_discover >= _DISCOVER_INTERVAL_S
        self._last = now
        if discover:
            self._last_discover = now
        self._busy = True
        skip = {str(proc.cluster_path) for proc in self._page.manager.running()}
        watcher = self._watcher

        def work():
            from dstools.shared.process_snapshot import snapshot_processes
            processes = snapshot_processes()
            if processes is None:
                return []  # 快照失败不等于游戏退出了，这一轮跳过
            return watcher.step(clusters, processes, skip, discover=discover)

        run_async(work, self._done, self._failed)

    def _failed(self, exc: Exception) -> None:
        self._busy = False
        print(f"[本地存档实时诊断] 轮询出错：{type(exc).__name__}: {exc}")

    def _done(self, events) -> None:
        self._busy = False
        for event in events:
            if event.kind == "finding":
                self._notify(event.cluster.name, event.run)
            self._on_event(event)

    def _notify(self, cluster_name: str, run) -> None:
        text = t("local.live_diag_tray", name=cluster_name, shard=run.shard_name, title=finding_title(run))
        print(f"[本地存档实时诊断] {text}")
        if notify := getattr(self._page.window(), "tray_notify", None):
            notify(t("local.live_diag_tray_title"), text)
