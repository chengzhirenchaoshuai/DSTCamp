"""统一的「设置」窗口：左侧分类，右侧该分类的设置项，改动立即生效（不设确定/取消）。

分类：常规、外观、开服、无人值守、联机、存储与系统；客户端模式只有常规和外观。
跟当前页面绑定的设置（内网穿透面板里的节点设置、SteamCMD 设置）留在原处，不放进这里；
各存档的崩溃/更新自动重启开关放在「无人值守」顶部，作用于打开窗口时本地服务器页选中的存档。流程较复杂的项（开服场景、服务器存档目录、缓存目录、Defender 排除项）
沿用原来的弹窗，这里放入口按钮和当前值；背景图、字体、无人值守、公网直连地址直接在页面里设置。
"""

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImageReader, QIntValidator, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QColorDialog, QComboBox, QFileDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
    QScrollArea, QSizePolicy, QSlider, QStackedWidget, QStyle, QStyleOptionSlider, QVBoxLayout, QWidget,
)

from dstools.i18n import get_lang, t
from dstools.qt import click_effect, dialogs
from dstools.features.local_service.autostart import startup_problem
from dstools.features.local_service.connect_address import check_public_host
from dstools.qt.theme import FONT_SIZE_LEVELS, THEME_NAMES, freetype_engine_active, theme
from dstools.qt.widgets import ColorSwatch, ToggleSwitch, section_card
from dstools.shared import app_settings
from dstools.shared.custom_background import get_custom_bg_path, preview_bg_path, set_custom_bg_image
from dstools.shared.discovery import auto_klei_root
from dstools.shared.font_styles import FONT_FAMILY_BY_STYLE, FONT_STYLE_NAMES
from dstools.shared.resource_paths import cache_root_dir

CATEGORIES = ("general", "appearance", "hosting", "unattended", "network", "system")
CLIENT_CATEGORIES = ("general", "appearance")  # 客户端模式不开服，只留这两类
_NAV_WIDTH = 150
_WINDOW_HEIGHT = 640
_WIDTH_SLACK = 40  # 默认宽度比内容所需最小宽度多出的余量


class SettingsWindow(dialogs.Dialog):
    def __init__(self, window, category: str = "general"):
        super().__init__(window, t("settings.window_title"), "lg")
        self._window = window
        self._categories = CLIENT_CATEGORIES if window.client_mode else CATEGORIES
        self._value_refreshers: list = []  # 从子弹窗回来后刷新显示的当前值
        self._on_close: list = []  # 关窗口前要做的事（输入框可能还没触发 editingFinished）

        row = QHBoxLayout()
        row.setSpacing(12)
        self._nav = QListWidget()
        self._nav.setFixedWidth(_NAV_WIDTH)
        self._nav.setFont(theme.font("FONT_SIZE_BASE"))
        self._nav.setStyleSheet("QListWidget { outline: none; }")  # 去掉选中项的虚线焦点框，选中底色已经足够醒目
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
        self._fit_content_width()
        # 默认比放下内容的最小宽度再宽一点，右边不至于刚好贴着滚动条
        dialogs.fit_to_screen(self, self.minimumWidth() + _WIDTH_SLACK, _WINDOW_HEIGHT)
        # 换字体样式、字体大小后内容宽度会变；关窗口时断开（theme 是全局对象，窗口关了它还在）
        theme.changed.connect(self._on_theme_changed)

    # ── 搭建 ────────────────────────────────────────────────────────────
    def _build(self, category: str) -> None:
        """（重新）生成全部分类页；切换语言后整体重建，保持当前分类。"""
        self._flush()
        self._value_refreshers.clear()
        self._on_close.clear()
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
            # 隐藏的分类页显示出来才按当前字号排版，之前量到的宽度可能偏小
            self._on_theme_changed()

    def _on_theme_changed(self) -> None:
        # 排版要等事件循环处理完布局请求，延后再算；以本窗口为上下文，窗口先销毁时定时器随之作废
        QTimer.singleShot(0, self, self._fit_content_width)

    def _fit_content_width(self) -> None:
        """窗口最小宽度跟着内容走（最宽的分类页放得下、不出横向滚动条），不超过屏幕工作区；
        比最小宽度窄时撑开。字体大小、字体样式、语言变了内容宽度会变，要再调一次。"""
        # 内容不在滚动区的布局里，内容字号变了不会让外层布局缓存的最小尺寸失效，要手动通知
        for index in range(self._stack.count()):
            self._stack.widget(index).updateGeometry()
        self.layout().activate()
        area = dialogs.screen_work_area(self)
        need = min(max(dialogs.DIALOG_WIDTHS["lg"], self.minimumSizeHint().width()), area.width())
        self.setMinimumWidth(need)
        if self.width() < need:
            self.resize(need, self.height())

    @staticmethod
    def _page(fill) -> QScrollArea:
        content = QWidget()
        layout = QVBoxLayout(content)
        # 右边留出与竖向滚动条的间隔，卡片边框不贴着滚动条
        layout.setContentsMargins(0, 0, 10, 0)
        layout.setSpacing(10)
        fill(layout)
        layout.addStretch(1)
        scroll = _PageScroll()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(content)
        # setWidget 会给内容开自动填充底色（系统窗口灰），关掉让对话框的主题底色透出来
        content.setAutoFillBackground(False)
        scroll.viewport().setAutoFillBackground(False)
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

    def _choice_buttons(self, layout: QVBoxLayout, label: str | None, choices: list[tuple[str, str]], current,
                        on_pick):
        """一组互斥按钮（选中的实心主题色，其余描边），current() 返回当前选中的键；label 为 None 时不加标题。
        返回刷新选中状态的函数（选项被别处改了时调用）。"""
        if label is not None:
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
            # 靠实心/淡底表示选中哪一项：关掉「区分主次按钮」后也保留次要样式（见 theme.qss）
            btn.setProperty("choice", True)
            btn.clicked.connect(lambda _checked=False, k=key: (on_pick(k), sync()))
            row.addWidget(btn)
            buttons[key] = btn
        row.addStretch()
        layout.addLayout(row)
        sync()
        return sync

    def _refresh_values(self) -> None:
        for refresh in self._value_refreshers:
            refresh()

    def _flush(self) -> None:
        for action in self._on_close:
            action()

    def done(self, result: int) -> None:
        self._flush()
        try:
            theme.changed.disconnect(self._on_theme_changed)
        except (RuntimeError, TypeError):  # done() 可能被调用两次，第二次已经断开
            pass
        super().done(result)

    def _number(self, layout: QVBoxLayout, label: str, hint: str, value: int, value_range: tuple[int, int],
                save, default: int) -> QLineEdit:
        """一行数字输入：编辑完成（回车、失焦、关窗口）时保存，越界的值夹到合法范围并回显实际值。"""
        row = QHBoxLayout()
        row.addWidget(self.text_label(label, size_key="FONT_SIZE_BASE", wrap=False))
        row.addStretch()
        edit = QLineEdit(str(value))
        edit.setFixedWidth(90)
        edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        edit.setValidator(QIntValidator(*value_range))

        def commit() -> None:
            text = edit.text().strip()
            edit.setText(str(save(int(text) if text.isdigit() else default)))

        edit.editingFinished.connect(commit)
        self._on_close.append(commit)
        row.addWidget(edit)
        layout.addLayout(row)
        if hint:
            self._hint(layout, hint)
        return edit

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
        page.addWidget(card)

        card, layout = section_card()
        self._switch(layout, t("settings.minimize_on_close_label"), t("settings.minimize_on_close_hint"),
                     app_settings.get_minimize_on_close(), app_settings.set_minimize_on_close)
        self._switch(layout, t("settings.lite_mode_label"), t("settings.lite_mode_hint"),
                     app_settings.get_lite_mode_enabled(), self._window.set_lite_mode)
        # 客户端模式只有加入房间一页，好友直连就是全部功能，不给关
        if not self._window.client_mode:
            self._switch(layout, t("settings.netbridge_feature_label"), t("settings.netbridge_feature_hint"),
                         app_settings.get_netbridge_feature_enabled(), self._window.set_netbridge_feature)
        page.addWidget(card)

        card, layout = section_card()
        current_mode = "client" if self._window.client_mode else "full"
        # 两种模式并排，当前的实心；点另一个确认后重启生效，取消则保持不变
        self._choice_buttons(layout, t("settings.app_mode_label"),
                             [("full", t("settings.app_mode_full_btn")), ("client", t("settings.app_mode_client_btn"))],
                             lambda: current_mode,
                             lambda mode: mode != current_mode and self._window.switch_app_mode())
        self._hint(layout, t("settings.app_mode_hint"))
        page.addWidget(card)

    def _fill_appearance(self, page: QVBoxLayout) -> None:
        card, layout = section_card()
        self._choice_buttons(layout, t("settings.color_scheme_label"),
                             [(key, t(f"theme.scheme_{key}")) for key in app_settings.COLOR_SCHEMES],
                             lambda: theme.color_scheme, theme.set_color_scheme)
        page.addWidget(card)
        for dark in (False, True):
            self._fill_scheme(page, dark)

        card, layout = section_card()
        self._switch(layout, t("theme.ornaments"), t("settings.ornaments_hint"),
                     app_settings.get_window_ornaments_enabled(), self._set_ornaments)
        self._switch(layout, t("settings.button_tiers_label"), t("settings.button_tiers_hint"),
                     theme.button_tiers, theme.set_button_tiers)
        # 点选项按钮本身就会以新选的特效响应，等于当场预览
        colors_box = QWidget()
        refresh_colors = None

        def pick_effect(kind: str) -> None:
            click_effect.set_effect(kind)
            colors_box.setVisible(kind != "off")
            if refresh_colors is not None:
                refresh_colors()  # 颜色按特效分开保存，换特效后色块和配色按钮显示新特效的
            self._on_theme_changed()  # 特效颜色一行显隐后重算宽度

        self._choice_buttons(layout, t("settings.click_effect_label"),
                             [(key, t(f"settings.click_effect_{key}")) for key in app_settings.CLICK_EFFECTS],
                             app_settings.get_click_effect, pick_effect)
        self._hint(layout, t("settings.click_effect_hint"))
        refresh_colors = self._fill_effect_colors(colors_box)
        layout.addWidget(colors_box)  # 先挂上父控件再设显隐，无父控件时设可见会闪出独立窗口
        colors_box.setVisible(app_settings.get_click_effect() != "off")
        page.addWidget(card)
        self._fill_font(page)

    def _fill_effect_colors(self, box: QWidget):
        """当前点击特效的颜色：浅色、深色两个色块（点开 Qt 取色窗口自选），加「跟随主题 / 牛油果」现成配色。
        各特效分开保存，改的是当前选中的特效；点击特效关闭时不显示。改完在鼠标处按新颜色重播一次，当场预览。
        返回刷新函数（换了特效时调用）。"""
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(self.text_label(t("settings.click_colors_label"), size_key="FONT_SIZE_BASE", wrap=False))
        row.addSpacing(6)
        swatches: list[ColorSwatch] = []
        sync_presets = None

        def refresh() -> None:
            for swatch in swatches:
                swatch.update()
            if sync_presets is not None:
                sync_presets()

        def pick(index: int) -> None:
            kind = app_settings.get_click_effect()
            colors = list(click_effect.effect_colors(kind))
            chosen = QColorDialog.getColor(QColor(colors[index]), self, t("settings.click_colors_pick_title"))
            if not chosen.isValid():
                return
            colors[index] = chosen.name()
            app_settings.set_click_effect_colors(kind, (colors[0], colors[1]))
            refresh()

        for index, key in enumerate(("light", "dark")):
            swatch = ColorSwatch(lambda i=index: click_effect.effect_colors(app_settings.get_click_effect())[i],
                                 t("settings.click_colors_pick_tip"))
            swatch.clicked.connect(lambda _checked=False, i=index: pick(i))
            swatches.append(swatch)
            row.addWidget(swatch)
            row.addWidget(self.text_label(t(f"settings.click_colors_{key}"), size_key="FONT_SIZE_SM", wrap=False))
            row.addSpacing(8)
        row.addStretch()
        layout.addLayout(row)

        def current_preset() -> str:
            custom = app_settings.get_click_effect_colors(app_settings.get_click_effect())
            if custom is None:
                return "theme"
            for name, colors in click_effect.COLOR_PRESETS.items():
                if tuple(c.lower() for c in custom) == tuple(c.lower() for c in colors):
                    return name
            return "custom"  # 自选的颜色：两个配色按钮都不选中

        def pick_preset(name: str) -> None:
            app_settings.set_click_effect_colors(app_settings.get_click_effect(), click_effect.COLOR_PRESETS.get(name))
            for swatch in swatches:
                swatch.update()
            click_effect.replay_last()

        sync_presets = self._choice_buttons(
            layout, None,
            [(name, t(f"settings.click_colors_preset_{name}")) for name in ("theme", *click_effect.COLOR_PRESETS)],
            current_preset, pick_preset)
        self._hint(layout, t("settings.click_colors_hint"))
        return refresh

    def _fill_scheme(self, page: QVBoxLayout, dark: bool) -> None:
        """浅色或深色模式一张卡片：颜色主题 + 背景图。改不在用的那个模式只保存，切到该模式时生效。"""
        card, layout = section_card(t("settings.custom_bg_dark" if dark else "settings.custom_bg_light"))
        choices = [(name, t(f"theme.{name}")) for name in THEME_NAMES]
        if dark:  # 深色可沿用浅色的主题（之后改浅色主题时跟着变）
            choices.insert(0, ("follow", t("settings.custom_bg_dark_follow")))
        self._choice_buttons(layout, t("settings.color_theme_label"), choices,
                             lambda: "follow" if dark and theme.dark_theme_follows_light else theme.theme_name(dark),
                             lambda name: theme.set_theme_for(dark, None if name == "follow" else name))
        layout.addSpacing(6)
        self._background_slot(layout, dark)
        if app_settings.get_lite_mode_enabled():
            # 轻量模式不加载背景图，这里照常可选，关掉轻量模式后才显示
            self._hint(layout, t("settings.custom_bg_lite_hint"))
        page.addWidget(card)

    def _background_slot(self, layout: QVBoxLayout, dark: bool) -> None:
        """一套背景图：左边缩略图，右边名称与文件名、选项按钮、选图按钮、不透明度滑块。
        浅色：使用 / 不使用；深色：沿用浅色 / 单独设置 / 不使用。「不使用」只是不显示，图片保留，
        缩略图照常显示但变淡，误点了可以直接改回来。"""
        slot = QHBoxLayout()
        slot.setSpacing(12)
        thumb = _Thumbnail()
        slot.addWidget(thumb, 0, Qt.AlignmentFlag.AlignTop)
        column = QVBoxLayout()
        column.setSpacing(6)
        title = QHBoxLayout()
        title.addWidget(self.text_label(t("settings.custom_bg_label"), size_key="FONT_SIZE_BASE", wrap=False))
        status = self.text_label("", muted=True, size_key="FONT_SIZE_SM")
        title.addWidget(status, 1)
        column.addLayout(title)
        slot.addLayout(column, 1)
        layout.addLayout(slot)

        def pick_file() -> bool:
            path_str, _ = QFileDialog.getOpenFileName(
                self, t("settings.custom_bg_choose"), "",
                f"{t('settings.custom_bg_filetypes')} (*.png *.jpg *.jpeg *.bmp *.gif)")
            if not path_str:
                return False
            set_custom_bg_image(Path(path_str), dark)
            return True

        if dark:
            modes = [(mode, t(f"settings.custom_bg_dark_{mode}")) for mode in app_settings.CUSTOM_BG_DARK_MODES]
            current_mode = app_settings.get_custom_bg_dark_mode
        else:
            modes = [("on", t("settings.custom_bg_light_on")), ("off", t("settings.custom_bg_light_off"))]
            current_mode = lambda: "on" if app_settings.get_custom_bg_light_enabled() else "off"  # noqa: E731

        def pick_mode(mode: str) -> None:
            if mode == current_mode():
                return
            # 要用自己的图却还没有图时先选一张，取消则保持原来的选项
            if mode in ("custom", "on") and get_custom_bg_path(dark) is None and not pick_file():
                return
            if dark:
                app_settings.set_custom_bg_dark_mode(mode)
            else:
                app_settings.set_custom_bg_light_enabled(mode == "on")
            self._background_changed()

        self._value_refreshers.append(self._choice_buttons(column, None, modes, current_mode, pick_mode))

        def choose() -> None:
            if not pick_file():
                return
            if dark:
                app_settings.set_custom_bg_dark_mode("custom")
            else:
                app_settings.set_custom_bg_light_enabled(True)  # 选了新图就是要用它
            self._background_changed()

        file_row = QWidget()
        buttons = QHBoxLayout(file_row)
        buttons.setContentsMargins(0, 0, 0, 0)
        choose_btn = QPushButton(t("settings.custom_bg_choose"))
        choose_btn.setAutoDefault(False)
        choose_btn.clicked.connect(choose)
        buttons.addWidget(choose_btn)
        buttons.addStretch()
        column.addWidget(file_row)

        opacity_row = QWidget()
        row = QHBoxLayout(opacity_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.text_label(t("settings.custom_bg_opacity_label"), size_key="FONT_SIZE_SM", wrap=False))
        slider = _JumpSlider(Qt.Orientation.Horizontal)
        slider.setRange(0, 100)
        slider.setValue(round(app_settings.get_custom_bg_opacity(dark) * 100))
        slider.setFixedWidth(160)

        def save_opacity() -> None:
            app_settings.set_custom_bg_opacity(slider.value() / 100, dark)

        def opacity_changed(value: int) -> None:
            if theme.dark == dark:  # 只有正在显示的这一套才实时预览；绘制时现读 opacity，无需节流
                self._window.background.opacity = value / 100
                self._window.text_halo.refresh()  # 拉到 0 时卸掉文字描边，跨过明暗临界点时整窗换深浅字
                self._window.update()
            if not slider.isSliderDown():  # 点击、键盘直接改值时立即持久化，拖动中等松开
                save_opacity()

        slider.valueChanged.connect(opacity_changed)
        slider.sliderReleased.connect(save_opacity)
        row.addWidget(slider)
        row.addStretch()
        column.addWidget(opacity_row)
        column.addStretch()

        def show_state() -> None:
            path, active = preview_bg_path(dark)
            thumb.set_image(path, self._window.devicePixelRatioF(), active)
            mode = current_mode()
            own = get_custom_bg_path(dark)
            if mode in ("custom", "on"):
                status.setText(own.name if own is not None else t("settings.custom_bg_none"))
            else:
                status.setText("")  # 沿用浅色 / 不使用：选项按钮本身已经表明
            file_row.setVisible(not dark or mode == "custom")  # 深色只有单独设置时才选图
            opacity_row.setVisible(active)

        self._value_refreshers.append(show_state)  # 浅色那张变了，深色"沿用"的缩略图也要跟着变
        show_state()

    def _background_changed(self) -> None:
        self._refresh_values()
        self._window.background.reload()
        self._window.text_halo.refresh()
        self._window.update()

    def _fill_font(self, page: QVBoxLayout) -> None:
        """字体样式做成同样大小的卡片，卡片里直接用该字体渲染（所见即所选），点了立即生效。"""
        card, layout = section_card(t("settings.font_label"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        cards: dict[str, _FontChoiceCard] = {}
        # 字体引擎只能在启动时选（像素字体用 FreeType，其它用系统 DirectWrite），当前
        # 样式与引擎不匹配时提示重启，见 app.py。
        restart_hint = self.text_label(t("settings.font_restart_hint"), muted=True, size_key="FONT_SIZE_XS")

        def pick(style: str) -> None:
            theme.set_font_style(style)
            for name, choice in cards.items():
                choice.set_selected(name == style)
            restart_hint.setVisible((theme.font_style == "pixel") != freetype_engine_active())

        for column, style in enumerate(FONT_STYLE_NAMES):
            choice = _FontChoiceCard(style)
            choice.set_selected(style == theme.font_style)
            choice.clicked.connect(pick)
            grid.addWidget(choice, 0, column)
            grid.setColumnStretch(column, 1)  # 卡片等宽
            cards[style] = choice
        layout.addLayout(grid)
        layout.addWidget(restart_hint)
        restart_hint.setVisible((theme.font_style == "pixel") != freetype_engine_active())
        layout.addSpacing(4)
        # 字体大小档位：缩放系数作用于全部字体样式，像素字体接近 12 整数倍物理像素时再吸附。
        self._choice_buttons(layout, t("settings.font_size_label"),
                             [(key, t(f"settings.font_size_{key}")) for key, _scale in FONT_SIZE_LEVELS],
                             lambda: theme.font_size_level, theme.set_font_size_level)
        page.addWidget(card)

    def _fill_hosting(self, page: QVBoxLayout) -> None:
        card, layout = section_card()
        self._button(layout, t("settings.scenario_row"), t("settings.scenario_hint"), t("settings.open_btn"),
                     self._window.show_scenario_dialog)
        self._button(layout, t("settings.klei_root_label"), t("settings.klei_root_short"), t("settings.open_btn"),
                     self._window.show_klei_root_dialog, value=_klei_root_text)
        self._switch(layout, t("settings.hide_local_saves"), t("settings.hide_local_saves_hint"),
                     app_settings.get_hide_local_saves(), self._window.set_hide_local_saves)
        page.addWidget(card)

    def _fill_unattended(self, page: QVBoxLayout) -> None:
        """顶部是当前存档的崩溃/更新自动重启开关（按存档保存），下面是全局选项。"""
        local = self._window.pages.get("local")
        cluster = local.unattended_cluster() if local is not None else None
        if cluster is None:
            card, layout = section_card()
            self._hint(layout, t("unattended.no_cluster"))
        else:
            card, layout = section_card(t("unattended.cluster_section", name=cluster.name))
            key = str(cluster.path)
            self._switch(layout, t("local.auto_restart_label"), t("local.auto_restart_tooltip"),
                         app_settings.get_auto_restart_enabled(key),
                         lambda checked: local.set_auto_restart_for(cluster, checked))
            self._switch(layout, t("local.update_restart_label"), t("local.update_restart_tooltip"),
                         app_settings.get_update_restart_enabled(key),
                         lambda checked: local.set_update_restart_for(cluster, checked))
        page.addWidget(card)

        card, layout = section_card(t("unattended.update_section"))
        low, high = app_settings.UPDATE_COUNTDOWN_MINUTES_RANGE
        self._number(layout, t("unattended.countdown_label"), t("unattended.countdown_hint", low=low, high=high),
                     app_settings.get_update_countdown_minutes(), app_settings.UPDATE_COUNTDOWN_MINUTES_RANGE,
                     app_settings.set_update_countdown_minutes, app_settings.UPDATE_COUNTDOWN_MINUTES_DEFAULT)
        wait_minutes: list[QLineEdit] = []

        def wait_empty_toggled(enabled: bool) -> None:
            app_settings.set_update_wait_empty(enabled)
            for edit in wait_minutes:
                edit.setEnabled(enabled)

        self._switch(layout, t("unattended.wait_empty_label"), "", app_settings.get_update_wait_empty(),
                     wait_empty_toggled)
        low, high = app_settings.UPDATE_WAIT_EMPTY_MINUTES_RANGE
        edit = self._number(layout, t("unattended.wait_empty_minutes_label"),
                            t("unattended.wait_empty_hint", low=low, high=high),
                            app_settings.get_update_wait_empty_minutes(), app_settings.UPDATE_WAIT_EMPTY_MINUTES_RANGE,
                            app_settings.set_update_wait_empty_minutes,
                            app_settings.UPDATE_WAIT_EMPTY_MINUTES_DEFAULT)
        edit.setEnabled(app_settings.get_update_wait_empty())
        wait_minutes.append(edit)
        page.addWidget(card)

        card, layout = section_card(t("unattended.hang_section"))
        self._switch(layout, t("unattended.hang_label"), t("unattended.hang_hint"),
                     app_settings.get_hang_restart_enabled(), app_settings.set_hang_restart_enabled)
        page.addWidget(card)

        card, layout = section_card(t("unattended.boot_section"))
        self._switch(layout, t("unattended.keep_awake_label"), t("unattended.keep_awake_hint"),
                     app_settings.get_keep_awake_enabled(), app_settings.set_keep_awake_enabled)

        def show_autostart_status() -> None:
            """开关开着时显示下次开机恢复哪些存档；启动项被禁用或被删时用醒目的颜色说明怎么办。"""
            enabled = app_settings.get_autostart_enabled()
            issue = startup_problem(enabled)
            problem.setVisible(issue is not None)
            if issue is not None:
                problem.setText(t(f"unattended.autostart_{issue}"))
            names = self._resume_cluster_names()
            status.setVisible(enabled and issue is None)
            status.setText(t("unattended.autostart_next", names=("、" if get_lang() == "zh" else ", ").join(names))
                           if names else t("unattended.autostart_next_none"))

        def autostart_toggled(enabled: bool) -> bool:
            ok = self._set_autostart(enabled)
            show_autostart_status()
            return ok

        self._switch(layout, t("unattended.autostart_label"), t("unattended.autostart_hint"),
                     app_settings.get_autostart_enabled(), autostart_toggled)
        status = self._hint(layout, "")  # 状态放在开关和说明下面
        problem = self.error_label()
        layout.addWidget(problem)
        show_autostart_status()
        self._value_refreshers.append(show_autostart_status)
        self._switch(layout, t("unattended.launch_resume_label"), t("unattended.launch_resume_hint"),
                     app_settings.get_launch_resume_enabled(), app_settings.set_launch_resume_enabled)
        self._choice_buttons(layout, t("unattended.launch_resume_delay_label"),
                             [(seconds, t("unattended.launch_resume_delay_now") if seconds == 0
                               else t("unattended.launch_resume_delay_seconds", seconds=seconds))
                              for seconds in app_settings.LAUNCH_RESUME_DELAYS],
                             app_settings.get_launch_resume_delay, app_settings.set_launch_resume_delay)
        page.addWidget(card)

    def _fill_network(self, page: QVBoxLayout) -> None:
        card, layout = section_card(t("settings.public_host_row"))
        self._hint(layout, t("settings.public_host_hint"))
        row = QHBoxLayout()
        edit = QLineEdit(app_settings.get_public_connect_host())
        edit.setPlaceholderText(t("local.public_host_placeholder"))
        save_btn = QPushButton(t("dlg.unsaved_save_btn"))
        save_btn.setAutoDefault(False)
        auto_btn = dialogs.style_button(QPushButton(t("local.public_host_auto_btn")), "secondary")
        auto_btn.setAutoDefault(False)
        row.addWidget(edit, 1)
        row.addWidget(save_btn)
        row.addWidget(auto_btn)
        layout.addLayout(row)
        error = self.error_label()
        error.hide()
        layout.addWidget(error)

        def save(value: str) -> None:
            value = value.strip()
            problem = check_public_host(value) if value else None  # 留空等于恢复自动检测
            error.setVisible(problem is not None)
            if problem:
                error.setText(t(f"local.public_host_err_{problem}"))
                return
            edit.setText(value)
            if value != app_settings.get_public_connect_host():
                app_settings.set_public_connect_host(value)
                self._window.ctx.public_connect_host_changed.emit()
            dialogs.show_toast(self, t("dlg.save_ok"), near=save_btn)

        save_btn.clicked.connect(lambda: save(edit.text()))
        edit.returnPressed.connect(lambda: save(edit.text()))
        auto_btn.clicked.connect(lambda: save(""))

        def show_toggled(enabled: bool) -> None:
            app_settings.set_show_public_connect(enabled)
            self._window.ctx.public_connect_host_changed.emit()

        layout.addSpacing(4)
        self._switch(layout, t("local.public_host_show_check"), t("settings.public_show_hint"),
                     app_settings.get_show_public_connect(), show_toggled)
        page.addWidget(card)

        card, layout = section_card()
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
        self._on_theme_changed()  # 英文文案更长，按新内容重算宽度

    def _set_autostart(self, enabled: bool) -> bool:
        """写开机启动项；注册表写不进去时开关退回并说明原因。"""
        from dstools.features.local_service.autostart import set_registered
        if set_registered(enabled):
            app_settings.set_autostart_enabled(enabled)
            return True
        dialogs.show_warning(self, t("unattended.autostart_label"), t("unattended.autostart_failed"))
        return False

    def _resume_cluster_names(self) -> list[str]:
        """下次开机会恢复的存档名：记下的世界里属于 Steam 服务器存档的（本地存档、WeGame、已删除的不恢复）。"""
        page = self._window.pages["local"]
        return [cluster.name for cluster in page.resumable_clusters(app_settings.get_resume_shards())]

    def _set_ornaments(self, enabled: bool):
        """轻量模式下点缀不显示，主窗口会弹提示并不保存，开关退回。"""
        self._window.set_ornaments_enabled(enabled)
        return app_settings.get_window_ornaments_enabled() == enabled


class _PageScroll(QScrollArea):
    """分类页的滚动区：最小宽度包含内容的最小宽度和竖向滚动条。

    QScrollArea 默认的最小宽度很小，窗口一窄，内容（如一排七个主题按钮）就比可视区宽，
    出现横向滚动条、卡片右边被竖向滚动条盖住；把内容宽度算进来，窗口就不会比内容窄。"""

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        content = self.widget()
        if content is None:
            return hint
        width = (content.minimumSizeHint().width() + self.verticalScrollBar().sizeHint().width()
                 + 2 * self.frameWidth())
        return QSize(max(hint.width(), width), hint.height())


class _JumpSlider(QSlider):
    """点击滑槽直接跳到点击位置并可接着拖动（默认只按页步进一点）。"""

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            option = QStyleOptionSlider()
            self.initStyleOption(option)
            style = self.style()
            groove = style.subControlRect(QStyle.ComplexControl.CC_Slider, option,
                                          QStyle.SubControl.SC_SliderGroove, self)
            handle = style.subControlRect(QStyle.ComplexControl.CC_Slider, option,
                                          QStyle.SubControl.SC_SliderHandle, self)
            if not handle.contains(event.position().toPoint()):
                span = groove.width() - handle.width()
                pos = round(event.position().x()) - groove.x() - handle.width() // 2
                self.setValue(QStyle.sliderValueFromPosition(
                    self.minimum(), self.maximum(), pos, max(1, span), option.upsideDown))
        super().mousePressEvent(event)  # 此时手柄已在指针下，交给默认处理即开始拖动


class _FontChoiceCard(QWidget):
    """字体选择卡片：上面用该字体写字体名，下面用该字体写一行示例；选中时主题色描边 + 右上角勾，
    悬停时浅色底。三张卡片同样大小。"""

    clicked = Signal(str)

    _SAMPLE = "饥荒 Aa 123"

    def __init__(self, style: str):
        super().__init__()
        self._style = style
        theme.ensure_font_registered(style)  # 预览要用该字体绘制，启动时只注册了当前样式的字体
        self._selected = False
        self._hover = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setMinimumSize(150, 86)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_selected(self, selected: bool) -> None:
        self._selected = selected
        self.update()

    def enterEvent(self, event):
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit(self._style)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        background = theme.color("PRIMARY_LIGHT") if (self._selected or self._hover) else theme.color("CARD_BG")
        if not self._selected and self._hover:
            background.setAlpha(140)
        painter.setBrush(background)
        painter.setPen(QPen(theme.color("PRIMARY" if self._selected else "CARD_BORDER"), 2 if self._selected else 1))
        painter.drawRoundedRect(rect, 10, 10)

        family = FONT_FAMILY_BY_STYLE[self._style]
        # 雅黑、麦圆体在 DirectWrite 默认 hinting 下笔画粗细不均，与 theme.apply_style_hints() 一致禁用。
        hinting = (QFont.HintingPreference.PreferNoHinting if self._style in ("default", "cute")
                   else QFont.HintingPreference.PreferDefaultHinting)
        name_font = QFont(family, theme.palette["FONT_SIZE_MD"])
        name_font.setHintingPreference(hinting)
        name_font.setBold(True)
        painter.setFont(name_font)
        painter.setPen(theme.color("TEXT"))
        painter.drawText(rect.adjusted(12, 10, -28, -rect.height() / 2),
                         int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                         t(f"settings.font_style_{self._style}"))
        sample_font = QFont(family, theme.palette["FONT_SIZE_BASE"])
        sample_font.setHintingPreference(hinting)
        painter.setFont(sample_font)
        painter.setPen(theme.color("TEXT_MUTED"))
        painter.drawText(rect.adjusted(12, rect.height() / 2, -12, -8),
                         int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), self._SAMPLE)
        if self._selected:
            badge = QRectF(rect.right() - 24, rect.top() + 8, 16, 16)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.color("PRIMARY"))
            painter.drawEllipse(badge)
            pen = QPen(theme.color("ON_PRIMARY"), 2)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawPolyline([QPointF(badge.left() + 4, badge.center().y()),
                                  QPointF(badge.left() + 7, badge.bottom() - 4.5),
                                  QPointF(badge.right() - 3.5, badge.top() + 5)])


class _Thumbnail(QWidget):
    """背景图缩略图：按物理像素居中裁剪填满，圆角描边；没有图时画占位文字；不使用时图片变淡并标出「不使用」。
    颜色在 paintEvent 里现取，跟随主题。"""

    _W, _H = 128, 72

    def __init__(self):
        super().__init__()
        self.setFixedSize(self._W, self._H)
        self._pixmap: QPixmap | None = None
        self._key = None
        self._active = True

    def set_image(self, path: Path | None, dpr: float, active: bool = True) -> None:
        key = (str(path), path.stat().st_mtime_ns if path is not None and path.exists() else None, dpr)
        if key != self._key:  # 同一张图不重复读
            self._key = key
            self._pixmap = _load_thumbnail(path, self._W, self._H, dpr) if path is not None else None
        self._active = active
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        clip = QPainterPath()
        clip.addRoundedRect(rect, 6, 6)
        painter.fillPath(clip, theme.color("CARD_BG"))
        text = None
        if self._pixmap is not None:
            painter.save()
            painter.setClipPath(clip)
            painter.setOpacity(1.0 if self._active else 0.3)
            painter.drawPixmap(0, 0, self._pixmap)
            painter.restore()
            if not self._active:
                text = t("settings.custom_bg_light_off")
        else:
            text = t("settings.custom_bg_thumb_none")
        if text:
            painter.setPen(theme.color("TEXT" if self._pixmap is not None else "TEXT_MUTED"))
            painter.setFont(theme.font("FONT_SIZE_SM"))
            painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), text)
        painter.setPen(QPen(theme.color("CARD_BORDER"), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(clip)


def _load_thumbnail(path: Path, width: int, height: int, dpr: float) -> QPixmap | None:
    """读图时直接按目标物理像素缩小（不把大图整张读进内存），再居中裁剪成 width×height 并设 devicePixelRatio。"""
    phys_w, phys_h = round(width * dpr), round(height * dpr)
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid() and size.width() > 0 and size.height() > 0:
        scale = max(phys_w / size.width(), phys_h / size.height())
        reader.setScaledSize(QSize(max(phys_w, round(size.width() * scale)), max(phys_h, round(size.height() * scale))))
    image = reader.read()
    if image.isNull():
        return None
    if image.width() < phys_w or image.height() < phys_h:  # 读不到原始尺寸时退回整张缩放
        image = image.scaled(phys_w, phys_h, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                             Qt.TransformationMode.SmoothTransformation)
    image = image.copy((image.width() - phys_w) // 2, (image.height() - phys_h) // 2, phys_w, phys_h)
    pixmap = QPixmap.fromImage(image)
    pixmap.setDevicePixelRatio(dpr)
    return pixmap


def _klei_root_text() -> str:
    path = app_settings.get_klei_root_override() or auto_klei_root()
    return str(path) if path else t("env.not_found")
