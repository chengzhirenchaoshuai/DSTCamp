"""「回档」窗口：列出主世界保留的存档（快照），选中哪份就回到哪份。

游戏的 c_rollback(n) 按存档份数回退，存完档 30 秒内还会自动多退一份，用户选"回退几天"常回不到想要的地方；
这里改成直接选快照，由专服当场换算该传的次数并核对列表没有过期（规则与实测见
features/local_service/save_snapshots.py）。结果靠轮询主世界最近的日志行读取，与在线玩家弹窗相同。
"""

from __future__ import annotations

import secrets
import time
from datetime import datetime, timedelta

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from dstools.features.local_service import rollback_undo as ru
from dstools.features.local_service import save_snapshots as ss
from dstools.features.local_service.dedicated_server import ServerStatus, detect_external_shard_processes
from dstools.features.local_service.shard_helpers import max_snapshots
from dstools.features.mod.shardindex import LOCAL_SAVE_RUNNING, local_save_play_state
from dstools.i18n import t
from dstools.models import SaveSource
from dstools.qt import dialogs
from dstools.qt.theme import theme
from dstools.qt.threads import run_async
from dstools.qt.widgets import clear_layout
from dstools.shared.shard_roles import master_shard

_POLL_MS = 200
_REPLY_TIMEOUT_MS = 10000
_REFRESH_MS = 2000          # 窗口开着时游戏可能又自动存档，定时重读列表
_VISIBLE_ROWS = 5           # 列表最多直接显示几份，更多的滚动查看

_SEASON_KEYS = {"autumn": "local.season_autumn", "winter": "local.season_winter",
                "spring": "local.season_spring", "summer": "local.season_summer"}
_PHASE_KEYS = {"day": "local.phase_day", "dusk": "local.phase_dusk", "night": "local.phase_night"}


# ── 文字 ─────────────────────────────────────────────────────────────
def day_text(snap: ss.Snapshot) -> str:
    return t("local.rollback_day", day=snap.day) if snap.day is not None else t("local.rollback_day_unknown")


def detail_text(snap: ss.Snapshot) -> str:
    """季节与时段，如「秋季第 5 天 · 白天」；世界刚生成的那份写「世界刚生成」。"""
    if snap.fresh:
        return t("local.rollback_fresh")
    parts = []
    if snap.season:
        season = t(_SEASON_KEYS[snap.season]) if snap.season in _SEASON_KEYS else snap.season
        parts.append(t("local.rollback_season_day", season=season, day=snap.season_day)
                     if snap.season_day is not None else season)
    if snap.phase:
        parts.append(t(_PHASE_KEYS[snap.phase]) if snap.phase in _PHASE_KEYS else snap.phase)
    return " · ".join(parts)


def describe(snap: ss.Snapshot) -> str:
    """一行描述，如「第 5 天 · 秋季第 5 天 · 白天」（控制台保存提示也用它）。"""
    detail = detail_text(snap)
    return f"{day_text(snap)} · {detail}" if detail else day_text(snap)


def saved_time_text(ts: float, now: float | None = None) -> str:
    saved = datetime.fromtimestamp(ts)
    today = datetime.fromtimestamp(now if now is not None else time.time()).date()
    clock = saved.strftime("%H:%M:%S")
    if saved.date() == today:
        return t("local.rollback_today", time=clock)
    if saved.date() == today - timedelta(days=1):
        return t("local.rollback_yesterday", time=clock)
    return saved.strftime("%Y-%m-%d %H:%M")


def ago_text(ts: float, now: float | None = None) -> str:
    seconds = max(0.0, (now if now is not None else time.time()) - ts)
    if seconds < 60:
        return t("local.rollback_just_now")
    if seconds < 3600:
        return t("local.rollback_minutes_ago", n=int(seconds // 60))
    if seconds < 86400:
        return t("local.rollback_hours_ago", n=int(seconds // 3600))
    return ""


def _label(text: str, size_key: str, *, bold: bool = False, color: str = "") -> QLabel:
    label = QLabel(text)
    label.setFont(theme.font(size_key, bold=bold))
    style = "background: transparent;"
    if color:
        style += f" color: {theme.hex(color)};"
    label.setStyleSheet(style)
    return label


# ── 一份存档的卡片 ─────────────────────────────────────────────────────
class _SnapshotCard(QFrame):
    """左边「第几天」和季节/时段，右边保存时刻和多久以前；最新一份带「最新」标签。整张可点选。"""

    def __init__(self, snap: ss.Snapshot, latest: bool, on_pick):
        super().__init__()
        self.snap = snap
        self._on_pick = on_pick
        self._selected = False
        self.setObjectName("snapshotCard")
        self.setCursor(Qt.CursorShape.ArrowCursor if snap.damaged else Qt.CursorShape.PointingHandCursor)
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 9, 14, 9)
        row.setSpacing(12)

        left = QVBoxLayout()
        left.setSpacing(2)
        head = QHBoxLayout()
        head.setSpacing(8)
        self._day = _label(day_text(snap), "FONT_SIZE_MD", bold=True)
        head.addWidget(self._day)
        if latest:
            badge = _label(t("local.rollback_latest_tag"), "FONT_SIZE_XS", bold=True)
            badge.setStyleSheet(f"color: {theme.hex('ACCENT')}; border: 1px solid {theme.hex('ACCENT')}; "
                                "border-radius: 8px; padding: 0px 8px; background: transparent;")
            head.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addStretch(1)
        left.addLayout(head)
        sub = t("local.rollback_damaged") if snap.damaged else detail_text(snap)
        self._detail = _label(sub, "FONT_SIZE_SM", color="ERROR" if snap.damaged else "TEXT_MUTED")
        left.addWidget(self._detail)
        row.addLayout(left, 1)

        right = QVBoxLayout()
        right.setSpacing(2)
        self._time = _label(saved_time_text(snap.saved_at), "FONT_SIZE_BASE")
        self._time.setAlignment(Qt.AlignmentFlag.AlignRight)
        right.addWidget(self._time)
        self._ago = _label(ago_text(snap.saved_at), "FONT_SIZE_SM", color="TEXT_MUTED")
        self._ago.setAlignment(Qt.AlignmentFlag.AlignRight)
        right.addWidget(self._ago)
        row.addLayout(right)
        self.set_selected(False)

    def refresh_ago(self) -> None:
        self._ago.setText(ago_text(self.snap.saved_at))
        self._time.setText(saved_time_text(self.snap.saved_at))

    def set_selected(self, selected: bool) -> None:
        self._selected = selected
        if self.snap.damaged:
            border, background, title = theme.hex("CARD_BORDER"), "transparent", theme.hex("TEXT_MUTED")
        elif selected:
            border, background, title = theme.hex("PRIMARY"), theme.hex("PRIMARY_LIGHT"), theme.hex("ACCENT")
        else:
            border, background, title = theme.hex("CARD_BORDER"), theme.hex("CARD_BG"), theme.hex("HEADING")
        # 边框宽度固定 2px，选中只换颜色，切换时内容不跳动（与选项卡一致）
        self.setStyleSheet(f"QFrame#snapshotCard {{ border: 2px solid {border}; border-radius: 10px; "
                           f"background: {background}; }}")
        self._day.setStyleSheet(f"background: transparent; color: {title};")

    def mousePressEvent(self, event) -> None:
        if not self.snap.damaged and event.button() == Qt.MouseButton.LeftButton:
            self._on_pick(self.snap.slot)
        super().mousePressEvent(event)


# ── 窗口 ─────────────────────────────────────────────────────────────
MODE_ONLINE = "online"     # 主世界运行且就绪：发命令让专服回滚，先复制留底
MODE_OFFLINE = "offline"   # 所有世界都没在 DSTCamp 里运行：直接移动文件，下次开服生效
MODE_BUSY = "busy"         # 有世界正在启动/停止，或主世界还没就绪：先不让操作
MODE_SCHEDULED = "scheduled"  # 都没在运行，但崩溃/更新重启在排队、等令牌或恢复开服在倒计时：马上会开服，也不让操作
_BLOCKED_MODES = (MODE_BUSY, MODE_SCHEDULED)


def _offline_blocker(cluster) -> str:
    """停服操作前的系统检查（要查进程和端口，须在后台线程调用）：被别的程序运行着时返回提示文案的键。"""
    try:
        external = detect_external_shard_processes(cluster)
    except (OSError, ValueError, KeyError):
        external = {}
    if any(info.get("running") for info in external.values()):
        return "local.rollback_external_running"
    if getattr(cluster, "source", None) == SaveSource.LOCAL:
        try:
            if local_save_play_state(cluster) == LOCAL_SAVE_RUNNING:
                return "local.rollback_local_running"
        except Exception:
            pass
    return ""


class RollbackDialog(dialogs.Dialog):
    """服务器运行中：选中后让专服回滚（先复制要被删掉的快照留底）；停服时：直接把更新的快照移进留底。
    有能撤销的留底时显示「撤销上次回档」（只在停服时可用）。"""

    def __init__(self, page, cluster):
        # 用宽档：选中较早存档时的说明（第几天、保存时间、移走几份）要放在一行内，换行会把存档列表挤短
        super().__init__(page.window(), t("local.rollback_title"), "lg",
                         confirm_text=t("local.rollback_confirm_btn"))
        self.page, self.cluster = page, cluster
        self._shard = master_shard(cluster) or (cluster.shards[0] if cluster.shards else None)
        self._listing: ss.SnapshotList | None = None
        self._selected_slot: int | None = None
        self._cards: list[_SnapshotCard] = []
        self._mode = MODE_BUSY
        self._undo: ru.UndoSet | None = None
        self._working = False           # 后台正在移动文件或等专服回音
        self._nonce = ""
        self._waited_ms = 0
        self._pending_snap: ss.Snapshot | None = None
        self._pending_undo: ru.UndoSet | None = None

        self.body.addWidget(self.text_label(t("local.rollback_prompt"), size_key="FONT_SIZE_BASE"))
        self._mode_label = self.text_label("")
        self.body.addWidget(self._mode_label)
        if len(cluster.shards) > 1:
            self.body.addWidget(self.text_label(t("local.rollback_shards_hint"), muted=True))

        self._area = QScrollArea()
        self._area.setObjectName("snapshotArea")
        self._area.setWidgetResizable(True)
        self._area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        inner.setObjectName("snapshotInner")
        # 滚动区和内容显式透明，否则视口露出系统调色板的纯灰底
        self._area.viewport().setAutoFillBackground(False)
        self._area.setStyleSheet("#snapshotArea, #snapshotInner { background: transparent; border: none; }")
        self._rows = QVBoxLayout(inner)
        self._rows.setContentsMargins(0, 0, 4, 0)
        self._rows.setSpacing(6)
        self._area.setWidget(inner)
        self.body.addWidget(self._area, 1)

        # 说明文案都控制在一行内，切换选中时上面的存档列表才不会跟着变短变长
        self._summary = self.text_label("", size_key="FONT_SIZE_BASE")
        self.body.addWidget(self._summary)

        # 撤销上次回档：淡底圆角条，左边说明留底的是哪几份，右边按钮；没有可撤销的留底时整条隐藏
        self._undo_bar = QFrame()
        self._undo_bar.setObjectName("undoBar")
        self._undo_bar.setStyleSheet(f"QFrame#undoBar {{ background: {theme.hex('BG_SOFT')}; "
                                     f"border: 1px solid {theme.hex('CARD_BORDER')}; border-radius: 10px; }}")
        undo_row = QHBoxLayout(self._undo_bar)
        undo_row.setContentsMargins(12, 8, 10, 8)
        undo_row.setSpacing(10)
        self._undo_label = _label("", "FONT_SIZE_SM")
        self._undo_label.setWordWrap(True)
        undo_row.addWidget(self._undo_label, 1)
        self._undo_btn = dialogs.style_button(QPushButton(t("local.rollback_undo_btn")), "secondary")
        self._undo_btn.setFont(theme.font("FONT_SIZE_SM"))
        self._undo_btn.setAutoDefault(False)
        self._undo_btn.clicked.connect(self._on_undo)
        undo_row.addWidget(self._undo_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.body.addWidget(self._undo_bar)

        # 保留份数提示：一行淡色说明，右侧一个次要按钮去「服务器配置」改「最大快照数」。
        # 本地存档的这一项由游戏管理、那边只读，不给按钮
        limit_row = QHBoxLayout()
        limit_row.setSpacing(10)
        self._limit = self.text_label(t("local.rollback_limit_hint", n=max_snapshots(cluster)), muted=True)
        limit_row.addWidget(self._limit, 1)
        if cluster.source == SaveSource.SERVER:
            limit_btn = dialogs.style_button(QPushButton(t("local.rollback_limit_btn")), "secondary")
            limit_btn.setFont(theme.font("FONT_SIZE_SM"))
            limit_btn.setAutoDefault(False)
            limit_btn.clicked.connect(self._goto_limit)
            limit_row.addWidget(limit_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.body.addLayout(limit_row)

        self._confirm = self.add_buttons()

        self._reload()
        self._refresh_timer = QTimer(self, interval=_REFRESH_MS)
        self._refresh_timer.timeout.connect(self._refresh)
        self._refresh_timer.start()
        self._reply_timer = QTimer(self, interval=_POLL_MS)
        self._reply_timer.timeout.connect(self._poll_reply)

    # ── 状态 ────────────────────────────────────────────────────────────
    def _master_proc(self):
        if self._shard is None:
            return None
        return self.page.ctx.manager.get(self.cluster.path, self._shard.name)

    def _current_mode(self) -> str:
        proc = self._master_proc()
        if proc is not None and proc.status == ServerStatus.RUNNING and proc.world_ready:
            return MODE_ONLINE
        if self.page.ctx.running_shard_names(self.cluster):
            return MODE_BUSY
        return MODE_SCHEDULED if self._auto_start_pending() else MODE_OFFLINE

    def _auto_start_pending(self) -> bool:
        # 存档页也会打开本窗口，而无人值守的排队状态只在专服页上，统一从主窗口取专服页判断
        local = getattr(self.page.window(), "pages", {}).get("local")
        return bool(local is not None and local.auto_start_pending(self.cluster))

    def _sync_state(self) -> None:
        """按运行状态与留底刷新：状态说明、撤销条、确认按钮。"""
        self._mode = self._current_mode()
        key = {MODE_ONLINE: "local.rollback_mode_online", MODE_OFFLINE: "local.rollback_mode_offline",
               MODE_BUSY: "local.rollback_mode_busy", MODE_SCHEDULED: "local.rollback_mode_scheduled"}[self._mode]
        self._mode_label.setText(t(key))
        color = "WARNING" if self._mode in _BLOCKED_MODES else "TEXT_MUTED"
        self._mode_label.setStyleSheet(f"color: {theme.hex(color)};")

        self._undo = ru.latest_usable(self.cluster.path)
        self._undo_bar.setVisible(self._undo is not None)
        if self._undo is not None:
            undo = self._undo
            day = (t("local.rollback_day", day=undo.newest_day) if undo.newest_day is not None
                   else t("local.rollback_day_unknown"))
            text = t("local.rollback_undo_hint", day=day, time=saved_time_text(undo.newest_saved_at),
                     n=len(undo.world_slots) or 1)
            self._undo_label.setText(text)
            offline = self._mode == MODE_OFFLINE
            self._undo_btn.setEnabled(offline and not self._working)
            self._undo_btn.setToolTip("" if offline else t("local.rollback_undo_need_stop"))
        self._pick(self._selected_slot)

    # ── 列表 ────────────────────────────────────────────────────────────
    def _read(self) -> ss.SnapshotList | None:
        return ss.list_snapshots(self._shard.path) if self._shard is not None else None

    def _reload(self, listing: ss.SnapshotList | None = None) -> None:
        self._listing = listing if listing is not None else self._read()
        clear_layout(self._rows)
        self._cards = []
        snaps = self._listing.snapshots if self._listing else ()
        if not snaps:
            self._rows.addWidget(self.text_label(t("local.rollback_no_snapshots"), muted=True))
        for index, snap in enumerate(snaps):
            card = _SnapshotCard(snap, index == 0, self._pick)
            self._cards.append(card)
            self._rows.addWidget(card)
        self._rows.addStretch()
        usable = [s.slot for s in snaps if not s.damaged]
        if self._selected_slot not in usable:
            self._selected_slot = usable[0] if usable else None
        self._fit_list_height()
        self._sync_state()

    def _refresh(self) -> None:
        if self._working:  # 正在移动文件或等回音，别动列表
            return
        listing = self._read()
        old = self._listing
        if (listing is None) != (old is None) or (listing and old and (
                listing.session_id != old.session_id
                or [s.slot for s in listing.snapshots] != [s.slot for s in old.snapshots])):
            self._reload(listing)
            return
        for card in self._cards:
            card.refresh_ago()
        self._sync_state()

    def _fit_list_height(self) -> None:
        """列表高度正好放下最多 _VISIBLE_ROWS 份，更多的滚动；不留大片空白。"""
        if not self._cards:
            self._area.setFixedHeight(48)
            return
        shown = self._cards[:_VISIBLE_ROWS]
        height = sum(card.sizeHint().height() for card in shown) + self._rows.spacing() * (len(shown) - 1)
        self._area.setFixedHeight(height + 2)

    def _pick(self, slot: int | None) -> None:
        self._selected_slot = slot
        for card in self._cards:
            card.set_selected(card.snap.slot == slot)
        snap = self._selected()
        newer = ss.newer_count(self._listing, snap.slot) if snap is not None else 0
        # 停服时选中的就是最新一份：什么都不用做
        nothing_to_do = self._mode == MODE_OFFLINE and newer == 0
        self._confirm.setEnabled(snap is not None and self._mode not in _BLOCKED_MODES and not self._working
                                 and not nothing_to_do)
        if snap is None:
            self._summary.setText("")
        elif newer == 0:
            self._summary.setText(t("local.rollback_summary_current" if self._mode == MODE_OFFLINE
                                    else "local.rollback_summary_latest"))
        else:
            self._summary.setText(t("local.rollback_summary", day=day_text(snap),
                                    time=saved_time_text(snap.saved_at), n=newer))

    def _selected(self) -> ss.Snapshot | None:
        if self._listing is None:
            return None
        return next((s for s in self._listing.snapshots if s.slot == self._selected_slot), None)

    def _goto_limit(self) -> None:
        self.reject()
        window = self.page.window()
        self.page.ctx.goto_tab("server")
        server_page = getattr(window, "pages", {}).get("server")
        if server_page is not None:
            server_page.locate_cluster_field("MISC", "max_snapshots", t("local.rollback_limit_locate"))

    def _set_working(self, working: bool) -> None:
        self._working = working
        self._confirm.setText(t("local.rollback_sending") if working else t("local.rollback_confirm_btn"))
        self._sync_state()

    # ── 回档 ────────────────────────────────────────────────────────────
    def accept_if_valid(self) -> None:
        snap = self._selected()
        if snap is None or self._listing is None or self._working:
            return
        self._sync_state()
        if self._mode in _BLOCKED_MODES:
            return
        newer = ss.newer_count(self._listing, snap.slot)
        key = "local.rollback_confirm_latest" if newer == 0 else "local.rollback_confirm"
        if not dialogs.ask_yes_no(self, t("local.rollback_title"),
                                  t(key, day=day_text(snap), time=saved_time_text(snap.saved_at)), danger=True):
            return
        self._sync_state()  # 确认框开着时状态可能变了（世界被拉起、自动重启排上队）
        if self._mode in _BLOCKED_MODES:
            dialogs.show_warning(self, t("local.rollback_title"), self._mode_label.text())
            return
        if self._mode == MODE_ONLINE:
            self._rollback_online(snap, newer)
        else:
            self._rollback_offline(snap)

    def _rollback_online(self, snap: ss.Snapshot, newer: int) -> None:
        listing, cluster_path = self._listing, self.cluster.path
        self._set_working(True)

        def copied(undo: ru.UndoSet | None) -> None:
            proc = self._master_proc()
            ready = proc is not None and proc.status == ServerStatus.RUNNING and proc.world_ready
            nonce = secrets.token_hex(4)
            if not ready or not proc.send_command(ss.rollback_command(nonce, listing, snap.slot)):
                if undo is not None:
                    ru.discard(undo)
                self._set_working(False)
                dialogs.show_warning(self, t("local.rollback_title"), t("local.rollback_none_running"))
                return
            self._nonce, self._waited_ms = nonce, 0
            self._pending_snap, self._pending_undo = snap, undo
            self._reply_timer.start()

        def failed(exc: Exception) -> None:
            self._set_working(False)
            dialogs.show_error(self, t("local.rollback_title"), t("local.rollback_failed", error=str(exc)), exc=exc)

        # 专服回滚会删掉比目标新的快照：先复制一份留底（回到最新一份时不删文件，不用留）；
        # 更早留底的清理等专服确认执行后再做，命令没发出去时不白白删掉最老的一份
        run_async(lambda: ru.save_newer(cluster_path, snap.slot, move=False, prune=False) if newer else None,
                  copied, failed)

    def _poll_reply(self) -> None:
        self._waited_ms += _POLL_MS
        proc = self._master_proc()
        reply = None
        if proc is not None:
            try:
                reply = ss.parse_rollback_reply(proc.recent_log_lines, self._nonce)
            except RuntimeError:  # 读线程正在追加，下一轮再读
                return
        if reply is None and self._waited_ms < _REPLY_TIMEOUT_MS:
            return
        self._reply_timer.stop()
        self._nonce = ""
        snap, undo = self._pending_snap, self._pending_undo
        self._pending_undo = None
        if undo is not None and (reply is None or reply.status == ss.REPLY_OK):
            # 已执行或不确定是否执行（留底保留）：这时再清理更早的留底
            cluster_path = self.cluster.path
            run_async(lambda: ru.prune_sets(cluster_path), lambda _r: None, lambda _exc: None)
        if reply is not None and reply.status == ss.REPLY_OK:
            self._working = False
            self.accept()
            dialogs.show_info(self.page.window(), t("local.rollback_title"), t(
                "local.rollback_sent", day=day_text(snap), time=saved_time_text(snap.saved_at)))
            return
        # 专服明确拒绝了：快照没被删，留底作废。没有回音时不确定是否已执行，留底保留
        if reply is not None and undo is not None:
            ru.discard(undo)
        self._set_working(False)
        if reply is not None and reply.status == ss.REPLY_STALE:
            self._reload()
            dialogs.show_warning(self, t("local.rollback_title"), t("local.rollback_stale"))
            return
        dialogs.show_warning(self, t("local.rollback_title"), t("local.rollback_no_reply"))

    def _rollback_offline(self, snap: ss.Snapshot) -> None:
        cluster, title = self.cluster, t("local.rollback_title")
        self._set_working(True)

        def work():
            blocker = _offline_blocker(cluster)
            if blocker:
                return blocker
            ru.rollback_offline(cluster.path, snap.slot)
            return ""

        def done(blocker: str) -> None:
            self._set_working(False)
            if blocker:
                dialogs.show_warning(self, title, t(blocker))
                return
            self.accept()
            dialogs.show_info(self.page.window(), title, t(
                "local.rollback_offline_done", day=day_text(snap), time=saved_time_text(snap.saved_at)))

        def failed(exc: Exception) -> None:
            self._set_working(False)
            self._reload()
            dialogs.show_error(self, title, t("local.rollback_failed", error=str(exc)), exc=exc)

        run_async(work, done, failed)

    # ── 撤销 ────────────────────────────────────────────────────────────
    def _on_undo(self) -> None:
        undo = self._undo
        if undo is None or self._working:
            return
        self._sync_state()
        if self._mode != MODE_OFFLINE:
            if self._mode in _BLOCKED_MODES:
                dialogs.show_warning(self, t("local.rollback_undo_btn"), self._mode_label.text())
            return
        title = t("local.rollback_undo_btn")
        day = (t("local.rollback_day", day=undo.newest_day) if undo.newest_day is not None
               else t("local.rollback_day_unknown"))
        when = saved_time_text(undo.newest_saved_at)
        if not dialogs.ask_yes_no(self, title, t("local.rollback_undo_confirm", day=day, time=when), danger=True):
            return
        self._sync_state()  # 确认框开着时状态可能变了
        if self._mode != MODE_OFFLINE:
            if self._mode in _BLOCKED_MODES:
                dialogs.show_warning(self, title, self._mode_label.text())
            return
        cluster = self.cluster
        self._set_working(True)

        def work():
            blocker = _offline_blocker(cluster)
            if blocker:
                return blocker
            current = ru.latest_usable(cluster.path)
            if current is None or current.path != undo.path:
                raise RuntimeError(t("local.rollback_undo_gone"))
            ru.restore(cluster.path, current)
            return ""

        def done(blocker: str) -> None:
            self._set_working(False)
            if blocker:
                dialogs.show_warning(self, title, t(blocker))
                return
            self._reload()
            dialogs.show_info(self, title, t("local.rollback_undo_done", day=day, time=when))

        def failed(exc: Exception) -> None:
            self._set_working(False)
            self._reload()
            dialogs.show_error(self, title, t("local.rollback_undo_failed", error=str(exc)), exc=exc)

        run_async(work, done, failed)

    def reject(self) -> None:
        if self._working:  # 正在移动文件：等做完再关，免得回调落到已关闭的窗口上
            return
        super().reject()

    def done(self, result: int) -> None:
        self._refresh_timer.stop()
        self._reply_timer.stop()
        super().done(result)
