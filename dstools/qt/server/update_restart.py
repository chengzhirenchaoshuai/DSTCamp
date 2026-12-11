"""有更新时自动更新并重启（计划重启）的调度。由 AutoRestartController 持有，规则常量见
features/local_service/auto_restart.py。

一轮的流程（全程不弹窗，原因写横幅、托盘和自动重启日志）：
1. pending：发现第一个更新后等 UPDATE_MERGE_DELAY 秒，把同一时段的其它更新并进来；
2. preparing：服务器照常运行，先确认重启真能解决问题再动手（重启了还是旧版，只会白踢玩家）：
   游戏更新先查开服程序现在能不能更新（别的存档还在用、Steam 没开等），不能就去掉这一项，只剩它时不重启；
   新版 Mod 先下载好，下载失败不重启；没下载到东西时再看本地版本有没有比运行中加载的新，没变新也不重启。
   不重启时 UPDATE_RETRY_COOLDOWN 内不再尝试；
3. 先问各世界有几个玩家在线（控制台查询，结果行由页面转交 feed_lines）：没人就立即重启；有人时按设置
   先等玩家都离开（waiting_empty，每分钟再问一次，最多等设定的分钟数），或直接
   countdown：在游戏内公告倒计时（主世界的 c_announce 会转发到洞穴，历史日志核对），到点后交给
   AutoRestartController.start_planned：整组正常关服 → 备份 → 拉起并等注册成功；查询没有回音时按有人处理；
4. 每个存档 UPDATE_RESTART_WINDOW 内最多 MAX_UPDATE_RESTARTS 次，超出只提示。

游戏更新要等用这份开服程序的服务器全部停下才能做，同一台电脑上有几个存档同时在跑时要协调：
发现游戏新版本时各存档各自走上面的流程，到点后不立即关服，先进入 ready 等其它带游戏更新的存档也到点，
全部 ready 后一起交给 AutoRestartController.start_planned_group：同时正常关服，全部停下后只更新一次开服程序，
再各自备份、核对 Mod、拉起。参与的存档中途失败或被取消就退出这一组；还有不参与的存档在运行时这一轮
不做游戏更新（只剩游戏更新的不重启），见 _game_update_blocker。
"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QTimer

from dstools.features.local_service.auto_restart import (
    MAX_UPDATE_RESTARTS, UPDATE_MERGE_DELAY, UPDATE_RESTART_WINDOW, UPDATE_RETRY_COOLDOWN, CrashBudget,
    countdown_marks,
)
from dstools.features.local_service import player_commands
from dstools.features.local_service.mod_outdated_watch import restart_loads_newer
from dstools.features.local_service.shard_helpers import RUNNING_LIKE
from dstools.i18n import t
from dstools.qt.threads import run_async
from dstools.shared.app_settings import (
    get_update_countdown_minutes, get_update_restart_enabled, get_update_wait_empty, get_update_wait_empty_minutes,
)

_PLAYER_QUERY_TIMEOUT_MS = 15_000  # 世界正在存档等原因没回音时，按有人在线处理
_ACTIVE = ("pending", "preparing", "querying", "waiting_empty", "countdown", "ready")  # 一轮进行中的阶段
_WAIT_EMPTY_RECHECK = 60.0         # 等玩家离开期间多久再问一次


def _restart_budget() -> CrashBudget:
    return CrashBudget(window=UPDATE_RESTART_WINDOW, limit=MAX_UPDATE_RESTARTS)


@dataclass
class _UpdateState:
    phase: str = "idle"          # idle / pending / preparing / querying / waiting_empty / countdown / ready / failed
    kinds: set[str] = field(default_factory=set)  # mods / game
    due: float = 0.0             # 下一次动作的时刻（time.time()）
    end: float = 0.0             # 倒计时结束（重启）的时刻
    marks: list[int] = field(default_factory=list)  # 还没公告的剩余秒数，从大到小
    budget: CrashBudget = field(default_factory=_restart_budget)
    cooldown_until: float = 0.0  # 失败或超出次数后，到这个时刻前不再发起
    reason: str = ""             # failed 的原因
    notified: str = ""           # 上次托盘提醒过的失败原因：同一原因（如别的存档一直在运行）冷却后反复失败时不再弹
    timer: QTimer | None = None
    wait_until: float = 0.0      # 等玩家离开最多等到的时刻
    queries: dict = field(default_factory=dict)  # 在线人数查询：进程对象 -> 标记（等结果中）
    counts: dict = field(default_factory=dict)   # 进程对象 -> 在线人数
    query_done: object = None    # 查询全部有结果（或超时）后的回调，参数为人数合计（有世界没回音时为 None）


class UpdateRestartController(QObject):
    def __init__(self, auto):
        super().__init__(auto)
        self._auto = auto
        self._states: dict[str, _UpdateState] = {}
        self._grouping = False  # 正在凑齐游戏更新的一组：其间失败的存档不再回头触发凑组

    @property
    def _page(self):
        return self._auto._page

    # ── 对外 ────────────────────────────────────────────────────────────
    def request(self, cluster, kind: str) -> None:
        """发现更新（kind 为 mods 或 game）：存档开启了「有更新时自动更新并重启」才发起一轮。"""
        key = str(cluster.path)
        if not get_update_restart_enabled(key):
            return
        state = self._states.setdefault(key, _UpdateState())
        now = time.time()
        if state.phase == "pending":
            state.kinds.add(kind)
            return
        if state.phase in _ACTIVE or now < state.cooldown_until:
            return
        if self._auto.busy(cluster):
            return  # 崩溃重启正在进行，拉起前它自己会更新 Mod
        if not any(self._running(cluster, shard.name) for shard in cluster.shards):
            return
        state.kinds, state.reason = {kind}, ""
        self._schedule(cluster, state, "pending", now + UPDATE_MERGE_DELAY)
        self._auto._log(cluster, f"发现{self._what(state.kinds)}更新，{int(UPDATE_MERGE_DELAY)} 秒后开始准备更新重启")

    def cancel(self, cluster) -> None:
        """用户手动启停/重启、关闭开关或崩溃重启接手：取消进行中的这一轮（次数统计保留）。"""
        state = self._states.get(str(cluster.path))
        if state is None or state.phase in ("idle", "failed"):
            return
        self._auto._log(cluster, "取消本轮更新重启")
        self._stop_timer(state)
        state.phase = "idle"
        state.queries.clear()
        state.query_done = None
        self._try_group_restart()  # 别的存档可能正等它一起更新开服程序

    def feed_lines(self, proc, lines) -> None:
        """控制台新到的输出行：取出在线人数查询的结果。"""
        for state in self._states.values():
            nonce = state.queries.get(proc)
            if nonce is None:
                continue
            counts = player_commands.parse_admin_line(lines, nonce)
            if counts is not None:
                del state.queries[proc]
                state.counts[proc] = counts[1]
                if not state.queries:
                    self._finish_query(state)

    def banner_text(self, cluster) -> str:
        state = self._states.get(str(cluster.path)) if cluster else None
        if state is None:
            return ""
        what = self._what(state.kinds)
        if state.phase == "pending":
            return t("local.update_restart_pending", what=what, seconds=max(0, int(state.due - time.time())))
        if state.phase == "preparing":
            return t("local.update_restart_preparing", what=what)
        if state.phase == "countdown":
            return t("local.update_restart_countdown", what=what, seconds=max(0, int(state.end - time.time())))
        if state.phase == "ready":
            return t("local.update_restart_waiting_group", what=what, names="、".join(self._unready_names()))
        if state.phase in ("querying", "waiting_empty") and state.wait_until:
            return t("local.update_restart_waiting_empty", what=what,
                     time=datetime.fromtimestamp(state.wait_until).strftime("%H:%M"))
        if state.phase == "failed" and time.time() < state.cooldown_until:
            return t("local.update_restart_failed", reason=state.reason,
                     time=datetime.fromtimestamp(state.cooldown_until).strftime("%H:%M"))
        return ""

    # ── 流程 ────────────────────────────────────────────────────────────
    def _run(self, key: str) -> None:
        state = self._states.get(key)
        cluster = next((c for c in self._page.ctx.env.clusters if str(c.path) == key), None)
        if state is None or state.phase not in ("pending", "waiting_empty", "countdown"):
            return
        if cluster is None or not get_update_restart_enabled(key) or \
                not any(self._running(cluster, shard.name) for shard in cluster.shards):
            state.phase = "idle"  # 开关关了，或服务器已被停掉
            self._try_group_restart()
            return
        if state.phase == "pending":
            self._prepare(cluster, state)
        elif state.phase == "waiting_empty":
            self._ask_players(cluster, state)
        else:
            self._tick(cluster, state)

    def _prepare(self, cluster, state: _UpdateState) -> None:
        now = time.time()
        if state.budget.full(now):  # 只算真正重启过的次数，下载失败的不算
            hours = UPDATE_RESTART_WINDOW // 3600
            self._fail(cluster, state, t("local.update_restart_reason_limit", hours=hours, count=MAX_UPDATE_RESTARTS),
                       until=min(m for m in state.budget.times if now - m < UPDATE_RESTART_WINDOW) + UPDATE_RESTART_WINDOW)
            return
        state.phase = "preparing"
        if "game" in state.kinds:
            blocker = self._page._game_update_blocker(self._game_members() | {str(cluster.path)})
            if blocker:
                state.kinds.discard("game")
                if not state.kinds:
                    self._fail(cluster, state, t("local.update_restart_reason_game_blocked", detail=blocker))
                    return
                self._auto._log(cluster, f"开服程序现在更新不了（{blocker}），本轮只更新 Mod")
        if "mods" not in state.kinds:
            self._after_prepared(cluster, state)
            return

        def log(line: str) -> None:
            self._auto._log(cluster, f"[Mod 更新] {line}")  # 后台线程调用：只追加日志文件

        def done(outcome) -> None:
            if state.phase != "preparing":
                return  # 下载期间被取消
            if outcome.error or outcome.failed:
                detail = outcome.error or "、".join(f"workshop-{wid}" for wid in outcome.failed)
                self._fail(cluster, state, t("local.update_restart_reason_download", detail=detail))
                return
            if outcome.updated:
                self._auto._log(cluster, f"已下载 {len(outcome.updated)} 个 Mod 的新版本：{'、'.join(outcome.updated)}")
                self._after_prepared(cluster, state)
                return
            self._check_local_newer(cluster, state)

        self._page._unattended_mod_update(cluster, sorted(self._auto.outdated_ids(cluster)), log, done,
                                          check_all=self._auto.has_unmapped_outdated(cluster))

    def _check_local_newer(self, cluster, state: _UpdateState) -> None:
        """这次没下载到东西（Steam 说已是最新，或 SteamCMD 查到本地已是新版）：本地版本比运行中的专服开服时
        加载的新才重启——它可能早被 Steam 在后台下好了；没变新说明 Steam 还没拉到这次工坊变更，重启了还是旧版。
        比较不了（名字对不上工坊 ID、开服时没记下版本）时照常重启。"""
        ids = sorted(self._auto.outdated_ids(cluster))
        procs = [proc for shard in cluster.shards
                 if (proc := self._page.manager.get(cluster.path, shard.name)) is not None
                 and proc.status in RUNNING_LIKE]
        ugc = next((getattr(proc, "ugc_directory", None) for proc in procs if getattr(proc, "ugc_directory", None)),
                   None)
        loaded: dict[int, int] = {}
        for proc in procs:
            for wid, stamp in getattr(proc, "loaded_mod_times", {}).items():
                loaded[wid] = min(stamp, loaded.get(wid, stamp))
        if not ids or ugc is None or not loaded or self._auto.has_unmapped_outdated(cluster):
            self._after_prepared(cluster, state)
            return

        def work():
            from dstools.features.mod.workshop_acf import read_acf_time_updated
            content_root = Path(ugc) / "content" / "322330"
            return restart_loads_newer(content_root, loaded, ids, read_acf_time_updated(content_root))

        def done(newer) -> None:
            if state.phase != "preparing":
                return
            if newer is False:
                if "game" not in state.kinds:
                    self._fail(cluster, state, t("local.update_restart_reason_not_downloaded"))
                    return
                state.kinds.discard("mods")
                self._auto._log(cluster, "Mod 的新版本还没下载到本地，本轮只更新开服程序")
            self._after_prepared(cluster, state)

        run_async(work, done, lambda _exc: done(None))

    def _after_prepared(self, cluster, state: _UpdateState) -> None:
        """更新已下载好：先看有没有玩家在线再决定立即重启、等玩家离开还是倒计时。"""
        state.wait_until = 0.0
        self._ask_players(cluster, state)

    def _ask_players(self, cluster, state: _UpdateState) -> None:
        def answered(players) -> None:
            if state.phase != "querying":
                return  # 查询期间被取消
            if players == 0:
                self._auto._log(cluster, "没有玩家在线，立即重启")
                self._restart(cluster, state)
                return
            now = time.time()
            if players and get_update_wait_empty():
                if not state.wait_until:
                    state.wait_until = now + get_update_wait_empty_minutes() * 60
                    self._auto._log(cluster, f"{players} 个玩家在线，等玩家都离开后再重启（最多等到 "
                                             f"{datetime.fromtimestamp(state.wait_until):%H:%M}）")
                if now < state.wait_until:
                    self._schedule(cluster, state, "waiting_empty", min(now + _WAIT_EMPTY_RECHECK, state.wait_until))
                    return
                self._auto._log(cluster, "等玩家离开已到上限，改为倒计时重启")
            elif players is None:
                self._auto._log(cluster, "查不到在线人数，按有人在线倒计时")
            self._begin_countdown(cluster, state)

        self._query_players(cluster, state, answered)

    def _query_players(self, cluster, state: _UpdateState, callback) -> None:
        """向每个运行中、已就绪的世界查在线人数，全部有结果或超时后 callback(合计)；有世界没回音时为 None。"""
        self._stop_timer(state)
        state.phase = "querying"
        state.queries.clear()
        state.counts.clear()
        state.query_done = callback
        for shard in cluster.shards:
            proc = self._page.manager.get(cluster.path, shard.name)
            if proc is None or proc.status not in RUNNING_LIKE or not proc.world_ready:
                continue
            nonce = secrets.token_hex(4)
            if proc.send_command(player_commands.admin_query_command(nonce)):
                state.queries[proc] = nonce
        if not state.queries:
            self._finish_query(state)
            return
        timer = QTimer(self, singleShot=True)
        timer.timeout.connect(lambda: self._finish_query(state))
        timer.start(_PLAYER_QUERY_TIMEOUT_MS)
        state.timer = timer

    def _finish_query(self, state: _UpdateState) -> None:
        callback, state.query_done = state.query_done, None
        if callback is None:
            return
        self._stop_timer(state)
        missing = bool(state.queries)
        state.queries.clear()
        callback(None if missing or not state.counts else sum(state.counts.values()))

    def _restart(self, cluster, state: _UpdateState) -> None:
        self._stop_timer(state)
        if "game" in state.kinds:
            # 游戏更新：等其它参与的存档也到点，一起关服、只更新一次开服程序
            state.phase = "ready"
            unready = self._unready_names()
            if unready:
                self._auto._log(cluster, f"已准备好，等存档 {'、'.join(unready)} 也准备好后一起关服更新开服程序")
                self._announce_text(cluster, t("local.update_restart_announce_waiting"))
            self._try_group_restart()
            return
        state.phase, state.notified = "idle", ""
        state.budget.allow(time.time())  # 记一次
        self._auto.start_planned(cluster, set(state.kinds))

    def _game_members(self) -> set[str]:
        """正在进行、带游戏更新的各存档路径（一起关服更新开服程序的一组）。"""
        return {key for key, state in self._states.items() if "game" in state.kinds and state.phase in _ACTIVE}

    def _unready_names(self) -> list[str]:
        names = []
        for key in sorted(self._game_members()):
            if self._states[key].phase != "ready":
                cluster = self._cluster(key)
                names.append(cluster.name if cluster is not None else key)
        return names

    def _try_group_restart(self) -> None:
        """一组里全部 ready 时一起重启；还有不参与的存档在运行就这轮不做游戏更新。"""
        if self._grouping:
            return
        members = sorted(self._game_members())
        if not members or any(self._states[key].phase != "ready" for key in members):
            return
        self._grouping = True
        try:
            blocker = self._page._game_update_blocker(set(members))
            items = []
            for key in members:
                state, cluster = self._states[key], self._cluster(key)
                if cluster is None:
                    state.phase = "idle"
                    continue
                kinds = set(state.kinds)
                if blocker:
                    kinds.discard("game")
                    if not kinds:
                        self._fail(cluster, state, t("local.update_restart_reason_game_blocked", detail=blocker))
                        continue
                    self._auto._log(cluster, f"开服程序现在更新不了（{blocker}），本轮只更新 Mod")
                state.phase, state.notified = "idle", ""
                state.budget.allow(time.time())  # 记一次
                items.append((cluster, kinds))
            if len(items) > 1:
                for cluster, _kinds in items:
                    self._auto._log(cluster, f"与存档 {'、'.join(c.name for c, _k in items if c is not cluster)} "
                                             "一起关服更新开服程序")
            self._auto.start_planned_group(items)
        finally:
            self._grouping = False

    def _begin_countdown(self, cluster, state: _UpdateState) -> None:
        total = get_update_countdown_minutes() * 60
        state.marks = countdown_marks(total)
        state.end = time.time() + total
        if total > 0:
            self._auto._log(cluster, f"游戏内倒计时 {total // 60} 分钟后重启")
        self._tick(cluster, state)

    def _tick(self, cluster, state: _UpdateState) -> None:
        remaining = state.end - time.time()
        announce = None
        while state.marks and state.marks[0] >= remaining - 1:
            announce = state.marks.pop(0)  # 定时器晚到时只报最近的那一个
        if announce is not None and remaining > 1:
            self._announce(cluster, announce)
        if remaining <= 1:
            self._restart(cluster, state)
            return
        next_at = state.end - (state.marks[0] if state.marks else 0)
        self._schedule(cluster, state, "countdown", next_at)

    def _announce(self, cluster, seconds: int) -> None:
        if seconds >= 60:
            when = t("local.update_restart_minutes", minutes=seconds // 60)
        else:
            when = t("local.update_restart_seconds", seconds=seconds)
        self._announce_text(cluster, t("local.update_restart_announce", time=when))

    def _announce_text(self, cluster, text: str) -> None:
        """在游戏内公告：只发给主世界，主世界的公告会转发到洞穴（历史日志核对：只在主世界执行的 c_announce
        洞穴聊天日志里也有）。"""
        master = self._page._master_shard(cluster)
        proc = self._page.manager.get(cluster.path, master.name) if master is not None else None
        if proc is None or proc.status not in RUNNING_LIKE:
            return
        text = text.replace("\\", "").replace('"', "'")
        proc.send_command(f'c_announce("{text}")')

    def _fail(self, cluster, state: _UpdateState, reason: str, until: float | None = None) -> None:
        self._stop_timer(state)
        state.phase, state.reason = "failed", reason
        state.cooldown_until = until if until is not None else time.time() + UPDATE_RETRY_COOLDOWN
        self._auto._log(cluster, f"暂不更新重启：{reason}")
        if reason != state.notified:
            state.notified = reason
            self._auto._notify(t("local.update_restart_tray_failed", cluster=cluster.name, reason=reason),
                               title=t("local.unattended_tray_title"))
        self._try_group_restart()  # 别的存档可能正等它一起更新开服程序

    # ── 工具 ────────────────────────────────────────────────────────────
    @staticmethod
    def _what(kinds: set[str]) -> str:
        if kinds == {"game"}:
            return t("local.update_kind_game")
        if kinds == {"mods"}:
            return t("local.update_kind_mods")
        return t("local.update_kind_both")

    def _cluster(self, key: str):
        return next((c for c in self._page.ctx.env.clusters if str(c.path) == key), None)

    def _running(self, cluster, shard_name: str) -> bool:
        proc = self._page.manager.get(cluster.path, shard_name)
        return proc is not None and proc.status in RUNNING_LIKE

    def _schedule(self, cluster, state: _UpdateState, phase: str, due: float) -> None:
        self._stop_timer(state)
        state.phase, state.due = phase, due
        key = str(cluster.path)
        timer = QTimer(self, singleShot=True)
        timer.timeout.connect(lambda: self._run(key))
        timer.start(max(0, int((due - time.time()) * 1000)))
        state.timer = timer

    @staticmethod
    def _stop_timer(state: _UpdateState) -> None:
        if state.timer is not None:
            state.timer.stop()
            state.timer.deleteLater()
            state.timer = None
