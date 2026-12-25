"""Qt 主题：调色板取自 shared/palettes.py，字体样式取自 shared/font_styles.py。

颜色一律通过 ``theme.color(key)`` 现查，不跨模块缓存；自绘控件在 paintEvent 里取色，
切主题后整窗重绘即可。
"""

import contextlib
import os

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase
from PySide6.QtWidgets import QApplication, QLabel

from dstools.shared import app_settings, palettes
from dstools.shared.font_styles import (
    FONT_FAMILY_BY_STYLE, FONT_SIZE_SCALE_BY_STYLE, FONT_STYLE_NAMES, FONT_STYLES,
)
from dstools.shared.resource_paths import bundled_resource_dir, tool_binary_dir

THEME_NAMES = palettes.THEME_NAMES

# 下拉框箭头：自定义 ::drop-down 后 Qt 不再画原生箭头，必须给 ::down-arrow 图像。
# 坑：QSS 的 url() 不支持 data URI，且 Windows 上要用正斜杠路径。浅色模式用深灰箭头，深色模式用浅灰箭头。
_DOWN_ARROW_PATH = (bundled_resource_dir() / "icons" / "ui" / "combo_arrow.png").as_posix()
_DOWN_ARROW_LIGHT_PATH = (bundled_resource_dir() / "icons" / "ui" / "combo_arrow_light.png").as_posix()

# 缝合像素字体按 12px 网格设计（只用 12px 版本，8/10px 字形风格不同）：
# - _PIXEL_CRISP_LEVELS 中的档位：字号吸附到 12 的整数倍物理像素并关抗锯齿，整档锐利；
# - 其他档位：与普通字体同一套字号公式，全部灰度抗锯齿，不吸附。
# 按档位整档切换，避免同屏锐利/柔和混杂。吸附时按 DPR 反推逻辑磅值；关抗锯齿只在
# FreeType 引擎下生效（DirectWrite 下会亚像素粘连，见 app.py）。
_PIXEL_GRID = 12
# 目前为空：吸附结果随用户缩放比差异很大（150% 时"小"档正文比"标准"还大），不适合默认发布
_PIXEL_CRISP_LEVELS: tuple[str, ...] = ()

# 字形左侧几乎无留白的样式（像素字体、麦圆体）：非整数缩放下首列像素会被裁，文字需离边界 1px
# （见 qss() 与 _patch_combo_paint()）；微软雅黑自带约 1px 留白
_TIGHT_BEARING_STYLES = ("pixel", "cute")
# 禁用 hinting 的样式（见 apply_style_hints）
_NO_HINTING_STYLES = ("default", "cute")

# 控件上记录字号语义层级（size_key）与是否加粗的动态属性名，见 _patch_widget_set_font()。
_FONT_KEY_PROP = "dstFontKey"
_FONT_BOLD_PROP = "dstFontBold"
# Qt 样式表在控件首次 polish 时把当时的字体存进这个动态属性，之后每次重设样式表（全局
# 或控件自己的）都会把字体还原成它；setFont() 不会更新它（Qt 内部属性名）。
_QSS_SAVED_FONT_PROP = "_q_styleSheetWidgetFont"
_ORIGINAL_SET_FONT = None
_SIZE_KEYS = ("FONT_SIZE_XL", "FONT_SIZE_LG", "FONT_SIZE_MD",
              "FONT_SIZE_BASE", "FONT_SIZE_SM", "FONT_SIZE_XS")

# 全局字体大小档位：缩放系数作用于全部字体样式的字号（像素字体之后再按 12 整数倍吸附）。
FONT_SIZE_LEVELS = (
    ("small", 0.85),
    ("normal", 1.0),
    ("large", 1.2),
    ("xlarge", 1.4),
)
_FONT_SIZE_LEVEL_KEYS = tuple(key for key, _ in FONT_SIZE_LEVELS)
_FONT_SIZE_SCALE_BY_LEVEL = dict(FONT_SIZE_LEVELS)


def _device_pixel_ratio() -> float:
    """主屏 devicePixelRatio，用于把物理像素换算回逻辑磅值（物理 px = 磅值 × 96/72 × DPR）；取不到时为 1.0。"""
    app = QApplication.instance()
    if app is not None:
        screen = app.primaryScreen()
        if screen is not None:
            return screen.devicePixelRatio()
    return 1.0


def _point_to_phys(point_size: float) -> float:
    """逻辑磅值换算成物理像素（Windows 逻辑 DPI 96 × devicePixelRatio）。"""
    return point_size * 96.0 / 72.0 * _device_pixel_ratio()


def freetype_engine_active() -> bool:
    """当前进程是否用 FreeType 字体引擎（app.py 启动时按字体样式选定，运行中不能换）。"""
    return "fontengine=freetype" in os.environ.get("QT_QPA_PLATFORM", "")


def _style_of_family(family: str) -> str | None:
    """字体族名属于哪个字体样式；不是本项目字体族返回 None。"""
    for name in FONT_STYLE_NAMES:
        if FONT_FAMILY_BY_STYLE[name] == family:
            return name
    return None


def _on_pixel_grid(font: QFont) -> bool:
    """字体物理像素是否正好落在像素字体的 12 整数倍网格上（可关抗锯齿清晰渲染）。"""
    phys = _point_to_phys(font.pointSizeF())
    snapped = round(phys / _PIXEL_GRID) * _PIXEL_GRID
    return snapped >= _PIXEL_GRID and abs(phys - snapped) < 0.05


def _set_pixel_point_size(font: QFont, point_size: float, crisp: bool) -> None:
    """像素字体设字号：crisp（锐利档位）时吸附到最近的 12 整数倍物理像素（至少 12），
    否则保持原磅值（见文件顶部说明）。"""
    if crisp:
        phys = _point_to_phys(point_size)
        snapped = max(_PIXEL_GRID, round(phys / _PIXEL_GRID) * _PIXEL_GRID)
        point_size = snapped * 72.0 / (96.0 * _device_pixel_ratio())
    font.setPointSizeF(point_size)


def _relative_luminance(color: QColor) -> float:
    def linear(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * linear(color.redF()) + 0.7152 * linear(color.greenF()) + 0.0722 * linear(color.blueF())


def _contrast_ratio(a: QColor, b: QColor) -> float:
    """WCAG 对比度（1~21）。"""
    la, lb = sorted((_relative_luminance(a), _relative_luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


@contextlib.contextmanager
def _busy_cursor():
    """切主题、字体时整个程序要重设样式（控件多时约半秒），期间显示忙碌指针，让人知道点击已生效。"""
    app = QApplication.instance()
    if app is None:
        yield
        return
    app.setOverrideCursor(Qt.CursorShape.WaitCursor)
    try:
        yield
    finally:
        app.restoreOverrideCursor()


def _rgba(hex_color: str, alpha: int) -> str:
    color = QColor(hex_color)
    return f"rgba({color.red()},{color.green()},{color.blue()},{alpha})"


_ORIGINAL_COMBO_SHOW_POPUP = None
_ORIGINAL_COMBO_PAINT = None
_ORIGINAL_COMBO_WHEEL = None
_ORIGINAL_LABEL_SET_PIXMAP = None
_LABEL_PIXMAP_PROP = "dstPixmap"
_POPUP_SHOW_FILTER = None
_POPUP_BG_LABEL_NAME = "dstcamp_combo_popup_bg_snapshot"
_POPUP_FILTER_PROPERTY = "dstcamp_popup_show_filter"
# 下拉框的 Qt 动态属性（逻辑像素）：设了就让展开列表至少这么宽，用于收起时固定宽度、长选项被截断的下拉框
POPUP_MIN_WIDTH_PROP = "dstPopupMinWidth"


def _patch_combo_popup_width() -> None:
    """全局补丁 QComboBox.showPopup：Show 事件时把弹出列表宽度收窄到略小于下拉框并贴假透明背景。

    Qt 默认按内容加宽列表；应用里各处直接 new QComboBox，没有统一子类，所以改父类方法，
    模块级标记保证只打一次。"""
    global _ORIGINAL_COMBO_SHOW_POPUP, _POPUP_SHOW_FILTER
    if _ORIGINAL_COMBO_SHOW_POPUP is not None:
        return
    from PySide6.QtWidgets import QComboBox

    _ORIGINAL_COMBO_SHOW_POPUP = QComboBox.showPopup
    _POPUP_SHOW_FILTER = _PopupShowFilter()
    # 关掉 Windows 的下拉展开动画：动画期间画的是 Qt 预先截下的默认样式列表，
    # 展开时会先闪一下默认背景再变成半透明，动画本身也让展开显得慢半拍。
    QApplication.setEffectEnabled(Qt.UIEffect.UI_AnimateCombo, False)

    def _show_popup(self) -> None:
        popup = self.view().parentWidget()
        # 弹出容器是 Qt 懒创建、之后复用的；用 Qt 动态属性（存在 C++ 对象上）标记只装
        # 一次过滤器，不用 Python 属性——包装对象身份不稳定，见下方 findChild 的说明。
        if popup is not None and not popup.property(_POPUP_FILTER_PROPERTY):
            popup.installEventFilter(_POPUP_SHOW_FILTER)
            popup.setProperty(_POPUP_FILTER_PROPERTY, True)
        _ORIGINAL_COMBO_SHOW_POPUP(self)

    QComboBox.showPopup = _show_popup


def _patch_widget_set_font() -> None:
    """全局补丁 QWidget.setFont，顺带做两件事：

    1. 把字号层级（theme.font() 的标签，没有则反推）记到控件属性上，切字号/样式时按它重算；
       从当前字号反推会被样式表还原的旧字体带偏，导致切几次后时大时小。
    2. 同步样式表保存的字体（_q_styleSheetWidgetFont），否则任何一次重设样式表都会把字体
       还原成控件首次显示时的字号（Qt 只在控件有独立样式表时才同步）。"""
    global _ORIGINAL_SET_FONT
    if _ORIGINAL_SET_FONT is not None:
        return
    from PySide6.QtWidgets import QWidget

    _ORIGINAL_SET_FONT = QWidget.setFont

    def _set_font(self, font) -> None:
        _ORIGINAL_SET_FONT(self, font)
        tag = getattr(font, "_dst_tag", None) or theme._infer_font_tag(font, self)
        # 换成别的字体（如等宽字体）时清掉记录，切换时不再动它。
        self.setProperty(_FONT_KEY_PROP, tag[0] if tag else None)
        self.setProperty(_FONT_BOLD_PROP, tag[1] if tag else None)
        if self.property(_QSS_SAVED_FONT_PROP) is not None:
            self.setProperty(_QSS_SAVED_FONT_PROP, self.font())

    QWidget.setFont = _set_font


def _patch_label_pixmap() -> None:
    """全局补丁 QLabel.setPixmap：给图片标签打 dstPixmap 标记，样式表据此不加防裁剪的 1px 内边距。"""
    global _ORIGINAL_LABEL_SET_PIXMAP
    if _ORIGINAL_LABEL_SET_PIXMAP is not None:
        return
    _ORIGINAL_LABEL_SET_PIXMAP = QLabel.setPixmap

    def _set_pixmap(self, pixmap) -> None:
        if not self.property(_LABEL_PIXMAP_PROP):
            self.setProperty(_LABEL_PIXMAP_PROP, True)
            if self.testAttribute(Qt.WidgetAttribute.WA_WState_Polished):
                # 已 polish 过的标签单纯 unpolish/polish 不会收回已加的内边距；重设一次
                # 自身样式表才会重新计算（Qt 会跳过与原值相同的设置，故补一个空格）。
                self.setStyleSheet(self.styleSheet() + " ")
        _ORIGINAL_LABEL_SET_PIXMAP(self, pixmap)

    QLabel.setPixmap = _set_pixmap


def _patch_combo_paint() -> None:
    """全局补丁 QComboBox.paintEvent：像素字体/麦圆体下当前项文字右移 1px 再画。

    坑：非整数缩放（如 125%）时裁剪边界落在小数像素，这两种字体首列像素会被裁掉
    （"Steam" 的 S 只剩 2/3）。可编辑、带图标或显示占位文字时走原逻辑。"""
    global _ORIGINAL_COMBO_PAINT
    if _ORIGINAL_COMBO_PAINT is not None:
        return
    from PySide6.QtGui import QPalette
    from PySide6.QtWidgets import QComboBox, QStyle, QStyleOptionComboBox, QStylePainter

    _ORIGINAL_COMBO_PAINT = QComboBox.paintEvent

    def _paint_event(self, event) -> None:
        if (theme.font_style not in _TIGHT_BEARING_STYLES or self.isEditable() or self.currentIndex() < 0
                or not self.itemIcon(self.currentIndex()).isNull()):
            _ORIGINAL_COMBO_PAINT(self, event)
            return
        painter = QStylePainter(self)
        painter.setPen(self.palette().color(QPalette.ColorRole.Text))
        opt = QStyleOptionComboBox()
        self.initStyleOption(opt)
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, opt)
        style = self.style()
        edit = style.subControlRect(QStyle.ComplexControl.CC_ComboBox, opt,
                                    QStyle.SubControl.SC_ComboBoxEditField, self)
        painter.setClipRect(edit)
        style.drawItemText(painter, edit.adjusted(1, 0, 0, 0),
                           Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                           opt.palette, self.isEnabled(), opt.currentText, QPalette.ColorRole.Text)

    QComboBox.paintEvent = _paint_event


def _patch_combo_wheel() -> None:
    """全局补丁 QComboBox.wheelEvent：下拉框不响应滚轮，只能点开选择。

    Qt 默认指针悬停时滚一格就换选项并发出 activated，滚动页面时路过就会误改：服务器配置、
    Mod 设置被改值，分片/存档下拉被切走（服务器配置页还会丢掉未保存的表单），创建向导的主世界
    被滚成洞穴。忽略事件后滚轮交给外层滚动区继续滚动页面；展开后的列表不经这里，照常可滚。"""
    global _ORIGINAL_COMBO_WHEEL
    if _ORIGINAL_COMBO_WHEEL is not None:
        return
    from PySide6.QtWidgets import QComboBox

    _ORIGINAL_COMBO_WHEEL = QComboBox.wheelEvent

    def _wheel_event(self, event) -> None:
        event.ignore()

    QComboBox.wheelEvent = _wheel_event


class _PopupShowFilter(QObject):
    """在 Show 事件（早于原生窗口显示）里调整宽度、位置并贴背景，避免先闪一帧默认样式。"""

    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.Type.Show:
            combo = obj.parentWidget()
            if combo is not None and combo.inherits("QComboBox"):
                _adjust_combo_popup(combo, obj)
        return False


def _adjust_combo_popup(combo, popup) -> None:
    width = max(10, combo.width() - 6)
    combo_left = combo.mapToGlobal(QPoint(0, 0)).x()
    wanted = combo.property(POPUP_MIN_WIDTH_PROP)
    screen = combo.screen()
    if isinstance(wanted, int) and wanted > width:
        # 下拉框收起时宽度固定、长选项被截断：展开列表按要求加宽显示全文，左边缘对齐下拉框，不超出屏幕
        area = screen.availableGeometry() if screen is not None else None
        width = min(wanted, area.width()) if area is not None else wanted
        left = combo_left
        if area is not None:
            left = max(area.left(), min(left, area.left() + area.width() - width))
    else:
        # 默认左对齐在下拉框左边缘，稍微收窄后会明显偏左——按下拉框居中重新摆放。
        left = combo_left + (combo.width() - width) // 2
    popup.setFixedWidth(width)
    popup.move(left, popup.y())
    _apply_fake_transparent_popup_bg(combo, popup)


def _apply_fake_transparent_popup_bg(combo, popup) -> None:
    """弹出列表的"假透明"：截取主窗口对应区域铺在列表底层，列表本身用 QSS 半透明色。

    坑：真开 WA_TranslucentBackground 在 Windows 上整块发黑。只能透出本应用窗口内容；
    超出窗口的部分用窗口底色补齐；截图失败则退回浅色实色。"""
    window = combo.window()
    if window is None or window is combo:
        return  # 没有真正的顶层窗口可截（比如独立弹出的下拉框本身就是"窗口"）
    top_left_local = window.mapFromGlobal(popup.mapToGlobal(QPoint(0, 0)))
    popup_rect = QRect(top_left_local, popup.size())
    # 坑：不能用 Python 动态属性标记"已贴背景"，PySide6 每次拿到的包装对象不保证相同；
    # 用 objectName + findChild() 查 C++ 子控件树
    label = popup.findChild(QLabel, _POPUP_BG_LABEL_NAME)
    grab_rect = popup_rect.intersected(window.rect())
    pixmap = window.grab(grab_rect) if not grab_rect.isEmpty() else None
    if pixmap is None or pixmap.isNull():
        if label is not None:
            label.hide()
            _set_popup_style(popup, "")
        return
    if grab_rect != popup_rect:
        # 列表伸出窗口时先用截图底边中点颜色铺满，再贴截到的部分，避免出现空洞
        pixmap = _extend_popup_bg_pixmap(pixmap, grab_rect.topLeft() - popup_rect.topLeft(), popup_rect.size())
    if label is None:
        label = QLabel(popup)
        label.setObjectName(_POPUP_BG_LABEL_NAME)
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    # 每次贴图都确认透明（同一容器可能上次退回过实色）。必须写显式选择器：
    # 无选择器的声明会被列表上弹出的 QToolTip 继承而画成黑底
    _set_popup_style(popup, _POPUP_TRANSPARENT_QSS)
    label.move(0, 0)
    label.resize(popup.size())
    label.setPixmap(_faded_popup_bg_pixmap(pixmap))
    label.lower()
    label.show()


# 弹出容器及其子控件（列表、滚动条、背景贴图）透明，不能写成无选择器形式，见上方说明。
_POPUP_TRANSPARENT_QSS = (
    "QComboBoxPrivateContainer, QComboBoxPrivateContainer QWidget { background: transparent; }"
)


def _set_popup_style(popup, style: str) -> None:
    """只在样式真的变化时才设置：setStyleSheet 会让容器和列表整套重算样式，每次展开都设会拖慢。"""
    if popup.styleSheet() != style:
        popup.setStyleSheet(style)


def _extend_popup_bg_pixmap(partial, offset, size):
    """把只截到一部分的背景补成 size 大小：底色取截图底边中点，截图贴在 offset 处。"""
    from PySide6.QtGui import QPainter, QPixmap

    ratio = partial.devicePixelRatio()
    image = partial.toImage()
    fill = image.pixelColor(image.width() // 2, image.height() - 1)
    full = QPixmap(round(size.width() * ratio), round(size.height() * ratio))
    full.setDevicePixelRatio(ratio)
    full.fill(fill)
    painter = QPainter(full)
    painter.drawPixmap(offset, partial)
    painter.end()
    return full


def _faded_popup_bg_pixmap(pixmap):
    """在背景截图上叠一层半透明压淡色（OVERLAY）（QLabel 无贴图透明度属性，只能烧进像素）。"""
    from PySide6.QtGui import QPainter

    faded = pixmap.copy()
    painter = QPainter(faded)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
    # alpha 217/255 ≈ 85% 不透明叠加，背景大概还剩 15% 能看出来。
    overlay = theme.color("OVERLAY")
    overlay.setAlpha(217)
    painter.fillRect(faded.rect(), overlay)
    painter.end()
    return faded


class Theme(QObject):
    changed = Signal()
    # 重设全局样式前后各发一次：应用级 Python 事件过滤器（如文字描边）可在期间暂时卸下，
    # 重设样式会给全部控件发上万个 PaletteChange/StyleChange 事件，逐个进 Python 很慢
    restyle_started = Signal()
    restyle_finished = Signal()

    def __init__(self):
        super().__init__()
        # 浅色、深色模式各记一个颜色主题，当前用哪个看实际明暗（见 name）；深色为 None 表示沿用浅色
        light = app_settings.get_theme_name(False)
        self._light_name = light if light in palettes.THEMES else "gray"
        dark_name = app_settings.get_theme_name(True)
        self._dark_name = dark_name if dark_name in palettes.THEMES else None
        style = app_settings.get_font_style_choice()
        self._font_style = style if style in FONT_STYLE_NAMES else "default"
        level = app_settings.get_font_size_level()
        self._font_size_level = level if level in _FONT_SIZE_LEVEL_KEYS else "normal"
        self._registered_font_styles: set[str] = set()
        self._button_tiers = app_settings.get_button_tiers_enabled()
        # 深浅色模式：light/dark/system。"跟随系统"要等 QApplication 建好后在 apply_to_app() 里才能确定
        self._scheme = app_settings.get_color_scheme()
        self._dark = self._scheme == "dark"
        self._scheme_hint = None  # 已设给 Qt 的 colorScheme，避免重复设置
        self._scheme_signal_connected = False

    # ── 状态 ────────────────────────────────────────────────────────────
    @property
    def name(self) -> str:
        return self.theme_name(self._dark)

    def theme_name(self, dark: bool) -> str:
        """浅色或深色模式实际用的颜色主题（深色沿用浅色时就是浅色的）。"""
        return (self._dark_name or self._light_name) if dark else self._light_name

    @property
    def dark_theme_follows_light(self) -> bool:
        return self._dark_name is None

    @property
    def font_style(self) -> str:
        return self._font_style

    @property
    def color_scheme(self) -> str:
        """用户选的深浅色模式：light（浅色）、dark（深色）、system（跟随系统）。"""
        return self._scheme

    @property
    def dark(self) -> bool:
        """当前是否深色模式（与颜色主题正交，每个颜色主题都有深色版）。"""
        return self._dark

    @property
    def palette(self) -> dict:
        return (palettes.DARK_THEMES if self._dark else palettes.THEMES)[self.name]

    @property
    def font_family(self) -> str:
        return FONT_FAMILY_BY_STYLE[self._font_style]

    @property
    def font_size_level(self) -> str:
        return self._font_size_level

    @property
    def font_size_scale(self) -> float:
        return _FONT_SIZE_SCALE_BY_LEVEL.get(self._font_size_level, 1.0)

    def color(self, key: str) -> QColor:
        return QColor(self.palette[key])

    def hex(self, key: str) -> str:
        return self.palette[key]

    def readable(self, color: QColor, background_key: str = "CARD_BG", min_ratio: float = 4.5) -> QColor:
        """深色模式下把不随主题变的固定色（世界设置分类色等）调亮到在 background_key 上可读；
        浅色模式原样返回。只提高明度、保留色相，调不到时返回能达到的最亮色。"""
        if not self._dark:
            return color
        background = self.color(background_key)
        h, s, l, a = color.getHslF()
        out = QColor(color)
        while _contrast_ratio(out, background) < min_ratio and l < 0.95:
            l = min(0.95, l + 0.03)
            out = QColor.fromHslF(max(h, 0.0), s, l, a)
        return out

    def _pixel_crisp(self) -> bool:
        """当前档位下像素字体是否整档锐利渲染（见文件顶部说明）。"""
        return self._font_size_level in _PIXEL_CRISP_LEVELS

    def apply_style_hints(self, font: QFont) -> None:
        """按当前字体样式设置抗锯齿/hinting，必须在字号设好之后调用。

        像素字体在锐利档位且 FreeType 下关抗锯齿、禁 hinting；麦圆体、微软雅黑禁 hinting（DirectWrite
        默认 hinting 会让笔画粗细不均：雅黑常规体 10 磅被对齐成细笔画、11 磅起突然变粗，标准档正文与
        标签同屏一细一粗，真机放大截图确认；禁用后各字号粗细连续）。显式恢复默认策略，因为复用的
        QFont 可能残留 NoAntialias。"""
        if (self._font_style == "pixel" and self._pixel_crisp() and freetype_engine_active()
                and _on_pixel_grid(font)):
            font.setStyleStrategy(QFont.StyleStrategy.NoAntialias)
            font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        elif self._font_style in _NO_HINTING_STYLES:
            font.setStyleStrategy(QFont.StyleStrategy.PreferDefault)
            font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        else:
            font.setStyleStrategy(QFont.StyleStrategy.PreferDefault)
            font.setHintingPreference(QFont.HintingPreference.PreferDefaultHinting)

    def font(self, size_key: str = "FONT_SIZE_BASE", bold: bool = False) -> QFont:
        font = QFont(self.font_family)
        self._apply_font_size(font, size_key)
        # 像素字体只有 Regular 字重，synthetic 加粗会把字形偏移 1px 并破坏像素
        # 网格对齐（实测笔画 run 从 [3,6,9,12] 变 [4,7,10,13]），故忽略 bold。
        font.setBold(bold and self._font_style != "pixel")
        # 记下语义层级与请求的加粗（像素样式虽忽略 bold，切回其它样式时要恢复），
        # setFont() 时由 _patch_widget_set_font() 记到控件上。
        font._dst_tag = (size_key, bold)
        return font

    def _infer_font_tag(self, font: QFont, widget) -> tuple[str, bool] | None:
        """未带标签的字体按当前样式/档位反推层级，非本项目字体族返回 None；已记录的层级字号一致时沿用。"""
        style = _style_of_family(font.family())
        if style is None:
            return None
        known = widget.property(_FONT_KEY_PROP)
        if known in _SIZE_KEYS and style == self._font_style:
            probe = QFont(font)
            self._apply_font_size(probe, known)
            if abs(probe.pointSizeF() - font.pointSizeF()) < 0.01:
                # 像素样式的字体总是不加粗，加粗意图只能沿用已记录的。
                bold = bool(widget.property(_FONT_BOLD_PROP)) if style == "pixel" else font.bold()
                return known, bold
        return self._size_key_from_font(font, style, self._font_size_level), font.bold()

    def _size_key_for_raw_point(self, raw_pt: float) -> str:
        """把未缩放磅值反推回最接近的 size_key（往返切字体时保留语义层级）。"""
        return min(_SIZE_KEYS, key=lambda k: abs(self.palette[k] - raw_pt))

    def _size_key_from_font(self, font: QFont, style: str, old_level: str) -> str:
        """从旧样式字体反推语义层级 size_key：按磅值扣掉样式缩放与档位系数取最近层级
        （像素字体吸附过的字号只是近似，仅作没有层级记录时的兜底）。"""
        style_scale = FONT_SIZE_SCALE_BY_STYLE.get(style, 1.0)
        level_scale = _FONT_SIZE_SCALE_BY_LEVEL.get(old_level, 1.0)
        raw_pt = font.pointSizeF() / (style_scale * level_scale)
        return self._size_key_for_raw_point(raw_pt)

    def _apply_font_size(self, font: QFont, size_key: str) -> None:
        """按当前样式把 size_key 应用为实际字号，并按字号补上抗锯齿策略。"""
        scale = FONT_SIZE_SCALE_BY_STYLE.get(self._font_style, 1.0) * self.font_size_scale
        point_size = max(6.0, round(self.palette[size_key] * scale))
        if self._font_style == "pixel":
            _set_pixel_point_size(font, point_size, self._pixel_crisp())
        else:
            font.setPointSizeF(point_size)
        self.apply_style_hints(font)

    def panel_font(self, logical_px: float) -> QFont:
        """自绘面板按逻辑像素构造字体（乘字号档位系数）；像素字体样式下按 12 整数倍
        物理像素吸附，并补齐抗锯齿策略。"""
        font = QFont(self.font_family)
        px = max(6.0, logical_px * self.font_size_scale)
        if self._font_style == "pixel":
            _set_pixel_point_size(font, px * 72.0 / 96.0, self._pixel_crisp())
        else:
            font.setPixelSize(round(px))
        self.apply_style_hints(font)
        return font

    # ── 切换 ────────────────────────────────────────────────────────────
    def load_fonts(self) -> None:
        """注册当前字体样式要用的打包字体。其余样式等切换或预览时再注册：每个字体文件注册后常驻十几 MB 内存。"""
        self.ensure_font_registered(self._font_style)

    def ensure_font_registered(self, style_name: str) -> None:
        """把该样式的打包字体私有注册进当前进程（之后才能按族名使用），每种只注册一次；缺文件时 Qt 静默回退系统字体。"""
        if style_name in self._registered_font_styles or QApplication.instance() is None:
            return  # 没有 QApplication 时字体库不可用，等建好后再注册
        self._registered_font_styles.add(style_name)
        for style in FONT_STYLES:
            if style.key == style_name and style.filename:
                QFontDatabase.addApplicationFont(str(tool_binary_dir() / "fonts" / style.filename))

    def set_theme(self, name: str) -> None:
        """切换当前模式（浅色或深色）的颜色主题。"""
        self.set_theme_for(self._dark, name)

    def set_theme_for(self, dark: bool, name: str | None) -> None:
        """设定浅色或深色模式的颜色主题，深色传 None 表示沿用浅色。当前显示的主题没变时只保存，
        不重设样式（改的是不在用的模式，或深色改成沿用的正好是同一个主题）。"""
        if name is not None and name not in palettes.THEMES or (name is None and not dark):
            return
        if (self._dark_name if dark else self._light_name) == name:
            return
        shown = self.name
        if dark:
            self._dark_name = name
        else:
            self._light_name = name
        app_settings.set_theme_name(name, dark)
        if self.name == shown:
            return
        with _busy_cursor():
            self.apply_to_app()
            # 重设样式表会把控件字体还原成 Qt 存的旧字体，切颜色主题也要按层级重设一遍。
            self._refresh_explicit_fonts(self._font_size_level)
            self.changed.emit()

    @property
    def button_tiers(self) -> bool:
        return self._button_tiers

    def secondary_active_text(self) -> str:
        """次要按钮悬停/按下时底色接近实心主题色，文字在 TEXT 与 ON_PRIMARY 中取对比度高的
        （浅色暮光主题的 TEXT 压在主题色上看不清）。"""
        c = self.palette
        primary = QColor(c['PRIMARY'])
        return max((c['TEXT'], c['ON_PRIMARY']), key=lambda text: _contrast_ratio(QColor(text), primary))

    def set_button_tiers(self, enabled: bool) -> None:
        """开关按钮分主次（见 qss）：关掉后次要按钮也用实心主题色，给不习惯淡底色按钮的用户。"""
        if enabled == self._button_tiers:
            return
        self._button_tiers = enabled
        app_settings.set_button_tiers_enabled(enabled)
        with _busy_cursor():
            self.apply_to_app()
            # 重设样式表会把控件字体还原成 Qt 存的旧字体，同切颜色主题，按层级重设一遍
            self._refresh_explicit_fonts(self._font_size_level)
            self.changed.emit()

    def set_color_scheme(self, scheme: str) -> None:
        """切换深浅色模式并保存；实际明暗没变（如系统本来就是浅色时选"跟随系统"）就不重设样式。"""
        if scheme == self._scheme or scheme not in app_settings.COLOR_SCHEMES:
            return
        self._scheme = scheme
        app_settings.set_color_scheme(scheme)
        self._switch_dark(self._sync_scheme_hint())

    def _switch_dark(self, dark: bool) -> None:
        """实际明暗变化时整套刷新，方式与切颜色主题相同；颜色主题同时换成该模式选定的，只重设一次样式。"""
        if dark == self._dark:
            return
        self._dark = dark
        with _busy_cursor():
            self.apply_to_app()
            self._refresh_explicit_fonts(self._font_size_level)
            self.changed.emit()
            # 标题栏由系统立即重画，客户区要等回到事件循环才重画：标题栏若先换，会看到它先变、
            # 窗口内容过一会儿才跟上。先把显示着的窗口同步重画完，再换标题栏，两者几乎同时变
            app = QApplication.instance()
            if app is not None:
                for widget in app.topLevelWidgets():
                    if widget.isVisible():
                        widget.repaint()
                _update_native_title_bars(app, dark)

    def _sync_scheme_hint(self) -> bool:
        """把用户的选择告诉 Qt（styleHints.colorScheme），返回应当用深色还是浅色。

        浅色/深色时固定 Qt 的明暗，Win11 的原生样式和原生弹窗就不会随系统设置变色；
        跟随系统时还给系统（Unknown），再读系统当前的明暗。系统明暗变化时 Qt 发 colorSchemeChanged。"""
        app = QApplication.instance()
        if app is None:
            return self._scheme == "dark"
        hints = app.styleHints()
        if not hasattr(hints, "setColorScheme"):  # Qt 6.8 起才有；没有时"跟随系统"按浅色处理
            return self._scheme == "dark"
        if not self._scheme_signal_connected:
            self._scheme_signal_connected = True
            # 排队连接：setColorScheme() 本身也会同步发这个信号，避免在设样式的中途重入
            hints.colorSchemeChanged.connect(self._on_color_scheme_changed, Qt.ConnectionType.QueuedConnection)
        target = {"light": Qt.ColorScheme.Light, "dark": Qt.ColorScheme.Dark}.get(self._scheme, Qt.ColorScheme.Unknown)
        if self._scheme_hint != target:
            self._scheme_hint = target
            hints.setColorScheme(target)
        if self._scheme == "system":
            return hints.colorScheme() == Qt.ColorScheme.Dark
        return self._scheme == "dark"

    def _on_color_scheme_changed(self, _scheme) -> None:
        """系统切换了深浅色：只有选了"跟随系统"时才跟着变。"""
        if self._scheme == "system":
            self._switch_dark(self._sync_scheme_hint())

    def set_font_style(self, choice: str) -> None:
        if choice == self._font_style or choice not in FONT_STYLE_NAMES:
            return
        old_level = self._font_size_level
        self.ensure_font_registered(choice)
        self._font_style = choice
        app_settings.set_font_style_choice(choice)
        with _busy_cursor():
            self.apply_to_app()
            self._refresh_explicit_fonts(old_level)
            self.changed.emit()
            self._refresh_explicit_fonts(old_level)  # 各页面响应 changed 时可能重建/重设了部分控件，再补一遍

    def set_font_size_level(self, level: str) -> None:
        """切换全局字体大小档位：重新计算字号并刷新所有已显式设过字体的控件。"""
        if level == self._font_size_level or level not in _FONT_SIZE_LEVEL_KEYS:
            return
        old_level = self._font_size_level
        self._font_size_level = level
        app_settings.set_font_size_level(level)
        with _busy_cursor():
            self.apply_to_app()
            self._refresh_explicit_fonts(old_level)
            self.changed.emit()
            # 第二次补刷时控件已经是新档位字号，须用新档位反推，否则会漂移到相邻更大层级。
            self._refresh_explicit_fonts(self._font_size_level)

    def _refresh_explicit_fonts(self, old_level: str) -> None:
        """刷新各页面用 setFont(theme.font(...)) 单独设过字体的控件，必须在 apply_to_app() 之后调用。

        层级以 setFont() 时记录的 dstFontKey/dstFontBold 为准（重设样式表后控件字体会被还原，
        不能从当前字号反推）；没记录的才按 old_level 反推；特意用其他字体（如 Consolas）的不动。"""
        app = QApplication.instance()
        if app is None:
            return
        new_family = self.font_family
        new_style = self._font_style
        # 父控件改字体时 Qt 会顺带改写部分子控件（如列表视口）的字体，重复到没有变化为止；
        # 第一遍已把层级记到控件上，后续迭代按记录幂等重设。
        for _ in range(3):
            changed = 0
            for widget in app.allWidgets():
                if not widget.testAttribute(Qt.WidgetAttribute.WA_SetFont):
                    continue  # 没单独设过字体的控件跟随应用默认字体，已经变了
                # 从没显示过的控件（隐藏的对话框里）还没 polish，等它第一次显示时才 polish
                # 又会把字体还原；先强制 polish，再改字体。
                widget.ensurePolished()
                # 以 Qt 样式表保存的"基础字体"为准：widget.font() 里已合并了 QSS 的
                # font-weight（如按钮加粗），拿它比较或重设会把加粗固化/丢掉。
                saved = widget.property(_QSS_SAVED_FONT_PROP)
                base = QFont(saved) if isinstance(saved, QFont) else widget.font()
                old_style = _style_of_family(base.family())
                if old_style is None:
                    continue
                size_key = widget.property(_FONT_KEY_PROP)
                if size_key in _SIZE_KEYS:
                    bold = bool(widget.property(_FONT_BOLD_PROP))
                else:
                    size_key = self._size_key_from_font(base, old_style, old_level)
                    bold = base.bold()
                font = QFont(base)
                if old_style != new_style:
                    font.setFamily(new_family)
                self._apply_font_size(font, size_key)
                # 像素字体只有 Regular 字重，忽略加粗（同 font()）。
                font.setBold(bold and new_style != "pixel")
                font._dst_tag = (size_key, bold)
                if font != base or widget.property(_FONT_KEY_PROP) != size_key:
                    widget.setFont(font)
                    if isinstance(saved, QFont):
                        # 直接 setFont 不会重新合并 QSS 的字体属性（加粗会丢、sizeHint 按
                        # 不加粗算），重新 polish 让 Qt 按刚同步的基础字体再合并一次。
                        widget.style().unpolish(widget)
                        widget.style().polish(widget)
                    changed += 1
            if not changed:
                break

    def apply_to_app(self) -> None:
        app = QApplication.instance()
        if app is not None:
            _remember_native_style(app)  # 必须在第一次设样式表之前：之后 app.style() 是样式表样式，取不到原生名
            self._dark = self._sync_scheme_hint()  # 首次调用时确定"跟随系统"的明暗；之后结果不变
            self.restyle_started.emit()
            # 应用默认字号用 FONT_SIZE_SM，与显式设字号的表单字段一致；样式表之前先设一次
            app_font = self.font("FONT_SIZE_SM")
            app.setFont(app_font)
            # 调色板与底层样式必须在样式表之前换好：重设样式表时 Qt 按当时的应用调色板给各控件
            # 算好调色板并固定下来，之后再换应用调色板就传不到这些控件（滚动区内容等会停在上一套颜色）
            _apply_app_style(app, self._dark)
            app.setStyleSheet(self.qss())
            _apply_tooltip_palette()
            _patch_combo_popup_width()
            _patch_combo_paint()
            _patch_combo_wheel()
            _patch_label_pixmap()
            _patch_widget_set_font()
            # 样式表/样式之后再设一次：首次 setStyleSheet()/setStyle() 会把 QMenu 等字体重置为系统 9pt
            app.setFont(app_font)
            # 已打开窗口的系统标题栏不在这里换（见 _switch_dark）：启动时还没有窗口，切颜色主题、字体时明暗不变
            self.restyle_finished.emit()

    def qss(self) -> str:
        c = self.palette
        # 像素字体只有 Regular 字重，synthetic 加粗会偏移 1px 破坏像素对齐，故像素
        # 样式下把强调字重退化为 normal（强调改由字号/颜色承担）。
        fw_bold = "normal" if self._font_style == "pixel" else "bold"
        # 字形左侧无留白的字体给文字标签留 1px，防止首列被控件边界裁掉；图片标签除外。
        label_pad = "1px" if self._font_style in _TIGHT_BEARING_STYLES else "0px"
        # 按钮分主次（默认开）：次要按钮淡主题色底，有后果的悬停时文字、描边变红。用户在设置里关掉后，
        # 次要按钮和主按钮一样实心，有后果的悬停时整块变红；设置窗口里的单选按钮（choice）靠主次表示
        # 选中哪一项，始终保留次要样式。
        secondary_active_text = self.secondary_active_text()
        if self._button_tiers:
            secondary = 'QPushButton[variant="secondary"]'
            # 底色保持较浅，红字才看得清
            risky_hover = (f'QPushButton[variant="secondary"][risky="true"]:hover {{ color: {c["ERROR"]}; '
                           f'border-color: {c["ERROR"]}; background: {_rgba(c["PRIMARY"], 120)}; }}')
        else:
            secondary = 'QPushButton[variant="secondary"][choice="true"]'
            risky_hover = (f'QPushButton[variant="secondary"][risky="true"]:hover, '
                           f'QPushButton[variant="secondary"][risky="true"]:pressed {{ '
                           f'background: {c["ERROR"]}; color: {c["ON_PRIMARY"]}; }}')
        return f"""
            QLabel {{ color: {c['TEXT']}; background: transparent; padding-left: {label_pad}; }}
            QLabel[{_LABEL_PIXMAP_PROP}="true"] {{ padding-left: 0px; }}
            QLabel[muted="true"] {{ color: {c['TEXT_MUTED']}; }}
            QLabel[accent="true"] {{ color: {c['ACCENT']}; }}
            QLabel[heading="true"] {{ color: {c['HEADING']}; font-weight: {fw_bold}; }}
            QPushButton {{ background: {c['PRIMARY']}; color: {c['ON_PRIMARY']}; border: none; border-radius: 0px;
                padding: 6px 16px; font-weight: {fw_bold}; }}
            QPushButton:hover {{ background: {c['PRIMARY_DARK']}; }}
            /* 按下比悬停再深一档，上下内边距对调 1px 让文字下沉，总尺寸不变 */
            QPushButton:pressed {{ background: {QColor(c['PRIMARY_DARK']).darker(115).name()};
                padding: 7px 16px 5px 16px; }}
            /* 不可用一律空心淡色（主按钮、次要、危险都一样），"有底色＝能点"在整个程序成立；
               主按钮本身无边框，加 1px 边框时内边距少 1px，切换可用状态时尺寸不变 */
            QPushButton:disabled {{ background: transparent; color: {_rgba(c['TEXT_MUTED'], 120)};
                border: 1px solid {_rgba(c['TEXT_MUTED'], 70)}; padding: 5px 15px; }}
            {secondary} {{ background: {_rgba(c['PRIMARY'], 70)}; color: {c['TEXT']};
                border: 1px solid {_rgba(c['PRIMARY'], 170)}; padding: 5px 15px; font-weight: normal; }}
            /* 次要按钮悬停、按下明显加深（用户要求），描边不透明；底色仍留一点透明，不完全等同主按钮 */
            {secondary}:hover {{ background: {_rgba(c['PRIMARY'], 215)}; border-color: {c['PRIMARY']};
                color: {secondary_active_text}; }}
            {secondary}:pressed {{ background: {_rgba(c['PRIMARY'], 240)}; border-color: {c['PRIMARY']};
                color: {secondary_active_text};
                padding: 6px 15px 4px 15px; }}
            QPushButton[variant="danger"] {{ background: {c['ERROR']}; color: {c['ON_PRIMARY']}; }}
            QPushButton[variant="danger"]:hover {{ background: {QColor(c['ERROR']).darker(120).name()}; }}
            QPushButton[variant="danger"]:pressed {{ background: {QColor(c['ERROR']).darker(135).name()}; }}
            /* 能不能点要一眼分清：可点的次要按钮有淡主题色底和主题色描边，不可点的没有底色、文字和描边都淡到一半 */
            QPushButton[variant="danger"]:disabled, QPushButton[variant="secondary"]:disabled {{
                background: transparent; color: {_rgba(c['TEXT_MUTED'], 120)};
                border: 1px solid {_rgba(c['TEXT_MUTED'], 70)}; padding: 5px 15px; }}
            {risky_hover}
            QPushButton[flat="true"] {{ background: transparent; color: {c['TEXT']}; font-weight: normal;
                border: none; border-radius: 5px; padding: 2px 8px; }}
            QPushButton[flat="true"]:disabled, QPushButton[link="true"]:disabled {{ border: none;
                color: {_rgba(c['TEXT_MUTED'], 120)}; }}
            QPushButton[flat="true"]:hover {{ background: {c['PRIMARY_LIGHT']}; }}
            /* flat 按下时不套用通用按钮的下沉内边距，保持原尺寸 */
            QPushButton[flat="true"]:pressed {{ background: {c['PRIMARY_LIGHT']}; padding: 2px 8px; }}
            QPushButton[flat="true"]::menu-indicator {{ width: 0px; image: none; }}
            /* 链接式入口（无人值守状态条、高级选项折叠）：没有底色和左右内边距，文字与上下内容左对齐，悬停变强调色 */
            QPushButton[link="true"], QLabel[link="true"] {{ background: transparent; border: none; padding: 2px 0px; }}
            QPushButton[link="true"] {{ color: {c['TEXT']}; font-weight: normal; text-align: left; }}
            QPushButton[link="true"]:hover, QLabel[link="true"]:hover {{ color: {c['ACCENT']}; }}
            QPushButton[link="true"]:pressed {{ background: transparent; padding: 2px 0px; }}
            QComboBox {{ background: {_rgba(c['INPUT_BG'], 200)}; border: 1px solid {c['CARD_BORDER']};
                border-radius: 8px; padding: 4px 10px; color: {c['TEXT']}; min-height: 22px; }}
            QComboBox:hover {{ border-color: {c['ACCENT']}; }}
            QComboBox::drop-down {{ border: none; width: 22px; }}
            QComboBox::down-arrow {{ image: url({_DOWN_ARROW_LIGHT_PATH if self._dark else _DOWN_ARROW_PATH});
                width: 10px; height: 6px; }}
            QComboBox QAbstractItemView {{ background: {_rgba(c['CARD_BG'], 110)}; color: {c['TEXT']};
                border: 1px solid {c['CARD_BORDER']}; selection-background-color: {c['PRIMARY_LIGHT']};
                selection-color: {c['TEXT']}; outline: none; }}
            QComboBox QAbstractItemView::item {{ padding: 2px 6px; }}
            QComboBox#opaquePopup QAbstractItemView {{ background: {_rgba(c['CARD_BG'], 230)}; }}
            QLineEdit {{ background: {_rgba(c['INPUT_BG'], 200)}; border: 1px solid {c['CARD_BORDER']};
                border-radius: 8px; padding: 5px 10px; color: {c['TEXT']}; }}
            QLineEdit:focus {{ border-color: {c['ACCENT']}; }}
            QMenu {{ background: {c['CARD_BG']}; color: {c['TEXT']}; border: 1px solid {c['CARD_BORDER']};
                padding: 4px; }}
            QMenu::item {{ padding: 6px 22px; border-radius: 4px; }}
            QMenu::item:selected {{ background: {c['PRIMARY_LIGHT']}; color: {c['TEXT']}; }}
            QMenu::item:disabled, QMenu::item:disabled:selected {{ background: transparent;
                color: {c['TEXT_MUTED']}; }}
            QMenu::separator {{ height: 1px; background: {c['CARD_BORDER']}; margin: 4px 8px; }}
            FrostedMenu {{ background: {_rgba(c['CARD_BG'], 200)}; border: 1px solid {c['CARD_BORDER']};
                padding: 5px; }}
            FrostedMenu::item {{ padding: 6px 24px 6px 10px; border-radius: 4px; background: transparent; }}
            FrostedMenu::item:selected {{ background: {c['PRIMARY_LIGHT']}; color: {c['TEXT']}; }}
            QScrollArea, WorldPanel, QListView {{ background: transparent; border: none; }}
            QSplitter::handle {{ background: transparent; }}
            QTabWidget::pane {{ background: {_rgba(c['CARD_BG'], 150)}; border: 1px solid {c['CARD_BORDER']};
                border-radius: 10px; top: 6px; }}
            QTabWidget::tab-bar {{ left: 4px; }}
            QTabWidget > QWidget, QTabWidget QStackedWidget > QWidget {{ background: transparent; }}
            /* 页签做成与 PillTabBar 一致的胶囊：选中主题色底白字，未选中浅色底；
               与下方面板的间距由 pane 的 top 让出。世界控制台页签另见下方 #consoleTabs。 */
            QTabBar::tab {{ background: {c['PRIMARY_LIGHT']}; color: {c['TEXT_MUTED']}; border: none;
                padding: 4px 18px; margin: 6px 8px 0 0; min-width: 48px; border-radius: 10px; }}
            QTabBar::tab:selected {{ background: {c['PRIMARY']}; color: {c['ON_PRIMARY']}; font-weight: {fw_bold}; }}
            QTabBar::tab:hover:!selected {{ background: {_rgba(c['PRIMARY'], 90)}; color: {c['TEXT']}; }}
            /* 世界控制台页签贴住下方日志框：面板不再下让，页签条右移避开面板圆角；页签上方小圆角、
               下方直角，间隔收窄，margin 与 local_console.TAB_MARGIN_TOP/RIGHT 一致。 */
            QTabWidget#consoleTabs::pane {{ top: -1px; }}
            QTabWidget#consoleTabs::tab-bar {{ left: 12px; }}
            QTabWidget#consoleTabs QTabBar::tab {{ margin: 6px 2px 0 0; border-radius: 0;
                padding: 4px 30px 4px 14px; border-top-left-radius: 4px; border-top-right-radius: 4px; }}
            QDialog {{ background: {c['BG_SOFT']}; }}
            QListWidget, QPlainTextEdit, QTextEdit {{ background: {_rgba(c['INPUT_BG'], 200)}; color: {c['TEXT']};
                border: 1px solid {c['CARD_BORDER']}; border-radius: 8px; padding: 4px; }}
            QListWidget::item {{ padding: 4px 6px; border-radius: 4px; }}
            QListWidget::item:selected {{ background: {c['PRIMARY_LIGHT']}; color: {c['TEXT']}; }}
            QToolTip {{ background: {c['TOOLTIP_BG']}; color: {c['TOOLTIP_TEXT']}; border: 1px solid {c['TOOLTIP_BORDER']};
                padding: 3px; }}
            QScrollBar:vertical {{ width: 10px; background: transparent; margin: 2px; }}
            QScrollBar::handle:vertical {{ background: {c['PRIMARY']}; border-radius: 4px; min-height: 36px; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
            QScrollBar:horizontal {{ height: 10px; background: transparent; margin: 2px; }}
            QScrollBar::handle:horizontal {{ background: {c['PRIMARY']}; border-radius: 4px; min-width: 36px; }}
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
            QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: transparent; }}
        """


theme = Theme()


_TOOLTIP_STYLE_CLASS = None
_NATIVE_STYLE_NAME: str | None = None  # 第一次设样式前应用原本的 Qt 样式名（Windows 10 上是 windowsvista）
_NATIVE_PALETTE = None  # 第一次设样式前应用原本的调色板，从深色切回浅色时还原
_STYLE_IS_DARK: bool | None = None  # 当前装上的是哪一套（None 表示还没装过）


def _tooltip_style_class():
    """提示框代理样式：统一 QToolTip 背景与弹出延迟。

    坑：Windows 上 QToolTip 走原生渲染，深色系统主题下变黑且 QSS/palette 不生效，所以用
    QProxyStyle 覆盖 PE_PanelTipLabel 自绘背景（TOOLTIP_BG）；延迟从 700ms 缩短到 100ms。"""
    global _TOOLTIP_STYLE_CLASS
    if _TOOLTIP_STYLE_CLASS is None:
        from PySide6.QtGui import QPalette
        from PySide6.QtWidgets import QProxyStyle, QStyle

        class _ToolTipStyle(QProxyStyle):
            def styleHint(self, hint, opt=None, widget=None, returnData=None):
                if hint == QStyle.StyleHint.SH_ToolTip_WakeUpDelay:
                    return 100
                return super().styleHint(hint, opt, widget, returnData)

            def drawPrimitive(self, elem, opt, painter, widget=None):
                if elem == QStyle.PrimitiveElement.PE_PanelTipLabel:
                    painter.fillRect(opt.rect, opt.palette.color(QPalette.ColorRole.ToolTipBase))
                    return
                super().drawPrimitive(elem, opt, painter, widget)

        _TOOLTIP_STYLE_CLASS = _ToolTipStyle
    return _TOOLTIP_STYLE_CLASS


def _dark_qpalette():
    """深色模式的应用调色板：样式表没覆盖的控件（复选框、单选框、进度条、滑块、表格表头等）靠它取色。"""
    from PySide6.QtGui import QPalette

    role, group = QPalette.ColorRole, QPalette.ColorGroup
    pal = QPalette()
    for r, key in (
        (role.Window, "BG_SOFT"), (role.WindowText, "TEXT"), (role.Base, "INPUT_BG"),
        (role.AlternateBase, "CARD_BG_ALT"), (role.Text, "TEXT"), (role.PlaceholderText, "TEXT_MUTED"),
        (role.Button, "CARD_BG_ALT"), (role.ButtonText, "TEXT"), (role.BrightText, "ERROR"),
        (role.Highlight, "PRIMARY"), (role.HighlightedText, "ON_PRIMARY"),
        (role.Link, "ACCENT"), (role.LinkVisited, "ACCENT"),
        (role.ToolTipBase, "TOOLTIP_BG"), (role.ToolTipText, "TOOLTIP_TEXT"),
        (role.Light, "CARD_BORDER"), (role.Midlight, "CARD_BORDER"), (role.Mid, "CARD_BORDER"),
        (role.Dark, "SHADOW"), (role.Shadow, "SHADOW"),
    ):
        pal.setColor(r, theme.color(key))
    for r in (role.WindowText, role.Text, role.ButtonText):
        pal.setColor(group.Disabled, r, theme.color("DISABLED_FG"))
    pal.setColor(group.Disabled, role.Button, theme.color("DISABLED_BG"))
    return pal


def _remember_native_style(app: QApplication) -> None:
    """记下应用原本的 Qt 样式名（Windows 10 是 windowsvista，Windows 11 是 windows11）与调色板，只记一次。"""
    global _NATIVE_STYLE_NAME, _NATIVE_PALETTE
    if _NATIVE_PALETTE is None:
        from PySide6.QtGui import QPalette

        _NATIVE_STYLE_NAME = app.style().name()
        _NATIVE_PALETTE = QPalette(app.palette())


def _apply_app_style(app: QApplication, dark: bool) -> None:
    """装提示框代理样式，并按深浅色模式选底层样式与调色板。

    浅色：包住系统原生样式（与以前完全相同），不设应用调色板。
    深色：底层换成 Fusion 并设深色调色板。原生 windowsvista 的复选框、进度条等由系统主题绘制，
    不认调色板，深色界面里会是一块块白色；Fusion 完全按调色板绘制。
    先设调色板再换样式：应用调色板显式设过之后，setStyle 不会再把它重置成样式的默认调色板。"""
    global _STYLE_IS_DARK
    from PySide6.QtWidgets import QStyleFactory

    _remember_native_style(app)
    if dark:
        app.setPalette(_dark_qpalette())  # 每次都设：切颜色主题时主色、强调色会变
    elif _STYLE_IS_DARK:
        app.setPalette(_NATIVE_PALETTE)
    if _STYLE_IS_DARK != dark:
        if dark:
            base = QStyleFactory.create("Fusion")
        elif _STYLE_IS_DARK is None:
            base = app.style()  # 首次浅色：包住原生样式实例
        else:
            base = QStyleFactory.create(_NATIVE_STYLE_NAME) or QStyleFactory.create("windowsvista")
        app.setStyle(_tooltip_style_class()(base))
        _STYLE_IS_DARK = dark


def _update_native_title_bars(app: QApplication, dark: bool) -> None:
    """已打开的系统边框窗口（设置窗口等对话框）的标题栏跟着换深浅色。

    Qt 只在窗口创建时按 colorScheme 决定标题栏深浅，之后切换不会更新已有窗口（已实测：深色下打开的
    对话框切到浅色后标题栏仍是黑的）。用 DWM 属性 20（Win10 2004 起；更早的版本是 19）逐个改，再让系统
    重画非客户区。无边框窗口（主窗口、创建向导）自绘标题栏，跳过；还没创建
    原生句柄的窗口跳过（不为它们提前创建句柄），它们显示时 Qt 会按当前 colorScheme 处理。"""
    import sys
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    dwmapi, user32 = ctypes.windll.dwmapi, ctypes.windll.user32
    value = ctypes.c_int(1 if dark else 0)
    flags = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020  # NOSIZE|NOMOVE|NOZORDER|NOACTIVATE|FRAMECHANGED
    for widget in app.topLevelWidgets():
        if (not widget.testAttribute(Qt.WidgetAttribute.WA_WState_Created)
                or widget.windowFlags() & Qt.WindowType.FramelessWindowHint
                or not widget.isWindow()):
            continue
        hwnd = wintypes.HWND(int(widget.winId()))
        for attribute in (20, 19):
            if dwmapi.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value)) == 0:
                break
        user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, flags)
        # Win10 上改了属性、发了 FRAMECHANGED 标题栏仍不重画（已实测），要等激活状态变化；
        # 来回发一次 WM_NCACTIVATE 逼它重画，最后停在窗口原来的激活状态
        active = widget.isActiveWindow()
        user32.SendMessageW(hwnd, 0x0086, int(not active), 0)
        user32.SendMessageW(hwnd, 0x0086, int(active), 0)


def _apply_tooltip_palette() -> None:
    from PySide6.QtGui import QPalette
    from PySide6.QtWidgets import QToolTip

    pal = QToolTip.palette()
    pal.setColor(QPalette.ColorRole.ToolTipBase, theme.color("TOOLTIP_BG"))
    pal.setColor(QPalette.ColorRole.ToolTipText, theme.color("TOOLTIP_TEXT"))
    QToolTip.setPalette(pal)
