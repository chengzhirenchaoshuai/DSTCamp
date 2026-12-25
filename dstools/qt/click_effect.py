"""全局点击特效：在软件里任意位置按下鼠标左键，点击处播放一段短动画。样式在「设置 → 外观」选一种：

- ring 光圈：浅色填充、深色描边的一圈光圈扩散淡出；
- sparks 火花：向四周迸出几道浅深相间的火星，边飞边减速、变短淡出；
- ripples 涟漪：中心落一个深色小水滴点，再先后荡开三圈越来越细、越来越淡的细圈（第一圈深色，后两圈浅色）；
- pixels 像素：散开几个直角小方块，浅色、深色各约一半，略往下落并淡出；
- stars 星星：先后冒出几颗浅深相间的小星星，边旋转边向上飘、淡出。

每种特效都用一浅一深两种颜色，分别保存：默认跟随主题（强调色与主题色按明暗排好），
可在设置里自选或套用现成配色（COLOR_PRESETS）。

只在选了特效时给整个程序装一个事件过滤器（只看鼠标左键按下）。每次点击在被点控件所在窗口的最上层
临时建一个不接收鼠标的小控件来画，动画结束即删除，平时没有额外开销。轻量模式（不播动画）下不显示。
下拉列表、菜单是独立的小窗口，点选后随即关闭，特效也跟着消失。
"""

import math
import random
import weakref

import shiboken6
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QCursor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QAbstractButton, QApplication, QWidget

from dstools.qt.theme import theme
from dstools.qt.widgets import in_resize_border
from dstools.shared import app_settings

# 标题栏等按下即交给系统拖动的控件设这个属性：在按下那一刻建特效控件，偶尔会让系统拖动失败。
# 其中的按钮（最小化、关闭等）照常有特效。
NO_CLICK_EFFECT_PROP = "dstNoClickEffect"

_HALF_SIZE = 56  # 特效画布半边长（逻辑像素），各样式的扩散范围都在这以内
# 现成配色 (浅色, 深色)，各特效通用。牛油果：果肉外圈靠近外皮的青绿 + 外皮的森绿（用户提议的配色）
COLOR_PRESETS = {"avocado": ("#9CC94A", "#2F5D1E")}


def effect_colors(kind: str) -> tuple[str, str]:
    """该特效当前的 (浅色, 深色)：用户自选的，或跟随主题（强调色与主题色按明暗排好）。"""
    custom = app_settings.get_click_effect_colors(kind)
    if custom is not None:
        return custom
    pair = sorted((theme.hex("ACCENT"), theme.hex("PRIMARY")), key=lambda c: QColor(c).lightnessF(), reverse=True)
    return pair[0], pair[1]


_DURATION_MS = {"ring": 700, "sparks": 650, "ripples": 1100, "pixels": 750, "stars": 1100}


def _ease_out(t: float) -> float:
    return 1.0 - (1.0 - t) ** 3


def _ease_in_out(t: float) -> float:
    return 0.5 - 0.5 * math.cos(math.pi * t)


def _smoothstep(edge0: float, edge1: float, t: float) -> float:
    x = max(0.0, min(1.0, (t - edge0) / (edge1 - edge0)))
    return x * x * (3 - 2 * x)


def _with_alpha(color: QColor, alpha: float) -> QColor:
    out = QColor(color)
    out.setAlphaF(max(0.0, min(1.0, alpha)))
    return out


def _star_path(center: QPointF, outer: float, angle: float) -> QPainterPath:
    """五角星路径，angle 为旋转角（弧度）。"""
    path = QPainterPath()
    for i in range(10):
        radius = outer if i % 2 == 0 else outer * 0.45
        a = angle - math.pi / 2 + i * math.pi / 5
        point = QPointF(center.x() + radius * math.cos(a), center.y() + radius * math.sin(a))
        if i == 0:
            path.moveTo(point)
        else:
            path.lineTo(point)
    path.closeSubpath()
    return path


class _Effect(QWidget):
    """盖在窗口最上层的一次性特效：不接收鼠标，动画结束自行删除。"""

    def __init__(self, window: QWidget, center: QPoint, kind: str):
        super().__init__(window)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        size = 2 * _HALF_SIZE
        self.setGeometry(center.x() - _HALF_SIZE, center.y() - _HALF_SIZE, size, size)
        self._kind = kind
        self._light, self._dark = (QColor(c) for c in effect_colors(kind))
        self._t = 0.0
        self._particles = self._make_particles(kind)
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(_DURATION_MS[kind])
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)  # 线性进度，各样式自己套缓动
        self._anim.valueChanged.connect(self._step)
        self._anim.finished.connect(self.deleteLater)
        self.raise_()
        self.show()
        self._anim.start()

    @staticmethod
    def _make_particles(kind: str) -> list[tuple]:
        if kind == "sparks":
            # (方向角, 飞行距离, 是否用深色)；浅深相间
            return [(i * 2 * math.pi / 8 + random.uniform(-0.25, 0.25), random.uniform(30, 44), i % 2 == 1)
                    for i in range(8)]
        if kind == "pixels":
            # (方向角, 飞行距离, 边长, 是否用深色)；浅色、深色大致各半，打乱顺序免得方向上成片同色
            dark = random.sample([i % 2 == 1 for i in range(9)], 9)
            return [(random.uniform(0, 2 * math.pi), random.uniform(16, 34), random.choice((4, 5, 6)), dark[i])
                    for i in range(9)]
        if kind == "stars":
            # (横向偏移, 上升高度, 大小, 旋转方向, 出现延迟, 是否用深色)；
            # 横向分五个位置打乱，免得挤成一团；中间的飞得高、两边的低一些，散成扇形
            slots = random.sample((-26, -13, 0, 13, 26), 5)
            return [(slot + random.uniform(-3, 3), 42 - abs(slot) * 0.5 + random.uniform(-4, 4),
                     random.uniform(5.5, 8.5), random.choice((-1, 1)), i * 0.08, i % 2 == 1)
                    for i, slot in enumerate(slots)]
        return []

    def _step(self, value) -> None:
        self._t = float(value)
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, self._kind != "pixels")
        center = QPointF(_HALF_SIZE, _HALF_SIZE)
        getattr(self, f"_paint_{self._kind}")(painter, center, self._t)

    def _paint_ring(self, painter: QPainter, center: QPointF, t: float) -> None:
        p = _ease_out(t)
        radius = max(1.0, 36 * p)
        painter.setPen(QPen(_with_alpha(self._dark, 1.0 - p), 2.5))
        painter.setBrush(_with_alpha(self._light, 0.45 * (1.0 - p)))
        painter.drawEllipse(center, radius, radius)

    def _paint_ripples(self, painter: QPainter, center: QPointF, t: float) -> None:
        # 与光圈区分：中心先落一个小水滴点，再先后扩散三圈无填充的细圈，越往外越细、后面的圈越淡
        if t < 0.25:
            drop = 1.0 - t / 0.25
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(_with_alpha(self._dark, 0.8 * drop))
            painter.drawEllipse(center, 3.5 * drop + 1, 3.5 * drop + 1)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        life = 0.64  # 每圈占整段时长的比例
        for index, (delay, strength) in enumerate(((0.0, 0.9), (0.18, 0.7), (0.36, 0.5))):
            local = (t - delay) / life
            if not 0.0 < local < 1.0:
                continue
            p = 1.0 - (1.0 - local) ** 2  # 比光圈的缓动更匀，像水面慢慢荡开
            color = self._dark if index == 0 else self._light
            painter.setPen(QPen(_with_alpha(color, strength * (1.0 - local) ** 1.5), 2.5 - 1.7 * p))
            radius = 4 + 42 * p
            painter.drawEllipse(center, radius, radius)

    def _paint_sparks(self, painter: QPainter, center: QPointF, t: float) -> None:
        p = _ease_out(t)
        # 起始一瞬的小闪光
        if t < 0.3:
            flash = 1.0 - t / 0.3
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(_with_alpha(self._light, 0.6 * flash))
            painter.drawEllipse(center, 5 + 4 * t, 5 + 4 * t)
        for angle, distance, use_dark in self._particles:
            pen = QPen(_with_alpha(self._dark if use_dark else self._light, 1.0 - t), 2.5)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            head = distance * p
            tail = max(0.0, head - 10 * (1.0 - t))  # 火星拖尾随减速变短
            dx, dy = math.cos(angle), math.sin(angle)
            painter.drawLine(QPointF(center.x() + dx * tail, center.y() + dy * tail),
                             QPointF(center.x() + dx * head, center.y() + dy * head))

    def _paint_pixels(self, painter: QPainter, center: QPointF, t: float) -> None:
        p = _ease_out(t)
        painter.setPen(Qt.PenStyle.NoPen)
        for angle, distance, size, use_dark in self._particles:
            color = self._dark if use_dark else self._light
            painter.setBrush(_with_alpha(color, 1.0 - t * t))
            x = center.x() + math.cos(angle) * distance * p
            y = center.y() + math.sin(angle) * distance * p + 14 * t * t  # 略往下落
            # 对齐整数像素，保持直角像素风
            painter.drawRect(QRectF(round(x - size / 2), round(y - size / 2), size, size))

    def _paint_stars(self, painter: QPainter, center: QPointF, t: float) -> None:
        # 全程连续变化，不突变：渐显并由小变大，上升两头平缓，匀速旋转，后半段柔和淡出
        painter.setPen(Qt.PenStyle.NoPen)
        for offset_x, rise, size, spin, delay, use_dark in self._particles:
            local = (t - delay) / (1.0 - delay)
            if not 0.0 < local < 1.0:
                continue
            p = _ease_in_out(local)
            grow = _ease_out(min(1.0, local / 0.3))
            alpha = min(1.0, local / 0.12) * (1.0 - _smoothstep(0.45, 1.0, local))
            # 横向先快后慢，尽早散开；上升两头平缓
            star_center = QPointF(center.x() + offset_x * _ease_out(local), center.y() - rise * p)
            painter.setBrush(_with_alpha(self._dark if use_dark else self._light, alpha))
            painter.drawPath(_star_path(star_center, size * (0.3 + 0.7 * grow), spin * 0.8 * math.pi * local))


_LAST: weakref.ref | None = None  # 最近一次播放的特效，切换样式时撤掉它改播新的


def play(window: QWidget, center: QPoint, kind: str) -> None:
    global _LAST
    if kind not in _DURATION_MS:
        return
    _LAST = weakref.ref(_Effect(window, center, kind))


def _blocked(widget: QWidget, window: QWidget, pos: QPoint) -> bool:
    """拖动窗口、缩放窗口的位置不出特效：无边框窗口的边/角缩放热区，以及标记了 NO_CLICK_EFFECT_PROP 的控件。"""
    if window.windowFlags() & Qt.WindowType.FramelessWindowHint and in_resize_border(window, pos):
        return True
    while widget is not None:
        if isinstance(widget, QAbstractButton):
            return False
        if widget.property(NO_CLICK_EFFECT_PROP):
            return True
        widget = widget.parentWidget()
    return False


class _EffectFilter(QObject):
    def __init__(self):
        super().__init__()
        self._last = None  # 同一次按下会沿父控件逐级派发，每级都经过过滤器，只画一次

    def eventFilter(self, obj, event) -> bool:
        if (event.type() == QEvent.Type.MouseButtonPress and isinstance(obj, QWidget)
                and event.button() == Qt.MouseButton.LeftButton):
            global_pos = event.globalPosition().toPoint()
            key = (event.timestamp(), global_pos.x(), global_pos.y())
            if key != self._last:
                self._last = key
                window = obj.window()
                pos = window.mapFromGlobal(global_pos)
                if not app_settings.get_lite_mode_enabled() and not _blocked(obj, window, pos):
                    play(window, pos, app_settings.get_click_effect())
        return False


_FILTER: _EffectFilter | None = None


def install() -> None:
    """按设置装上或卸下全局过滤器；启动时和切换样式时调用。"""
    global _FILTER
    app = QApplication.instance()
    if app is None:
        return
    wanted = app_settings.get_click_effect() != "off"
    if wanted and _FILTER is None:
        _FILTER = _EffectFilter()
        app.installEventFilter(_FILTER)
    elif not wanted and _FILTER is not None:
        app.removeEventFilter(_FILTER)
        _FILTER = None


def set_effect(kind: str) -> None:
    """保存样式并当场预览：点设置里的选项时，按下那一刻已按旧样式播了一次，撤掉它，在鼠标处改播新样式。"""
    app_settings.set_click_effect(kind)
    install()
    replay_last()


def replay_last() -> None:
    """撤掉刚播的特效，在鼠标处按当前设置重播：设置里点了改样式、改颜色的按钮后当场预览新效果。"""
    last = _LAST() if _LAST is not None else None
    if last is not None and shiboken6.isValid(last):
        window = last.window()
        last.deleteLater()
        kind = app_settings.get_click_effect()
        if kind != "off" and not app_settings.get_lite_mode_enabled():
            play(window, window.mapFromGlobal(QCursor.pos()), kind)
