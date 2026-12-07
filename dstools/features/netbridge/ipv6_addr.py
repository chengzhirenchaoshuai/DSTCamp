"""找本机稳定的全局 IPv6，用来绑定直连口。

打洞时对方的回包源地址必须是它发往的地址，所以要绑定一个固定的地址，不能让系统挑临时地址
（临时地址会定期更换）。规则来自实测（reference/ipv6直连实施方案.md 第二、十二节）：

- 只要全局单播、状态为 Preferred 的地址；排除临时地址（后缀来源 Random）、链路本地、ULA
  （如 Tailscale 的 fd7a::）、Teredo（2001::/32）和 6to4（2002::/16）。
- 前缀来自路由通告、后缀来自网卡（PowerShell 显示为 Link）的排前面；DHCPv6 地址排后面：
  家宽换前缀后，旧前缀的 DHCPv6 地址实测仍显示为 Preferred。
- 网线和热点同时在时，优先系统默认 IPv6 出口所在的网卡（对公网地址做 UDP connect 不发包，
  看系统选的源地址落在哪张网卡上）。

用 ctypes 调 GetAdaptersAddresses，不起 PowerShell 子进程；非 Windows 返回空列表。
"""

import ctypes
import ipaddress
import socket
import sys
from dataclasses import dataclass

# IP_PREFIX_ORIGIN / IP_SUFFIX_ORIGIN / IP_DAD_STATE（iptypes.h / nldef.h）
PREFIX_DHCP, PREFIX_ROUTER_ADVERTISEMENT = 3, 4
SUFFIX_DHCP, SUFFIX_LINK_LAYER, SUFFIX_RANDOM = 3, 4, 5
DAD_PREFERRED = 4
IF_OPER_UP = 1

# 只用来让系统选路由、不发包；阿里公共 DNS 的 IPv6 地址
ROUTE_PROBE_ADDR = "2400:3200::1"

_EXCLUDED_NETS = (ipaddress.IPv6Network("2001::/32"), ipaddress.IPv6Network("2002::/16"))


@dataclass(frozen=True)
class Candidate:
    addr: str
    if_index: int
    adapter: str
    prefix_origin: int
    suffix_origin: int
    dad_state: int = DAD_PREFERRED
    adapter_up: bool = True


def _rank(c: Candidate) -> int | None:
    """越小越好；None 表示不能用来打洞。"""
    try:
        ip = ipaddress.IPv6Address(c.addr)
    except ValueError:
        return None
    if (not c.adapter_up or c.dad_state != DAD_PREFERRED or not ip.is_global
            or any(ip in net for net in _EXCLUDED_NETS)):
        return None
    if c.prefix_origin == PREFIX_ROUTER_ADVERTISEMENT and c.suffix_origin == SUFFIX_LINK_LAYER:
        return 0
    if c.suffix_origin == SUFFIX_DHCP:
        return 1
    return None                      # 临时地址（Random）、手动配置等


def pick_stable(candidates, default_if_index: int | None = None) -> list[str]:
    """筛出可用地址并排序：默认出口网卡优先，同网卡内按 _rank，其余保持系统给出的顺序。"""
    ranked = []
    for order, c in enumerate(candidates):
        r = _rank(c)
        if r is not None:
            ranked.append((c.if_index != default_if_index, r, order, str(ipaddress.IPv6Address(c.addr))))
    seen, result = set(), []
    for *_, addr in sorted(ranked):
        if addr not in seen:
            seen.add(addr)
            result.append(addr)
    return result


# ---- 读系统 ----

class _SocketAddress(ctypes.Structure):
    _fields_ = [("lpSockaddr", ctypes.c_void_p), ("iSockaddrLength", ctypes.c_int)]


class _Unicast(ctypes.Structure):
    pass


_Unicast._fields_ = [
    ("Length", ctypes.c_ulong), ("Flags", ctypes.c_ulong),
    ("Next", ctypes.POINTER(_Unicast)),
    ("Address", _SocketAddress),
    ("PrefixOrigin", ctypes.c_int), ("SuffixOrigin", ctypes.c_int), ("DadState", ctypes.c_int),
    ("ValidLifetime", ctypes.c_ulong), ("PreferredLifetime", ctypes.c_ulong), ("LeaseLifetime", ctypes.c_ulong),
    ("OnLinkPrefixLength", ctypes.c_ubyte),
]


class _Adapter(ctypes.Structure):
    pass


# 只声明到 OperStatus 为止：后面的字段用不到，结构体由系统分配，只按指针读前面的部分
_Adapter._fields_ = [
    ("Length", ctypes.c_ulong), ("IfIndex", ctypes.c_ulong),
    ("Next", ctypes.POINTER(_Adapter)),
    ("AdapterName", ctypes.c_char_p),
    ("FirstUnicastAddress", ctypes.POINTER(_Unicast)),
    ("FirstAnycastAddress", ctypes.c_void_p),
    ("FirstMulticastAddress", ctypes.c_void_p),
    ("FirstDnsServerAddress", ctypes.c_void_p),
    ("DnsSuffix", ctypes.c_wchar_p), ("Description", ctypes.c_wchar_p), ("FriendlyName", ctypes.c_wchar_p),
    ("PhysicalAddress", ctypes.c_ubyte * 8), ("PhysicalAddressLength", ctypes.c_ulong),
    ("Flags", ctypes.c_ulong), ("Mtu", ctypes.c_ulong), ("IfType", ctypes.c_ulong),
    ("OperStatus", ctypes.c_int),
]

_AF_INET6 = 23
_GAA_FLAGS = 0x0002 | 0x0004 | 0x0008     # 跳过任播、组播、DNS 服务器
_ERROR_BUFFER_OVERFLOW = 111
_SOCKADDR_IN6_SIZE = 28


def _sockaddr_in6_to_str(ptr: int, length: int) -> str | None:
    if not ptr or length < _SOCKADDR_IN6_SIZE:
        return None
    raw = ctypes.string_at(ptr, _SOCKADDR_IN6_SIZE)
    if int.from_bytes(raw[0:2], "little") != _AF_INET6:
        return None
    return str(ipaddress.IPv6Address(raw[8:24]))


def list_candidates() -> list[Candidate]:
    """系统里所有 IPv6 单播地址（未筛选）；读取失败返回空列表。"""
    if sys.platform != "win32":
        return []
    iphlpapi = ctypes.windll.iphlpapi
    size = ctypes.c_ulong(16 * 1024)
    for _ in range(3):
        buf = ctypes.create_string_buffer(size.value)
        ret = iphlpapi.GetAdaptersAddresses(_AF_INET6, _GAA_FLAGS, None, buf, ctypes.byref(size))
        if ret != _ERROR_BUFFER_OVERFLOW:
            break
    else:
        return []
    if ret != 0:
        return []
    result = []
    adapter = ctypes.cast(buf, ctypes.POINTER(_Adapter))
    while adapter:
        a = adapter.contents
        name = a.FriendlyName or ""
        unicast = a.FirstUnicastAddress
        while unicast:
            u = unicast.contents
            addr = _sockaddr_in6_to_str(u.Address.lpSockaddr, u.Address.iSockaddrLength)
            if addr:
                result.append(Candidate(addr, a.IfIndex, name, u.PrefixOrigin, u.SuffixOrigin, u.DadState,
                                        a.OperStatus == IF_OPER_UP))
            unicast = u.Next
        adapter = a.Next
    return result


def default_route_source() -> str | None:
    """系统访问公网 IPv6 时会用的源地址（UDP connect 只选路由、不发包）；没有 IPv6 出口返回 None。"""
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as s:
            s.connect((ROUTE_PROBE_ADDR, 53))
            return str(ipaddress.IPv6Address(s.getsockname()[0].split("%")[0]))
    except OSError:
        return None


def stable_ipv6() -> list[str]:
    """本机可用于直连的稳定 IPv6，最合适的在前；没有则返回空列表（只能走中继）。"""
    candidates = list_candidates()
    source = default_route_source()
    default_if = next((c.if_index for c in candidates if c.addr == source), None)
    return pick_stable(candidates, default_if)
