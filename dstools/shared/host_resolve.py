"""穿透节点域名解析：绕开本机或玩家电脑上不稳的 DNS。

不少用户的运营商 DNS 或路由器解析不了节点域名（如 Lolia 的 cn-sh-5.qwq.fan：权威 DNS 在 Cloudflare，
还要经 CNAME 跨到另一个域名），而直接用 IP 没问题。这里先用系统 DNS，失败再走阿里、腾讯的 HTTPS 解析接口
（2026-11-30 实测两者都返回 Google 风格 JSON：Status 0 成功、3 为域名不存在，Answer 里 type 1 是 A 记录）。

必须在工作线程调用：系统解析和 HTTPS 请求都可能要等几秒。
"""

from __future__ import annotations

import ipaddress
import json
import socket
import threading
import urllib.parse
import urllib.request

# 代理软件 TUN 模式的假 IP 段：系统 DNS 返回它时只在本机有效，不能写进发给玩家的连接代码
_FAKE_IP_NETWORK = ipaddress.ip_network("198.18.0.0/15")
_DOH_URLS = (
    "https://223.5.5.5/resolve?name={name}&type=1",
    "https://doh.pub/resolve?name={name}&type=1",
)
_SYSTEM_TIMEOUT_S = 4.0
_DOH_TIMEOUT_S = 5.0


def _ipv4_literal(host: str) -> str | None:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return None
    return str(address) if address.version == 4 else None


def system_resolve(host: str, timeout: float = _SYSTEM_TIMEOUT_S) -> list[str]:
    """用系统 DNS 解析 IPv4，超时或失败返回空列表。

    getaddrinfo 本身没有超时（DNS 不响应时 Windows 上能卡十几秒），放进守护线程等待。"""
    result: list[str] = []

    def work() -> None:
        try:
            infos = socket.getaddrinfo(host, None, socket.AF_INET)
        except (OSError, UnicodeError):
            return
        for info in infos:
            ip = info[4][0]
            if ip not in result:
                result.append(ip)

    thread = threading.Thread(target=work, name="host-resolve", daemon=True)
    thread.start()
    thread.join(timeout)
    return [] if thread.is_alive() else list(result)


def _parse_doh_answer(payload: dict) -> list[str]:
    if payload.get("Status") != 0:
        return []
    ips = []
    for answer in payload.get("Answer") or []:
        if answer.get("type") == 1 and (ip := _ipv4_literal(str(answer.get("data", "")))):
            ips.append(ip)
    return ips


def doh_resolve(host: str, timeout: float = _DOH_TIMEOUT_S) -> list[str]:
    """依次问阿里、腾讯的 HTTPS 解析接口，取第一个有 A 记录的结果；都失败返回空列表。"""
    name = urllib.parse.quote(host, safe="")
    for template in _DOH_URLS:
        try:
            with urllib.request.urlopen(template.format(name=name), timeout=timeout) as resp:
                ips = _parse_doh_answer(json.load(resp))
        except (OSError, ValueError, AttributeError):
            continue
        if ips:
            return ips
    return []


def system_can_resolve(host: str) -> bool:
    """本机系统 DNS 能否解析该地址（IP 直接算能）。frpc 用的也是系统解析，能解析就让它自己用域名。"""
    return bool(_ipv4_literal(host) or system_resolve(host))


def resolve_for_frpc(host: str) -> str | None:
    """frpc 连接节点用的地址：系统 DNS 能解析就保留域名（节点 IP 变了 frpc 重连时能跟上），
    否则换成公共 DNS 查到的 IP；都查不到返回 None（启动时照用原地址，让 frpc 报出原本的解析错误）。"""
    if system_can_resolve(host):
        return host
    ips = doh_resolve(host)
    return ips[0] if ips else None


def resolve_for_players(host: str) -> str:
    """发给玩家的连接代码用的地址：尽量给 IP，玩家电脑就不用解析域名。

    系统 DNS 结果是 TUN 假 IP 时不能用，改问公共 DNS；全部失败时退回域名，至少不比原来差。
    用户在设置里关掉「连接代码使用节点 IP」时原样返回域名。"""
    from dstools.shared.app_settings import get_connect_code_use_ip

    if literal := _ipv4_literal(host):
        return literal
    if not get_connect_code_use_ip():
        return host
    for ip in system_resolve(host):
        if ipaddress.ip_address(ip) not in _FAKE_IP_NETWORK:
            return ip
    ips = doh_resolve(host)
    return ips[0] if ips else host
