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

from dstools.features.local_service import save_snapshots as ss
from dstools.features.local_service.dedicated_server import ServerStatus
from dstools.features.local_service.shard_helpers import max_snapshots
from dstools.i18n import t
from dstools.qt import dialogs
from dstools.qt.theme import theme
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
class RollbackDialog(dialogs.Dialog):
    def __init__(self, page, cluster):
        super().__init__(page.window(), t("local.rollback_title"), "md",
                         confirm_text=t("local.rollback_confirm_btn"))
        self.page, self.cluster = page, cluster
        self._shard = master_shard(cluster) or (cluster.shards[0] if cluster.shards else None)
        self._listing: ss.SnapshotList | None = None
        self._selected_slot: int | None = None
        self._cards: list[_SnapshotCard] = []
        self._nonce = ""
        self._waited_ms = 0
        self._pending_snap: ss.Snapshot | None = None

        self.body.addWidget(self.text_label(t("local.rollback_prompt"), size_key="FONT_SIZE_BASE"))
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

        self._summary = self.text_label("", size_key="FONT_SIZE_BASE")
        self.body.addWidget(self._summary)

        # 保留份数提示：一行淡色说明，右侧一个次要按钮去「服务器配置」调大
        limit_row = QHBoxLayout()
        limit_row.setSpacing(10)
        self._limit = self.text_label(t("local.rollback_limit_hint", n=max_snapshots(cluster)), muted=True)
        limit_row.addWidget(self._limit, 1)
        limit_btn = dialogs.style_button(QPushButton(t("local.rollback_limit_btn")), "secondary")
        limit_btn.setFont(theme.font("FONT_SIZE_SM"))
        limit_btn.setAutoDefault(False)
        limit_btn.clicked.connect(self._goto_limit)
        limit_row.addWidget(limit_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.body.addLayout(limit_row)

        self._confirm = self.add_buttons()

        self._reload()
        self._refresh_timer = QTimer(self, interval=_REFRESH_MS)
        self._refresh_timer.timeout.connect(self._reload_if_changed)
        self._refresh_timer.start()
        self._reply_timer = QTimer(self, interval=_POLL_MS)
        self._reply_timer.timeout.connect(self._poll_reply)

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
        self._pick(self._selected_slot)
        self._fit_list_height()

    def _reload_if_changed(self) -> None:
        if self._nonce:  # 正在等回档结果，别动列表
            return
        listing = self._read()
        old = self._listing
        if (listing is None) != (old is None) or (listing and old and (
                listing.session_id != old.session_id
                or [s.slot for s in listing.snapshots] != [s.slot for s in old.snapshots])):
            self._reload(listing)
        else:
            for card in self._cards:
                card.refresh_ago()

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
        self._confirm.setEnabled(snap is not None and not self._nonce)
        if snap is None:
            self._summary.setText("")
            return
        newer = ss.newer_count(self._listing, snap.slot)
        self._summary.setText(t("local.rollback_summary_latest") if newer == 0 else t(
            "local.rollback_summary", day=day_text(snap), time=saved_time_text(snap.saved_at), n=newer))

    def _selected(self) -> ss.Snapshot | None:
        if self._listing is None:
            return None
        return next((s for s in self._listing.snapshots if s.slot == self._selected_slot), None)

    def _goto_limit(self) -> None:
        self.reject()
        self.page.ctx.goto_tab("server")

    # ── 回档 ────────────────────────────────────────────────────────────
    def _master_proc(self):
        if self._shard is None:
            return None
        proc = self.page.ctx.manager.get(self.cluster.path, self._shard.name)
        ready = proc is not None and proc.status == ServerStatus.RUNNING and proc.world_ready
        return proc if ready else None

    def accept_if_valid(self) -> None:
        snap = self._selected()
        if snap is None or self._listing is None:
            return
        if not dialogs.ask_yes_no(self, t("local.rollback_title"), t(
                "local.rollback_confirm", day=day_text(snap), time=saved_time_text(snap.saved_at)), danger=True):
            return
        proc = self._master_proc()
        if proc is None:
            dialogs.show_warning(self, t("local.rollback_title"), t("local.rollback_none_running"))
            return
        nonce = secrets.token_hex(4)
        if not proc.send_command(ss.rollback_command(nonce, self._listing, snap.slot)):
            dialogs.show_warning(self, t("local.rollback_title"), t("local.rollback_none_running"))
            return
        self._nonce, self._waited_ms, self._pending_snap = nonce, 0, snap
        self._confirm.setEnabled(False)
        self._confirm.setText(t("local.rollback_sending"))
        self._reply_timer.start()

    def _poll_reply(self) -> None:
        self._waited_ms += _POLL_MS
        proc = self.page.ctx.manager.get(self.cluster.path, self._shard.name) if self._shard else None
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
        self._confirm.setText(t("local.rollback_confirm_btn"))
        snap = self._pending_snap
        if reply is not None and reply.status == ss.REPLY_OK:
            self.accept()
            dialogs.show_info(self.page.window(), t("local.rollback_title"), t(
                "local.rollback_sent", day=day_text(snap), time=saved_time_text(snap.saved_at)))
            return
        if reply is not None and reply.status == ss.REPLY_STALE:
            self._reload()
            dialogs.show_warning(self, t("local.rollback_title"), t("local.rollback_stale"))
            return
        self._pick(self._selected_slot)
        dialogs.show_warning(self, t("local.rollback_title"), t("local.rollback_no_reply"))

    def done(self, result: int) -> None:
        self._refresh_timer.stop()
        self._reply_timer.stop()
        super().done(result)
