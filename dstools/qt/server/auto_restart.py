"""本地服务器页的崩溃自动重启调度（判定规则见 features/local_service/auto_restart.py）：

1. 世界运行后崩溃，等 CRASH_RESTART_DELAY 秒再拉起，只重启崩溃的世界。主世界崩溃时洞穴等从世界保持运行：
   饥荒会让它暂停并每 10 秒左右重连，主世界回来后自动回退到对应快照（"Synchronizing backward to master
   snapshot"），存档保持一致，无需重启从世界；
2. 拉起前：原令牌仍在等待期、开启换令牌且已过设定分钟数（默认 0）、池中有空闲令牌时直接换用；
   否则用原令牌拉起（忽略其等待标记）；
3. 注册冲突时不停服，等专服自行重试成功；设定了等待分钟数时，到点仍冲突且池中有替代令牌才停服换令牌重启；
   超过 TOKEN_WAIT_LIMIT 不再管理。注册成功即结束本轮并记录用时。
4. 拉起前先更新过期的 Mod（SteamCMD 通道按 Web API 查；Steam 客户端通道只处理专服报过 [Mod Warning] 的），
   更新失败照常拉起；更新了 Mod 而同存档还有世界在运行时改为整组重启，V1 Mod 拉起前重新解压。
全程不弹模态框（用户可能不在电脑前），失败原因显示在横幅并发托盘通知。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime

from PySide6.QtCore import QObject, QTimer

from dstools.features.cluster_config.config_manager import load_cluster_config
from dstools.features.local_service import luajit_injector, save_integrity
from dstools.features.local_service.auto_restart import (
    CRASH_RESTART_DELAY, MAX_CRASH_RESTARTS, TOKEN_BUSY_RECHECK, TOKEN_WAIT_LIMIT, CrashBudget, append_log,
    is_restartable,
)
from dstools.features.local_service.shard_helpers import RUNNING_LIKE, ordered_shards
from dstools.i18n import t
from dstools.qt.threads import run_async
from dstools.shared.app_settings import (
    get_auto_restart_enabled, get_token_switch_after_minutes, get_token_switch_on_timeout,
)
from dstools.shared.resource_paths import data_dir
from dstools.shared.token_manager import read_token, token_fingerprint


@dataclass
class _ClusterState:
    budget: CrashBudget = field(default_factory=CrashBudget)
    phase: str = "idle"          # idle / scheduled / waiting_token / starting / waiting_release / gave_up
    due: float = 0.0             # 下一次动作的时刻（time.time()）
    full: bool = False           # True：整组重启 group（只在超时换令牌时）；False：只重启 shards
    shards: set[str] = field(default_factory=set)
    group: set[str] = field(default_factory=set)  # 崩溃时实际在运行的世界（含崩溃的那个），整组重启的范围
    crashed_at: float = 0.0
    attempts: int = 0            # 本轮崩溃后已拉起几次
    conflicts: int = 0           # 本轮注册冲突次数
    registered: bool = False
    switched: bool = False       # 本轮已经（尝试）换过令牌，不再换第二次
    switch_pending: bool = False  # 下一次拉起前换用池中其它令牌
    reason: str = ""             # gave_up 的原因
    timer: QTimer | None = None
    planned: bool = False        # 本轮是「有更新时自动更新并重启」发起的计划重启（不是崩溃）
    kinds: set[str] = field(default_factory=set)  # 计划重启要更新的内容：mods / game；开机恢复开服为 resume，程序重启后恢复为 resume_restart
    luajit_tried: bool = False   # 本轮已自动重新生成过 LuaJIT 副本，再过期就交给用户


class AutoRestartController(QObject):
    def __init__(self, page):
        super().__init__(page)
        self._page = page
        self._states: dict[str, _ClusterState] = {}
        # 已知过期的工坊 Mod（存档路径 -> 工坊 ID）：专服报出 [Mod Warning] 时记下，拉起前让 Steam 先下载
        self._outdated: dict[str, set[str]] = {}
        # 运行中发现过的过期 Mod（存档路径 -> {工坊 ID: 名字}，横幅提示用）；存档的世界全部停下后清掉，重新开服仍过期会再报
        self._outdated_notice: dict[str, dict[str, str]] = {}
        self._log_path = data_dir("auto_restart") / "auto_restart.log"
        # 一起更新开服程序的一组存档：各自关服后在这里等，全部停下才更新一次（存档路径 -> 更新完后的回调）
        self._game_group: set[str] = set()
        self._game_waiters: dict[str, object] = {}
        from dstools.qt.server.update_restart import UpdateRestartController
        self.updates = UpdateRestartController(self)

    # ── 页面回调 ────────────────────────────────────────────────────────
    def on_failure(self, proc, report) -> None:
        """控制台诊断出一次失败（每个进程最多一次）。页面已先更新令牌等待标记。"""
        cluster = self._page._cluster_for_running_process(proc, None)
        if cluster is None:
            return
        state = self._state(cluster)
        if not (get_auto_restart_enabled(str(cluster.path)) or (state.planned and state.phase != "idle")):
            return  # 没开崩溃自动重启；计划重启拉起过程中的失败仍由本流程处理
        now = time.time()
        in_attempt = (state.phase in ("starting", "waiting_release")
                      and proc.shard_name in (state.group if state.full else state.shards))
        if report.category == "token_conflict":
            if in_attempt:
                state.conflicts += 1
                due = self._release_deadline(state)
                self._log(cluster, f"{proc.shard_name} 注册冲突（E_ROWID_EXIST），距崩溃 {self._elapsed(state)}，"
                                   f"保持运行等专服自行重试，{datetime.fromtimestamp(due):%H:%M:%S} 再检查")
                self._schedule(cluster, state, "waiting_release", due)
            return
        if not is_restartable(report.category, proc.world_ready, in_attempt):
            if in_attempt:
                self._give_up(cluster, state, report.title)
            return
        if not get_auto_restart_enabled(str(cluster.path)):
            # 计划重启拉起后又失败，而存档没开崩溃自动重启：不再拉起，说明原因
            self._give_up(cluster, state, report.title)
            return
        if state.phase in ("scheduled", "waiting_token"):
            # 已在排队：又有世界崩溃，一并重启它
            state.shards.add(proc.shard_name)
            state.group.add(proc.shard_name)
            return
        if not state.budget.allow(now):
            self._give_up(cluster, state, t("local.auto_restart_reason_limit", count=MAX_CRASH_RESTARTS))
            return
        self.updates.cancel(cluster)  # 崩溃重启接手：拉起前它自己会先更新过期的 Mod
        state.crashed_at = now
        state.planned = state.luajit_tried = False
        state.full = False
        state.shards = {proc.shard_name}
        # 崩溃的进程已不算"运行中"，要单独补进去；没开过的世界（如用户只开了地上）不在范围内
        state.group = {s.name for s in cluster.shards if self._running(cluster, s.name)} | {proc.shard_name}
        state.attempts = state.conflicts = 0
        state.registered = state.switched = state.switch_pending = False
        self._schedule(cluster, state, "scheduled", now + CRASH_RESTART_DELAY)
        self._log(cluster, f"{proc.shard_name} 崩溃（{report.title}），{int(CRASH_RESTART_DELAY)} 秒后自动重启，"
                           f"30 分钟内第 {len(state.budget.times)} 次")
        self._notify(t("local.auto_restart_tray_crashed", cluster=cluster.name, shard=proc.shard_name))
        self._maybe_update_game()  # 计划重启关服中崩溃、改由崩溃重启接手时，其它存档不再等它

    def on_registered(self, proc) -> None:
        state = self._states.get(str(proc.cluster_path))
        if state is None or state.phase not in ("starting", "waiting_release"):
            return
        if state.phase == "waiting_release":
            self._stop_timer(state)
            state.phase = "starting"
        state.registered = True
        cluster = self._page._cluster_for_running_process(proc, None)
        if cluster is not None:
            self._log(cluster, f"注册成功，距崩溃 {self._elapsed(state)}，共拉起 {state.attempts} 次")
        self._finish_if_ready(str(proc.cluster_path), state)

    def note_outdated(self, cluster, workshop_ids) -> None:
        """记下专服报告过期的 Mod，下次拉起前先更新它们。"""
        ids = {str(w) for w in workshop_ids if str(w).isdigit()}
        if ids:
            self._outdated.setdefault(str(cluster.path), set()).update(ids)

    def outdated_ids(self, cluster) -> set[str]:
        return set(self._outdated.get(str(cluster.path), ()))

    def has_unmapped_outdated(self, cluster) -> bool:
        """专服报过的过期 Mod 里有名字对不上工坊 ID 的。"""
        return any(key.startswith("?") for key in self._outdated_notice.get(str(cluster.path), {}))

    def on_mods_outdated(self, cluster, mods: dict[str, str], source: str) -> None:
        """运行中的专服 Mod 已过期（新玩家进不来）。mods 为 {工坊 ID: 名字}，对不上工坊 ID 的键为 "?名字"；
        source 为 chat（专服 [Mod Warning]）或 web（工坊比开服时加载的版本新）。

        记下待更新的工坊 ID（拉起前先更新），第一次报到某个 Mod 时写日志并提醒。"""
        key = str(cluster.path)
        self.note_outdated(cluster, [wid for wid in mods if wid.isdigit()])
        reported = self._outdated_notice.setdefault(key, {})
        new = {wid: name for wid, name in mods.items() if wid not in reported}
        reported.update(mods)
        self.updates.request(cluster, "mods")
        if not new:
            return
        origin = "专服报告" if source == "chat" else "工坊上有新版本"
        self._log(cluster, f"{origin}，Mod 已过期、新玩家进不来："
                           f"{'、'.join(f'{name}（{wid}）' for wid, name in sorted(new.items()))}")
        self._notify(t("local.mod_outdated_tray", cluster=cluster.name,
                       mods="、".join(sorted(set(reported.values())))),
                     title=t("local.unattended_tray_title"))

    def feed_lines(self, proc, lines) -> None:
        """控制台新到的输出行（页面转交）：更新重启查在线人数要读结果行。"""
        self.updates.feed_lines(proc, lines)

    def busy(self, cluster) -> bool:
        """崩溃重启或计划重启正在进行（排队、拉起、等令牌）。"""
        state = self._states.get(str(cluster.path))
        return state is not None and state.phase in ("scheduled", "waiting_token", "starting", "waiting_release")

    def start_planned_group(self, items) -> None:
        """一组存档同时计划重启（items 为 [(存档, kinds)]）：要更新开服程序的同时关服，全部停下后只更新一次，
        再各自备份、核对 Mod、拉起。"""
        started = [(cluster, kinds) for cluster, kinds in items if self.start_planned(cluster, kinds, defer=True)]
        self._game_group = {str(cluster.path) for cluster, kinds in started if "game" in kinds}
        self._game_waiters.clear()
        for cluster, _kinds in started:
            self._begin_planned_stop(cluster)

    def start_planned(self, cluster, kinds: set[str], defer: bool = False) -> bool:
        """计划重启（更新已下载好、倒计时结束）：整组正常关服（c_shutdown 先存档）→ 备份 → 拉起前再核对一次 Mod
        → 拉起并等注册成功。之后令牌冲突、拉起失败等沿用崩溃重启的处理。

        关服后再核对 Mod：实测专服关服时会把开服时的工坊清单写回，运行中下好的更新在清单里被改回旧版本，
        SteamCMD 通道要再跑一遍才能把清单改对（文件已是新的，很快）。"""
        running = {s.name for s in cluster.shards if self._running(cluster, s.name)}
        if not running:
            self._log(cluster, "更新重启时服务器已经停了，本轮取消")
            return False
        group = set(running)
        master = self._page._master_shard(cluster)
        if master is not None and master.name not in running:
            # 主世界已经停了（崩溃而没开崩溃自动重启等）：只重启洞穴连不上主世界，一并拉起
            group.add(master.name)
        state = self._state(cluster)
        self._stop_timer(state)
        state.phase, state.planned, state.full = "starting", True, True
        state.kinds, state.luajit_tried = set(kinds), False
        state.group, state.shards = set(group), set(group)
        state.crashed_at = time.time()
        state.attempts = state.conflicts = 0
        state.registered = state.switched = state.switch_pending = False
        if "game" in kinds and not defer:
            self._game_group = {str(cluster.path)}
            self._game_waiters.clear()
        if not defer:
            self._begin_planned_stop(cluster)
        return True

    def _begin_planned_stop(self, cluster) -> None:
        state = self._state(cluster)
        targets = self._target_shards(cluster, state)
        stopping = [s for s in targets if self._running(cluster, s.name)]
        self._log(cluster, f"开始更新重启：正常关闭 {'、'.join(s.name for s in stopping)}")
        self._notify(t("local.update_restart_tray_started", cluster=cluster.name), title=t("local.unattended_tray_title"))
        self._page._stop_shards_and_then(cluster, stopping, lambda: self._after_planned_stop(cluster, state, targets))

    def start_resume(self, cluster, shard_names, after_restart: bool = False) -> None:
        """开机自动启动后恢复开服：按无人值守方式拉起上次在运行的世界（不弹窗；令牌冲突、存档损坏、
        LuaJIT 副本过期等沿用崩溃重启的处理），拉起前先更新过期的 Mod。after_restart：程序自更新或重启后
        拉回重启前停掉的世界（流程相同，日志和提醒措辞不同）。"""
        names = {name for name in shard_names}
        what = "程序重启后恢复开服" if after_restart else "开机自动恢复开服"
        known = {s.name for s in ordered_shards(cluster)}
        missing = sorted(names - known)
        if missing:
            self._log(cluster, f"{what}：存档里已没有世界 {'、'.join(missing)}，跳过")
        targets = [s for s in ordered_shards(cluster) if s.name in names and not self._running(cluster, s.name)]
        if not targets:
            if names & known:
                self._log(cluster, f"{what}：{'、'.join(sorted(names & known))} 已在运行，不用再拉起")
            return
        if self.busy(cluster):
            self._log(cluster, f"{what}：存档正在自动重启或更新重启中，本次不再拉起")
            return
        state = self._state(cluster)
        self._stop_timer(state)
        state.phase, state.planned, state.full = "starting", True, True
        state.kinds, state.luajit_tried = {"resume_restart" if after_restart else "resume"}, False
        state.group, state.shards = {s.name for s in targets}, {s.name for s in targets}
        state.crashed_at = time.time()
        state.attempts = state.conflicts = 0
        state.registered = state.switched = state.switch_pending = False
        self._log(cluster, f"{what}：{'、'.join(s.name for s in targets)}")
        self._update_mods_then(cluster, state, lambda: self._start(cluster, state, self._target_shards(cluster, state)))

    def _after_planned_stop(self, cluster, state: _ClusterState, targets) -> None:
        if state.phase != "starting":
            return  # 关服期间被用户取消

        def backed_up(path) -> None:
            if path is not None:
                self._log(cluster, f"已备份存档：{path.name}")
            self._update_mods_then(cluster, state, lambda: self._start(cluster, state, targets))

        def failed(exc: Exception) -> None:
            self._log(cluster, f"更新重启前备份失败（{type(exc).__name__}: {exc}），继续重启")
            backed_up(None)

        def backup() -> None:
            if state.phase != "starting":
                return
            from dstools.features.local_service.backup_manager import create_backup
            run_async(lambda: create_backup(cluster.path), backed_up, failed)

        if "game" not in state.kinds:
            backup()
            return

        def game_updated(ok: bool, detail: str) -> None:
            if ok:
                self._log(cluster, f"开服程序已更新到 Build {detail}")
            else:
                self._log(cluster, f"开服程序更新失败（{detail}），按现有版本拉起")
                self._notify(t("local.update_restart_tray_game_failed", cluster=cluster.name, reason=detail),
                             title=t("local.unattended_tray_title"))
            backup()

        self._game_waiters[str(cluster.path)] = game_updated
        self._maybe_update_game()

    def _maybe_update_game(self) -> None:
        """一组里要更新开服程序的存档全部停下后，只更新一次，再通知各存档继续。中途被取消、放弃的不再等它。"""
        for key in list(self._game_group):
            state = self._states.get(key)
            if state is None or state.phase != "starting" or not state.planned:
                self._game_group.discard(key)
                self._game_waiters.pop(key, None)
        if not self._game_waiters or self._game_group - set(self._game_waiters):
            return
        waiters = dict(self._game_waiters)
        self._game_group.clear()
        self._game_waiters.clear()
        clusters = [c for c in self._page.ctx.env.clusters if str(c.path) in waiters]
        for cluster in clusters:
            self._log(cluster, "服务器已停下，开始更新开服程序")

        def log(line: str) -> None:
            for cluster in clusters:
                self._log(cluster, f"[开服程序更新] {line}")  # 后台线程调用：只追加日志文件

        def done(ok: bool, detail: str) -> None:
            for callback in waiters.values():
                callback(ok, detail)

        self._page._unattended_game_update(log, done)

    def poll(self) -> None:
        for key, state in list(self._states.items()):
            if state.phase == "starting":
                self._finish_if_ready(key, state)
        if self._outdated_notice:
            running = {str(proc.cluster_path) for proc in self._page.manager.running()}
            for key in [key for key in self._outdated_notice if key not in running]:
                del self._outdated_notice[key]

    def cancel(self, cluster) -> None:
        """用户手动启停/重启或关闭开关：取消排队中的自动重启和更新重启，清掉放弃提示。"""
        self.updates.cancel(cluster)
        state = self._states.get(str(cluster.path))
        if state is None or state.phase == "idle":
            return
        if state.phase in ("scheduled", "waiting_token", "starting", "waiting_release"):
            self._log(cluster, "用户手动操作，取消本轮自动重启")
        self._stop_timer(state)
        state.phase = "idle"
        state.planned = False
        self._maybe_update_game()  # 一起更新开服程序的其它存档不再等它

    def banner_text(self, cluster) -> str:
        text = self._phase_text(cluster) or self.updates.banner_text(cluster)
        if text or cluster is None:
            return text
        reported = self._outdated_notice.get(str(cluster.path))
        if reported:
            names = sorted(set(reported.values()))
            return t("local.mod_outdated_banner", count=len(names), mods="、".join(names))
        return ""

    def _phase_text(self, cluster) -> str:
        state = self._states.get(str(cluster.path)) if cluster else None
        if state is None:
            return ""
        if state.phase == "scheduled":
            return t("local.auto_restart_scheduled", seconds=max(0, int(state.due - time.time())))
        if state.phase == "waiting_token":
            return t("local.auto_restart_waiting_token", time=datetime.fromtimestamp(state.due).strftime("%H:%M"),
                     minutes=int((time.time() - state.crashed_at) // 60))
        if state.phase == "starting":
            return t("local.auto_restart_starting", attempt=state.attempts)
        if state.phase == "waiting_release":
            minutes = int((time.time() - state.crashed_at) // 60)
            if state.due < state.crashed_at + TOKEN_WAIT_LIMIT:
                return t("local.auto_restart_waiting_release_switch", minutes=minutes,
                         time=datetime.fromtimestamp(state.due).strftime("%H:%M"))
            return t("local.auto_restart_waiting_release", minutes=minutes)
        if state.phase == "gave_up":
            return t("local.auto_restart_gave_up", reason=state.reason)
        return ""

    # ── 流程 ────────────────────────────────────────────────────────────
    def _run(self, key: str) -> None:
        state = self._states.get(key)
        cluster = next((c for c in self._page.ctx.env.clusters if str(c.path) == key), None)
        if state is None or state.phase not in ("scheduled", "waiting_token", "waiting_release"):
            return
        if cluster is None or not (get_auto_restart_enabled(key) or state.planned):
            state.phase = "idle"
            return
        if state.phase == "waiting_release":
            self._on_release_deadline(cluster, state)
            return
        state.phase = "starting"
        master = self._page._master_shard(cluster)
        master_running = master is not None and self._running(cluster, master.name)
        if master is not None and not master_running and master.name in state.group:
            state.shards.add(master.name)  # 从世界崩溃时主世界也已经掉了：从世界单独起来连不上，带上主世界
        self._update_mods_then(cluster, state, lambda: self._stop_then_start(cluster, state))

    def _update_mods_then(self, cluster, state: _ClusterState, then) -> None:
        """拉起前先把过期的 Mod 更新好，否则拉起来还是旧版，玩家照样进不来。更新失败不拦拉起（旧版也比停着好）。

        更新了 Mod 而同存档还有世界在运行时改为整组重启：各世界加载的 Mod 版本必须一致。"""
        key = str(cluster.path)
        known = sorted(self._outdated.get(key, ()))

        def log(line: str) -> None:
            self._log(cluster, f"[Mod 更新] {line}")  # 后台线程调用：只追加日志文件

        def done(outcome) -> None:
            if state.phase != "starting":
                return  # 更新期间被用户取消
            if outcome.error:
                self._log(cluster, f"Mod 更新失败（{outcome.error}），仍按现有版本拉起")
            elif outcome.failed:
                self._log(cluster, f"{len(outcome.failed)} 个 Mod 没更新成功（{'、'.join(outcome.failed)}），仍按现有版本拉起")
            if outcome.updated:
                self._outdated.pop(key, None)
                self._log(cluster, f"已更新 {len(outcome.updated)} 个 Mod：{'、'.join(outcome.updated)}")
                running = {s.name for s in cluster.shards if self._running(cluster, s.name)}
                if not state.full and running - state.shards:
                    state.full = True
                    state.group |= running | state.shards
                    self._log(cluster, f"Mod 有更新，{'、'.join(sorted(running))} 一并重启，保持各世界 Mod 版本一致")
            elif not outcome.error and not outcome.failed:
                self._outdated.pop(key, None)
            then()

        self._page._unattended_mod_update(cluster, known, log, done)

    def _stop_then_start(self, cluster, state: _ClusterState) -> None:
        if state.phase != "starting":
            return
        targets = self._target_shards(cluster, state)
        stop_first = [s for s in targets if self._running(cluster, s.name)]
        self._page._stop_shards_and_then(cluster, stop_first, lambda: self._start(cluster, state, targets))

    def _start(self, cluster, state: _ClusterState, targets) -> None:
        if state.phase != "starting":
            return  # 停服期间被用户取消
        page = self._page
        switch_now = state.switch_pending or self._switch_due_before_start(cluster, state)
        switched = switch_now and page._switch_to_alternative_token(cluster)
        state.switch_pending = False
        if switched:
            state.switched = True
        if not switched and not page._choose_start_token(cluster, allow_switch=False, retry_current=True):
            self._wait_for_token(cluster, state)
            return
        if page._install_dir is None:
            page._detect_install_dir()
        if page._install_dir is None:
            self._give_up(cluster, state, t("local.auto_restart_reason_install"))
            return
        if page._steamcmd_update_running():
            self._give_up(cluster, state, t("local.auto_restart_reason_steamcmd_update"))
            return
        storage_args = page._storage_args_for(cluster)
        if luajit_injector.needs_regeneration(page._install_dir):
            # 游戏更新后 LuaJIT 副本必然过期：静默重新生成一次（与手动启动时一样不必询问），再过期才交给用户
            if state.luajit_tried:
                self._give_up(cluster, state, t("local.auto_restart_reason_luajit"))
                return
            state.luajit_tried = True
            self._regenerate_luajit(cluster, state, targets)
            return
        # 无人值守不弹框：存档写坏了照常拉起只会读档报错，或不报错地生成新世界，交给用户处理
        if save_integrity.find_save_problems([shard.path for shard in targets]):
            self._give_up(cluster, state, t("local.auto_restart_reason_save_damaged"))
            return
        # Mod 刚更新过时 V1 Mod 要重新解压到专服 mods 目录，否则加载的还是旧副本
        legacy_error = page._prepare_legacy_mods_quiet(cluster)
        if legacy_error:
            self._give_up(cluster, state, t("local.auto_restart_reason_legacy", detail=legacy_error))
            return
        keys = {(str(cluster.path), shard.name) for shard in targets}
        page._launching_keys.update(keys)

        def after_accel(ok, detail):
            page._launching_keys.difference_update(keys)
            if state.phase != "starting":
                page._release_token_reservation_if_stopped(cluster.path)
                return
            if not ok:
                self._give_up(cluster, state, t("selfhost.lobby_accel_start_failed", detail=detail))
                return
            state.attempts += 1
            token = read_token(cluster.token_path or (cluster.path / "cluster_token.txt"))
            since = "距开始" if state.planned else "距崩溃"
            self._log(cluster, f"第 {state.attempts} 次拉起 {'、'.join(s.name for s in targets)}，"
                               f"令牌 {token_fingerprint(token)[:8] if token else '-'}，{since} {self._elapsed(state)}")
            for shard in targets:
                page._continue_start_shard(cluster, shard, storage_args, on_error=lambda detail: (
                    self._give_up(cluster, state, detail) if state.phase == "starting" else None))
            page._select_master_console_tab(cluster)

        page.ctx.ensure_lobby_accel(cluster, after_accel)

    def _regenerate_luajit(self, cluster, state: _ClusterState, targets) -> None:
        from dstools.features.local_service.dedicated_server import find_bin64_dir
        bin64_dir = find_bin64_dir(self._page._install_dir)
        self._log(cluster, "LuaJIT 补丁副本已过期（多半是游戏更新了），自动重新生成")

        def done(result) -> None:
            if state.phase != "starting":
                return
            if getattr(result, "ok", False):
                self._log(cluster, "LuaJIT 补丁副本已重新生成")
                self._start(cluster, state, targets)
            else:
                self._give_up(cluster, state, t("local.auto_restart_reason_luajit"))

        def error(exc: Exception) -> None:
            self._log(cluster, f"LuaJIT 补丁副本重新生成出错：{type(exc).__name__}: {exc}")
            done(None)

        run_async(lambda: luajit_injector.regenerate(
            bin64_dir, on_log=lambda line: self._log(cluster, f"[LuaJIT] {line}")), done, error)

    def _switch_due_before_start(self, cluster, state: _ClusterState) -> bool:
        """拉起前是否该换令牌：开启换令牌、本轮没换过、已过设定分钟数，且原令牌仍在 Klei 释放等待期内。

        原令牌没有等待标记（例如注册前就崩溃，Klei 端没有房间要释放）时照常用原令牌。"""
        return (get_token_switch_on_timeout() and not state.switched
                and time.time() - state.crashed_at >= get_token_switch_after_minutes() * 60
                and self._page._current_token_hold(cluster) is not None)

    def _release_deadline(self, state: _ClusterState) -> float:
        """注册冲突后下一次检查的时刻：还能换令牌时是换令牌的时刻，否则是总等待上限。"""
        switch_at = state.crashed_at + get_token_switch_after_minutes() * 60
        if not state.switched and get_token_switch_on_timeout() and time.time() < switch_at:
            return switch_at
        return state.crashed_at + TOKEN_WAIT_LIMIT

    def _on_release_deadline(self, cluster, state: _ClusterState) -> None:
        """冲突等到检查时刻仍未注册成功：能换令牌就停服换令牌重启，否则停止管理但不关服。"""
        now = time.time()
        if (not state.switched and get_token_switch_on_timeout()
                and now < state.crashed_at + TOKEN_WAIT_LIMIT):
            state.switched = True
            token = self._page._alternative_start_token(cluster)
            if token:
                self._log(cluster, f"距崩溃 {self._elapsed(state)} 仍注册冲突，"
                                   f"换用令牌 {token_fingerprint(token)[:8]} 重启")
                state.phase, state.full, state.switch_pending = "starting", True, True
                # 令牌是整个存档共用的：此刻在运行的世界都要停下换新令牌再拉起，并入重启范围
                state.group |= {s.name for s in cluster.shards if self._running(cluster, s.name)}
                targets = self._target_shards(cluster, state)
                running = [s for s in targets if self._running(cluster, s.name)]
                self._page._stop_shards_and_then(cluster, running, lambda: self._start(cluster, state, targets))
                return
            self._log(cluster, f"距崩溃 {self._elapsed(state)} 仍注册冲突，令牌池没有可换的令牌，继续等原令牌")
            self._schedule(cluster, state, "waiting_release", state.crashed_at + TOKEN_WAIT_LIMIT)
            return
        self._give_up(cluster, state, t("local.auto_restart_reason_release_timeout",
                                        hours=TOKEN_WAIT_LIMIT // 3600))

    def _wait_for_token(self, cluster, state: _ClusterState) -> None:
        """令牌暂时拉不起（正被别的存档使用，或令牌池没有可用令牌）：隔一会儿再查；超过总时长就放弃。"""
        due = time.time() + TOKEN_BUSY_RECHECK
        if due - state.crashed_at > TOKEN_WAIT_LIMIT:
            self._give_up(cluster, state, t("local.auto_restart_reason_token_timeout",
                                             hours=TOKEN_WAIT_LIMIT // 3600))
            return
        self._schedule(cluster, state, "waiting_token", due)
        self._log(cluster, f"暂无可拉起的令牌（可能正被其它存档使用），{datetime.fromtimestamp(due):%H:%M:%S} 再试")

    def _finish_if_ready(self, key: str, state: _ClusterState) -> None:
        cluster = next((c for c in self._page.ctx.env.clusters if str(c.path) == key), None)
        if cluster is None:
            state.phase = "idle"
            return
        if state.attempts == 0:
            # 还没拉起：此刻在跑的是正在关的旧进程（整组重启、更新重启），它们"已就绪"不代表恢复了
            # （真机端到端实测：没有这一条时更新重启刚开始关服就被判完成，关完后没人拉起）
            return
        names = [s.name for s in self._target_shards(cluster, state)]
        procs = [self._page.manager.get(cluster.path, name) for name in names]
        if not procs or any(proc is None or proc.status not in RUNNING_LIKE or not proc.world_ready for proc in procs):
            return
        master = self._page._master_shard(cluster)
        needs_registration = master is not None and master.name in names \
            and not load_cluster_config(cluster.path).network.get("offline_cluster", False)
        if needs_registration and not state.registered:
            return  # 主世界要等 Klei 注册成功才算恢复，注册冲突可能在世界就绪之后才出现
        state.phase = "idle"
        if state.planned:
            state.planned = False
            if "resume" in state.kinds:
                self._log(cluster, f"开机恢复开服完成，用时 {self._elapsed(state)}")
                self._notify(t("local.resume_tray_done", cluster=cluster.name), title=t("local.unattended_tray_title"))
                return
            if "resume_restart" in state.kinds:
                self._log(cluster, f"程序重启后恢复开服完成，用时 {self._elapsed(state)}")
                self._notify(t("local.resume_restart_tray_done", cluster=cluster.name),
                             title=t("local.unattended_tray_title"))
                return
            self._log(cluster, f"更新重启完成，用时 {self._elapsed(state)}")
            self._notify(t("local.update_restart_tray_done", cluster=cluster.name), title=t("local.unattended_tray_title"))
            return
        self._log(cluster, f"自动重启完成，距崩溃 {self._elapsed(state)}")
        self._notify(t("local.auto_restart_tray_done", cluster=cluster.name))

    # ── 工具 ────────────────────────────────────────────────────────────
    def _state(self, cluster) -> _ClusterState:
        return self._states.setdefault(str(cluster.path), _ClusterState())

    @staticmethod
    def _target_shards(cluster, state: _ClusterState) -> list:
        """本轮要重启的世界（按启动顺序）：整组重启是崩溃时在运行的那组，否则只是崩溃的世界。"""
        names = state.group if state.full else state.shards
        return [shard for shard in ordered_shards(cluster) if shard.name in names]

    def _running(self, cluster, shard_name: str) -> bool:
        proc = self._page.manager.get(cluster.path, shard_name)
        return proc is not None and proc.status in RUNNING_LIKE

    def _schedule(self, cluster, state: _ClusterState, phase: str, due: float) -> None:
        self._stop_timer(state)
        state.phase, state.due = phase, due
        key = str(cluster.path)
        timer = QTimer(self, singleShot=True)
        timer.timeout.connect(lambda: self._run(key))
        timer.start(max(0, int((due - time.time()) * 1000)))
        state.timer = timer

    @staticmethod
    def _stop_timer(state: _ClusterState) -> None:
        if state.timer is not None:
            state.timer.stop()
            state.timer.deleteLater()
            state.timer = None

    def _give_up(self, cluster, state: _ClusterState, reason: str) -> None:
        self._stop_timer(state)
        state.phase, state.reason = "gave_up", reason
        state.planned = False
        self._page._release_token_reservation_if_stopped(cluster.path)
        self._log(cluster, f"放弃自动重启：{reason}")
        self._notify(t("local.auto_restart_tray_gave_up", cluster=cluster.name, reason=reason))
        self._maybe_update_game()  # 一起更新开服程序的其它存档不再等它

    @staticmethod
    def _elapsed(state: _ClusterState) -> str:
        seconds = int(time.time() - state.crashed_at)
        return f"{seconds // 60} 分 {seconds % 60} 秒"

    def _log(self, cluster, message: str) -> None:
        append_log(self._log_path, cluster.name, message)

    def log_resume(self, label: str, message: str) -> None:
        """开机/重启后恢复开服时与具体存档无关的记录（没有要恢复的世界、存档已不存在等）。"""
        append_log(self._log_path, label, message)

    def _notify(self, message: str, title: str = "") -> None:
        tray = getattr(self._page.window(), "tray", None)
        if tray is not None and tray.isVisible():
            tray.showMessage(title or t("local.auto_restart_tray_title"), message)
