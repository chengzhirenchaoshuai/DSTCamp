"""Windows「受控文件夹访问」相关：识别写入被拦截的错误、打开安全中心的勒索软件防护页面。

受控文件夹访问默认保护「文档」目录，Klei 存档目录在其中；没被允许的程序写入会被拦截，
Python 收到的是 WinError 2/5 之类的普通文件错误，看不出是被拦了（2026-12-12 用户实例：
新建存档时建临时文件夹报 [WinError 2] 系统找不到指定的文件，父目录明明存在）。
"""

import logging
import os
from pathlib import Path

_logger = logging.getLogger(__name__)

# 勒索软件防护页面（里面有「允许应用通过受控文件夹访问」）；打不开时退回安全中心首页
_RANSOMWARE_PROTECTION_URI = "windowsdefender://ransomwareprotection"
_SECURITY_HOME_URI = "windowsdefender:"

# 被拦截时见过或可能出现的错误码：2 找不到文件（实例）、3 找不到路径、5 拒绝访问
_BLOCKED_WINERRORS = frozenset({2, 3, 5})


def documents_dir() -> Path | None:
    """当前用户「文档」文件夹的真实位置（可能被移到别的盘），取不到返回 None。"""
    try:
        import ctypes
        from ctypes import wintypes

        class _GUID(ctypes.Structure):
            _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                        ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

        # FOLDERID_Documents {FDD39AD0-238F-46AF-ADB4-6C85480369C7}
        folder_id = _GUID(0xFDD39AD0, 0x238F, 0x46AF,
                          (ctypes.c_ubyte * 8)(0xAD, 0xB4, 0x6C, 0x85, 0x48, 0x03, 0x69, 0xC7))
        buffer = ctypes.c_wchar_p()
        shell32 = ctypes.windll.shell32
        if shell32.SHGetKnownFolderPath(ctypes.byref(folder_id), 0, None, ctypes.byref(buffer)) == 0:
            try:
                return Path(buffer.value)
            finally:
                ctypes.windll.ole32.CoTaskMemFree(buffer)
    except (AttributeError, OSError):
        pass
    return None


def _is_under(path: Path, root: Path) -> bool:
    try:
        return os.path.normcase(os.path.abspath(path)).startswith(
            os.path.normcase(os.path.abspath(root)).rstrip("\\/") + os.sep)
    except (OSError, ValueError):
        return False


def looks_blocked(exc: BaseException | None, documents: Path | None = None) -> bool:
    """写入「文档」里的文件或文件夹失败，且像是被受控文件夹访问拦截。

    只用于写入操作的报错：读一个本来就不存在的文件同样是 WinError 2。判断条件是错误码为 2/3/5、
    目标在「文档」下，且（找不到类错误时）目标的上级目录确实存在——目录在却建不出、写不进。
    ``documents`` 供测试指定，默认取系统登记的「文档」位置。"""
    if not isinstance(exc, OSError) or getattr(exc, "winerror", None) not in _BLOCKED_WINERRORS:
        return False
    if not exc.filename:
        return False
    root = documents if documents is not None else documents_dir()
    if root is None:
        return False
    target = Path(os.fsdecode(exc.filename))
    if not _is_under(target, root):
        return False
    if exc.winerror in (2, 3):
        return target.parent.is_dir()
    return True


def open_ransomware_protection() -> bool:
    """打开 Windows 安全中心的勒索软件防护页面，都打不开（没有安全中心等）返回 False。"""
    for uri in (_RANSOMWARE_PROTECTION_URI, _SECURITY_HOME_URI):
        try:
            os.startfile(uri)  # noqa: S606 —— 固定的系统 URI
            return True
        except OSError as exc:
            _logger.info("打开 %s 失败：%s", uri, exc)
    return False
