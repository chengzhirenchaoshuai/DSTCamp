"""只在内存里编辑的 Mod 列表（不读写任何存档）：扫描本机已安装的 Mod，开关、依赖检查、打开配置窗口。

创建向导的 Mod 页签和「编辑配置集」窗口共用。宿主通过信号得知改动，通过 selected_ids / overrides /
client_mods_disabled / mod_data 读结果；load_state() 整体载入一份配置集形状的 {wid: {enabled, configuration_options}}。
本组件同时充当 Mod 配置窗口和「保存为配置集」窗口要求的 page 接口（get_cluster、_render_list、config_applied 等）。
"""

import copy
import os
import webbrowser
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

from dstools.features.mod.icons import get_mod_icon_path, load_mod_icon_image
from dstools.features.mod.list_model import build_mod_rows, localize_mod_name, sort_mod_data
from dstools.features.mod.locations import resolve_mod_open_location
from dstools.features.mod.manager import CLIENT_MODS_DISABLED_KEY
from dstools.features.mod.parser import (
    engine_folder_name, find_mod_folder, list_installed_mod_ids, parse_modinfo, resolve_wegame_client_mods_dir,
    split_installed_mod_counts,
)
from dstools.features.world.location_profiles import (
    DEPENDENCY_MOD_NAMES, MOD_HARD_DEPENDENCIES, dependency_label, dependent_mod_ids, find_mod_key,
)
from dstools.features.world.mod_settings import get_mod_world_settings
from dstools.i18n import t
from dstools.models import ModEntry, Platform
from dstools.qt import dialogs
from dstools.qt.mod import client_mods_switch
from dstools.qt.mod.mod_config_dialog import open_mod_config
from dstools.qt.mod.mod_panel import ModListPanel
from dstools.qt.threads import run_async
from dstools.qt.widgets import PillTabBar
from dstools.shared import app_settings

# 筛选页签顺序，与页签一一对应。只列服务端 Mod（新世界和配置集都用不到客户端 Mod），
# 所以没有"客户端 Mod"页签，"全部"实际也就是全部服务端 Mod。
FILTER_SHOWS = ("all", "enabled", "disabled", "server", "custom")


class ModSessionPanel(QWidget):
    # 开关或载入改变了 Mod 选择；参数为启用的 Mod 是否真的变了（只切"禁用客户端 Mod"开关、依赖被拒时为 False）
    changed = Signal(bool)
    config_changed = Signal()  # Mod 配置窗口点了"应用"
    status_message = Signal(str)  # 依赖自动启用/关闭等提示，宿主显示在状态行
    scan_running_changed = Signal(bool)
    scan_finished = Signal()  # 扫描结果已填进列表（含缓存命中）
    # 世界设置里 Mod 图标；第二个参数为是否需要立刻重画世界页（缓存命中后的后台补齐）
    world_icons_changed = Signal(dict, bool)

    def __init__(self, ctx, enabled_tooltip: str, all_tooltip: str, keep_missing: bool = False):
        """keep_missing：载入的条目里本机没装的 Mod 也列出来（编辑配置集用，否则保存时会被当作移除）；
        此时扫描完成后不自动处理依赖，免得悄悄关掉配置集里依赖没装的 Mod，只在用户开关时检查。"""
        super().__init__()
        self.ctx = ctx
        self._keep_missing = keep_missing
        self.selected_ids: set[str] = set()
        self.overrides: dict[str, dict] = {}
        self.missing_ids: set[str] = set()
        # "禁用客户端 Mod"开关（新世界与配置集都按服务器存档处理，开关总在列表里）；_sort_* 是上次排序时的快照，
        # 用来定开关行在列表里的位置，切换时不跳动
        self.client_mods_disabled = False
        self._client_mods_sort_enabled = False
        self._sort_enabled_ids: frozenset = frozenset()
        self._mod_data: dict[str, ModEntry] = {}
        self._mod_infos: dict = {}
        self._mod_paths: dict = {}
        self._icon_imgs: dict = {}
        self._full_resolved_cache: dict = {}
        self.scan_running = False
        self._scan_generation = 0
        self.scan_platform = Platform.STEAM
        self._scan_client_mods_dir = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel(t("world.creation_search_mod")))
        self._filter_edit = QLineEdit()
        # 固定宽度：QLineEdit 默认横向可伸缩，右侧扫描状态文字变长/变短时会挤压
        # 搜索框，连带后面的筛选页签和按钮一起左右移动。
        self._filter_edit.setFixedWidth(220)
        self._filter_edit.textChanged.connect(lambda _t: self._render_list())
        filter_row.addWidget(self._filter_edit)
        self._filter_tabs = PillTabBar(
            [t(f"mod.show_{show}") for show in FILTER_SHOWS],
            # 间距参数跟主页面 Mod 管理的同一排筛选页签一致（qt/pages/mod.py）。
            height=32, pill_height=24, font_size_key="FONT_SIZE_SM", gap=2, pad=12, margin=6)
        # 每个筛选列出哪些 Mod，鼠标停在页签上时显示；"全部""已启用"的含义随宿主不同，由宿主给出
        self._filter_tabs.set_tooltips([
            {"all": all_tooltip, "enabled": enabled_tooltip}.get(show) or t(f"mod.filter_desc_{show}")
            for show in FILTER_SHOWS])
        self._filter_tabs.current_changed.connect(lambda _i: self._render_list())
        filter_row.addWidget(self._filter_tabs)
        rescan_btn = QPushButton(t("world.creation_rescan"))
        rescan_btn.clicked.connect(lambda: self.scan(force=True))
        filter_row.addWidget(rescan_btn)
        # 列表列数切换（1/2/3 列），跟主页面 Mod 管理共用同一个设置。放在扫描状态文字前面，
        # 避免状态文字长短变化时带着它左右移动。
        self._column_choices = app_settings.MOD_LIST_COLUMN_CHOICES
        self._columns_tabs = PillTabBar(
            [t("mod.columns_option", count=n) for n in self._column_choices],
            height=32, pill_height=24, font_size_key="FONT_SIZE_SM", gap=2, pad=12, uniform_width=True)
        self._columns_tabs.setToolTip(t("mod.columns_hint"))
        columns = app_settings.get_mod_list_columns()
        self._columns_tabs.set_current_index(self._column_choices.index(columns))
        self._columns_tabs.current_changed.connect(self._on_columns_changed)
        filter_row.addWidget(self._columns_tabs)
        filter_row.addStretch()
        self._scan_status_label = QLabel("")
        self._scan_status_label.setProperty("muted", True)
        filter_row.addWidget(self._scan_status_label)
        layout.addLayout(filter_row)

        self._list_panel = ModListPanel()
        self._list_panel.toggle_requested.connect(self._toggle_mod)
        self._list_panel.config_requested.connect(self._open_mod_config)
        self._list_panel.link_requested.connect(self._open_mod_link)
        self._list_panel.folder_requested.connect(self._open_mod_folder)
        self._list_panel.copy_id_requested.connect(self._on_copy_id)
        self._list_panel.copy_name_requested.connect(self._on_copy_name)
        self._list_panel.set_column_count(columns)
        layout.addWidget(self._list_panel, 1)

    # ── 宿主接口 ────────────────────────────────────────────────────────
    @property
    def mod_data(self) -> dict[str, ModEntry]:
        return self._mod_data

    @property
    def mod_infos(self) -> dict:
        return self._mod_infos

    def load_state(self, mods: dict, client_mods_disabled: bool) -> None:
        """整体替换当前选择（不在 mods 里的 Mod 会被关掉）；mods 为配置集形状。"""
        self.overrides = copy.deepcopy(mods)
        self.selected_ids = {wid for wid, saved in mods.items()
                             if isinstance(saved, dict) and bool(saved.get("enabled", True))}
        for mod_id, mod in self._mod_data.items():
            saved = mods.get(mod_id, {})
            mod.enabled = bool(saved.get("enabled", False)) if saved else False
            mod.configuration_options = copy.deepcopy(saved.get("configuration_options", {})) if saved else {}
        self.client_mods_disabled = client_mods_disabled
        if not self._keep_missing:
            self._ensure_mod_dependencies(show_dialog=True)
        self.scan(force=False)

    def sync_overrides(self) -> None:
        self.overrides = {}
        for mod_id, mod in self._mod_data.items():
            if not mod.enabled:
                continue
            entry = {"enabled": True}
            if mod.configuration_options:
                entry["configuration_options"] = copy.deepcopy(mod.configuration_options)
            self.overrides[mod_id] = entry

    # ── Mod 配置窗口 / 保存配置集窗口要求的 page 接口 ───────────────────
    def _resolve_mod_folder_args(self, _cluster):
        platform = self.ctx.platform
        return platform, resolve_wegame_client_mods_dir(platform)

    def get_cluster(self):
        return None

    def preset_client_mods_disabled(self) -> bool | None:
        """保存配置集时"禁用客户端 Mod"开关的当前状态；开关总在列表里。"""
        return self.client_mods_disabled

    def config_applied(self) -> None:
        """Mod 配置窗口点了"应用"。"""
        self.sync_overrides()
        self._render_list()
        self.config_changed.emit()

    # ── 扫描 ────────────────────────────────────────────────────────────
    def _on_columns_changed(self, index: int) -> None:
        columns = self._column_choices[index]
        app_settings.set_mod_list_columns(columns)
        self._list_panel.set_column_count(columns)

    def _set_scan_running(self, running: bool) -> None:
        self.scan_running = running
        self.scan_running_changed.emit(running)

    def scan(self, force: bool = False) -> None:
        if self.scan_running:
            return
        platform, client_mods_dir = self._resolve_mod_folder_args(None)
        self.scan_platform, self._scan_client_mods_dir = platform, client_mods_dir
        self._scan_generation += 1
        generation = self._scan_generation
        if force:
            self.ctx.mod_catalog.invalidate(platform)
        else:
            snapshot = self.ctx.mod_catalog.get(platform, client_mods_dir)
            if snapshot is not None:
                records = [(mid, snapshot.infos.get(mid), snapshot.icons.get(mid), snapshot.paths.get(mid))
                          for mid in snapshot.mod_ids]
                self._apply_scan_result(generation, records, {}, None)
                self._refresh_world_icons(generation, tuple(snapshot.mod_ids), platform, client_mods_dir,
                                          dict(snapshot.paths))
                return
        self._scan_status_label.setText(t("mod.loading"))
        self._set_scan_running(True)

        def work():
            ids, seen = [], set()
            for raw_id in list_installed_mod_ids(platform, client_mods_dir):
                mod_id = str(raw_id)
                if mod_id not in seen:
                    seen.add(mod_id)
                    ids.append(mod_id)
            records = []
            for mod_id in ids:
                folder = find_mod_folder(mod_id, platform, client_mods_dir)
                info = parse_modinfo(folder) if folder else None
                icon = None
                if info and folder:
                    try:
                        icon_path = get_mod_icon_path(info, folder, platform)
                        if icon_path and icon_path.exists():
                            icon = load_mod_icon_image(icon_path)
                    except Exception:
                        pass
                records.append((mod_id, info, icon, folder))
            self.ctx.mod_catalog.publish(
                platform, {mid: info for mid, info, _i, _f in records},
                {mid: folder for mid, _i, _icon, folder in records if folder},
                {mid: icon for mid, _i, icon, _f in records if icon is not None}, client_mods_dir)
            from dstools.features.world.mod_icons import resolve_mod_setting_icons
            installed_settings = get_mod_world_settings(ids)
            try:
                world_icons = resolve_mod_setting_icons(
                    installed_settings, platform, client_mods_dir,
                    known_folders={mid: folder for mid, _i, _icon, folder in records if folder})
            except Exception:
                world_icons = {}
            return records, world_icons

        def done(result) -> None:
            records, world_icons = result
            self._apply_scan_result(generation, records, world_icons, None)

        def error(exc: Exception) -> None:
            self._apply_scan_result(generation, [], {}, exc)

        run_async(work, done, error)

    def _refresh_world_icons(self, generation: int, mod_ids: tuple, platform, client_mods_dir,
                             known_folders: dict) -> None:
        """缓存命中路径下补齐世界设置里 Mod 图标的后台刷新，不阻塞已经出来的列表。
        快照来自 Mod 页时含专服 mods 目录里的 Mod，沿用快照里的目录，不按客户端目录重新查找。"""
        from dstools.features.world.mod_icons import resolve_mod_setting_icons

        def work():
            settings = get_mod_world_settings(mod_ids)
            try:
                return resolve_mod_setting_icons(settings, platform, client_mods_dir,
                                                 known_folders=known_folders)
            except Exception:
                return {}

        def done(world_icons) -> None:
            if generation != self._scan_generation:
                return
            self.world_icons_changed.emit(world_icons, True)

        run_async(work, done, lambda _exc: None)

    def _apply_scan_result(self, generation: int, records, world_icons, error) -> None:
        if generation != self._scan_generation:
            return
        if self.scan_running:
            self._set_scan_running(False)
        if error is not None:
            self._scan_status_label.setText(t("mod.update_status_check_failed", error=str(error)))
            return
        self._mod_data.clear()
        self._mod_infos.clear()
        self._mod_paths.clear()
        self._icon_imgs.clear()
        self.world_icons_changed.emit(world_icons, False)
        for mod_id, info, icon, folder in records:
            self._mod_infos[mod_id] = info
            if folder is not None:
                self._mod_paths[mod_id] = folder
            configured = self.overrides.get(mod_id, {})
            self._mod_data[mod_id] = ModEntry(
                workshop_id=mod_id, enabled=mod_id in self.selected_ids,
                configuration_options=copy.deepcopy(configured.get("configuration_options", {})),
                name=info.name if info else "", description=info.description if info else "")
            if icon is not None:
                self._icon_imgs[mod_id] = icon
        self.missing_ids = set()
        if self._keep_missing:
            # 本机没装的也列出（名称只能显示 ID），关掉就等于从配置集移除
            for mod_id in sorted((self.selected_ids | set(self.overrides)) - set(self._mod_data)):
                configured = self.overrides.get(mod_id, {})
                self._mod_data[mod_id] = ModEntry(
                    workshop_id=mod_id, enabled=mod_id in self.selected_ids,
                    configuration_options=copy.deepcopy(configured.get("configuration_options", {})),
                    name=mod_id)
                self.missing_ids.add(mod_id)
        else:
            self._ensure_mod_dependencies(show_dialog=False)
        self._mod_data = sort_mod_data(self._mod_data, self._mod_infos)
        self._sort_enabled_ids = frozenset(wid for wid, mod in self._mod_data.items() if mod.enabled)
        self._client_mods_sort_enabled = self.client_mods_disabled
        regular, custom = split_installed_mod_counts((mid for mid, _i, _icon, _f in records), self.scan_platform)
        self._scan_status_label.setText(t("mod.scan_found_breakdown", regular=regular, custom=custom))
        self._render_list()
        self.scan_finished.emit()
        self._resolve_mod_versions(generation)

    def _resolve_mod_versions(self, generation: int) -> None:
        """快速静态解析拿不到版本号的 Mod（version_status 仍为 pending），另起后台
        任务跑沙箱补上并刷新列表——否则首次进入时版本一直停在「版本检查中」。"""
        targets = []
        for mod_id, info in self._mod_infos.items():
            folder = self._mod_paths.get(mod_id)
            if info and folder and info.version_status == "pending":
                targets.append((mod_id, folder, engine_folder_name(folder)))
        if not targets:
            return
        platform = self.scan_platform
        client_mods_dir = self._scan_client_mods_dir

        def work():
            from concurrent.futures import ThreadPoolExecutor, as_completed

            from dstools.features.mod.local_version import resolve_local_version_target

            resolved = {}
            with ThreadPoolExecutor(max_workers=4) as pool:
                futures = [pool.submit(resolve_local_version_target, target) for target in targets]
                for future in as_completed(futures):
                    try:
                        wid, normalized = future.result()
                    except Exception:
                        continue
                    resolved[wid] = normalized
            return resolved

        def done(resolved: dict) -> None:
            if generation != self._scan_generation or not resolved:
                return
            for wid, normalized in resolved.items():
                info = self._mod_infos.get(wid)
                if info is None:
                    continue
                if normalized.name_status == "confirmed":
                    info.name = normalized.name
                info.version = normalized.version
                info.version_status = normalized.status
                info.version_compatible = normalized.version_compatible
            self.ctx.mod_catalog.publish(platform, self._mod_infos, self._mod_paths, self._icon_imgs, client_mods_dir)
            self._render_list()

        run_async(work, done, lambda _exc: None)

    # ── 列表 ────────────────────────────────────────────────────────────
    def _build_mod_rows(self):
        show = FILTER_SHOWS[self._filter_tabs.current_index()]
        rows = build_mod_rows(self._mod_data, self._mod_infos, self._filter_edit.text(), show, self.scan_platform,
                              show_local=False, separate_client_mods=True)
        from dstools.features.mod.parser import detect_mod_format, find_workshop_dir

        workshop_root = find_workshop_dir()
        for row in rows:
            path = self._mod_paths.get(row["workshop_id"])
            row["has_folder"] = bool(path and Path(path).is_dir())
            row["mod_format"] = None if row.get("is_local") else detect_mod_format(row["workshop_id"], workshop_root)
        switch_row = client_mods_switch.switch_row(self.client_mods_disabled, show, self._filter_edit.text())
        if switch_row is not None:
            rows.insert(client_mods_switch.switch_row_index(
                rows, switch_row["name"], self._client_mods_sort_enabled, self._sort_enabled_ids), switch_row)
        return rows

    def _render_list(self) -> None:
        rows = self._build_mod_rows()
        icons = self._icon_imgs
        if any(row["workshop_id"] == CLIENT_MODS_DISABLED_KEY for row in rows):
            icons = {**icons, CLIENT_MODS_DISABLED_KEY: client_mods_switch.client_mods_disabled_icon()}
        self._list_panel.set_rows(rows, icons, interactive=True)

    def _toggle_mod(self, mod_id: str) -> None:
        if mod_id == CLIENT_MODS_DISABLED_KEY:
            self.client_mods_disabled = not self.client_mods_disabled
            self._render_list()
            self.changed.emit(False)
            return
        mod = self._mod_data.get(mod_id)
        if mod is None:
            return
        mod.enabled = not mod.enabled
        if mod.enabled and not mod.configuration_options:
            # 还没配置过：套用默认配置（对应游戏主菜单"模组"里的全局配置）
            from dstools.features.mod.config_memory import recall_for
            mod.configuration_options = recall_for(mod_id, self._mod_infos.get(mod_id))
        if mod.enabled:
            self.selected_ids.add(mod_id)
        else:
            self.selected_ids.discard(mod_id)
        if not mod.enabled:
            disabled_children = []
            for child_id in dependent_mod_ids(mod_id):
                child_key = find_mod_key(self._mod_data, child_id)
                child = self._mod_data.get(child_key) if child_key else None
                if child is not None and child.enabled:
                    child.enabled = False
                    self.selected_ids.discard(child_key)
                    disabled_children.append(child_id)
            if disabled_children:
                self.status_message.emit(t("mod.dependents_disabled",
                                           mods=dependency_label(disabled_children, with_id=False)))
        if not self._ensure_mod_dependencies(show_dialog=True):
            self._render_list()
            self.changed.emit(False)
            return
        self.sync_overrides()
        self._render_list()
        self.changed.emit(True)

    def _ensure_mod_dependencies(self, show_dialog: bool) -> bool:
        """已启用的 Mod 缺硬依赖时一并启用；依赖未安装或用户拒绝时关闭该 Mod，返回是否全部满足。"""
        satisfied = True
        for child_id, dependency_ids in MOD_HARD_DEPENDENCIES.items():
            child_key = find_mod_key(self._mod_data, child_id)
            child = self._mod_data.get(child_key) if child_key else None
            if child is None or not child.enabled:
                continue
            child_name = DEPENDENCY_MOD_NAMES[child_id]
            dependency_keys = {dep: find_mod_key(self._mod_data, dep) for dep in dependency_ids}
            missing = [dep for dep, key in dependency_keys.items() if key is None]
            if missing:
                child.enabled = False
                self.selected_ids.discard(child_key)
                if show_dialog:
                    dialogs.show_error(self.window(), t("mod.dependency_required_title"),
                                       t("mod.dependency_missing", mod=child_name,
                                         dependency=dependency_label(missing)))
                satisfied = False
                continue
            disabled = [dep for dep, key in dependency_keys.items() if not self._mod_data[key].enabled]
            if disabled and show_dialog:
                if not dialogs.ask_yes_no(self.window(), t("mod.dependency_required_title"),
                                          t("mod.dependency_required_confirm", mod=child_name,
                                            dependency=dependency_label(disabled))):
                    child.enabled = False
                    self.selected_ids.discard(child_key)
                    self.status_message.emit(t("mod.dependency_enable_cancelled"))
                    satisfied = False
                    continue
            for key in dependency_keys.values():
                self._mod_data[key].enabled = True
                self.selected_ids.add(key)
            if disabled and show_dialog:
                self.status_message.emit(t("mod.dependency_enabled",
                                           dependency=dependency_label(disabled, with_id=False)))
        return satisfied

    def _open_mod_config(self, mod_id: str) -> None:
        mod = self._mod_data.get(mod_id)
        info = self._mod_infos.get(mod_id)
        if not mod or not info or not (info.config_options or info.unsupported_schema):
            return
        open_mod_config(self, mod_id, mod, info, read_only=False, read_only_reason="")

    def _open_mod_link(self, mod_id: str) -> None:
        numeric_id = str(mod_id).removeprefix("workshop-")
        if not numeric_id.isdigit():
            return
        platform, _ = self._resolve_mod_folder_args(None)
        if platform == Platform.WEGAME:
            webbrowser.open(f"https://www.wegame.com.cn/pc_game/assistant.html#/2000004/newMod/{numeric_id}")
        else:
            webbrowser.open(f"https://steamcommunity.com/sharedfiles/filedetails/?id={numeric_id}")

    def _open_mod_folder(self, mod_id: str) -> None:
        path = resolve_mod_open_location(mod_id, self._mod_paths.get(mod_id))
        if path is None:
            dialogs.show_warning(self.window(), t("env.open_location"), t("mod.open_location_missing"))
            return
        try:
            os.startfile(str(path))
        except OSError as exc:
            dialogs.show_error(self.window(), t("env.open_location"), str(exc))

    def _on_copy_id(self, mod_id: str) -> None:
        numeric_id = mod_id.replace("workshop-", "")
        QGuiApplication.clipboard().setText(numeric_id)
        dialogs.show_toast(self.window(), t("mod.id_copied_toast", id=numeric_id))

    def _on_copy_name(self, mod_id: str) -> None:
        if mod_id == CLIENT_MODS_DISABLED_KEY:
            name = t("mod.client_mods_disabled")
        else:
            info = self._mod_infos.get(mod_id)
            name = localize_mod_name(mod_id, info.name if info else "") or mod_id
        QGuiApplication.clipboard().setText(name)
        dialogs.show_toast(self.window(), t("mod.name_copied_toast", name=name))
