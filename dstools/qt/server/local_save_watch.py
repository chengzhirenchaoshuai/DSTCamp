"""游戏客户端正在开的本地存档（「创建游戏」）的实时诊断与只读日志：由本地服务器页的慢轮询驱动，后台读进程快照和日志。

玩家此时多半在游戏里，所以和无人值守流程一样不弹模态框：发现问题时写页面横幅、发托盘通知，点横幅看详情。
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
    def __init__(self, page, on_change, on_log=None):
        self._page = page
        self._on_change = on_change
        self._on_log = on_log  # 日志相关事件（attached/lines/started/detached）交给只读日志页
        self._watcher = LocalSaveWatcher()
        self._busy = False
        self._last = 0.0
        self._last_discover = 0.0
        # 存档路径 -> (存档名, 这次运行发现的问题 [ShardRun])；世界重新开始运行时清掉这个世界的旧问题
        self.findings: dict[str, tuple[str, list]] = {}
        self.latest_key: str | None = None  # 最近一次发现问题的存档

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
            return watcher.step(clusters, snapshot_processes() or [], skip, discover=discover)

        run_async(work, self._done, self._failed)

    def _failed(self, exc: Exception) -> None:
        self._busy = False
        print(f"[本地存档实时诊断] 轮询出错：{type(exc).__name__}: {exc}")

    def _done(self, events) -> None:
        self._busy = False
        changed = False
        for event in events:
            if self._on_log is not None and event.kind in ("attached", "lines", "started", "detached"):
                self._on_log(event)
            if event.kind not in ("started", "finding"):
                continue
            key = str(event.cluster.path)
            name, runs = self.findings.get(key, (event.cluster.name, []))
            if event.kind == "started":
                kept = [run for run in runs if run.shard_name != event.run.shard_name]
                if len(kept) != len(runs):
                    changed = True
                runs = kept
            else:
                runs = runs + [event.run]
                self.latest_key = key
                changed = True
                self._notify(name, event.run)
            if runs:
                self.findings[key] = (name, runs)
            else:
                self.findings.pop(key, None)
        if self.latest_key not in self.findings:
            self.latest_key = next(reversed(self.findings), None) if self.findings else None
        if changed:
            self._on_change()

    def _notify(self, cluster_name: str, run) -> None:
        text = t("local.live_diag_tray", name=cluster_name, shard=run.shard_name, title=finding_title(run))
        print(f"[本地存档实时诊断] {text}")
        if notify := getattr(self._page.window(), "tray_notify", None):
            notify(t("local.live_diag_tray_title"), text)

    def banner_text(self) -> str:
        if self.latest_key is None:
            return ""
        name, runs = self.findings[self.latest_key]
        return t("local.live_diag_banner", name=name, shard=runs[-1].shard_name, title=finding_title(runs[-1]))

    def clear(self, key: str) -> None:
        self.findings.pop(key, None)
        if self.latest_key == key:
            self.latest_key = next(reversed(self.findings), None) if self.findings else None
        self._on_change()
