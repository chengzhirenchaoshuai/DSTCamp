"""Windows「受控文件夹访问」相关：打开安全中心的勒索软件防护页面。

受控文件夹访问默认保护「文档」目录，Klei 存档目录在其中；没被允许的程序写入会被拦截，
Python 收到的是 WinError 2/5 之类的普通文件错误，看不出是被拦了（2026-12-12 用户实例）。
"""

import logging
import os

_logger = logging.getLogger(__name__)

# 勒索软件防护页面（里面有「允许应用通过受控文件夹访问」）；打不开时退回安全中心首页
_RANSOMWARE_PROTECTION_URI = "windowsdefender://ransomwareprotection"
_SECURITY_HOME_URI = "windowsdefender:"


def open_ransomware_protection() -> bool:
    """打开 Windows 安全中心的勒索软件防护页面，都打不开（没有安全中心等）返回 False。"""
    for uri in (_RANSOMWARE_PROTECTION_URI, _SECURITY_HOME_URI):
        try:
            os.startfile(uri)  # noqa: S606 —— 固定的系统 URI
            return True
        except OSError as exc:
            _logger.info("打开 %s 失败：%s", uri, exc)
    return False
