"""统一的「设置」窗口：左侧分类，右侧该分类的设置项，改动立即生效（不设确定/取消）。

分类：常规、外观、开服、联机、存储与系统；客户端模式只有常规和外观。
跟当前存档、当前页面绑定的设置（各存档的自动重启开关、内网穿透面板里的节点设置、SteamCMD 设置）
留在原处，不放进这里。流程较复杂的项（服务器存档目录、缓存目录、Defender 排除项等）沿用原来的
弹窗，这里放入口按钮和当前值。
"""

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton, QScrollArea, QStackedWidget,
    QVBoxLayout, QWidget,
)

from dstools.i18n import get_lang, t
from dstools.qt import dialogs
from dstools.qt.theme import THEME_NAMES, theme
from dstools.qt.widgets import ToggleSwitch, section_card
from dstools.shared import app_settings
from dstools.shared.discovery import auto_klei_root
from dstools.shared.resource_paths import cache_root_dir

CATEGORIES = ("general", "appearance", "hosting", "network", "system")
CLIENT_CATEGORIES = ("general", "appearance")  # 客户端模式不开服，只留这两类
_NAV_WIDTH = 150
_WINDOW_HEIGHT = 640


class SettingsWindow(dialogs.Dialog):
    def __init__(self, window, category: str = "general"):
        super().__init__(window, t("settings.window_title"), "lg")
        self._window = window
        self._categories = CLIENT_CATEGORIES if window.client_mode else CATEGORIES
        self._value_refreshers: list = []  # 从子弹窗回来后刷新显示的当前值

        row = QHBoxLayout()
        row.setSpacing(12)
        self._nav = QListWidget()
        self._nav.setFixedWidth(_NAV_WIDTH)
        self._nav.setFont(theme.font("FONT_SIZE_BASE"))
        self._nav.currentRowChanged.connect(self._on_nav_changed)
        self._stack = QStackedWidget()
        row.addWidget(self._nav)
        row.addWidget(self._stack, 1)
        self.body.addLayout(row, 1)

        close = dialogs.style_button(QPushButton(t("dlg.close_btn")), "secondary")
        close.setAutoDefault(False)
        close.clicked.connect(self.accept)
        self.add_footer([], [close])

        self._build(category)
        dialogs.fit_to_screen(self, dialogs.DIALOG_WIDTHS["lg"], _WINDOW_HEIGHT)

    # ── 搭建 ────────────────────────────────────────────────────────────
    def _build(self, category: str) -> None:
        """（重新）生成全部分类页；切换语言后整体重建，保持当前分类。"""
        self._value_refreshers.clear()
        self._nav.blockSignals(True)
        self._nav.clear()
        while self._stack.count():
            page = self._stack.widget(0)
            self._stack.removeWidget(page)
            page.deleteLater()
        for key in self._categories:
            item = QListWidgetItem(t(f"settings.cat_{key}"))
            # 显式行高：不设时偶尔按不含 QSS 内边距的高度排版，选中行会重叠
            item.setSizeHint(QSize(0, self._nav.fontMetrics().height() + 18))
            self._nav.addItem(item)
            self._stack.addWidget(self._page(getattr(self, f"_fill_{key}")))
        self._nav.blockSignals(False)
        self.select(category)
        self.setWindowTitle(t("settings.window_title"))

    def select(self, category: str) -> None:
        index = self._categories.index(category) if category in self._categories else 0
        self._nav.setCurrentRow(index)
        self._stack.setCurrentIndex(index)

    def _current_category(self) -> str:
        return self._categories[max(0, self._nav.currentRow())]

    def _on_nav_changed(self, row: int) -> None:
        if row >= 0:
            self._stack.setCurrentIndex(row)

    @staticmethod
    def _page(fill) -> QScrollArea:
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 6, 0)
        layout.setSpacing(10)
        fill(layout)
        layout.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        return scroll

    # ── 行控件 ──────────────────────────────────────────────────────────
    def _hint(self, layout: QVBoxLayout, text: str) -> QLabel:
        label = self.text_label(text, muted=True, size_key="FONT_SIZE_SM")
        layout.addWidget(label)
        return label

    def _switch(self, layout: QVBoxLayout, label: str, hint: str, checked: bool, on_toggled) -> ToggleSwitch:
        """一行开关：左边名称、右边开关，下面一行灰色说明。on_toggled 返回 False 时开关退回原状态。"""
        row = QHBoxLayout()
        row.addWidget(self.text_label(label, size_key="FONT_SIZE_BASE", wrap=False))
        row.addStretch()
        switch = ToggleSwitch(checked)

        def toggled(value: bool) -> None:
            if on_toggled(value) is False:
                switch.setChecked(not value)

        switch.toggled.connect(toggled)
        row.addWidget(switch)
        layout.addLayout(row)
        if hint:
            self._hint(layout, hint)
        return switch

    def _button(self, layout: QVBoxLayout, label: str, hint: str, button_text: str, on_click,
                value=None) -> QPushButton:
        """一行入口：左边名称（value 给出时下面显示当前值），右边按钮，再下面灰色说明。
        value 是返回当前值文字的函数，点按钮做完后自动刷新。"""
        row = QHBoxLayout()
        texts = QVBoxLayout()
        texts.setSpacing(2)
        texts.addWidget(self.text_label(label, size_key="FONT_SIZE_BASE", wrap=False))
        if value is not None:
            value_label = self.text_label(value(), size_key="FONT_SIZE_SM")
            value_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            texts.addWidget(value_label)
            self._value_refreshers.append(lambda: value_label.setText(value()))
        row.addLayout(texts, 1)
        button = QPushButton(button_text)
        button.setAutoDefault(False)

        def clicked() -> None:
            on_click()
            self._refresh_values()

        button.clicked.connect(clicked)
        row.addWidget(button, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(row)
        if hint:
            self._hint(layout, hint)
        return button

    def _choice_buttons(self, layout: QVBoxLayout, label: str, choices: list[tuple[str, str]], current,
                        on_pick) -> None:
        """一组互斥按钮（选中的实心主题色，其余描边），current() 返回当前选中的键。"""
        layout.addWidget(self.text_label(label, size_key="FONT_SIZE_BASE", wrap=False))
        row = QHBoxLayout()
        row.setSpacing(6)
        buttons: dict[str, QPushButton] = {}

        def sync() -> None:
            selected = current()
            for key, btn in buttons.items():
                dialogs.style_button(btn, "" if key == selected else "secondary")

        for key, text in choices:
            btn = QPushButton(text)
            btn.setAutoDefault(False)
            btn.clicked.connect(lambda _checked=False, k=key: (on_pick(k), sync()))
            row.addWidget(btn)
            buttons[key] = btn
        row.addStretch()
        layout.addLayout(row)
        sync()

    def _refresh_values(self) -> None:
        for refresh in self._value_refreshers:
            refresh()

    # ── 各分类 ──────────────────────────────────────────────────────────
    def _fill_general(self, page: QVBoxLayout) -> None:
        card, layout = section_card()
        lang_row = QHBoxLayout()
        lang_row.addWidget(self.text_label(t("settings.language_label"), size_key="FONT_SIZE_BASE", wrap=False))
        lang_row.addStretch()
        lang = QComboBox()
        for code, key in (("zh", "menu.lang_zh"), ("en", "menu.lang_en")):
            lang.addItem(t(key), code)
        lang.setCurrentIndex(max(0, lang.findData(get_lang())))
        lang.activated.connect(lambda index: self._switch_language(lang.itemData(index)))
        lang_row.addWidget(lang)
        layout.addLayout(lang_row)
        self._hint(layout, t("settings.language_hint"))
        page.addWidget(card)

        card, layout = section_card()
        self._switch(layout, t("settings.minimize_on_close_label"), t("settings.minimize_on_close_hint"),
                     app_settings.get_minimize_on_close(), app_settings.set_minimize_on_close)
        self._switch(layout, t("about.remind_update_label"), t("settings.remind_update_hint"),
                     app_settings.get_remind_update_enabled(), app_settings.set_remind_update_enabled)
        self._switch(layout, t("settings.lite_mode_label"), t("settings.lite_mode_hint"),
                     app_settings.get_lite_mode_enabled(), self._window.set_lite_mode)
        page.addWidget(card)

        card, layout = section_card()
        mode_hint = "settings.app_mode_client" if self._window.client_mode else "settings.app_mode_full"
        self._button(layout, t("settings.app_mode_label"), t(mode_hint),
                     self._window.app_mode_switch_text(), self._window.switch_app_mode)
        page.addWidget(card)

    def _fill_appearance(self, page: QVBoxLayout) -> None:
        card, layout = section_card()
        self._choice_buttons(layout, t("settings.color_theme_label"),
                             [(name, t(f"theme.{name}")) for name in THEME_NAMES],
                             lambda: theme.name, theme.set_theme)
        layout.addSpacing(4)
        self._choice_buttons(layout, t("settings.color_scheme_label"),
                             [(key, t(f"theme.scheme_{key}")) for key in app_settings.COLOR_SCHEMES],
                             lambda: theme.color_scheme, theme.set_color_scheme)
        page.addWidget(card)

        card, layout = section_card()
        self._switch(layout, t("theme.ornaments"), t("settings.ornaments_hint"),
                     app_settings.get_window_ornaments_enabled(), self._set_ornaments)
        self._button(layout, t("settings.custom_bg_label"), "", t("settings.open_btn"),
                     self._window.show_custom_bg_dialog)
        self._button(layout, t("settings.font_label"), "", t("settings.open_btn"),
                     self._window.show_font_settings_dialog)
        page.addWidget(card)

    def _fill_hosting(self, page: QVBoxLayout) -> None:
        card, layout = section_card()
        self._button(layout, t("settings.scenario_row"), t("settings.scenario_hint"), t("settings.open_btn"),
                     self._window.show_scenario_dialog)
        self._button(layout, t("settings.klei_root_label"), t("settings.klei_root_hint"), t("settings.open_btn"),
                     self._window.show_klei_root_dialog, value=_klei_root_text)
        self._switch(layout, t("settings.hide_local_saves"), t("settings.hide_local_saves_hint"),
                     app_settings.get_hide_local_saves(), self._window.set_hide_local_saves)
        page.addWidget(card)

        card, layout = section_card()
        self._button(layout, t("local.unattended_settings_btn"), t("settings.unattended_hint"),
                     t("settings.open_btn"), self._window.show_unattended_dialog)
        page.addWidget(card)

    def _fill_network(self, page: QVBoxLayout) -> None:
        card, layout = section_card()
        self._button(layout, t("settings.public_host_row"), t("settings.public_host_hint"), t("settings.open_btn"),
                     self._window.show_public_host_dialog,
                     value=lambda: app_settings.get_public_connect_host() or t("settings.public_host_auto"))
        self._switch(layout, t("settings.connect_code_use_ip"), t("settings.connect_code_use_ip_hint"),
                     app_settings.get_connect_code_use_ip(), self._window.set_connect_code_use_ip)
        page.addWidget(card)

    def _fill_system(self, page: QVBoxLayout) -> None:
        card, layout = section_card()
        self._button(layout, t("settings.cache_dir_label"), t("settings.cache_dir_hint"), t("settings.open_btn"),
                     self._window.show_cache_dir_dialog, value=lambda: str(cache_root_dir()))
        self._button(layout, t("app.clear_cache_dir"), t("settings.clear_cache_hint"), t("app.clear_cache_dir"),
                     self._window.clear_cache_dir)
        page.addWidget(card)

        card, layout = section_card()
        self._button(layout, t("settings.defender_row"), t("settings.defender_hint"), t("settings.open_btn"),
                     self._window.show_defender_dialog)
        self._button(layout, t("app.install_vcredist"), t("app.install_vcredist_hint"), t("app.install_vcredist"),
                     self._window.install_vcredist)
        page.addWidget(card)

    # ── 动作 ────────────────────────────────────────────────────────────
    def _switch_language(self, lang: str) -> None:
        if lang == get_lang():
            return
        category = self._current_category()
        self._window.switch_language(lang)
        self._build(category)

    def _set_ornaments(self, enabled: bool):
        """轻量模式下点缀不显示，主窗口会弹提示并不保存，开关退回。"""
        self._window.set_ornaments_enabled(enabled)
        return app_settings.get_window_ornaments_enabled() == enabled


def _klei_root_text() -> str:
    path = app_settings.get_klei_root_override() or auto_klei_root()
    return str(path) if path else t("env.not_found")
