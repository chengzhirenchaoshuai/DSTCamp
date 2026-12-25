"""通用自绘控件：圆角开关、半透明圆角卡片、胶囊页签条、缩放热区（颜色在 paintEvent 里现查）。"""

import ctypes
from ctypes import wintypes

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractButton, QAbstractScrollArea, QComboBox, QFrame, QHBoxLayout, QLabel, QMenu, QScrollArea,
                               QSizePolicy, QStyle, QStyleOptionComboBox, QStylePainter, QToolTip, QVBoxLayout, QWidget)

from dstools.i18n import t
from dstools.qt.text_halo import draw_adaptive_text
from dstools.qt.theme import POPUP_MIN_WIDTH_PROP, theme


def settle_vertical_scrollbar(area: QAbstractScrollArea, content_height) -> None:
    """按不带滚动条时的视口宽度决定竖向滚动条显示与否，并固定下来。

    自绘列表的行高随宽度同比缩放时，若交给 Qt 按需显示：滚动条出现 → 视口变窄 → 内容变矮放得下
    → 滚动条消失 → 视口变宽 → 内容变高放不下……在临界尺寸上无限来回切换，列表"抽搐"（离屏已复现）。
    这里只用满宽判断一次，结果不随滚动条本身变化。content_height(width) 返回该宽度下的内容总高。"""
    full = area.maximumViewportSize()
    need = content_height(max(1, full.width())) > full.height()
    policy = Qt.ScrollBarPolicy.ScrollBarAlwaysOn if need else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    if area.verticalScrollBarPolicy() != policy:
        area.setVerticalScrollBarPolicy(policy)


class ShardCombo(QComboBox):
    """世界（分片）下拉：显示文件夹名，主世界后面加“（主世界）”；世界名存在每一项的 data 里。

    取值、定位一律用 shard_name()/set_current_shard()/find_shard()，不要用 currentText()/findText()
    （主世界那一项的文字带后缀）。切换语言时由 retranslate 调 refresh_labels() 按新语言重拼后缀。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._master = ""

    def showPopup(self) -> None:
        # 坑（离屏点击实测）：子类不重写 showPopup 时，点击展开走不到 theme 打在 QComboBox 上的
        # showPopup 补丁，列表不收窄、没有假透明背景；重写后经 super() 就能走到（wheelEvent/paintEvent 补丁不受影响）
        super().showPopup()

    def _label(self, name: str) -> str:
        return t("world.shard_master_label", name=name) if name and name == self._master else name

    def set_shards(self, names, master: str = "") -> None:
        """整体替换列表（调用方自行 blockSignals）；master 为主世界的文件夹名，排在第一位，其余保持原顺序。"""
        self._master = master
        self.clear()
        names = list(names)
        if master in names:
            names.remove(master)
            names.insert(0, master)
        for name in names:
            self.addItem(self._label(name), name)

    def set_master(self, master: str) -> None:
        self._master = master
        self.refresh_labels()

    def add_shard(self, name: str) -> None:
        self.addItem(self._label(name), name)

    def insert_shard(self, index: int, name: str) -> None:
        self.insertItem(index, self._label(name), name)

    def refresh_labels(self) -> None:
        for index in range(self.count()):
            self.setItemText(index, self._label(self.itemData(index)))

    def shard_name(self) -> str:
        return self.currentData() or ""

    def shard_names(self) -> list[str]:
        return [self.itemData(index) for index in range(self.count())]

    def find_shard(self, name: str) -> int:
        return self.findData(name)

    def set_current_shard(self, name: str) -> None:
        index = self.findData(name)
        if index >= 0:
            self.setCurrentIndex(index)


class ShardSelector(QWidget):
    """世界选择：世界不多于 3 个且放得下时平铺成胶囊页签，一眼看全、点一下就切换；否则显示下拉框。

    接口与 ShardCombo 相同（取值、定位用 shard_name()/set_current_shard()/find_shard()）。列表以内部的
    下拉框 combo 为准，页签只是它的另一种显示；改列表的方法都会重新决定用哪种显示。
    activated(index) 只在用户选择时发出（与 QComboBox 一致），程序设置当前项不发；调用方 blockSignals 照常有效。
    下拉框专有的外观设置（最小宽度、objectName 等）直接设在 combo 上，页签模式下不会撑出空白。"""

    activated = Signal(int)
    MAX_PILLS = 3
    MAX_PILLS_WIDTH = 460  # 页签总宽上限（逻辑像素），世界名很长时退回下拉框，免得把同一行的按钮挤开
    PILLS_RIGHT_GAP = 10  # 页签模式下底槽右侧额外留出的间距（逻辑像素）

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.combo = ShardCombo(self)
        self.combo.activated.connect(self.activated)
        # 页签字号、高度与各页面的子页签一致，外面套一条与下拉框同底色同边框的底槽
        self._pills = _SegmentedPillBar([], self, height=32, pill_height=24, font_size_key="FONT_SIZE_SM",
                                        gap=8, margin=4)
        self._pills.current_changed.connect(self._on_pill_clicked)
        layout.addWidget(self.combo)
        layout.addWidget(self._pills)
        # 字号随主题设置变化，页签宽度跟着变，要重新判断放不放得下
        theme.changed.connect(self._sync)
        self._sync()

    def _on_pill_clicked(self, index: int) -> None:
        self.combo.setCurrentIndex(index)
        self.activated.emit(index)

    def _sync(self) -> None:
        """把列表同步到页签，并决定显示页签还是下拉框。"""
        labels = [self.combo.itemText(index) for index in range(self.combo.count())]
        self._pills.set_labels(labels)
        self._pills.set_current_index(self.combo.currentIndex())
        use_pills = 0 < len(labels) <= self.MAX_PILLS and self._pills.sizeHint().width() <= self.MAX_PILLS_WIDTH
        # 先隐藏再显示，避免两者同时可见的一瞬撑宽布局
        (self.combo if use_pills else self._pills).setVisible(False)
        (self._pills if use_pills else self.combo).setVisible(True)
        # 页签底槽右侧多留一点，与同一行后面的按钮拉开；下拉框保持原来的间距
        self.layout().setContentsMargins(0, 0, self.PILLS_RIGHT_GAP if use_pills else 0, 0)

    def uses_pills(self) -> bool:
        return not self._pills.isHidden()

    # ── 与 ShardCombo 相同的接口 ──────────────────────────────────────
    def set_shards(self, names, master: str = "") -> None:
        self.combo.set_shards(names, master)
        self._sync()

    def set_master(self, master: str) -> None:
        self.combo.set_master(master)
        self._sync()

    def add_shard(self, name: str) -> None:
        self.combo.add_shard(name)
        self._sync()

    def insert_shard(self, index: int, name: str) -> None:
        self.combo.insert_shard(index, name)
        self._sync()

    def removeItem(self, index: int) -> None:
        self.combo.removeItem(index)
        self._sync()

    def clear(self) -> None:
        self.combo.clear()
        self._sync()

    def refresh_labels(self) -> None:
        # 切换语言时由 retranslate 调用：重拼“（主世界）”后缀，页签文字跟着换
        self.combo.refresh_labels()
        self._sync()

    def count(self) -> int:
        return self.combo.count()

    def currentIndex(self) -> int:
        return self.combo.currentIndex()

    def setCurrentIndex(self, index: int) -> None:
        self.combo.setCurrentIndex(index)
        self._pills.set_current_index(self.combo.currentIndex())

    def shard_name(self) -> str:
        return self.combo.shard_name()

    def shard_names(self) -> list[str]:
        return self.combo.shard_names()

    def find_shard(self, name: str) -> int:
        return self.combo.find_shard(name)

    def set_current_shard(self, name: str) -> None:
        index = self.combo.find_shard(name)
        if index >= 0:
            self.setCurrentIndex(index)


class ElidedCombo(QComboBox):
    """收起时固定宽度的下拉框：当前项放不下时末尾显示省略号（Qt 默认直接截掉），悬停提示显示全文；
    展开列表按最长一项加宽（经 theme.POPUP_MIN_WIDTH_PROP 交给全局 showPopup 补丁），能看到完整选项。

    宽度由调用方用 setMinimumContentsLength 等设定；用于选项文字可能很长、又不能挤压同排控件的地方。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.currentIndexChanged.connect(lambda _i: self.setToolTip(self.currentText()))

    def showPopup(self) -> None:
        # 展开时按当前字体量最长一项：文字加列表项左右内边距与滚动条余量
        metrics = self.view().fontMetrics()
        widest = max((metrics.horizontalAdvance(self.itemText(i)) for i in range(self.count())), default=0)
        self.setProperty(POPUP_MIN_WIDTH_PROP, widest + 48)
        # 必须经 super()：子类不重写时点击展开走不到 theme 打在 QComboBox 上的补丁（见 ShardCombo）
        super().showPopup()

    def paintEvent(self, event) -> None:
        opt = QStyleOptionComboBox()
        self.initStyleOption(opt)
        edit = self.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, opt,
                                           QStyle.SubControl.SC_ComboBoxEditField, self)
        room = edit.width() - 4  # 给样式表内边距和字形外伸留几像素
        if self.isEditable() or self.fontMetrics().horizontalAdvance(opt.currentText) <= room:
            super().paintEvent(event)  # 放得下时走原逻辑（含 theme 的 paintEvent 补丁）
            return
        opt.currentText = self.fontMetrics().elidedText(opt.currentText, Qt.TextElideMode.ElideRight, room)
        painter = QStylePainter(self)
        painter.setPen(self.palette().color(QPalette.ColorRole.Text))
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, opt)
        painter.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, opt)


class ToggleSwitch(QWidget):
    """绑定布尔值的圆角开关。``toggled(bool)`` 只在用户点击时发出。"""

    toggled = Signal(bool)

    def __init__(self, checked: bool = False, enabled: bool = True, parent=None):
        super().__init__(parent)
        self._checked = checked
        self.setFixedSize(44, 22)
        self.setEnabled(enabled)
        self.setCursor(Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor)

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, checked: bool) -> None:
        if checked != self._checked:
            self._checked = checked
            self.update()

    def mousePressEvent(self, event):
        if self.isEnabled() and event.button() == Qt.MouseButton.LeftButton:
            self._checked = not self._checked
            self.update()
            self.toggled.emit(self._checked)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        if self.isEnabled():
            color = theme.color("PRIMARY" if self._checked else "CONTROL_OFF")
        else:
            color = theme.color("CONTROL_ON_DISABLED" if self._checked else "CONTROL_OFF_DISABLED")
        painter.setBrush(color)
        painter.drawRoundedRect(QRectF(0, 0, 44, 22), 11, 11)
        painter.setBrush(theme.color("CARD_BG"))
        cx = 33 if self._checked else 11
        painter.drawEllipse(QRectF(cx - 8, 3, 16, 16))


class Card(QWidget):
    """圆角半透明卡片：透出下面的背景图，只画描边和淡淡的底色。"""

    def __init__(self, parent=None, radius: int | None = None, alpha: int = 150,
                 fill_key: str = "CARD_BG", border_key: str = "CARD_BORDER", border: bool | None = None):
        super().__init__(parent)
        self._radius = radius
        self._alpha = alpha
        self._fill_key = fill_key
        self._border_key = border_key
        # None：边框随底色显隐；True/False 让边框独立于底色（alpha=0 + True 即"只有描边、内部透明"）
        self._border = border

    def set_fill_key(self, fill_key: str) -> None:
        if fill_key != self._fill_key:
            self._fill_key = fill_key
            self.update()

    def paintEvent(self, _event):
        show_border = self._border if self._border is not None else (self._alpha > 0)
        if self._alpha <= 0 and not show_border:
            return  # 全透明：连描边一起不画，等于没有这张卡片
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._alpha > 0:
            fill = theme.color(self._fill_key)
            fill.setAlpha(self._alpha)
            painter.setBrush(fill)
        else:
            painter.setBrush(Qt.BrushStyle.NoBrush)
        if show_border:
            painter.setPen(QPen(theme.color(self._border_key), 1))
        else:
            painter.setPen(Qt.PenStyle.NoPen)
        radius = self._radius if self._radius is not None else 22
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)


def clear_layout(layout, keep_last: int = 0) -> None:
    """移除并销毁布局里的控件，保留末尾 keep_last 项（如撑底的弹簧）。

    坑：只 deleteLater() 时旧控件要等回到事件循环才消失，期间会和新建的行重叠、占着尺寸；
    必须先 hide() + setParent(None) 同步摘除。"""
    while layout.count() > keep_last:
        widget = layout.takeAt(0).widget()
        if widget is not None:
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()


def section_card(title: str | None = None) -> tuple[Card, QVBoxLayout]:
    """带可选标题的内容分区卡片，样式跟存档信息页"玩家概览"卡片一致；
    返回 (卡片, 卡片内的纵向布局)，调用方往布局里继续加内容。"""
    card = Card(radius=14, alpha=128, fill_key="CARD_BG_ALT")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(16, 12, 16, 14)
    layout.setSpacing(6)
    if title:
        heading = QLabel(title)
        heading.setProperty("heading", True)
        heading.setFont(theme.font("FONT_SIZE_BASE", bold=True))
        layout.addWidget(heading)
    return card, layout


def mod_format_tag_colors(fmt: str) -> tuple[QColor, QColor]:
    """V1/V2 小标签的（底色, 文字色）。V1 用很浅的琥珀色提醒，V2 用主题浅色再向 OVERLAY 冲淡一半
    （浅色模式 OVERLAY 是白色，深色模式是近卡片的深色）。"""
    if fmt == "V1":
        return theme.color("WARNING_BG"), theme.color("WARNING")
    light, overlay = theme.color("PRIMARY_LIGHT"), theme.color("OVERLAY")
    background = QColor((light.red() + overlay.red()) // 2, (light.green() + overlay.green()) // 2,
                        (light.blue() + overlay.blue()) // 2)
    return background, theme.color("TEXT")


class AutoHideLabel(QLabel):
    """文字为空时自动隐藏的标签：平时为空的错误提示不再白占一行高度。"""

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setVisible(bool(text))

    def setText(self, text: str) -> None:
        super().setText(text)
        self.setVisible(bool(text))


def text_width(widget: QLabel | QAbstractButton, texts) -> int:
    """控件按自己当前的字体与样式表放下 texts 里每条文字所需宽度的最大值（取 Qt 的 sizeHint）。

    定宽不要用 horizontalAdvance 加常数：荆南麦圆体等字体的字形会画出字宽之外，Qt 的 sizeHint
    给这部分留了余量（特大字号下比字宽多约 11px，真机实测），按字宽定宽会把最后一个字裁掉。"""
    widget.ensurePolished()
    old = widget.text()
    try:
        widths = []
        for text in texts:
            widget.setText(text)
            widths.append(widget.sizeHint().width())
    finally:
        widget.setText(old)
    return max(widths, default=0)


def fit_width(base: int, texts, font=None, button: bool = False) -> int:
    """列宽：base 放得下 texts 时就用 base（保持原有排版），大字号或英文放不下时加宽到放得下。
    用一个临时的 QLabel（button=True 时用 QPushButton）按当前全局样式表和给定字体来量。"""
    from PySide6.QtWidgets import QPushButton
    probe = QPushButton() if button else QLabel()
    if font is not None:
        probe.setFont(font)
    return max(base, text_width(probe, texts))


class ElidedLabel(QLabel):
    """单行文字：放得下时照常显示，窗口窄、字号大放不下时按 mode 省略并在悬停提示里给全文，
    不会被布局硬裁掉一截。text() 返回全文。"""

    def __init__(self, text: str = "", mode: Qt.TextElideMode = Qt.TextElideMode.ElideRight, parent=None):
        super().__init__(parent)
        self._full = ""
        self._mode = mode
        self._full_hint = 0
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.setText(text)

    def text(self) -> str:
        return self._full

    def setText(self, text: str) -> None:
        self._full = text
        self._apply()
        self.updateGeometry()

    def _apply(self) -> None:
        # 先放全文，取 Qt 的 sizeHint（含内边距与字形出界的余量），放不下时扣掉这部分余量再省略
        QLabel.setText(self, self._full)
        self._full_hint = QLabel.sizeHint(self).width()
        if self._full_hint <= self.width() or not self._full:
            self.setToolTip("")
            return
        fm = self.fontMetrics()
        pad = self._full_hint - fm.horizontalAdvance(self._full)
        QLabel.setText(self, fm.elidedText(self._full, self._mode, max(0, self.width() - pad)))
        self.setToolTip(self._full)

    def sizeHint(self) -> QSize:
        return QSize(self._full_hint, super().sizeHint().height())

    def minimumSizeHint(self) -> QSize:
        return QSize(min(self._full_hint, 40), super().minimumSizeHint().height())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._apply()
            self.updateGeometry()


class StableWidthLabel(QLabel):
    """在几种文字之间切换的标签：宽度取其中最宽那条所需的宽度，换字时右边的控件不左右跳。

    字体、字号或样式表变了（含运行中切换字体与字号）自动重量，不用写死 setFixedWidth；
    min_width 是最小宽度（几行对齐用）。"""

    def __init__(self, texts=(), text: str = "", min_width: int = 0, parent=None):
        super().__init__(text, parent)
        self._texts = list(texts)
        self._min_width = min_width
        self._width: int | None = None
        self._measuring = False
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)

    def set_texts(self, texts) -> None:
        self._texts = list(texts)
        self._invalidate()

    def setText(self, text: str) -> None:
        super().setText(text)
        if not self._measuring and text not in self._texts:
            self._invalidate()  # 候选以外的文字可能更宽

    def _invalidate(self) -> None:
        self._width = None
        self.updateGeometry()

    def _stable_width(self) -> int:
        if self._width is None:
            self._measuring = True
            try:
                self._width = max(self._min_width, text_width(self, [*self._texts, self.text()]))
            finally:
                self._measuring = False
        return self._width

    def sizeHint(self) -> QSize:
        size = super().sizeHint()
        return size if self._measuring else QSize(self._stable_width(), size.height())

    def minimumSizeHint(self) -> QSize:
        size = super().minimumSizeHint()
        return size if self._measuring else QSize(self._stable_width(), size.height())

    def changeEvent(self, event) -> None:
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._invalidate()
        super().changeEvent(event)


class PillTabBar(QWidget):
    """顶层胶囊页签条。``current_changed(index)`` 只在用户切换时发出。"""

    current_changed = Signal(int)

    def __init__(self, labels: list[str], parent=None, height: int = 44, pill_height: int = 34,
                 font_size_key: str | None = None, gap: int = 6, pad: int | None = None,
                 uniform_width: bool = False, bold: bool = False, margin: int = 24):
        super().__init__(parent)
        self._labels = list(labels)
        # 左右留白：顶层页签条两侧要空出来；放进一行控件里的子页签条传小值，免得与左右控件隔得太开
        self._margin = margin
        self._tooltips: list[str] | None = None  # 每个页签各自的悬停说明，None 时沿用整条的 toolTip
        self._bold = bold  # 主页签文字加粗，子页签保持常规字重
        self._index = 0
        self._hover = -1
        self._pill_h = pill_height
        self._font_size_key = font_size_key  # None 表示用应用默认字体；子页签条传较小的字号键
        self._gap = gap  # 页签之间的间距
        # 页签文字左右内边距：未选中页签只画文字，视觉间隔主要来自这里而不是 gap
        self._pad = pad if pad is not None else (44 if font_size_key is None else 32)
        # 统一用最宽页签的宽度，避免字数不同时大小不一
        self._uniform_width = uniform_width
        self.setFixedHeight(height)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_labels(self, labels: list[str]) -> None:
        self._labels = list(labels)
        self.updateGeometry()  # 文字变长（如"待更新（83）"）时通知布局按新的 sizeHint 重排，否则会被右侧控件压住
        self.update()

    def set_tooltips(self, tooltips: list[str]) -> None:
        """给每个页签单独设悬停说明，顺序与标签一致。"""
        self._tooltips = list(tooltips)

    def event(self, event):
        if event.type() == QEvent.Type.ToolTip and self._tooltips is not None:
            pos = QPointF(event.pos())
            index = next((i for i, r in enumerate(self._rects()) if r.contains(pos)), -1)
            if 0 <= index < len(self._tooltips) and self._tooltips[index]:
                # 带上页签矩形：鼠标移出这个页签时提示自动消失，移到别的页签会重新触发
                QToolTip.showText(event.globalPos(), self._tooltips[index], self,
                                  self._rects()[index].toAlignedRect())
            else:
                QToolTip.hideText()
                event.ignore()
            return True
        return super().event(event)

    def current_index(self) -> int:
        return self._index

    def set_current_index(self, index: int) -> None:
        if index != self._index:
            self._index = index
            self.update()

    def _rects(self) -> list[QRectF]:
        # 从左边距起左对齐绘制（不居中），窗口缩放时页签位置不动
        metrics = QFontMetrics(self._font())
        widths = [metrics.horizontalAdvance(text) + self._pad for text in self._labels]
        if self._uniform_width and widths:
            widths = [max(widths)] * len(widths)
        x = float(self._margin)
        top = (self.height() - self._pill_h) / 2
        rects = []
        for width in widths:
            rects.append(QRectF(x, top, width, self._pill_h))
            x += width + self._gap
        return rects

    def _font(self):
        if self._font_size_key:
            return theme.font(self._font_size_key, bold=self._bold)
        font = self.font()
        font.setBold(self._bold)
        return font

    def sizeHint(self) -> QSize:
        # 坑：放进 QHBoxLayout 并与 addStretch() 抢空间时会被挤成 0 宽，必须提供尺寸提示
        rects = self._rects()
        width = int(rects[-1].right()) + self._margin if rects else 0
        return QSize(width, self.height())

    def mouseMoveEvent(self, event):
        hover = next((i for i, r in enumerate(self._rects()) if r.contains(event.position())), -1)
        if hover != self._hover:
            self._hover = hover
            self.update()

    def leaveEvent(self, _event):
        self._hover = -1
        self.update()

    def mousePressEvent(self, event):
        for i, rect in enumerate(self._rects()):
            if rect.contains(event.position()) and i != self._index:
                self._index = i
                self.update()
                self.current_changed.emit(i)
                return

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setFont(self._font())
        for i, rect in enumerate(self._rects()):
            selected = i == self._index
            if selected or i == self._hover:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(theme.color("PRIMARY") if selected else theme.color("PRIMARY_LIGHT"))
                painter.drawRoundedRect(rect, self._pill_h / 2, self._pill_h / 2)
            if selected:
                painter.setPen(theme.color("ON_PRIMARY"))
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._labels[i])
            else:  # 未选中页签的文字直接压在背景上，自定义背景图时随底下明暗调整
                draw_adaptive_text(painter, self, rect, Qt.AlignmentFlag.AlignCenter, self._labels[i],
                                   theme.color("TEXT_MUTED"))


class _SegmentedPillBar(PillTabBar):
    """带底槽的胶囊页签（分段选择器）：底色、边框与下拉框一致（theme 里 QComboBox 的样式），
    未选中的页签也有清楚的边界，不会和同一行后面的按钮粘在一起。悬停时边框不变色。"""

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        background = theme.color("INPUT_BG")
        background.setAlpha(200)
        painter.setBrush(background)
        painter.setPen(QPen(theme.color("CARD_BORDER"), 1))
        track = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        # 底槽圆角 = 页签圆角 + 内缩，同心圆角看着更齐
        radius = track.height() / 2
        painter.drawRoundedRect(track, radius, radius)
        painter.end()
        super().paintEvent(event)


WM_SETCURSOR, WM_NCHITTEST, WM_NCLBUTTONDOWN, WM_NCLBUTTONDBLCLK = 0x0020, 0x0084, 0x00A1, 0x00A3
HTLEFT, HTRIGHT, HTTOP, HTTOPLEFT, HTTOPRIGHT, HTBOTTOM, HTBOTTOMLEFT, HTBOTTOMRIGHT = range(10, 18)
_RESIZE_EDGE, _RESIZE_CORNER = 6, 12  # 边宽、角边长（逻辑像素）
_E = Qt.Edge
# 命中码 -> (系统光标 IDC_SIZE*，Qt 缩放边)
_RESIZE_HITS = {
    HTLEFT: (32644, _E.LeftEdge), HTRIGHT: (32644, _E.RightEdge),
    HTTOP: (32645, _E.TopEdge), HTBOTTOM: (32645, _E.BottomEdge),
    HTTOPLEFT: (32642, _E.TopEdge | _E.LeftEdge), HTBOTTOMRIGHT: (32642, _E.BottomEdge | _E.RightEdge),
    HTTOPRIGHT: (32643, _E.TopEdge | _E.RightEdge), HTBOTTOMLEFT: (32643, _E.BottomEdge | _E.LeftEdge),
}


class ColorSwatch(QAbstractButton):
    """可点的色块（如像素点击特效的自选颜色）：color() 返回 #RRGGBB，绘制时现取；描边悬停变强调色。
    显示的是用户选的颜色而非主题色，边框才用主题色。"""

    def __init__(self, color, tooltip: str = ""):
        super().__init__()
        self._color = color
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(tooltip)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:
        return QSize(30, 22)

    def enterEvent(self, event) -> None:
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(self._color()))
        border = theme.color("ACCENT" if self.underMouse() else "CARD_BORDER")
        painter.setPen(QPen(border, 1))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))


def in_resize_border(window: QWidget, pos: QPoint) -> bool:
    """pos（窗口坐标，逻辑像素）是否落在 resize_border_result 报成缩放边框的边/角热区里。"""
    w, h = window.width(), window.height()
    x, y = pos.x(), pos.y()
    near_x = x < _RESIZE_CORNER or x >= w - _RESIZE_CORNER
    near_y = y < _RESIZE_CORNER or y >= h - _RESIZE_CORNER
    return (near_x and near_y) or x < _RESIZE_EDGE or x >= w - _RESIZE_EDGE or y < _RESIZE_EDGE or y >= h - _RESIZE_EDGE


class _WinRect(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def resize_border_result(window: QWidget, msg) -> int | None:
    """无边框窗口的边/角缩放热区，在顶层窗口的 nativeEvent 里调用；返回值不为 None 时原样作为消息结果返回。

    边/角在 WM_NCHITTEST 里报成缩放边框（HTLEFT 等），成为非客户区。
    不用子控件 setCursor：Qt 只在光标形状变化且它记录的"鼠标所在窗口"正好是本窗口时才调 SetCursor，
    从其他窗口移入时这份记录可能过时，移回内容区的那次恢复被跳过，"拖动"指针就一直留着。
    报成边框后，鼠标从边框回到内容区会触发离开/进入，Qt 按正常路径重新应用指针。
    Qt 的无边框窗口是 WS_POPUP、没有 WS_THICKFRAME，系统默认处理不会给这些命中码换缩放指针（已实测仍是箭头），
    所以指针在 WM_SETCURSOR 里自己设（每次鼠标移动系统都会发），按下时仍走 startSystemResize。"""
    if msg.message == WM_SETCURSOR and (msg.lParam & 0xFFFF) in _RESIZE_HITS:
        user32 = ctypes.windll.user32
        user32.LoadCursorW.restype = wintypes.HANDLE
        user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
        user32.SetCursor.argtypes = [wintypes.HANDLE]
        user32.SetCursor(user32.LoadCursorW(None, _RESIZE_HITS[msg.lParam & 0xFFFF][0]))
        return 1
    if msg.message == WM_NCLBUTTONDOWN and msg.wParam in _RESIZE_HITS:
        window.windowHandle().startSystemResize(_RESIZE_HITS[msg.wParam][1])
        return 0
    if msg.message == WM_NCLBUTTONDBLCLK and msg.wParam in _RESIZE_HITS:
        return 0  # 双击边框不做任何事（原先的热区也没有双击行为）
    if msg.message != WM_NCHITTEST or not window.isEnabled():
        return None
    rect = _WinRect()
    if not ctypes.windll.user32.GetWindowRect(wintypes.HWND(msg.hWnd), ctypes.byref(rect)):
        return None
    # lParam 是屏幕物理像素坐标，低/高 16 位各为有符号数（副屏在左侧/上方时为负）
    x = ctypes.c_short(msg.lParam & 0xFFFF).value - rect.left
    y = ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value - rect.top
    w, h = rect.right - rect.left, rect.bottom - rect.top
    dpr = window.devicePixelRatioF()
    edge, corner = round(_RESIZE_EDGE * dpr), round(_RESIZE_CORNER * dpr)
    if not (0 <= x < w and 0 <= y < h):
        return None
    left, right = x < corner, x >= w - corner
    top, bottom = y < corner, y >= h - corner
    if top and left:
        return HTTOPLEFT
    if top and right:
        return HTTOPRIGHT
    if bottom and left:
        return HTBOTTOMLEFT
    if bottom and right:
        return HTBOTTOMRIGHT
    if x < edge:
        return HTLEFT
    if x >= w - edge:
        return HTRIGHT
    if y < edge:
        return HTTOP
    if y >= h - edge:
        return HTBOTTOM
    return None


class Banner(QWidget):
    """醒目的提示条（本地存档只读、没有存档等）。文字为空时隐藏；文字自动折行，
    高度跟着当前宽度和内容重新计算——放在窄的侧栏里的长提示文字也不会被裁掉。"""

    _MIN_HEIGHT = 34
    _PAD_X, _PAD_Y = 14, 8
    clicked = Signal()  # 仅 set_clickable(True) 后发出

    def __init__(self, parent=None):
        super().__init__(parent)
        self._text = ""
        self._clickable = False
        self.setVisible(False)
        self.setFixedHeight(self._MIN_HEIGHT)

    def set_clickable(self, clickable: bool) -> None:
        self._clickable = clickable
        self.setCursor(Qt.CursorShape.PointingHandCursor if clickable else Qt.CursorShape.ArrowCursor)

    def mouseReleaseEvent(self, event):
        if (self._clickable and event.button() == Qt.MouseButton.LeftButton
                and self.rect().contains(event.position().toPoint())):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def text(self) -> str:
        return self._text

    def set_text(self, text: str) -> None:
        self._text = text
        # 还没放进布局时不能 setVisible(True)：无父控件会成为顶层窗口在屏幕中间闪一下，等 ParentChange 再决定显隐
        if self.parentWidget() is not None:
            self.setVisible(bool(text))
        self._relayout()
        self.update()

    def event(self, event):
        if event.type() == QEvent.Type.ParentChange and self.parentWidget() is not None:
            self.setVisible(bool(self._text))
        return super().event(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout()

    def _relayout(self) -> None:
        if not self._text or self.width() <= 2 * self._PAD_X:
            self.setFixedHeight(self._MIN_HEIGHT)
            return
        metrics = QFontMetrics(theme.font("FONT_SIZE_SM", bold=True))
        bounds = metrics.boundingRect(
            QRect(0, 0, self.width() - 2 * self._PAD_X, 0),
            Qt.TextFlag.TextWordWrap | int(Qt.AlignmentFlag.AlignLeft), self._text)
        self.setFixedHeight(max(self._MIN_HEIGHT, bounds.height() + 2 * self._PAD_Y))

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.color("BANNER_BG"))
        painter.drawRoundedRect(QRectF(self.rect()), 8, 8)
        painter.setFont(theme.font("FONT_SIZE_SM", bold=True))
        painter.setPen(theme.color("BANNER_TEXT"))
        rect = self.rect().adjusted(self._PAD_X, self._PAD_Y, -self._PAD_X, -self._PAD_Y)
        painter.drawText(rect, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter) | int(Qt.TextFlag.TextWordWrap),
                          self._text)


class CachedRowList:
    """长列表的行控件管理：按 key 缓存复用，签名不变就不重建（搜索、筛选、全选只调整显隐和顺序）；
    新建的行先同步建第一屏，其余在事件循环空闲时分批补齐，不卡住界面。

    签名用 == 比较：任何会改变行内容的数据都要放进签名；勾选、底色等可原地改的状态交给 place。
    """

    def __init__(self, layout: QVBoxLayout, *, row_height: int | None = None, first_batch: int = 12, batch: int = 30):
        self._layout = layout
        self._row_height = row_height
        self._first_batch = first_batch
        self._batch = batch
        self._cache: dict[str, tuple[object, QWidget]] = {}
        self._generation = 0

    def render(self, keys, *, signature, build, place, empty=None) -> None:
        """按 keys 顺序显示各行。signature(key) 给出行内容签名，build(key) 新建行，
        place(widget, key, index) 在每次摆放时同步可原地更新的状态；没有行时显示 empty() 返回的控件。"""
        self._generation += 1
        cached = {id(widget) for _sig, widget in self._cache.values()}
        while self._layout.count():
            widget = self._layout.takeAt(0).widget()
            if widget is None:
                continue  # 弹簧
            widget.hide()
            if id(widget) not in cached:  # 空列表提示等临时控件
                widget.setParent(None)
                widget.deleteLater()
        keys = list(keys)
        if self._row_height is not None:
            # 先把容器撑到最终高度：分批补齐时滚动区要过几轮事件才放大容器，期间布局会把行压扁
            # （真机反馈：打开窗口时各行挤成一团，补齐后才恢复）；设最小高度会同步放大容器
            margins = self._layout.contentsMargins()
            self._layout.parentWidget().setMinimumHeight(
                margins.top() + margins.bottom() + len(keys) * (self._row_height + self._layout.spacing())
                if keys else 0)
        if not keys and empty is not None:
            self._layout.addWidget(empty())
        self._layout.addStretch()
        self._fill(self._generation, keys, 0, signature, build, place, self._first_batch)

    def clear(self) -> None:
        """丢弃全部缓存的行（数据整体换掉时用），下次 render 全部重建。"""
        for _sig, widget in self._cache.values():
            widget.setParent(None)
            widget.deleteLater()
        self._cache.clear()

    def _fill(self, generation, keys, start, signature, build, place, budget) -> None:
        if generation != self._generation:
            return  # 中途又重新 render 过，旧的补齐任务作废
        created = 0
        index = start
        while index < len(keys) and created < budget:
            key = keys[index]
            sig = signature(key)
            entry = self._cache.get(key)
            if entry is not None and entry[0] == sig:
                widget = entry[1]
            else:
                if entry is not None:
                    entry[1].setParent(None)
                    entry[1].deleteLater()
                widget = build(key)
                self._cache[key] = (sig, widget)
                created += 1
            place(widget, key, index)
            self._layout.insertWidget(self._layout.count() - 1, widget)  # 插在末尾弹簧之前
            widget.show()
            index += 1
        if index < len(keys):
            # 以布局所在控件为上下文：窗口关闭销毁后定时器自动作废
            QTimer.singleShot(0, self._layout.parentWidget(), lambda: self._fill(
                generation, keys, index, signature, build, place, self._batch))


class FrostedMenu(QMenu):
    """"假透明"菜单：弹出时截取主窗口对应区域压淡后画在底层，菜单半透明底色叠在上面。

    不开 WA_TranslucentBackground（Windows 上会整块发黑）；截图失败时退回实色底。"""

    def __init__(self, *args):
        super().__init__(*args)
        self._snapshot: QPixmap | None = None

    def showEvent(self, event):
        self._snapshot = None
        anchor = self.parentWidget()
        window = anchor.window() if anchor is not None else None
        if window is not None and window is not self:
            top_left = window.mapFromGlobal(self.pos())
            grab_rect = QRect(top_left, self.size()).intersected(window.rect())
            if not grab_rect.isEmpty():
                pixmap = window.grab(grab_rect)
                if not pixmap.isNull():
                    from dstools.qt.theme import _faded_popup_bg_pixmap
                    self._snapshot = (_faded_popup_bg_pixmap(pixmap), grab_rect.topLeft() - top_left)
        super().showEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), theme.color("CARD_BG"))
        if self._snapshot is not None:
            pixmap, offset = self._snapshot
            painter.drawPixmap(offset, pixmap)
        painter.end()
        super().paintEvent(event)


class MenuTextItem(QWidget):
    """菜单里一项可点击的纯文字（默认居中）。QSS 改不了 QMenu 菜单项的文字对齐，
    需要居中时用 QWidgetAction 包这个自绘控件。"""

    _PAD_X = 20

    def __init__(self, menu: QMenu, text: str, on_click,
                 align: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignHCenter):
        super().__init__(menu)
        self._menu = menu
        self._text = text
        self._on_click = on_click
        self._align = align
        self._hover = False
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def setText(self, text: str) -> None:
        self._text = text
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        metrics = QFontMetrics(self.font())
        return QSize(metrics.horizontalAdvance(self._text) + 2 * self._PAD_X, metrics.height() + 12)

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
            self._menu.hide()
            self._on_click()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._hover:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.color("PRIMARY_LIGHT"))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 0, -1, 0), 4, 4)
        painter.setPen(theme.color("TEXT"))
        painter.setFont(self.font())
        painter.drawText(self.rect().adjusted(self._PAD_X, 0, -self._PAD_X, 0),
                         int(self._align | Qt.AlignmentFlag.AlignVCenter), self._text)


class TitleButton(QWidget):
    """标题栏的最小化/最大化/关闭按钮：QPainter 画细线图标，悬停时圆角浅色底，
    关闭按钮悬停为红底白叉；最大化状态下画"还原"图标（两个错开的方框）。"""

    clicked = Signal()

    def __init__(self, kind: str, is_maximized=None):
        super().__init__()
        self._kind = kind  # "min" / "max" / "close"
        # 返回窗口当前是否处于最大化（决定画"最大化"还是"还原"图标）；
        # 主窗口是保持 16:9 的伪最大化，由调用方自己提供判断。
        self._is_maximized = is_maximized or (lambda: False)
        self._hover = False
        self._pressed = False
        self.setFixedSize(40, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def enterEvent(self, event):
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover = self._pressed = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._pressed:
            self._pressed = False
            self.update()
            if self.rect().contains(event.position().toPoint()):
                self.clicked.emit()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        close = self._kind == "close"
        if self._hover:
            if close:
                bg = QColor("#c62828" if self._pressed else "#e53935")
            else:
                bg = theme.color("PRIMARY_DARK" if self._pressed else "PRIMARY_LIGHT")
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bg)
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(2, 2, -2, -2), 6, 6)
        color = QColor("white") if (close and self._hover) else theme.color("TEXT")
        pen = QPen(color, 1.3)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        cx, cy = self.width() / 2, self.height() / 2
        r = 5.0  # 图标半边长，三个图标同样大小
        if self._kind == "min":
            painter.drawLine(QPointF(cx - r, cy), QPointF(cx + r, cy))
        elif self._kind == "max":
            if self._is_maximized():
                # 还原：后面一个方框只露出上边和右边，前面一个完整方框
                painter.drawRoundedRect(QRectF(cx - r, cy - r + 2.5, 2 * r - 2.5, 2 * r - 2.5), 1.5, 1.5)
                painter.drawLine(QPointF(cx - r + 2.5, cy - r + 2.5), QPointF(cx - r + 2.5, cy - r))
                painter.drawLine(QPointF(cx - r + 2.5, cy - r), QPointF(cx + r, cy - r))
                painter.drawLine(QPointF(cx + r, cy - r), QPointF(cx + r, cy + r - 2.5))
                painter.drawLine(QPointF(cx + r, cy + r - 2.5), QPointF(cx + r - 2.5, cy + r - 2.5))
            else:
                painter.drawRoundedRect(QRectF(cx - r, cy - r, 2 * r, 2 * r), 1.5, 1.5)
        else:
            painter.drawLine(QPointF(cx - r, cy - r), QPointF(cx + r, cy + r))
            painter.drawLine(QPointF(cx + r, cy - r), QPointF(cx - r, cy + r))


class VScrollArea(QScrollArea):
    """只纵向滚动的透明滚动区：窗口矮时内容出现滚动条，而不是被压到比自身最小高度还矮、按钮和文字被挤没。

    最小宽度跟随内容并预留滚动条宽度，窗口变窄时不横向裁字。"""

    def __init__(self, inner: QWidget):
        super().__init__()
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.viewport().setAutoFillBackground(False)
        self.setWidget(inner)
        inner.setAutoFillBackground(False)  # QScrollArea.setWidget 会把它改成 True，必须在之后再关

    def minimumSizeHint(self) -> QSize:
        width = self.widget().minimumSizeHint().width() + self.verticalScrollBar().sizeHint().width()
        return QSize(width, super().minimumSizeHint().height())
