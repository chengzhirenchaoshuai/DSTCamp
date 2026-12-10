"""有更新时自动更新并重启（计划重启）的调度。由 AutoRestartController 持有，规则常量见
features/local_service/auto_restart.py。

一轮的流程（全程不弹窗，原因写横幅、托盘和自动重启日志）：
1. pending：发现第一个更新后等 UPDATE_MERGE_DELAY 秒，把同一时段的其它更新并进来；
2. preparing：服务器照常运行，先把新版 Mod 下载好；下载失败就不重启（重启了还是旧版，只会白踢玩家），
   UPDATE_RETRY_COOLDOWN 内不再尝试；
3. countdown：在游戏内公告倒计时（主世界的 c_announce 会转发到洞穴，历史日志核对），到点后交给
   AutoRestartController.start_planned：整组正常关服 → 备份 → 拉起并等注册成功；
4. 每个存档 UPDATE_RESTART_WINDOW 内最多 MAX_UPDATE_RESTARTS 次，超出只提示。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime

from PySide6.QtCore import QObject, QTimer

from dstools.features.local_service.auto_restart import (
    MAX_UPDATE_RESTARTS, UPDATE_MERGE_DELAY, UPDATE_RESTART_WINDOW, UPDATE_RETRY_COOLDOWN, CrashBudget,
    countdown_marks,
)
from dstools.features.local_service.shard_helpers import RUNNING_LIKE
from dstools.i18n import t
from dstools.shared.app_settings import get_update_countdown_minutes, get_update_restart_enabled


def _restart_budget() -> CrashBudget:
    return CrashBudget(window=UPDATE_RESTART_WINDOW, limit=MAX_UPDATE_RESTARTS)


@dataclass
class _UpdateState:
    phase: str = "idle"          # idle / pending / preparing / countdown / failed
    kinds: set[str] = field(default_factory=set)  # mods / game
    due: float = 0.0             # 下一次动作的时刻（time.time()）
    end: float = 0.0             # 倒计时结束（重启）的时刻
    marks: list[int] = field(default_factory=list)  # 还没公告的剩余秒数，从大到小
    budget: CrashBudget = field(default_factory=_restart_budget)
    cooldown_until: float = 0.0  # 失败或超出次数后，到这个时刻前不再发起
    reason: str = ""             # failed 的原因
    timer: QTimer | None = None


class UpdateRestartController(QObject):
    def __init__(self, auto):
        super().__init__(auto)
        self._auto = auto
        self._states: dict[str, _UpdateState] = {}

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
        if state.phase in ("preparing", "countdown") or now < state.cooldown_until:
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

    def active(self, cluster) -> bool:
        state = self._states.get(str(cluster.path))
        return state is not None and state.phase in ("pending", "preparing", "countdown")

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
        if state.phase == "failed" and time.time() < state.cooldown_until:
            return t("local.update_restart_failed", reason=state.reason,
                     time=datetime.fromtimestamp(state.cooldown_until).strftime("%H:%M"))
        return ""

    # ── 流程 ────────────────────────────────────────────────────────────
    def _run(self, key: str) -> None:
        state = self._states.get(key)
        cluster = next((c for c in self._page.ctx.env.clusters if str(c.path) == key), None)
        if state is None or state.phase not in ("pending", "countdown"):
            return
        if cluster is None or not get_update_restart_enabled(key) or \
                not any(self._running(cluster, shard.name) for shard in cluster.shards):
            state.phase = "idle"  # 开关关了，或服务器已被停掉
            return
        if state.phase == "pending":
            self._prepare(cluster, state)
        else:
            self._tick(cluster, state)

    def _prepare(self, cluster, state: _UpdateState) -> None:
        now = time.time()
        if not state.budget.allow(now):
            hours = UPDATE_RESTART_WINDOW // 3600
            self._fail(cluster, state, t("local.update_restart_reason_limit", hours=hours, count=MAX_UPDATE_RESTARTS),
                       until=min(state.budget.times) + UPDATE_RESTART_WINDOW)
            return
        state.phase = "preparing"
        if "mods" not in state.kinds:
            self._begin_countdown(cluster, state)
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
            self._begin_countdown(cluster, state)

        self._page._unattended_mod_update(cluster, sorted(self._auto.outdated_ids(cluster)), log, done,
                                          check_all=self._auto.has_unmapped_outdated(cluster))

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
            self._stop_timer(state)
            state.phase = "idle"
            self._auto.start_planned(cluster, set(state.kinds))
            return
        next_at = state.end - (state.marks[0] if state.marks else 0)
        self._schedule(cluster, state, "countdown", next_at)

    def _announce(self, cluster, seconds: int) -> None:
        """在游戏内公告：只发给主世界，主世界的公告会转发到洞穴（历史日志核对：只在主世界执行的 c_announce
        洞穴聊天日志里也有）。"""
        master = self._page._master_shard(cluster)
        proc = self._page.manager.get(cluster.path, master.name) if master is not None else None
        if proc is None or proc.status not in RUNNING_LIKE:
            return
        if seconds >= 60:
            when = t("local.update_restart_minutes", minutes=seconds // 60)
        else:
            when = t("local.update_restart_seconds", seconds=seconds)
        text = t("local.update_restart_announce", time=when).replace("\\", "").replace('"', "'")
        proc.send_command(f'c_announce("{text}")')

    def _fail(self, cluster, state: _UpdateState, reason: str, until: float | None = None) -> None:
        self._stop_timer(state)
        state.phase, state.reason = "failed", reason
        state.cooldown_until = until if until is not None else time.time() + UPDATE_RETRY_COOLDOWN
        self._auto._log(cluster, f"暂不更新重启：{reason}")
        self._auto._notify(t("local.update_restart_tray_failed", cluster=cluster.name, reason=reason),
                           title=t("local.unattended_tray_title"))

    # ── 工具 ────────────────────────────────────────────────────────────
    @staticmethod
    def _what(kinds: set[str]) -> str:
        if kinds == {"game"}:
            return t("local.update_kind_game")
        if kinds == {"mods"}:
            return t("local.update_kind_mods")
        return t("local.update_kind_both")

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
