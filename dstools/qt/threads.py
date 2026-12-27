"""后台任务：耗时工作放线程池，结果经常驻界面线程的 QObject 桥接回到界面线程回调。

坑：不能把普通函数直接连到信号上，否则会在发信号的工作线程里执行。页面用"代数"丢弃过期结果。
"""

import gc

from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Signal


class _UiThreadGc(QObject):
    """关掉 Python 的自动垃圾回收，改由界面线程的定时器按原来的阈值执行。

    坑：自动回收在哪个线程触发，就在哪个线程销毁对象。关掉的弹窗多半有循环引用，只能等垃圾回收，后台解析存档时
    触发就会在工作线程里销毁 Qt 控件；窗口上还有动画（如点「取消」的点击特效）时整个程序闪退（已复现）。
    因此后台线程里也不要调用 gc.collect()。"""

    INTERVAL_MS = 1000

    def __init__(self, parent: QObject):
        super().__init__(parent)
        gc.disable()
        self._timer = QTimer(self, interval=self.INTERVAL_MS)
        self._timer.timeout.connect(self.check)
        self._timer.start()

    def check(self) -> None:
        # 与解释器相同的分代规则：从最老的一代看起，哪一代的计数超过阈值就回收到哪一代
        counts, thresholds = gc.get_count(), gc.get_threshold()
        if counts[0] <= thresholds[0]:
            return
        generation = 0
        if counts[1] > thresholds[1]:
            generation = 2 if counts[2] > thresholds[2] else 1
        gc.collect(generation)


def collect_garbage_in_ui_thread(app: QObject) -> None:
    """界面启动时在界面线程调用一次，见 _UiThreadGc。"""
    _UiThreadGc(app)


class _Bridge(QObject):
    delivered = Signal(object)

    def __init__(self):
        super().__init__()
        self.delivered.connect(self._invoke)

    def _invoke(self, payload) -> None:
        callback, argument = payload
        callback(argument)


_bridge: _Bridge | None = None


def _get_bridge() -> _Bridge:
    global _bridge
    if _bridge is None:
        _bridge = _Bridge()  # 必须首次在界面线程里创建，之后信号才会排队回界面线程
    return _bridge


def _safe_emit(bridge: _Bridge, payload) -> None:
    """应用退出阶段 C++ 对象可能已随 QApplication 销毁，此时投递结果没有意义，吞掉异常即可。"""
    try:
        bridge.delivered.emit(payload)
    except RuntimeError:
        pass


class _Task(QRunnable):
    def __init__(self, work, on_done, on_error):
        super().__init__()
        self._work, self._on_done, self._on_error = work, on_done, on_error

    def run(self) -> None:
        bridge = _get_bridge()
        try:
            result = self._work()
        except Exception as exc:  # noqa: BLE001 - 原样交给界面层展示
            _safe_emit(bridge, (self._on_error, exc))
            return
        _safe_emit(bridge, (self._on_done, result))


def run_async(work, on_done, on_error=None) -> None:
    """在线程池执行 work()；成功调 on_done(result)，异常调 on_error(exc)，都在界面线程。"""
    _get_bridge()  # 保证桥接对象在调用方（界面线程）里创建
    QThreadPool.globalInstance().start(_Task(work, on_done, on_error or _raise))


def run_async_with_log(work, on_line, on_done, on_error=None) -> None:
    """同 run_async，但 work(emit) 里可以多次 emit(line)，每一行都在界面线程回调 on_line(line)。
    行与最终结果走同一个队列，先后顺序保持一致。"""
    bridge = _get_bridge()
    run_async(lambda: work(lambda line: _safe_emit(bridge, (on_line, line))), on_done, on_error)


def post_to_ui(callback, argument=None) -> None:
    """把回调从后台线程转到界面线程执行（如 ServerManager.stop() 的 on_done）。"""
    _safe_emit(_get_bridge(), (callback, argument))


def _raise(exc: Exception) -> None:
    raise exc
