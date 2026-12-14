"""核对专服在 Klei 公开大厅里登记的地址（大厅加速生效时应为 VPS 的 IP）。

2026-12-14 真机实测：
- 专服日志 ``Begin Session: X`` 的 X 就是大厅列表里的 ``session``，同一存档重开不变，用它认出本服；
- 注册成功后日志写 ``Server registered via geo DNS in <地区>``，只需下载该地区的列表；
- 列表的 ``__addr`` 是大厅看到的出口地址：加速生效时等于 VPS IP，走本机代理时是代理出口；
- 列表每 1–2 秒重新生成，Begin Session 后 20–55 秒能查到；下载偶尔读到一半断开，要重试。
"""

from __future__ import annotations

import gzip
import http.client
import ipaddress
import json
import re
import socket
import urllib.request
from dataclasses import dataclass
from typing import Iterable

LOBBY_LIST_URL = "https://lobby-v2-cdn.klei.com/{region}-Steam.json.gz"
_SESSION_RE = re.compile(r"Begin Session: ([0-9A-Fa-f]+)")
_REGION_RE = re.compile(r"Server registered via geo DNS in ([a-z0-9-]+)")
_DOWNLOAD_TRIES = 2


@dataclass(frozen=True)
class Registration:
    session: str
    region: str | None = None   # 还没注册成功时为 None


class RegistrationLog:
    """按存档记录主世界本次开服的会话与注册地区；主世界换了新进程就清空重来。"""

    def __init__(self):
        self._sessions: dict[str, object] = {}
        self._registrations: dict[str, Registration] = {}

    def feed(self, cluster_path, session_obj: object, lines: Iterable[str], *, is_master: bool) -> None:
        if not is_master:
            return
        key = str(cluster_path)
        if self._sessions.get(key) is not session_obj:
            self._sessions[key] = session_obj
            self._registrations.pop(key, None)
        for line in lines:
            match = _SESSION_RE.search(line)
            if match:
                # 重新生成世界会换新会话，地区要等再次注册
                self._registrations[key] = Registration(match.group(1).upper())
                continue
            match = _REGION_RE.search(line)
            current = self._registrations.get(key)
            if match and current is not None:
                self._registrations[key] = Registration(current.session, match.group(1))

    def get(self, cluster_path) -> Registration | None:
        return self._registrations.get(str(cluster_path)) if cluster_path is not None else None


@dataclass(frozen=True)
class ListingCheck:
    found: bool
    addr: str = ""
    port: int | None = None
    vps_ips: tuple[str, ...] = ()

    @property
    def via_vps(self) -> bool:
        return self.found and self.addr in self.vps_ips


def _resolve_ipv4(host: str) -> tuple[str, ...]:
    try:
        return (str(ipaddress.IPv4Address(host)),)
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, socket.AF_INET)
    except OSError:
        return ()
    return tuple(sorted({info[4][0] for info in infos}))


def _download(region: str, timeout: float) -> list:
    url = LOBBY_LIST_URL.format(region=region)
    last_error: Exception | None = None
    for _ in range(_DOWNLOAD_TRIES):
        try:
            with urllib.request.urlopen(url, timeout=timeout) as response:
                payload = json.loads(gzip.decompress(response.read()))
            servers = payload.get("GET") if isinstance(payload, dict) else None
            if not isinstance(servers, list):
                raise ValueError("大厅列表格式无效")
            return servers
        except (OSError, ValueError, EOFError, http.client.HTTPException) as exc:  # 含 IncompleteRead、gzip 截断
            last_error = exc
    raise OSError(f"{region}：{last_error}")


def check_listing(registration: Registration, vps_host: str, *, timeout: float = 30.0) -> ListingCheck:
    """下载注册地区的大厅列表，按 session 找到本服并对照 VPS 地址。网络失败抛 OSError。"""
    if not registration.region:
        raise ValueError("专服尚未注册大厅")
    vps_ips = _resolve_ipv4(vps_host)
    for item in _download(registration.region, timeout):
        if isinstance(item, dict) and str(item.get("session", "")).upper() == registration.session:
            try:
                port = int(item.get("port"))
            except (TypeError, ValueError):
                port = None
            return ListingCheck(True, str(item.get("__addr", "")), port, vps_ips)
    return ListingCheck(False, vps_ips=vps_ips)
