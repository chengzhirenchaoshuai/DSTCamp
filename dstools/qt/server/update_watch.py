"""运行中的专服 Mod 过期时及时发现（依据见 features/local_service/mod_outdated_watch.py）。

页面慢轮询时调用 poll()，两路来源：
1. 每 _CHAT_INTERVAL 秒尾随本程序启动、世界已就绪的各世界 server_chat_log.txt，把 [Mod Warning] 的 Mod 名字
   对回工坊 ID（专服自己判定，最准，但空服暂停时不报）；
2. 每 _WEB_INTERVAL 秒在后台查一次工坊 Web API，与开服时加载的版本（清单更新时间）比较（兜底空服暂停）。
发现的过期 Mod 交给自动重启调度器（记下、提示、按设置更新重启）。
"""

from __future__ import annotations

import time

from dstools.features.local_service.dedicated_server import ServerStatus
from dstools.features.local_service.mod_outdated_watch import (
    LogTail, chat_log_path, outdated_by_remote, parse_mod_warning, resolve_outdated,
)
from dstools.qt.threads import run_async

_CHAT_INTERVAL = 10.0       # 秒；专服约每 120 秒报一次，没必要读得更勤
_WEB_FIRST_DELAY = 60.0     # 世界就绪后多久第一次查工坊
_WEB_INTERVAL = 10 * 60.0   # 之后每隔多久查一次（Steam 客户端自己约 45 分钟拉一次）


class ModOutdatedWatcher:
    def __init__(self, page, controller):
        self._page = page
        self._controller = controller
        self._tails: dict[object, LogTail] = {}  # 进程对象 -> 它的聊天日志尾随（重新开服是新的进程对象）
        self._last_chat_poll = 0.0
        self._web_due: dict[str, float] = {}     # 存档路径 -> 下次查工坊的时刻（monotonic）
        self._web_busy: set[str] = set()

    def poll(self) -> None:
        now = time.monotonic()
        running = [proc for proc in self._page.manager.running()
                   if proc.status == ServerStatus.RUNNING and proc.world_ready]
        by_cluster: dict[str, list] = {}
        for proc in running:
            by_cluster.setdefault(str(proc.cluster_path), []).append(proc)
        for key in [key for key in self._web_due if key not in by_cluster]:
            del self._web_due[key]
        for key, procs in by_cluster.items():
            due = self._web_due.setdefault(key, now + _WEB_FIRST_DELAY)
            if now >= due and key not in self._web_busy:
                self._web_due[key] = now + _WEB_INTERVAL
                self._check_web(key, procs)
        if now - self._last_chat_poll >= _CHAT_INTERVAL:
            self._last_chat_poll = now
            self._check_chat(running, by_cluster)

    # ── 聊天日志 ────────────────────────────────────────────────────────
    def _check_chat(self, running, by_cluster) -> None:
        alive = set(running)
        for proc in list(self._tails):
            if proc not in alive:
                del self._tails[proc]
        for key, procs in by_cluster.items():
            names: set[str] = set()
            for proc in procs:
                tail = self._tails.get(proc)
                if tail is None:
                    tail = self._tails[proc] = LogTail(chat_log_path(proc.cluster_path, proc.shard_name))
                names.update(name for name in map(parse_mod_warning, tail.read_new()) if name)
            if not names:
                continue
            name_to_id: dict[str, str] = {}
            for proc in procs:
                name_to_id.update(getattr(proc, "mod_names", {}))
            ids, unknown = resolve_outdated(names, name_to_id)
            id_to_name = {wid: name for name, wid in name_to_id.items() if wid in ids}
            mods = {wid: id_to_name.get(wid, f"workshop-{wid}") for wid in ids}
            mods.update({f"?{name}": name for name in unknown})
            self._report(procs[0], mods, "chat")

    # ── 工坊 Web API ────────────────────────────────────────────────────
    def _check_web(self, key: str, procs) -> None:
        loaded: dict[int, int] = {}
        for proc in procs:
            for wid, stamp in getattr(proc, "loaded_mod_times", {}).items():
                loaded[wid] = min(stamp, loaded.get(wid, stamp))
        cluster = self._page._cluster_for_running_process(procs[0], None)
        if cluster is None or not loaded:
            return
        from dstools.features.mod.sync import get_enabled_mod_ids
        ids = [str(w) for w in get_enabled_mod_ids(cluster) if str(w).isdigit() and int(w) in loaded]
        if not ids:
            return
        self._web_busy.add(key)

        def work():
            from dstools.features.mod.workshop_webapi import fetch_remote_items
            return fetch_remote_items(ids)

        def done(remote) -> None:
            self._web_busy.discard(key)
            mods = outdated_by_remote(loaded, remote)
            if mods:
                self._report(procs[0], mods, "web")

        def error(_exc: Exception) -> None:
            self._web_busy.discard(key)  # 网络问题下一轮再查，不提示

        run_async(work, done, error)

    def _report(self, proc, mods: dict[str, str], source: str) -> None:
        cluster = self._page._cluster_for_running_process(proc, None)
        if cluster is not None:
            self._controller.on_mods_outdated(cluster, mods, source)
