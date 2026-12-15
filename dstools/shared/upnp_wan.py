"""用 UPnP（IGD）问路由器它自己的 WAN 口 IPv4，用来判断宽带是不是真公网。

联网查到的出口 IP 分不清是不是运营商大内网；路由器 WAN 口地址和查到的出口 IP 一样才是真公网，
WAN 口是 100.64.0.0/10（运营商 NAT）或私网地址（多层路由）就肯定不是。
好友直连「房间设置 → 公网 IPv4 直连」卡片打开时用它判断（qt/tunnel/netbridge_host_panel.py）。

流程：从每个本机私网 IPv4 发 SSDP M-SEARCH（组播 239.255.255.250:1900；开着代理 TUN 时默认出口是虚拟网卡，
所以逐个网卡发而不是只走默认出口），收集应答里的 LOCATION → 下载设备描述 XML → 找 WANIPConnection / WANPPPConnection 服务的 controlURL →
SOAP 调 GetExternalIPAddress。路由器没开 UPnP 时收不到应答，返回原因 no_gateway。

安全：只接受 LOCATION 主机就是应答来源地址、且为私网地址的设备，不跟着应答去访问别处；
描述和 SOAP 应答限制大小；不走系统代理（http.client 直连）。全程只读，不添加端口映射。
会收发网络包、最长约数秒，必须在工作线程调用。
"""

import http.client
import ipaddress
import select
import socket
import time
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass

SSDP_ADDR = ("239.255.255.250", 1900)
# 设备和服务两类都搜：有的路由器只应答其中一种
SEARCH_TARGETS = (
    "urn:schemas-upnp-org:device:InternetGatewayDevice:1",
    "urn:schemas-upnp-org:device:InternetGatewayDevice:2",
    "urn:schemas-upnp-org:service:WANIPConnection:1",
    "urn:schemas-upnp-org:service:WANPPPConnection:1",
)
WAN_SERVICE_PREFIXES = (
    "urn:schemas-upnp-org:service:WANIPConnection:",
    "urn:schemas-upnp-org:service:WANPPPConnection:",
)
DISCOVER_SECONDS = 2.5
HTTP_TIMEOUT = 3.0
MAX_BODY = 256 * 1024
# 代理软件 TUN 网段与链路本地地址上不发搜索
_SKIP_NETS = (ipaddress.ip_network("198.18.0.0/15"), ipaddress.ip_network("169.254.0.0/16"))
_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")


@dataclass(frozen=True)
class WanResult:
    """wan_ip 为路由器报告的 WAN 口 IPv4；拿不到时为空，reason 说明原因：
    no_gateway（没有路由器应答，多半没开 UPnP）、no_service（应答了但没有 WAN 连接服务）、
    query_failed（服务有，但 GetExternalIPAddress 失败或给的不是有效地址，如未拨号时的 0.0.0.0）。"""
    wan_ip: str = ""
    reason: str = ""
    gateway: str = ""        # 应答的路由器地址，便于日志与排查


def wan_kind(wan_ip: str) -> str:
    """WAN 地址分类：public（公网地址）、cgnat（运营商大内网 100.64/10）、private（私网，多层路由）、invalid。"""
    try:
        ip = ipaddress.IPv4Address(wan_ip)
    except ValueError:
        return "invalid"
    if ip in _CGNAT_NET:
        return "cgnat"
    if ip.is_global:
        return "public"
    return "private" if ip.is_private else "invalid"


def _local_ipv4s() -> list[str]:
    """本机各网卡的私网 IPv4（不含回环、TUN、链路本地）。"""
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return []
    result = []
    for info in infos:
        addr = info[4][0]
        ip = ipaddress.IPv4Address(addr)
        if ip.is_loopback or not ip.is_private or any(ip in net for net in _SKIP_NETS):
            continue
        if addr not in result:
            result.append(addr)
    return result


def _parse_ssdp(data: bytes) -> str:
    """从 SSDP 应答里取 LOCATION，没有返回空串。"""
    for line in data.decode("latin-1", errors="ignore").split("\r\n")[1:]:
        name, sep, value = line.partition(":")
        if sep and name.strip().lower() == "location":
            return value.strip()
    return ""


def _location_trusted(location: str, responder: str) -> bool:
    """LOCATION 必须是 http、主机就是应答来源、且为私网地址，避免被引去访问别处。"""
    parts = urllib.parse.urlsplit(location)
    if parts.scheme != "http" or parts.hostname != responder:
        return False
    try:
        return ipaddress.IPv4Address(responder).is_private
    except ValueError:
        return False


def discover(timeout: float = DISCOVER_SECONDS) -> list[tuple[str, str]]:
    """搜索局域网里的网关，返回去重后的 [(应答地址, LOCATION)]，按应答先后排列。"""
    sockets = []
    for local in _local_ipv4s():
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.bind((local, 0))
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(local))
            sock.setblocking(False)
            for target in SEARCH_TARGETS:
                message = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\n"
                           f'MAN: "ssdp:discover"\r\nMX: 2\r\nST: {target}\r\n\r\n')
                sock.sendto(message.encode("ascii"), SSDP_ADDR)
            sockets.append(sock)
        except OSError:
            sock.close()
    found: list[tuple[str, str]] = []
    deadline = time.monotonic() + timeout
    try:
        while sockets and (remaining := deadline - time.monotonic()) > 0:
            readable, _, _ = select.select(sockets, [], [], remaining)
            for sock in readable:
                try:
                    data, (responder, _port) = sock.recvfrom(4096)
                except OSError:
                    continue
                location = _parse_ssdp(data)
                if location and _location_trusted(location, responder) and (responder, location) not in found:
                    found.append((responder, location))
    finally:
        for sock in sockets:
            sock.close()
    return found


def _http(method: str, url: str, body: bytes = b"", headers: dict | None = None) -> bytes:
    """直连路由器发 HTTP 请求（不走代理），返回应答正文；非 200 或超过大小上限时抛 OSError。"""
    parts = urllib.parse.urlsplit(url)
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=HTTP_TIMEOUT)
    try:
        conn.request(method, path, body=body or None, headers=headers or {})
        response = conn.getresponse()
        data = response.read(MAX_BODY + 1)
        if len(data) > MAX_BODY:
            raise OSError("应答过大")
        if response.status != 200:
            raise OSError(f"HTTP {response.status}")
        return data
    except http.client.HTTPException as exc:
        raise OSError(str(exc)) from exc
    finally:
        conn.close()


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def wan_services(description: bytes, location: str) -> list[tuple[str, str]]:
    """从设备描述 XML 找 WAN 连接服务，返回 [(serviceType, 绝对 controlURL)]；
    相对地址按 URLBase（有的话）或描述地址拼接，拼出来的主机必须与描述地址相同。"""
    root = ET.fromstring(description)
    base = location
    for element in root.iter():
        if _local_name(element.tag) == "URLBase" and (element.text or "").strip():
            base = element.text.strip()
            break
    host = urllib.parse.urlsplit(location).hostname
    services = []
    for element in root.iter():
        if _local_name(element.tag) != "service":
            continue
        fields = {_local_name(child.tag): (child.text or "").strip() for child in element}
        service_type, control = fields.get("serviceType", ""), fields.get("controlURL", "")
        if not control or not service_type.startswith(WAN_SERVICE_PREFIXES):
            continue
        url = urllib.parse.urljoin(base, control)
        if urllib.parse.urlsplit(url).scheme == "http" and urllib.parse.urlsplit(url).hostname == host:
            services.append((service_type, url))
    return services


def parse_external_ip(response: bytes) -> str:
    """从 GetExternalIPAddress 的 SOAP 应答取 NewExternalIPAddress，不是有效 IPv4 返回空串。"""
    root = ET.fromstring(response)
    for element in root.iter():
        if _local_name(element.tag) == "NewExternalIPAddress":
            try:
                ip = ipaddress.IPv4Address((element.text or "").strip())
            except ValueError:
                return ""
            return "" if ip.is_unspecified else str(ip)
    return ""


def get_external_ip(service_type: str, control_url: str) -> str:
    body = ('<?xml version="1.0"?>\r\n'
            '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
            f'<s:Body><u:GetExternalIPAddress xmlns:u="{service_type}"/></s:Body></s:Envelope>')
    headers = {"Content-Type": 'text/xml; charset="utf-8"',
               "SOAPAction": f'"{service_type}#GetExternalIPAddress"'}
    return parse_external_ip(_http("POST", control_url, body.encode("utf-8"), headers))


def query_wan_ip() -> WanResult:
    """问局域网路由器的 WAN 口 IPv4。多台网关或多个 WAN 服务时取第一个给出有效地址的。"""
    gateways = discover()
    if not gateways:
        return WanResult(reason="no_gateway")
    any_service = False
    for responder, location in gateways:
        try:
            services = wan_services(_http("GET", location), location)
        except (OSError, ET.ParseError):
            continue
        for service_type, control_url in services:
            any_service = True
            try:
                wan_ip = get_external_ip(service_type, control_url)
            except (OSError, ET.ParseError):
                continue
            if wan_ip:
                return WanResult(wan_ip=wan_ip, gateway=responder)
    return WanResult(reason="query_failed" if any_service else "no_service", gateway=gateways[0][0])


if __name__ == "__main__":
    # 手动实测：python -X utf8 -m dstools.shared.upnp_wan
    started = time.monotonic()
    print("本机私网地址：", _local_ipv4s())
    for item in discover():
        print("网关应答：", item)
    result = query_wan_ip()
    print(f"结果：{result}  分类：{wan_kind(result.wan_ip) if result.wan_ip else '-'}  "
          f"耗时 {time.monotonic() - started:.1f} 秒")
