"""本机公网 IPv4：联网查询、代理检测，以及用户在「设置 → 公网直连地址」填的地址。

开服页的公网直连代码和好友直连的公网 IPv4 候选共用。查询会联网，必须在工作线程调用。
"""

import ipaddress
import re
import socket
import urllib.error
import urllib.parse
import urllib.request

from dstools.shared import host_resolve
from dstools.shared.ssl_context import default_ssl_context

PUBLIC_IP_SOURCES = (
    ("https://cip.cc/", "curl/8.0"),
    ("https://myip.ipip.net", "DSTCamp/1.0"),
    ("https://cdid.c-ctrip.com/model-poc2/h", "DSTCamp/1.0"),
)
# Clash/Mihomo/sing-box 等代理软件的 TUN 网卡地址和 fake-ip DNS 习惯用的网段。
PROXY_TUN_NETWORK = ipaddress.ip_network("198.18.0.0/15")


def route_source_ip(destination: str) -> str:
    """访问 destination 时系统选用的本机地址；UDP connect 只做路由选择、不发包。"""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect((destination, 80))
        return sock.getsockname()[0]


def fetch_public_ipv4() -> str | None:
    """依次查询公网 IPv4 地址；严格拒绝 IPv6 和无效响应。"""
    # 不走系统代理：urlopen 默认读取 Windows 系统代理，开着代理软件时查到的是代理出口 IP。
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=default_ssl_context()))
    for url, user_agent in PUBLIC_IP_SOURCES:
        try:
            request = urllib.request.Request(url, headers={"User-Agent": user_agent})
            with opener.open(request, timeout=4) as response:
                body = response.read(256).decode("ascii", errors="ignore")
            for candidate in re.findall(r"(?<![\da-fA-F:])(?:\d{1,3}\.){3}\d{1,3}(?![\da-fA-F:])", body):
                address = ipaddress.ip_address(candidate)
                if address.version == 4:
                    return str(address)
        except (OSError, ValueError, urllib.error.URLError):
            continue
    return None


def tun_proxy_detected() -> bool:
    """默认出口或查询域名解析落在 198.18.0.0/15 时，判定代理软件 TUN 模式接管了流量
    （此时查到的公网 IP 可能是代理出口）。
    """
    try:
        if ipaddress.ip_address(route_source_ip("8.8.8.8")) in PROXY_TUN_NETWORK:
            return True
    except (OSError, ValueError):
        pass
    for url, _user_agent in PUBLIC_IP_SOURCES:
        try:
            infos = socket.getaddrinfo(urllib.parse.urlsplit(url).hostname, 443, socket.AF_INET)
        except OSError:
            continue
        if any(ipaddress.ip_address(info[4][0]) in PROXY_TUN_NETWORK for info in infos):
            return True
    return False


def resolve_public_ipv4(custom_host: str) -> tuple[str | None, str]:
    """好友直连要告诉玩家的公网 IPv4，返回 (地址, 原因)；拿到地址时原因为空。
    原因：resolve（自定义域名解析不出 IPv4）、unavailable（联网查不到）、proxy（开着代理 TUN，查到的可能是代理出口）。
    填了自定义地址就用它（IP 直接用，域名解析成 IPv4：玩家那边只认 IP），不联网查询、不做代理检测。"""
    host = custom_host.strip()
    if host:
        try:
            address = ipaddress.ip_address(host)
            return (str(address), "") if address.version == 4 else (None, "resolve")
        except ValueError:
            pass
        ips = [ip for ip in host_resolve.system_resolve(host) if ipaddress.ip_address(ip) not in PROXY_TUN_NETWORK]
        ips = ips or host_resolve.doh_resolve(host)
        return (ips[0], "") if ips else (None, "resolve")
    ip = fetch_public_ipv4()
    if ip is None:
        return None, "unavailable"
    if tun_proxy_detected():
        return None, "proxy"
    return ip, ""
