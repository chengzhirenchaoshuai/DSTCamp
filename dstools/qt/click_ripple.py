"""点按钮时的波纹特效：从点击位置向外扩散一圈半透明圆，约 0.4 秒淡出。

只在开关打开时给整个程序装一个事件过滤器（只看鼠标左键按下），按下按钮时临时建一个盖在按钮上、
不接收鼠标的子控件画波纹，动画结束即删除，平时不给任何按钮增加开销。轻量模式（不播动画）下不显示。
波纹颜色取按钮按下时的文字色，保证在各主题、各类按钮的按下底色上都看得见。
"""

import math

import shiboken6
from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPointF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import QApplication, QPushButton, QWidget

from dstools.qt.theme import theme
from dstools.shared import app_settings

_DURATION_MS = 400
_START_ALPHA = 0.35  # 波纹刚出现时的不透明度，随扩散线性淡到 0
_FLAT_RADIUS = 5  # flat 按钮的圆角（与 theme.qss 一致），波纹裁在圆角内


def _ripple_color(button: QPushButton) -> QColor | None:
    """按钮按下时的文字色；链接式按钮没有底色，不画波纹。"""
    if button.property("link") in (True, "true"):
        return None
    if button.property("flat") in (True, "true"):
        return theme.color("PRIMARY")
    variant = button.property("variant")
    if variant == "secondary" and (theme.button_tiers or button.property("choice") in (True, "true")):
        if button.property("risky") in (True, "true"):
            return theme.color("ERROR")
        return QColor(theme.secondary_active_text())
    return theme.color("ON_PRIMARY")


class _Ripple(QWidget):
    """盖在按钮上的一次性波纹层：铺满按钮、不接收鼠标，动画结束自行删除。"""

    def __init__(self, button: QPushButton, center: QPointF, color: QColor):
        super().__init__(button)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setGeometry(button.rect())
        self._center = center
        self._color = color
        self._rounded = button.property("flat") in (True, "true")
        # 扩散到离点击位置最远的角，波纹恰好盖满整个按钮
        w, h = button.width(), button.height()
        self._max_radius = max(math.hypot(x - center.x(), y - center.y()) for x in (0, w) for y in (0, h))
        self._progress = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(_DURATION_MS)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._step)
        self._anim.finished.connect(self.deleteLater)
        self.show()
        self._anim.start()

    def _step(self, value) -> None:
        self._progress = float(value)
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._rounded:
            clip = QPainterPath()
            clip.addRoundedRect(self.rect(), _FLAT_RADIUS, _FLAT_RADIUS)
            painter.setClipPath(clip)
        color = QColor(self._color)
        color.setAlphaF(_START_ALPHA * (1.0 - self._progress))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        radius = self._max_radius * self._progress
        painter.drawEllipse(self._center, radius, radius)


class _RippleFilter(QObject):
    def eventFilter(self, obj, event) -> bool:
        if (event.type() == QEvent.Type.MouseButtonPress and isinstance(obj, QPushButton)
                and event.button() == Qt.MouseButton.LeftButton and obj.isEnabled()
                and not app_settings.get_lite_mode_enabled()):
            color = _ripple_color(obj)
            if color is not None and shiboken6.isValid(obj):
                _Ripple(obj, event.position(), color)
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
