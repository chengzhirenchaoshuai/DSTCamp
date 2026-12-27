"""存档信息页：存档概况（右侧是本页全部操作按钮）→ 世界选择与该世界的天数、份数 → 玩家角色状态。

取数在后台线程（features/save_browser/view_data.py），连续切换时用"代数"丢弃过期结果。
"""

import logging
import os
import zipfile

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QGuiApplication, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QVBoxLayout,
    QWidget, QWidgetAction,
)

from dstools.features.local_service.backup_manager import (
    create_backup, list_backups, restore_backup, shards_missing_from_backup,
)
from dstools.features.local_service.dedicated_server import detect_external_shard_processes
from dstools.features.local_service.local_save_diagnostics import running_inside_client
from dstools.features.save_browser import view_data
from dstools.shared.cluster_names import validate_cluster_folder_name
from dstools.features.save_browser.cluster_copy import (
    LOCAL_COPY_BAD_SHARDS, MAX_LOCAL_SLOT, copy_local_cluster_to_server, copy_server_cluster_to_local,
    local_cluster_dir, local_copy_blocker, next_local_slot, suggest_new_cluster_name,
)
from dstools.features.save_browser.save_bundle import create_save_bundle, default_save_bundle_output_dir
from dstools.features.save_browser.save_delete import recycle_cluster_dir
from dstools.features.save_browser import initial_map, session_switch
from dstools.features.save_browser.world_reset import (
    master_shard_dir_name, reset_worlds, shards_with_sessions, shards_without_initial_map,
)
from dstools.features.mod.legacy_v1 import is_dst_client_running
from dstools.features.mod.shardindex import LOCAL_SAVE_OPEN, ShardIndexError, local_save_play_state
from dstools.i18n import t
from dstools.models import SaveSource
from dstools.qt import dialogs
from dstools.qt.option_cards import OptionCard, OptionCardsDialog
from dstools.qt.tunnel.lan_mapping_guard import mapping_method_names
from dstools.qt.pages.base import Page
from dstools.qt.server.rollback_dialog import RollbackDialog
from dstools.qt.theme import theme
from dstools.qt.threads import run_async, run_async_with_log
from dstools.qt.widgets import Card, FrostedMenu, MenuTextItem, ShardSelector, clear_layout
from dstools.shared.shard_roles import master_shard_name
from dstools.shared.app_settings import set_player_note
from dstools.shared.clipboard import copy_file_to_clipboard

AVATAR_SIZE = 72


class _ResetWorldsDialog(OptionCardsDialog):
    """离线重置世界：勾选要重置的世界（默认全选），再二选一：生成新地图 / 保留原来的地图。

    只有从世界能单独重置（已实测）；勾上主世界就是全部重置（同官方 c_regenerateworld 连带其它世界），
    此时其它世界跟着勾上且不能取消，单独重置主世界没有实测过。
    勾选的世界都留有初始快照才能保留地图，否则那张卡片不可选并说明缺哪几个。"""

    _WORLDS_PER_ROW = 3

    def __init__(self, parent, cluster_name: str, shards: list[str], master: str,
                 no_map: list[str]):
        super().__init__(parent, t("save.reset_world_title"), "md", t("save.reset_world_confirm_btn"))
        self._master = master
        self._no_map = no_map
        self._checks: list[tuple[str, QCheckBox]] = []
        single = len(shards) == 1
        self.body.addWidget(self.heading_label(
            t("save.reset_world_single_heading", name=cluster_name, shard=shards[0]) if single
            else t("save.reset_world_pick_heading", name=cluster_name)))
        grid = QGridLayout()
        grid.setHorizontalSpacing(20)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(self._WORLDS_PER_ROW, 1)
        for index, name in enumerate(sorted(shards, key=lambda n: n != master)):  # 主世界排第一，其余保持原顺序
            check = QCheckBox(t("world.shard_master_label", name=name) if name == master else name, self)
            check.setFont(theme.font("FONT_SIZE_BASE"))
            check.setChecked(True)
            check.toggled.connect(self._sync)
            self._checks.append((name, check))
            if single:
                check.hide()  # 只有一个世界没得选，标题已写明是哪个
            else:
                grid.addWidget(check, *divmod(index, self._WORLDS_PER_ROW))
        self._scope_hint = self.text_label("", muted=True)
        if single:
            self._scope_hint.hide()
        else:
            self.body.addLayout(grid)
        self.body.addWidget(self._scope_hint)

        self._keep_card = OptionCard(t("save.reset_world_keep_map"), t("save.reset_world_keep_map_points"),
                                     recommended=False)
        self._add_cards([
            (False, OptionCard(t("save.reset_world_new_map"), t("save.reset_world_new_map_points"),
                               recommended=False)),
            (True, self._keep_card),
        ], False)
        wiped = self.error_label()
        wiped.setText(t("save.reset_world_wiped"))
        self.body.addWidget(wiped)
        self.body.addWidget(self.text_label(t("save.reset_world_kept"), muted=True))
        self._confirm = self.add_buttons()
        dialogs.style_button(self._confirm, "danger")
        self._sync()

    def _sync(self) -> None:
        master_checked = any(name == self._master and check.isChecked() for name, check in self._checks)
        for name, check in self._checks:
            if name != self._master:
                if master_checked and not check.isChecked():
                    check.blockSignals(True)
                    check.setChecked(True)
                    check.blockSignals(False)
                check.setEnabled(not master_checked)
        selected = self.selected()
        self._scope_hint.setText(t("save.reset_world_scope_all" if master_checked
                                   else "save.reset_world_scope_part" if selected else "save.reset_world_scope_none"))
        self._confirm.setEnabled(bool(selected))
        missing = [name for name in selected if name in self._no_map]
        if not selected:
            blocked = t("save.reset_world_scope_none")
        elif missing:
            blocked = t("save.reset_world_keep_map_missing", shards="、".join(missing))
        else:
            blocked = ""
        self._keep_card.set_blocked(blocked)
        if blocked:
            self._cards[False].radio.setChecked(True)
        self._restyle_cards()
        if self.isVisible():  # 说明文字行数变了，高度跟着收放；先让嵌套布局按新文字重算，否则高度晚一步
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self._fit_height()

    def selected(self) -> list[str]:
        return [name for name, check in self._checks if check.isChecked()]

    def keep_map(self) -> bool:
        return self._selected()


def _label(text: str = "", size_key: str = "FONT_SIZE_XS", bold: bool = False, muted: bool = True) -> QLabel:
    label = QLabel(text)
    label.setFont(theme.font(size_key, bold))
    label.setProperty("muted", muted)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


class SaveInfoPage(Page):
    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        self._generation = 0
        self._shard = ""
        self._player_count: int | None = None  # 当前世界的玩家数，没取到时标题不带数字

        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 12, 24, 12)
        # 外层边框内部全透明，跟其它主页签统一；概况卡片和每行玩家卡片是内容级的 Card，各自保留底色。
        card = Card(radius=15, alpha=0, border=True)
        outer.addWidget(card)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(22, 14, 22, 14)
        layout.setSpacing(8)

        # ── 概况：左边存档名、要点和路径；右边是这页的全部操作，常用的在前，有后果的放最右
        self._overview = Card(radius=14, alpha=128, fill_key="CARD_BG_ALT")
        overview_row = QHBoxLayout(self._overview)
        overview_row.setContentsMargins(16, 10, 14, 10)
        overview_row.setSpacing(8)
        overview_text = QVBoxLayout()
        overview_text.setSpacing(2)
        self._name_label = _label(size_key="FONT_SIZE_MD", bold=True, muted=False)
        self._detail_label = _label(size_key="FONT_SIZE_SM")
        self._path_label = _label()
        for label in (self._name_label, self._detail_label, self._path_label):
            label.setWordWrap(True)  # 窄窗口、大字号放不下时折行，不被右侧按钮挤掉一截
            overview_text.addWidget(label)
        overview_row.addLayout(overview_text, 1)

        # 本地存档才有"复制为服务器存档"，它是这块唯一的实心主按钮
        self._copy_to_server = QPushButton()
        self._copy_to_server.clicked.connect(self._on_copy_to_server)
        # 服务器存档在同一位置是"复制为本地存档"，不是这页的主要操作，用次要样式
        self._copy_to_local = dialogs.style_button(QPushButton(), "secondary")
        self._copy_to_local.clicked.connect(self._on_copy_to_local)
        # "备份"下拉：立即备份 / 查看备份 / 备份策略。展开菜单用假透明底；按钮和菜单取两者
        # 自然宽度的较大值、两边设成同宽（见 _sync_manage_width），菜单文字不被挤占。
        self._manage_button = dialogs.style_button(QPushButton(), "secondary")
        self._manage_menu = FrostedMenu(self._manage_button)
        # 菜单项文字居中：QMenu 原生菜单项改不了对齐，用自绘的 MenuTextItem。
        self._backup_now_item = MenuTextItem(self._manage_menu, "", self._on_backup_now)
        self._restore_item = MenuTextItem(self._manage_menu, "", self._on_restore)
        self._backup_policy_item = MenuTextItem(self._manage_menu, "", self._on_backup_policy)
        for item in (self._backup_now_item, self._restore_item, self._backup_policy_item):
            action = QWidgetAction(self._manage_menu)
            action.setDefaultWidget(item)
            self._manage_menu.addAction(action)
        self._manage_button.setMenu(self._manage_menu)
        # 回档：回到游戏自己保留的较早存档（快照）；运行中、停服都能用，回档前的存档会留底、可撤销
        self._rollback_button = dialogs.style_button(QPushButton(), "secondary", risky=True)
        self._rollback_button.clicked.connect(self._on_rollback)
        self._bundle_button = dialogs.style_button(QPushButton(), "secondary")
        self._bundle_button.clicked.connect(self._on_bundle)
        self._bundle_running = False
        self._log_dialog = None  # 复制存档的日志窗口，保持引用避免被回收
        # 重置世界、删除存档有后果，用次要样式、悬停显出红色
        self._reset_button = dialogs.style_button(QPushButton(), "secondary", risky=True)
        self._reset_button.clicked.connect(self._on_reset_world)
        self._reset_running = False
        self._delete_button = dialogs.style_button(QPushButton(), "secondary", risky=True)
        self._delete_button.clicked.connect(self._on_delete)
        self._delete_running = False
        for button in (self._copy_to_server, self._copy_to_local, self._manage_button, self._rollback_button, self._bundle_button,
                       self._reset_button, self._delete_button):
            overview_row.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self._overview)

        # ── 世界：选一个世界，下面是它的天数、份数、大小和 Mod 数；有没在用的旧世界时提示并可切回
        layout.addSpacing(4)
        shard_row = QHBoxLayout()
        shard_row.setSpacing(10)
        self._shard_label = _label(size_key="FONT_SIZE_BASE", bold=True, muted=False)
        self._shard_combo = ShardSelector()
        self._shard_combo.combo.setMinimumWidth(180)
        self._shard_combo.activated.connect(self._on_shard_picked)
        shard_row.addWidget(self._shard_label)
        shard_row.addWidget(self._shard_combo)
        shard_row.addStretch()
        layout.addLayout(shard_row)

        self._world_summary = _label(size_key="FONT_SIZE_SM", muted=False)  # 悬停显示会话 ID，排查时用
        self._world_stats = _label()
        layout.addWidget(self._world_summary)
        layout.addWidget(self._world_stats)
        extra_row = QHBoxLayout()
        self._extra_label = _label()
        self._extra_label.setVisible(False)
        extra_row.addWidget(self._extra_label)
        self._switch_button = dialogs.style_button(QPushButton(), "secondary")
        self._switch_button.clicked.connect(self._on_switch_session)
        self._switch_button.setVisible(False)
        self._switch_running = False
        extra_row.addWidget(self._switch_button)
        extra_row.addStretch()
        layout.addLayout(extra_row)
        self._style_extra_label()

        # ── 玩家
        layout.addSpacing(4)
        self._players_title = _label(size_key="FONT_SIZE_BASE", bold=True, muted=False)
        layout.addWidget(self._players_title)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.viewport().setAutoFillBackground(False)
        self._rows = QWidget()
        self._rows_layout = QVBoxLayout(self._rows)
        self._rows_layout.setContentsMargins(0, 0, 6, 0)
        self._rows_layout.setSpacing(6)
        self._rows_layout.addStretch()
        self._scroll.setWidget(self._rows)
        self._rows.setAutoFillBackground(False)
        layout.addWidget(self._scroll, 1)

        theme.changed.connect(self._on_theme_changed)
        self.retranslate()

    # ── 文案 ────────────────────────────────────────────────────────────
    def retranslate(self) -> None:
        self._shard_label.setText(t("save.shard"))
        self._sync_players_title()
        self._delete_button.setText(t("save.delete_busy") if self._delete_running else t("save.delete_btn"))
        self._reset_button.setText(t("save.reset_world_busy") if self._reset_running else t("save.reset_world_btn"))
        self._reset_button.setToolTip(t("save.reset_world_hover"))
        self._switch_button.setText(t("save.switch_session_busy") if self._switch_running else t("save.switch_session_btn"))
        self._switch_button.setToolTip(t("save.switch_session_hover"))
        self._copy_to_server.setText(t("save.copy_to_server"))
        self._copy_to_local.setText(t("save.copy_to_local"))
        self._bundle_button.setText(t("save.bundle_running") if self._bundle_running else t("save.bundle_btn"))
        self._bundle_button.setToolTip(t("save.bundle_hover"))
        self._rollback_button.setText(t("local.rollback_btn"))
        self._manage_button.setText(t("save.backup_management"))
        self._backup_now_item.setText(t("save.backup_now"))
        self._restore_item.setText(t("save.backup_list_title"))
        self._backup_policy_item.setText(t("save.backup_policy_btn"))
        self._sync_manage_width()

    def _sync_players_title(self) -> None:
        self._players_title.setText(t("save.players_section") if self._player_count is None
                                    else t("save.players_count", count=self._player_count))

    def _style_extra_label(self) -> None:
        # 旧世界/索引异常的提示用警告色，主题切换时重设
        self._extra_label.setStyleSheet(f"color: {theme.hex('WARNING')};")

    def _sync_manage_width(self) -> None:
        self._manage_button.setMinimumWidth(0)
        self._manage_button.setMaximumWidth(16777215)
        self._manage_menu.setMinimumWidth(0)
        self._manage_menu.setMaximumWidth(16777215)
        width = max(self._manage_button.sizeHint().width(), self._manage_menu.sizeHint().width())
        self._manage_button.setFixedWidth(width)
        self._manage_menu.setFixedWidth(width)

    def _on_theme_changed(self) -> None:
        # 字体样式/字号可能变了：整页重新取数重建，颜色由 QSS/自绘控件自己跟随
        self._sync_manage_width()
        self._style_extra_label()
        if self.isVisible():
            self.load()
        else:
            self.stale = True

    # ── 加载 ────────────────────────────────────────────────────────────
    def on_cluster_changed(self, cluster) -> None:
        self._generation += 1
        self._shard_combo.blockSignals(True)
        if cluster is not None:
            self._shard_combo.set_shards(view_data.shard_names(cluster), master_shard_name(cluster))
            self._shard = view_data.default_shard_name(cluster, self._shard)
            self._shard_combo.set_current_shard(self._shard)
        else:
            self._shard_combo.set_shards([])
            self._shard = ""
        self._shard_combo.blockSignals(False)
        self._overview.setVisible(cluster is not None)
        has_cluster = cluster is not None
        self._bundle_button.setEnabled(has_cluster and not self._bundle_running)
        self._manage_button.setEnabled(has_cluster)
        self._rollback_button.setEnabled(has_cluster and bool(cluster.shards))
        # 本地存档显示"复制为服务器存档"，服务器存档显示"复制为本地存档"
        self._copy_to_server.setVisible(has_cluster and cluster.source == SaveSource.LOCAL)
        self._copy_to_local.setVisible(has_cluster and cluster.source == SaveSource.SERVER)
        self._load_overview(cluster)
        self._load_session(cluster)

    def _on_shard_picked(self, _index: int) -> None:
        self._shard = self._shard_combo.shard_name()
        self._generation += 1
        self._load_session(self.ctx.selected_cluster())

    def _load_overview(self, cluster) -> None:
        if cluster is None:
            return
        generation = self._generation
        self._name_label.setText(t("save.loading"))
        self._detail_label.setText("")
        self._path_label.setText("")
        self._delete_button.setEnabled(not self._delete_running)
        self._reset_button.setEnabled(not self._reset_running)

        def done(overview: view_data.ClusterOverview) -> None:
            if generation != self._generation:
                return
            self._name_label.setText(overview.cluster_name)
            # cluster.ini 里游戏模式可能留空，空的那项不显示
            parts = [t("save.kind_server" if overview.is_server else "save.kind_local"), overview.game_mode.strip(),
                     t("save.overview_players", n=overview.max_players),
                     t("save.overview_shards", n=overview.shard_count)]
            self._detail_label.setText(" · ".join(part for part in parts if part))
            self._path_label.setText(str(overview.path))

        run_async(lambda: view_data.load_cluster_overview(cluster), done, self._show_error)
        # 顺便留存初始快照：在游戏里自己开的存档和以前的存档不经过专服启动，靠这里补上，已被清掉的到备份里找
        paths = [shard.path for shard in cluster.shards]
        run_async(lambda: [initial_map.capture_or_recover(path) for path in paths], lambda _saved: None,
                  lambda exc: logging.getLogger(__name__).warning("留存初始地图失败：%s", exc))

    def _reset_world_info(self, summary: str = "") -> None:
        """清空世界信息区，只在第一行显示 summary（加载中、没有存档、出错原因）。"""
        self._world_summary.setText(summary)
        self._world_summary.setToolTip("")
        self._world_stats.setText("")
        self._world_stats.setVisible(False)
        self._extra_label.setVisible(False)
        self._switch_button.setVisible(False)

    def _load_session(self, cluster) -> None:
        generation = self._generation
        self._clear_rows()
        self._player_count = None
        self._sync_players_title()
        if cluster is None or not self._shard:
            self._reset_world_info(t("save.no_saves"))
            return
        self._reset_world_info(t("save.loading"))
        self._add_row_message(t("save.loading"))
        shard = self._shard

        def done(session: view_data.SessionView | None) -> None:
            if generation != self._generation:
                return
            self._clear_rows()
            if session is None:
                self._reset_world_info(t("save.no_saves"))
                self._add_row_message(t("save.no_players"))
                return
            self._reset_world_info(session.summary)
            self._world_summary.setToolTip(t("save.session_id_hover", id=session.session_id))
            self._world_stats.setText(t("save.shard_stats", slots=session.slot_count,
                                        size=f"{session.size_mb:.1f}", mods=session.mod_count))
            self._world_stats.setVisible(True)
            extra = (t("save.no_active_session") if not session.active
                     else t("save.extra_sessions", count=session.extra_sessions) if session.extra_sessions > 0
                     else "")
            self._extra_label.setText(extra)
            self._extra_label.setVisible(bool(extra))
            self._switch_button.setVisible(session.extra_sessions > 0)
            self._player_count = len(session.players)
            self._sync_players_title()
            if not session.players:
                self._add_row_message(t("save.no_players"))
            for player in session.players:
                self._add_player_row(player)

        run_async(lambda: view_data.load_session_view(cluster, shard), done, self._show_error)

    def _show_error(self, exc: Exception) -> None:
        self._clear_rows()
        self._reset_world_info(str(exc))

    # ── 控件 ────────────────────────────────────────────────────────────
    def _clear_rows(self) -> None:
        clear_layout(self._rows_layout, keep_last=1)  # 最后一项是撑开底部的 stretch

    def _add_row_message(self, text: str) -> None:
        label = _label(text, size_key="FONT_SIZE_BASE")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setContentsMargins(0, 10, 0, 10)
        self._rows_layout.insertWidget(self._rows_layout.count() - 1, label)

    def _add_player_row(self, player: view_data.PlayerView) -> None:
        row = Card(radius=14, alpha=128, fill_key="CARD_BG_ALT")
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(12, 8, 12, 8)
        row_layout.setSpacing(10)

        avatar = QLabel()
        avatar.setFixedSize(AVATAR_SIZE, AVATAR_SIZE)
        avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if player.icon_path:
            pixmap = QPixmap(str(player.icon_path))
            if not pixmap.isNull():
                # 按物理像素缩放并设置像素比，避免 Qt 二次放大；只有约 60px 的小头像可用时不放大，按原尺寸显示
                dpr = self.devicePixelRatioF()
                box = round(AVATAR_SIZE * dpr)
                if pixmap.width() > box or pixmap.height() > box:
                    pixmap = pixmap.scaled(box, box, Qt.AspectRatioMode.KeepAspectRatio,
                                           Qt.TransformationMode.SmoothTransformation)
                    pixmap.setDevicePixelRatio(dpr)
                avatar.setPixmap(pixmap)
        row_layout.addWidget(avatar)

        # 中间三行：昵称（查不到时用角色名）+ 角色名小标签 → 四项状态 → 上线记录与各种 ID（小字淡色）
        body = QVBoxLayout()
        body.setSpacing(3)
        account_id, nickname = player.identity or ("", "")
        if player.parse_error:
            # 这个世界里没有可读的角色存档（如角色此刻在另一个世界），只能认出是谁
            tag = t("save.player_no_character")
        else:
            tag = player.character_name if nickname else ""
        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        name_row.addWidget(_label(nickname or (player.player_id if player.parse_error else player.character_name),
                                  size_key="FONT_SIZE_BASE", bold=True, muted=False))
        if tag:
            name_row.addWidget(_label(tag, size_key="FONT_SIZE_SM"), 0, Qt.AlignmentFlag.AlignBottom)
        name_row.addStretch()
        body.addLayout(name_row)

        if not player.parse_error:
            def fmt(value):
                return "?" if value is None else (f"{value:.0f}" if isinstance(value, float) else str(value))
            stats = [(t("save.stat_health"), fmt(player.health)), (t("save.stat_sanity"), fmt(player.sanity)),
                     (t("save.stat_hunger"), fmt(player.hunger)),
                     (t("save.stat_temperature"), fmt(player.temperature) + ("°" if player.temperature is not None
                                                                            else ""))]
            body.addWidget(_label("  ·  ".join(f"{name} {value}" for name, value in stats),
                                  size_key="FONT_SIZE_SM", muted=False))

        meta = []
        if player.connection_times:
            meta.append(t("save.player_connection_fragment",
                          last=player.connection_times[-1], count=len(player.connection_times)))
        meta.append(t("save.player_identity_fragment", id=account_id or t("save.player_pending")))
        meta.append(t("save.player_id_fragment", id=player.player_id))
        body.addWidget(_label("  ·  ".join(meta)))
        row_layout.addLayout(body, 1)

        # 右侧：备注框（按玩家标识全局存一份，所有存档通用）和打开角色存档所在文件夹
        note = QLineEdit(player.note)
        note.setPlaceholderText(t("save.player_note_label"))
        note.setFixedWidth(180)
        note.setFont(theme.font("FONT_SIZE_XS"))
        # 备注框比全局输入框矮一些：上下内边距收小并固定高度。
        note.setStyleSheet("padding: 1px 8px;")
        note.setFixedHeight(26)
        # 回车/失焦提交（输入法组词时 Qt 不会提前触发 editingFinished）
        note.editingFinished.connect(
            lambda pid=player.player_id, edit=note: set_player_note(pid, edit.text().strip()))
        row_layout.addWidget(note, 0, Qt.AlignmentFlag.AlignVCenter)

        open_path = dialogs.style_button(QPushButton(t("save.player_open_path")), "secondary")
        open_path.setEnabled(bool(player.save_file))
        open_path.clicked.connect(lambda _c=False, p=player.save_file: self._open_path(p.parent if p else None))
        row_layout.addWidget(open_path, 0, Qt.AlignmentFlag.AlignVCenter)
        self._rows_layout.insertWidget(self._rows_layout.count() - 1, row)

    # ── 动作 ────────────────────────────────────────────────────────────
    def _cluster_in_use(self, cluster, strict: bool = False) -> bool:
        """本程序启动的世界、外部启动的专服进程，或游戏客户端（本地存档）正在用这个存档。
        查不出来时当成没在用，``strict`` 为真则抛出原始错误。"""
        if self.ctx.running_shard_names(cluster):
            return True
        try:
            external = detect_external_shard_processes(cluster, strict)
            if any(info.get("running") for info in external.values()):
                return True
        except (OSError, ValueError, KeyError):
            if strict:
                raise
        return (cluster.source == SaveSource.LOCAL and is_dst_client_running()
                and running_inside_client(cluster))

    def _warn_in_use(self, cluster, title: str, text: str) -> None:
        """提示存档正在运行：``text`` 是停止服务器的说法；本地存档不是本程序开的，就是在游戏里开着。"""
        if cluster.source == SaveSource.LOCAL and not self.ctx.running_shard_names(cluster):
            text = t("save.running_in_game", name=cluster.name)
        dialogs.show_warning(self._window(), title, text)

    def _on_delete(self) -> None:
        """删除当前存档（移到回收站）：可选先打包 ZIP 备份（存到存档目录之外）再删除。"""
        cluster = self.ctx.selected_cluster()
        if cluster is None or self._delete_running:
            return
        title = t("save.delete_title")
        if self._cluster_in_use(cluster):
            self._warn_in_use(cluster, title, t("save.delete_running", name=cluster.name))
            return
        message = t("save.delete_confirm", name=cluster.name, dir=str(default_save_bundle_output_dir()))
        methods = mapping_method_names(self.ctx, cluster)
        if methods:
            message += t("save.delete_mapping_note", methods="、".join(methods))
        choice = dialogs.ask_choice(
            self._window(), title, message,
            [(t("save.delete_backup_btn"), "backup"), (t("save.delete_direct_btn"), "delete"),
             (t("dlg.cancel_btn"), "cancel")],
            default="cancel", min_width=420, danger_values=("backup", "delete"))
        if choice not in ("backup", "delete"):
            return
        self._delete_running = True
        self._delete_button.setEnabled(False)
        self._delete_button.setText(t("save.delete_busy"))
        cluster_path = cluster.path

        def work():
            backup = create_save_bundle(cluster_path) if choice == "backup" else None
            recycle_cluster_dir(cluster_path)  # 两种删除方式都是移到回收站
            return backup

        def finish() -> None:
            self._delete_running = False
            self._delete_button.setText(t("save.delete_btn"))
            self._delete_button.setEnabled(True)

        def done(backup) -> None:
            # 存档已移走：关闭它的映射（本地记录要在重新扫描前清掉），远程隧道在后台删完再提示
            release = self.ctx.release_cluster_mappings(cluster, True)
            self.ctx.refresh_env()
            run_async(release, lambda failures: report(backup, failures),
                      lambda exc: report(backup, [str(exc)]))

        def report(backup, failures: list[str]) -> None:
            finish()
            if backup is not None:
                dialogs.show_file_location(self._window(), title, backup,
                                           t("save.delete_done_backup", name=cluster.name, path="").strip(),
                                           "")
            else:
                dialogs.show_info(self._window(), title, t("save.delete_done", name=cluster.name))
            if failures:
                dialogs.show_warning(self._window(), title, t("save.delete_mapping_failed_msg", name=cluster.name,
                                                              items="\n".join(failures)))

        def failed(exc: Exception) -> None:
            finish()
            self.ctx.refresh_env()
            dialogs.show_error(self._window(), title, t("save.delete_failed", error=str(exc)), exc=exc)

        run_async(work, done, failed)

    def _on_reset_world(self) -> None:
        """不启动服务器重置世界：先备份，再删各世界的会话存档（业务见 features/save_browser/world_reset.py）。"""
        cluster = self.ctx.selected_cluster()
        if cluster is None or self._reset_running:
            return
        title = t("save.reset_world_title")
        if self._cluster_in_use(cluster):
            self._warn_in_use(cluster, title, t("save.reset_world_running", name=cluster.name))
            return
        shards = shards_with_sessions(cluster.path)
        if not shards:
            dialogs.show_info(self._window(), title, t("save.reset_world_none", name=cluster.name))
            return
        self._reset_running = True
        self._reset_button.setEnabled(False)

        def prepare() -> list[str]:
            for name in shards:
                try:
                    initial_map.capture_or_recover(cluster.path / name)
                except OSError as exc:  # 存不下来只影响能不能保留地图，不妨碍重置
                    logging.getLogger(__name__).warning("留存初始地图失败：%s", exc)
            return shards_without_initial_map(cluster.path)

        def restore_button() -> None:
            self._reset_running = False
            self._reset_button.setEnabled(True)

        def ready(no_map: list[str]) -> None:
            restore_button()
            current = self.ctx.selected_cluster()
            if current is not None and current.path == cluster.path:  # 查找期间换了存档就不再弹
                self._ask_reset_world(cluster, shards, no_map)

        def failed(exc: Exception) -> None:
            restore_button()
            dialogs.show_error(self._window(), title, t("save.reset_world_failed", error=str(exc)), exc=exc)

        run_async(prepare, ready, failed)  # 可能要逐个翻备份，放后台

    def _ask_reset_world(self, cluster, shards: list[str], no_map: list[str]) -> None:
        """弹窗选要重置哪些世界、要不要保留地图，确认后在后台备份并重置。"""
        title = t("save.reset_world_title")
        dialog = _ResetWorldsDialog(self._window(), cluster.name, shards, master_shard_dir_name(cluster.path), no_map)
        if dialog.exec() != dialogs.Dialog.DialogCode.Accepted:
            return
        only, keep_map = dialog.selected(), dialog.keep_map()
        self._reset_running = True
        self._reset_button.setEnabled(False)
        self._reset_button.setText(t("save.reset_world_busy"))

        def work():
            create_backup(cluster.path, keep=True)
            return reset_worlds(cluster.path, only, keep_map)

        def finish() -> None:
            self._reset_running = False
            self._reset_button.setText(t("save.reset_world_btn"))
            self._reset_button.setEnabled(True)

        def done(reset: list[str]) -> None:
            finish()
            self.load()
            dialogs.show_info(self._window(), title, t("save.reset_world_done_keep_map" if keep_map
                                                         else "save.reset_world_done", shards="、".join(reset)))

        def failed(exc: Exception) -> None:
            finish()
            self.load()
            dialogs.show_error(self._window(), title, t("save.reset_world_failed", error=str(exc)), exc=exc)

        run_async(work, done, failed)

    @staticmethod
    def _brief_text(brief) -> str:
        day = t("local.save_day", day=brief.day) if brief.day is not None else t("local.save_day_unknown")
        return t("save.switch_session_brief", session=brief.session_id, day=day, slot=brief.latest)

    def _on_switch_session(self) -> None:
        """切回旧会话：改各世界 shardindex 的 session_id（业务见 features/save_browser/session_switch.py）。"""
        cluster = self.ctx.selected_cluster()
        if cluster is None or self._switch_running or not self._shard:
            return
        title = t("save.switch_session_title")
        if self._cluster_in_use(cluster):
            self._warn_in_use(cluster, title, t("save.switch_session_running", name=cluster.name))
            return
        shard_dir = next((s.path for s in cluster.shards if s.name == self._shard), None)
        candidates = session_switch.inactive_sessions(shard_dir) if shard_dir is not None else []
        if not candidates:
            dialogs.show_info(self._window(), title, t("save.switch_session_none", shard=self._shard))
            return
        chosen = candidates[0]
        if len(candidates) > 1:
            choices = [(self._brief_text(b), b.session_id) for b in candidates[:3]]
            value = dialogs.ask_choice(self._window(), title, t("save.switch_session_pick", shard=self._shard),
                                       choices + [(t("dlg.cancel_btn"), "cancel")], default="cancel",
                                       min_width=dialogs.DIALOG_WIDTHS["md"])
            chosen = next((b for b in candidates if b.session_id == value), None)
            if chosen is None:
                return
        try:
            plan = session_switch.plan_switch(cluster.path, self._shard, chosen.session_id)
        except (OSError, ShardIndexError) as exc:
            dialogs.show_error(self._window(), title, t("save.switch_session_failed", error=str(exc)), exc=exc)
            return
        if cluster.source == SaveSource.LOCAL:
            # 本地存档：游戏客户端开着时缓存了存档设置，要回到开始页面才重读（检测会跑 tasklist，放后台）
            run_async(lambda: local_save_play_state(cluster),
                      lambda state: self._confirm_switch(cluster, plan, state == LOCAL_SAVE_OPEN),
                      lambda _exc: self._confirm_switch(cluster, plan, False))
        else:
            self._confirm_switch(cluster, plan, False)

    def _confirm_switch(self, cluster, plan, game_open: bool) -> None:
        title = t("save.switch_session_title")
        # 只写天数，不列会话 ID：天数变化相同的世界合成一行，要切换的在前、不变的在后
        def day_of(brief) -> str:
            if brief is None:
                return t("save.switch_session_no_current")
            return t("local.save_day", day=brief.day) if brief.day is not None else t("local.save_day_unknown")

        groups: dict[tuple, list[str]] = {}
        for item in plan:
            key = (item.target is None, day_of(item.current_brief), day_of(item.target) if item.target else "")
            groups.setdefault(key, []).append(item.shard)
        lines = []
        for (keep, current, target), shards in sorted(groups.items(), key=lambda kv: kv[0][0]):
            names = "、".join(shards)
            lines.append(t("save.switch_session_keep_line", shards=names, current=current) if keep
                         else t("save.switch_session_line", shards=names, current=current, target=target))
        message = t("save.switch_session_confirm", name=cluster.name, details="\n".join(lines))
        if game_open:
            message += t("save.switch_session_game_open")
        choice = dialogs.ask_choice(self._window(), title, message,
                                    [(t("dlg.cancel_btn"), "cancel"), (t("save.switch_session_confirm_btn"), "switch")],
                                    default="cancel", min_width=dialogs.DIALOG_WIDTHS["md"])
        if choice != "switch":
            return
        self._switch_running = True
        self._switch_button.setEnabled(False)
        self._switch_button.setText(t("save.switch_session_busy"))

        def work():
            create_backup(cluster.path, keep=True)
            return session_switch.apply_switch(plan)

        def finish() -> None:
            self._switch_running = False
            self._switch_button.setText(t("save.switch_session_btn"))
            self._switch_button.setEnabled(True)

        def done(switched: list[str]) -> None:
            finish()
            self.load()
            dialogs.show_info(self._window(), title, t("save.switch_session_done", shards="、".join(switched)))

        def failed(exc: Exception) -> None:
            finish()
            self.load()
            dialogs.show_error(self._window(), title, t("save.switch_session_failed", error=str(exc)), exc=exc)

        run_async(work, done, failed)

    @staticmethod
    def _open_path(path) -> None:
        if path is not None:
            os.startfile(str(path))

    def _window(self):
        return self.window()

    def _on_backup_now(self) -> None:
        cluster = self.ctx.selected_cluster()
        if cluster is None:
            return
        title = t("save.backup_title")
        run_async(
            lambda: create_backup(cluster.path, keep=True),
            lambda path: dialogs.show_file_location(self._window(), title, path,
                                                    t("save.backup_ok_location"), ""),
            lambda exc: dialogs.show_error(self._window(), title, t("save.backup_failed", error=str(exc))),
        )

    def _on_backup_policy(self) -> None:
        dialogs.BackupPolicyDialog(self._window()).exec()

    def _on_restore(self) -> None:
        cluster = self.ctx.selected_cluster()
        if cluster is None:
            return
        title = t("save.restore_backup")
        backups = list_backups(cluster.path)
        if not backups:
            dialogs.show_info(self._window(), title, t("save.restore_none"))
            return
        picker = dialogs.RestoreBackupDialog(self._window(), cluster, backups)
        if not picker.exec() or picker.result_backup is None:
            return
        # 世界文件被服务器进程占着时没法覆盖/删除，必须先确认这个存档下所有世界都已停止
        running = self.ctx.running_shard_names(cluster)
        if running:
            dialogs.show_warning(self._window(), title, t("save.restore_shards_running", shards="、".join(running)))
            return
        if self._cluster_in_use(cluster):  # 游戏里开着，或别的开服工具开着
            self._warn_in_use(cluster, title, t("save.restore_running", name=cluster.name))
            return
        backup = picker.result_backup
        try:
            extra = shards_missing_from_backup(cluster.path, backup)
        except (OSError, zipfile.BadZipFile) as exc:
            dialogs.show_error(self._window(), title, t("save.restore_failed", error=str(exc)), exc=exc)
            return
        confirm = t("save.restore_confirm")
        if extra:
            confirm += "\n\n" + t("save.restore_removes_shards", shards="、".join(extra))
        if not dialogs.ask_yes_no(self._window(), title, confirm, danger=True):
            return

        def work():
            create_backup(cluster.path, keep=True)  # 恢复前先保险备份一次当前状态，恢复本身也能撤销
            restore_backup(cluster.path, backup)

        def done(_result) -> None:
            dialogs.show_info(self._window(), title, t("save.restore_ok"))
            self.load()

        run_async(work, done, lambda exc: dialogs.show_error(
            self._window(), title, t("save.restore_failed", error=str(exc))))

    def _on_rollback(self) -> None:
        cluster = self.ctx.selected_cluster()
        if cluster is None or not cluster.shards:
            return
        RollbackDialog(self, cluster).exec()
        self.load()  # 停服回档、撤销会改动快照，刷新天数等信息

    def _on_bundle(self) -> None:
        """后台打包当前完整存档，完成后把 ZIP 文件放入系统剪贴板。"""
        cluster = self.ctx.selected_cluster()
        if cluster is None or self._bundle_running:
            return
        self._bundle_running = True
        self._bundle_button.setEnabled(False)
        self._bundle_button.setText(t("save.bundle_running"))
        title = t("save.bundle_title")

        def finish() -> None:
            self._bundle_running = False
            self._bundle_button.setText(t("save.bundle_btn"))
            self._bundle_button.setEnabled(self.ctx.selected_cluster() is not None)

        def done(zip_path) -> None:
            finish()
            if copy_file_to_clipboard(zip_path):
                dialogs.show_file_location(
                    self._window(), title, zip_path, t("save.bundle_location_label"),
                    t("save.bundle_clipboard_hint"))
                return
            QGuiApplication.clipboard().setText(str(zip_path))
            dialogs.show_warning(self._window(), title, t("save.bundle_path_copied", path=str(zip_path)))

        def failed(exc: Exception) -> None:
            finish()
            dialogs.show_error(self._window(), title, t("save.bundle_failed", error=str(exc)))

        run_async(lambda: create_save_bundle(cluster.path), done, failed)

    def _on_copy_to_server(self) -> None:
        """把本地存档整个文件夹复制成一份新的服务器存档，过程日志实时显示在弹窗里。"""
        cluster = self.ctx.selected_cluster()
        if cluster is None or cluster.source != SaveSource.LOCAL:
            return
        klei_root = self.ctx.env.klei_root_for(cluster.platform)
        if not klei_root:
            dialogs.show_error(self._window(), t("save.copy_to_server"), t("save.no_saves"))
            return

        def validate(name: str):
            reason = validate_cluster_folder_name(name)
            if reason:
                return t(f"save.copy_name_{reason}")
            if (klei_root / name.strip()).exists():
                return t("save.copy_name_exists")
            return None

        picker = dialogs.CopyToServerDialog(
            self._window(), cluster.name, suggest_new_cluster_name(klei_root, cluster.name), validate)
        if not picker.exec() or not picker.result_name:
            return
        new_name = picker.result_name

        self._copy_to_server.setEnabled(False)
        log = self._log_dialog = dialogs.LogDialog(self._window(), t("save.copy_result_title"))
        log.setModal(False)
        log.show()

        def work(emit):
            try:
                copy_local_cluster_to_server(cluster.path, klei_root, new_name, on_log=emit)
            except Exception as exc:  # noqa: BLE001 - 原始错误写进日志窗口
                emit(t("sync.error_prefix", detail=str(exc)))

        def done(_result) -> None:
            log.finish()
            self._copy_to_server.setEnabled(True)
            self.ctx.refresh_env()
            self.ctx.clear_stale_mappings(klei_root / new_name)

        run_async_with_log(work, log.append, done)

    def _on_copy_to_local(self) -> None:
        """把服务器存档复制成当前游戏账号下新的本地存档（文件夹名固定为 Cluster_编号，编号可选）。"""
        cluster = self.ctx.selected_cluster()
        if cluster is None or cluster.source != SaveSource.SERVER:
            return
        title = t("save.copy_to_local")
        blocker = local_copy_blocker([shard.path for shard in cluster.shards])
        if blocker:
            text = (t("save.copy_to_local_shards", shards="、".join(shard.name for shard in cluster.shards))
                    if blocker == LOCAL_COPY_BAD_SHARDS else t("save.copy_to_local_no_world"))
            dialogs.show_warning(self._window(), title, text)
            return
        account = self.ctx.env.current_account(cluster.platform)
        if account is None or not account.path.is_dir():
            dialogs.show_warning(self._window(), title, t("save.copy_to_local_no_account"))
            return

        def checked(in_use: bool) -> None:
            self._copy_to_local.setEnabled(True)
            if in_use:
                dialogs.show_warning(self._window(), title, t("save.copy_to_local_running", name=cluster.name))
                return
            self._confirm_copy_to_local(cluster, account)

        def failed(exc: Exception) -> None:
            # 确认不了有没有在运行就不复制：边写边复制出来的存档可能是坏的
            self._copy_to_local.setEnabled(True)
            dialogs.show_error(self._window(), title,
                               t("save.copy_to_local_check_failed", name=cluster.name, error=str(exc)), exc=exc)

        # 查外部专服进程要跑系统命令，慢的机器要好几秒，放后台
        self._copy_to_local.setEnabled(False)
        run_async(lambda: self._cluster_in_use(cluster, strict=True), checked, failed)

    def _confirm_copy_to_local(self, cluster, account) -> None:
        def validate(slot: int) -> str | None:
            if not 1 <= slot <= MAX_LOCAL_SLOT:
                return t("save.copy_to_local_slot_invalid", max=MAX_LOCAL_SLOT)
            if local_cluster_dir(account.path, slot).exists():
                return t("save.copy_to_local_slot_taken", slot=slot)
            return None

        picker = dialogs.CopyToLocalDialog(
            self._window(), t("save.copy_to_local_confirm", name=cluster.name, account=self.ctx.account_text(account)),
            next_local_slot(account.path), validate)
        if not picker.exec() or picker.result_slot is None:
            return
        slot = picker.result_slot

        self._copy_to_local.setEnabled(False)
        log = self._log_dialog = dialogs.LogDialog(self._window(), t("save.copy_result_title"))
        log.setModal(False)
        log.show()

        def work(emit):
            try:
                copy_server_cluster_to_local(cluster.path, account.path, slot, on_log=emit)
                if is_dst_client_running():
                    emit(t("copy.local_game_open"))
            except Exception as exc:  # noqa: BLE001 - 原始错误写进日志窗口
                emit(t("sync.error_prefix", detail=str(exc)))

        def done(_result) -> None:
            log.finish()
            self._copy_to_local.setEnabled(True)
            self.ctx.refresh_env()

        run_async_with_log(work, log.append, done)
