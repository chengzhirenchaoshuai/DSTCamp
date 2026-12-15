"""开机自动启动 DSTCamp（当前用户登录后），用于断电来电、系统更新重启后恢复开服。

写当前用户的 Run 注册表项（不需要管理员权限，删除只删本程序这一项）：
HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run 下的值 DSTCamp，命令行带 --autostart，
程序据此在启动后恢复上次在运行、且没被用户手动停止的服务器。每次启动按当前程序路径重写一次，
EXE 换了位置或自动更新后仍然有效。
"""

from __future__ import annotations

import sys
from pathlib import Path

AUTOSTART_FLAG = "--autostart"
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_VALUE_NAME = "DSTCamp"
_APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"


def launch_command() -> str:
    """开机时执行的命令：发布版是 EXE 本身，源码运行时用 pythonw 运行模块（不弹控制台窗口）。"""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" {AUTOSTART_FLAG}'
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    return f'"{pythonw if pythonw.is_file() else exe}" -m dstools.qt.app {AUTOSTART_FLAG}'


def registered_command() -> str | None:
    """注册表里本程序的开机启动命令；没有时为 None。"""
    if sys.platform != "win32":
        return None
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            value, _kind = winreg.QueryValueEx(key, _VALUE_NAME)
            return str(value)
    except OSError:
        return None


def set_registered(enabled: bool) -> bool:
    """写入或删除本程序的开机启动项，返回是否成功。"""
    if sys.platform != "win32":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, _VALUE_NAME, 0, winreg.REG_SZ, launch_command())
            else:
                try:
                    winreg.DeleteValue(key, _VALUE_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


def disabled_by_windows() -> bool:
    """开机启动项在任务管理器「启动」页（或 Windows 设置的启动应用）里被禁用：Run 项还在，但开机不运行。

    禁用状态记在 Explorer 的 StartupApproved 下 Run 子键的同名值里（12 字节）：首字节 0x02/0x06 为启用，
    0x03 为禁用、后 8 字节是禁用时间（本机实测 Steam 被禁用时为 03 加时间戳，与公开资料一致），按首字节为奇数判禁用。
    没有这个值说明从没被改过，即启用。"""
    if sys.platform != "win32":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _APPROVED_KEY) as key:
            value, _kind = winreg.QueryValueEx(key, _VALUE_NAME)
    except OSError:
        return False
    return isinstance(value, bytes) and len(value) >= 4 and bool(value[0] & 1)


def startup_problem(enabled: bool) -> str | None:
    """开关开着时开机启动项是否真能生效：disabled（被系统禁用）、missing（注册表里没有，多半被安全软件删了）
    或 None（正常，或开关本来就关着）。"""
    if not enabled or sys.platform != "win32":
        return None
    if registered_command() is None:
        return "missing"
    return "disabled" if disabled_by_windows() else None


def sync_registered(enabled: bool) -> None:
    """启动时按设置同步：开着就按当前程序路径重写（路径变了也能开机启动），关着就删掉残留。"""
    current = registered_command()
    if enabled and current != launch_command():
        set_registered(True)
    elif not enabled and current is not None:
        set_registered(False)
