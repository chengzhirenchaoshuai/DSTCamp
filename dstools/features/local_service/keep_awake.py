"""专服运行期间阻止电脑自动睡眠（不阻止关屏）：系统睡眠时专服进程被挂起，玩家全部掉线、大厅里房间消失。

用 SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)：效果属于调用它的线程，所以始终在界面线程调用；
取消时传 ES_CONTINUOUS 清掉。不影响用户手动睡眠/关机。
"""

from __future__ import annotations

import sys

_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001

_active = False


def set_keep_awake(enabled: bool) -> bool:
    """开启/取消阻止自动睡眠，状态没变时不调用系统；返回当前是否处于阻止状态。"""
    global _active
    if enabled == _active or sys.platform != "win32":
        return _active
    import ctypes

    flags = _ES_CONTINUOUS | (_ES_SYSTEM_REQUIRED if enabled else 0)
    if ctypes.windll.kernel32.SetThreadExecutionState(flags):
        _active = enabled
    return _active
