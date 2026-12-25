"""全局点击特效：在软件里任意位置按下鼠标左键，点击处泛起一圈强调色光圈，约 0.45 秒扩散淡出。

只在开关打开时给整个程序装一个事件过滤器（只看鼠标左键按下）。每次点击在被点控件所在窗口的最上层
临时建一个只有光圈大小、不接收鼠标的子控件来画，动画结束即删除，平时没有额外开销。
轻量模式（不播动画）下不显示。下拉列表、菜单是独立的小窗口，点选后随即关闭，特效也跟着消失。
"""

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPoint, QPointF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QApplication, QWidget

from dstools.qt.theme import theme
from dstools.shared import app_settings

_DURATION_MS = 450
_MAX_RADIUS = 26  # 光圈扩散到的最大半径（逻辑像素）
_FILL_ALPHA = 0.28  # 内部填充刚出现时的不透明度，随扩散淡到 0
_RING_ALPHA = 0.85  # 外圈描边刚出现时的不透明度
_RING_WIDTH = 2.0


class _Ripple(QWidget):
    """盖在窗口最上层的一次性光圈：只有光圈大小、不接收鼠标，动画结束自行删除。"""

    def __init__(self, window: QWidget, center: QPoint):
        super().__init__(window)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        size = 2 * (_MAX_RADIUS + int(_RING_WIDTH) + 1)
        self.setGeometry(center.x() - size // 2, center.y() - size // 2, size, size)
        self._color = theme.color("ACCENT")
        self._progress = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(_DURATION_MS)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._step)
        self._anim.finished.connect(self.deleteLater)
        self.raise_()
        self.show()
        self._anim.start()

    def _step(self, value) -> None:
        self._progress = float(value)
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        fade = 1.0 - self._progress
        radius = max(1.0, _MAX_RADIUS * self._progress)
        center = QPointF(self.width() / 2, self.height() / 2)
        fill = QColor(self._color)
        fill.setAlphaF(_FILL_ALPHA * fade)
        ring = QColor(self._color)
        ring.setAlphaF(_RING_ALPHA * fade)
        painter.setPen(QPen(ring, _RING_WIDTH))
        painter.setBrush(fill)
        painter.drawEllipse(center, radius, radius)


class _RippleFilter(QObject):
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
                if not app_settings.get_lite_mode_enabled():
                    window = obj.window()
                    _Ripple(window, window.mapFromGlobal(global_pos))
        return False


_FILTER: _RippleFilter | None = None


def install() -> None:
    """按设置装上或卸下全局过滤器；启动时和开关变化时调用。"""
    global _FILTER
    app = QApplication.instance()
    if app is None:
        return
    wanted = app_settings.get_click_ripple_enabled()
    if wanted and _FILTER is None:
        _FILTER = _RippleFilter()
        app.installEventFilter(_FILTER)
    elif not wanted and _FILTER is not None:
        app.removeEventFilter(_FILTER)
        _FILTER = None


def set_enabled(enabled: bool) -> None:
    app_settings.set_click_ripple_enabled(enabled)
    install()
