"""桥接引擎：房主与玩家两端的套接字收发与事件循环（单线程 select）。

- 房主（HostBridge）：中继口 127.0.0.1:<中继端口> 由一条 frp UDP 隧道映射到公网节点；直连口绑定本机稳定
  IPv6。每个玩家按玩家 ID 区分，每个（玩家, 世界端口, 客户端源端口）对应一个本地 UDP 会话，转发给专服。
- 玩家（PlayerBridge）：只知道房间码里的中继地址。经中继 JOIN，拿到房主 IPv6 与世界端口后同时打洞；
  在 <监听地址>:<各世界端口>（与房主同号：下洞穴时客户端按进服 IP + 目标世界端口重连）收游戏的包。

仅 IPv6（档 B，不建隧道，reference/ipv6直连实施方案.md 第十三节）：房主不传中继端口、玩家不传中继地址
而传房间码里的房主地址，两端都没有中继套接字。玩家直接往房主发 JOIN 并持续 HELLO；房主收直连到达的
JOIN（HMAC 认证），ACK、名单、KICK 都走直连。房主连入被防火墙拦住时，房主按玩家的回码调用 punch()
主动往玩家地址发 HELLO，打开自己这边的防火墙。没有兜底：直连中断时两端继续 HELLO/PING，地址没变能自己恢复；
房主 DIRECT_ONLY_DROP 秒收不到玩家的包才把它移出，玩家 DIRECT_ONLY_REJOIN 秒收不到房主的包就重新 JOIN。

房主公网 IPv4（档 A 的又一个直连候选）：房主有公网 IPv4、在路由器把 UDP 端口转发到本机时，房主桥接另绑一个
IPv4 直连口（0.0.0.0:<端口>），ACK 之后经中继发 ADDR4 告诉玩家。玩家从自己的 IPv4 套接字主动往那里发 HELLO，
房主收到认证通过的包就按来包地址回（玩家在 NAT 后面，地址端口事先不知道），不用打洞。与 IPv6 共用同一条直连
路径和全部切换规则，IPv6 优先。不建隧道的房间（没有中继）也能用：房间码里写着房主公网 IPv4（或域名）和端口，
玩家直接往那里发 JOIN，房主验证来源（见下）后登记，ACK、名单等控制消息也走这条路。

新来源先验证（房主侧）：HMAC 只证明包是有房间密钥的人做的，不防重放，也不防伪造源地址。房主从没验证过的地址
收到某玩家的包时（公网 IPv4 口的任何新来源；仅 IPv6 房间里在线玩家从新地址发来的 JOIN），先不采用这个地址，
往它发一个带随机数的 PING（挑战），对方用房间密钥原样回 PONG 才认。重放旧包的人做不出新随机数的 PONG，
伪造源地址的人收不到挑战。玩家本来就会回 PING，旧版玩家也兼容；代价是第一次连上多一个往返。
不认识的玩家 ID 第一次 JOIN 也要先过挑战（隧道牵线经中继挑战），重放离线玩家的旧 JOIN 不会登记出「幽灵成员」；
房主判断玩家还在不在按新鲜的往返（自己发的 PING 换回的 PONG，时间戳不超过 PONG_MAX_AGE_MS），不按收没收到包：
重放的保活包只能证明有人在发，证明不了玩家还在。

run() 阻塞运行直到 stop()，由调用方放进后台线程；日志与状态回调都在引擎线程里调用，界面要经
post_to_ui 转到界面线程。日志用英文、IPv6 打码（日志包会被用户发到群里）。
"""

import ipaddress
import secrets
import select
import socket
import sys
import threading
import time

from dstools.features.netbridge import ipv6_addr
from dstools.features.netbridge import path_state as ps
from dstools.features.netbridge import protocol as p

ADDR_CHECK_INTERVAL = 5.0       # 本机稳定 IPv6 检测间隔（后台线程，不阻塞收发）
JOIN_INTERVAL = 0.5
RESOLVE_RETRY = 10.0            # 玩家没连上、中继节点地址又没解析出来时，多久重新解析一次（网络恢复后能自己连上）
SESSION_IDLE = 120.0
STATUS_INTERVAL = 1.0
ROSTER_INTERVAL = 3.0           # 房间名单没变时多久补发一次（防丢包、更新延迟）
KICK_BLOCK = 600.0              # 被移出的玩家 ID 多久内再 JOIN 也不收（对方断开重连会换新 ID，彻底拦住要重新生成房间码）
DIRECT_PORT_TRIES = 20          # 直连端口被占用时往后试几个（端口经 JOIN/ACK 告诉对方，不必固定）
DIRECT_ONLY_DROP = 60.0         # 仅 IPv6：房主多久收不到玩家的包才把它移出（短时中断等它自己恢复）
DIRECT_ONLY_REJOIN = 15.0       # 仅 IPv6：玩家多久收不到房主的包就重新 JOIN（房主可能重启过、已不认识它）
PUNCH_TIMEOUT = 600.0           # 仅 IPv6：房主按回码往玩家打洞，多久没连上就放弃
CHALLENGE_INTERVAL = 0.5        # 新来源验证：挑战多久重发一次
CHALLENGE_TTL = 5.0             # 新来源验证：多久没回应就作废（对方再发包会重新挑战）
MAX_CHALLENGES = 32             # 同时在验证的来源上限：伪造大量源地址时房主不跟着往外发一大片
PONG_MAX_AGE_MS = 5000          # PONG 带回的发送时间早于这么久（或在未来）就当重放丢掉，不算往返
VIA_RELAY, VIA_V4, VIA_V6 = "relay", "v4", "v6"   # 挑战走哪条路
_SELECT_TIMEOUT = 0.1


def mask_ipv6(addr: str) -> str:
    """日志里的 IPv6 只留前两段（能看出运营商、看不出具体用户）。"""
    parts = str(addr).split(":")
    return ":".join(parts[:2]) + ":…" if len(parts) > 2 else str(addr)


def mask_ip(addr: str) -> str:
    """日志里的地址打码：IPv4 只留前两段（公网 IPv4 比 IPv6 前缀更容易定位到具体用户），IPv6 同 mask_ipv6。"""
    text = str(addr)
    if ":" in text:
        return mask_ipv6(text)
    parts = text.split(".")
    return ".".join(parts[:2]) + ".*.*" if len(parts) == 4 else text


def _is_v4(addr) -> bool:
    """直连地址是不是 IPv4：IPv4 是 (地址, 端口) 二元组，IPv6 是四元组。"""
    return addr is not None and len(addr) == 2


def _udp(family: int, addr: tuple) -> socket.socket:
    s = socket.socket(family, socket.SOCK_DGRAM)
    if sys.platform == "win32":
        try:
            # 收到 ICMP 端口不可达后 recvfrom 会抛 ConnectionResetError，关掉这个行为
            s.ioctl(socket.SIO_UDP_CONNRESET, False)
        except (AttributeError, OSError):
            pass
    try:
        s.bind(addr)
    except OSError:
        s.close()
        raise
    s.setblocking(False)
    return s


def _norm_ip(raw: str) -> str:
    return str(ipaddress.ip_address(raw.split("%")[0]))


class _BridgeBase:
    def __init__(self, key: bytes, direct_port: int, bind: str, log, on_status, detect):
        self.key = key
        self.direct_port = direct_port
        self.bind = bind                   # "auto"、"none" 或指定的 IPv6
        self.log = log or (lambda _text: None)
        self.on_status = on_status
        self._detect = detect or ipv6_addr.stable_ipv6
        self.local_addrs: list[str] = []
        self.direct_sock: socket.socket | None = None
        self.direct_sock4: socket.socket | None = None   # 公网 IPv4 直连口（房主：转发进来的端口；玩家：主动连出）
        self._latest_addrs = None          # 检测线程最近一次的结果（整体替换，主循环只读）
        self._retry = threading.Event()    # 界面线程请求手动重试直连，主循环下一轮处理
        self._stop = threading.Event()
        self._next_status = 0.0
        self.direct_only = False           # 仅 IPv6（没有中继）：子类构造时设置

    # ---- 直连口 ----
    def _detect_addrs(self) -> list[str]:
        if self.bind == "none":
            return []
        if self.bind == "auto":
            return self._detect()
        return [_norm_ip(self.bind)]

    def _watch_addrs(self) -> None:
        while not self._stop.wait(ADDR_CHECK_INTERVAL):
            try:
                self._latest_addrs = self._detect_addrs()
            except Exception as e:        # 检测失败不影响收发，下一轮再试
                self.log(f"address check failed: {e}")

    def _rebind(self, addrs: list[str]) -> bool:
        """只绑定一个地址：回包源地址必须是对方发往的地址。地址没变返回 False。"""
        want = list(addrs[:1])
        if want == self.local_addrs and (self.direct_sock is not None or not want):
            return False
        if self.direct_sock is not None:
            self.direct_sock.close()
            self.direct_sock = None
        self.local_addrs = []
        if want:
            for port in range(self.direct_port, self.direct_port + DIRECT_PORT_TRIES):
                try:
                    self.direct_sock = _udp(socket.AF_INET6, (want[0], port, 0, 0))
                except OSError:
                    continue
                self.direct_port = port
                self.local_addrs = want
                break
            else:
                self.log(f"direct port {self.direct_port}+ all busy, relay only")
        return True

    def _check_addrs(self) -> None:
        addrs = self._latest_addrs
        if addrs is None:
            return
        self._latest_addrs = None
        # 已绑定的地址还在就不动：同时有网线和热点时不来回换
        if self.local_addrs and self.local_addrs[0] in addrs and self.direct_sock is not None:
            return
        old = self.local_addrs
        if self._rebind(addrs):
            new = self.local_addrs
            self.log(f"local IPv6 changed {[mask_ipv6(a) for a in old] or 'none'} -> "
                     f"{[mask_ipv6(a) for a in new] or 'none (relay only)'}")
            self._on_addr_changed()

    def _on_addr_changed(self) -> None:
        pass

    def request_direct_retry(self) -> None:
        """（任意线程）手动重试直连：主循环下一轮立即重新检测本机 IPv6，并对走中继的连接清掉退避、重新打洞。"""
        self._retry.set()

    def _retry_direct(self, now: float) -> None:
        try:
            self._latest_addrs = self._detect_addrs()   # 不等检测线程的下一轮（刚关掉 VPN、换回网络时）
        except Exception as e:
            self.log(f"address check failed: {e}")
        self._check_addrs()
        for link in self._links():
            link.retry_direct(now)

    def _links(self) -> list:
        return []

    def _send(self, link: ps.Link, path: ps.Path, sock, ptype: int, pid: int, body: bytes = b"", addr=None):
        addr = addr or path.addr
        if path is link.direct and _is_v4(addr):
            sock = self.direct_sock4               # 直连路径上的 IPv4 地址走 IPv4 直连口
        if sock is None or addr is None:
            return
        pkt = p.seal(self.key, ptype, pid, body)
        try:
            sock.sendto(pkt, addr)
        except OSError:
            return
        path.note_tx(time.monotonic(), len(pkt))

    def _keepalive(self, link: ps.Link, relay_sock, pid: int, now: float, relay_ping: bool = True) -> None:
        d = link.direct
        if link.update(now) or link.direct_ping_due(now):
            d.last_ping = now
            self._send(link, d, self.direct_sock, p.PING, pid, p.encode_ping(p.PATH_DIRECT, time.perf_counter()))
        elif link.hello_due(now):
            for a in link.candidates:
                self._send(link, d, self.direct_sock, p.HELLO, pid, b"", (a, link.peer_port, 0, 0))
            if link.v4_peer:
                self._send(link, d, self.direct_sock4, p.HELLO, pid, b"", link.v4_peer)
        if relay_ping and link.relay_ping_due(now):
            link.relay.last_ping = now
            self._send(link, link.relay, relay_sock, p.PING, pid, p.encode_ping(p.PATH_RELAY, time.perf_counter()))

    def _ping_pong(self, link: ps.Link, path: ps.Path, pkt: p.Packet, reply) -> None:
        if pkt.ptype == p.PING:
            reply(p.PONG, pkt.body)
        elif pkt.ptype == p.PONG:
            ping = p.decode_ping(pkt.body)
            if ping:
                rtt = (time.perf_counter() - ping[1]) * 1000
                if 0 <= rtt <= PONG_MAX_AGE_MS:    # 重放的旧 PONG 不算往返（不续命、不污染延迟）
                    link.on_pong(path, time.monotonic(), rtt)

    def _send_data(self, link: ps.Link, relay_sock, pid: int, game_port: int, client_port: int, payload: bytes):
        wire = p.wire_size(len(payload))
        link.on_data_sent(wire, p.IPV6_MIN_MTU)
        body = p.encode_data(game_port, client_port, payload)
        if link.current == ps.DIRECT:
            self._send(link, link.direct, self.direct_sock, p.DATA, pid, body)
        else:
            self._send(link, link.relay, relay_sock, p.DATA, pid, body)

    @staticmethod
    def _path_status(link: ps.Link) -> dict:
        def rtt(path):
            v = path.avg_rtt()
            return round(v) if v is not None else None
        trying = link.trying_since
        return {"path": link.current, "switches": link.switches,
                "direct_up": link.direct.round_trip_ok(time.monotonic()),   # 直连往返正常（仅 IPv6 时据此显示中断）
                # 走中继时已尝试直连多少秒（None：在走直连，或对方没有 IPv6 不会尝试）；对方有没有报告 IPv6
                "trying_s": round(time.monotonic() - trying) if trying is not None else None,
                "peer_ipv6": bool(link.candidates),
                # 直连当前走的是 IPv4；（玩家视角）房主有没有提供公网 IPv4
                "direct_v4": _is_v4(link.direct.addr), "host_v4": bool(link.v4_peer),
                "direct_rtt_ms": rtt(link.direct) if link.direct.rtts else None,
                "relay_rtt_ms": rtt(link.relay) if link.relay.rtts else None,
                "relay_bytes": link.relay.bytes_rx + link.relay.bytes_tx,
                "oversize": link.oversize, "max_wire": link.max_wire}

    # ---- 运行 ----
    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        try:
            self._rebind(self._detect_addrs())
            if self.direct_sock is None:
                if self.direct_only:
                    self.log("no stable IPv6, public IPv4 only" if self._has_v4()
                             else "no stable IPv6, direct-only room cannot work")
                else:
                    self.log("no stable IPv6, relay only")
            else:
                self.log(f"direct [{mask_ipv6(self.local_addrs[0])}]:{self.direct_port}")
            if self.bind != "none":
                threading.Thread(target=self._watch_addrs, daemon=True).start()
            self._started()
            while not self._stop.is_set():
                socks = self._sockets()
                readable = select.select(socks, [], [], _SELECT_TIMEOUT)[0] if socks else []
                if not socks:
                    self._stop.wait(_SELECT_TIMEOUT)
                for s in readable:
                    self._readable(s)
                now = time.monotonic()
                self._check_addrs()
                if self._retry.is_set():
                    self._retry.clear()
                    self._retry_direct(now)
                self._tick(now)
                if self.on_status and now >= self._next_status:
                    self._next_status = now + STATUS_INTERVAL
                    self.on_status(self.status())
        finally:
            self._shutdown()
            for s in self._sockets():
                s.close()
            self.direct_sock = self.direct_sock4 = None
            self.log("stopped")

    def _has_v4(self) -> bool:
        """有没有公网 IPv4 这条路（房主：开了 IPv4 直连口；玩家：房间码里带了房主公网 IPv4）。"""
        return False

    # 子类实现
    def _started(self): ...
    def _sockets(self) -> list: ...
    def _readable(self, s): ...
    def _tick(self, now: float): ...
    def _shutdown(self): ...
    def status(self) -> dict: ...


class HostBridge(_BridgeBase):
    """房主桥接：开服时随专服启动。中继口绑定失败（端口被占用）会在构造时抛 OSError。
    relay_port 为 None：仅 IPv6 房间，没有中继口（房间码里的地址和端口看 status() 的 local_addrs、direct_port）。"""

    def __init__(self, key: bytes, relay_port: int | None, world_ports, *, target_ip: str = "127.0.0.1",
                 direct_port: int = 11010, bind: str = "auto", log=None, on_status=None, detect=None,
                 password: str = "", room: str = "", host_name: str = "", v4_port: int | None = None,
                 public_v4: str | None = None, bind4: str = "0.0.0.0"):
        super().__init__(key, direct_port, bind, log, on_status, detect)
        self.world_ports = tuple(world_ports)
        # 公网 IPv4：v4_port 是要绑定（也是告诉玩家）的端口，房主在路由器把同号 UDP 端口转发到本机；
        # public_v4 是公网地址（可以稍后经 set_public_v4 补上，联网查询要时间）。不建隧道的房间也能用
        self.v4_port = v4_port
        self.bind4 = bind4
        self.public_v4 = public_v4
        self._pending_v4: tuple | None = None      # (新地址,)：界面线程设置，主循环处理
        self._pending_ports: tuple[int, ...] | None = None
        self.password = password               # 服务器密码：经 ACK 加密下发，房间码里不放（改了不用重发房间码）
        self._pending_password: str | None = None
        self.room, self.host_name = room, host_name   # 房间名、房主名字：经 ACK 下发，玩家界面显示
        self._pending_info: tuple[str, str] | None = None
        self.names: dict[int, str] = {}        # 玩家 ID -> 玩家报的名字（JOIN 里带，改名后重发 JOIN）
        self.server_state = p.SERVER_OFFLINE   # 专服状态：随名单发给好友（没开服也能连进房间）
        self._pending_server: str | None = None
        self._pending_kicks: list[int] = []    # 要移出的玩家 ID（界面线程加，主循环处理）
        self.blocked: dict[int, float] = {}    # 被移出的玩家 ID -> 到期时间（monotonic）
        self._pending_kick_all: int | None = None   # 要把所有在线玩家移出时的原因（重新生成房间码前用）
        self._roster_sig = None                # 上次发出的名单（不含延迟），变了立即重发
        self._roster_at = 0.0
        self.target_ip = target_ip
        self.direct_only = relay_port is None
        self.relay_sock = None if self.direct_only else _udp(socket.AF_INET, ("127.0.0.1", relay_port))
        self._pending_punches: list[tuple] = []     # 界面线程按回码加的打洞目标（玩家ID, 地址, 端口）
        self.punching: dict[int, list] = {}         # 玩家 ID -> [地址, 端口, 放弃时间, 上次发 HELLO]
        self.players: dict[int, ps.Link] = {}
        self.sessions: dict[tuple, list] = {}       # (玩家ID, 世界端口, 客户端端口) -> [套接字, 最后活动]
        self._session_key: dict[socket.socket, tuple] = {}
        # 新来源验证：(玩家ID, (地址, 端口)) -> [挑战载荷, 上次发出, 开始时间, 通过后调用 f(now)]
        self._challenges: dict[tuple, list] = {}
        self._v4_src: dict[int, tuple] = {}         # 玩家 ID -> 已验证的公网 IPv4 来源 (地址, 端口)

    def _who(self, pid: int) -> str:
        return f"player {pid:08x}"

    def _new_link(self, pid: int) -> ps.Link:
        who = self._who(pid)
        return ps.Link(lambda text: self.log(f"{who} {text}"), has_relay=not self.direct_only)

    @property
    def _reply_sock(self):
        """控制消息（ACK、名单、KICK、BYE）走的套接字：有中继走中继，仅 IPv6 走直连。"""
        return self.direct_sock if self.direct_only else self.relay_sock

    def _send_ctrl(self, link: ps.Link, ptype: int, pid: int, body: bytes = b"") -> None:
        if self.direct_only:
            self._send(link, link.direct, self.direct_sock, ptype, pid, body)
        else:
            self._send(link, link.relay, self.relay_sock, ptype, pid, body)

    def _send_ack(self, link: ps.Link, pid: int) -> None:
        body = p.encode_ack(self.key, self.local_addrs if self.direct_sock else [], self.direct_port,
                            self.world_ports, self.password, self.room, self.host_name)
        self._send_ctrl(link, p.ACK, pid, body)

    def _started(self) -> None:
        if not self.v4_port:
            return
        try:
            self.direct_sock4 = _udp(socket.AF_INET, (self.bind4, self.v4_port))
            self.log(f"public IPv4 port {self.v4_port} open")
        except OSError as e:
            self.log(f"public IPv4 port {self.v4_port} unavailable: {e}")

    def _has_v4(self) -> bool:
        return bool(self.v4_port)

    def set_public_v4(self, ip: str | None) -> None:
        """（任意线程）房主公网 IPv4 变了（查到了、换了、关掉了）：主循环下一轮更新并告诉在线玩家。"""
        self._pending_v4 = (ip or None,)

    def _v4_endpoint(self) -> tuple[str, int] | None:
        if self.direct_sock4 is None or not self.public_v4:
            return None
        return self.public_v4, self.v4_port

    def _send_addr4(self, link: ps.Link, pid: int, withdraw: bool = False) -> None:
        """紧跟 ACK 经中继告诉玩家房主公网 IPv4；没有时不发（撤回时 withdraw 发空载荷）。"""
        ep = self._v4_endpoint()
        if ep is None and not withdraw:
            return
        self._send_ctrl(link, p.ADDR4, pid, p.encode_addr4(*(ep or (None,))))

    def punch(self, player_id: int, addrs, port: int) -> None:
        """（任意线程，仅 IPv6）按好友的回码往它的地址打洞：主循环持续发 HELLO，打开本机这边的防火墙，
        直到它的 JOIN 到达或 PUNCH_TIMEOUT 秒后放弃。"""
        norm = tuple(_norm_ip(a) for a in addrs)
        self._pending_punches.append((int(player_id), norm, int(port)))

    def _tick_punches(self, now: float) -> None:
        while self._pending_punches:
            pid, addrs, port = self._pending_punches.pop(0)
            self.punching[pid] = [addrs, port, now + PUNCH_TIMEOUT, 0.0]
            self.log(f"{self._who(pid)} punching to {[mask_ipv6(a) for a in addrs]}")
        for pid, entry in list(self.punching.items()):
            link = self.players.get(pid)
            if link is not None and link.direct.usable(now):
                del self.punching[pid]                 # 它的 JOIN 已经进来了
                continue
            addrs, port, until, last = entry
            if now >= until:
                del self.punching[pid]
                self.log(f"{self._who(pid)} punching gave up")
                continue
            if self.direct_sock is None or now - last < ps.HELLO_INTERVAL:
                continue
            entry[3] = now
            pkt = p.seal(self.key, p.HELLO, pid)
            for a in addrs:
                try:
                    self.direct_sock.sendto(pkt, (a, port, 0, 0))
                except OSError:
                    pass

    def kick(self, player_id: str) -> None:
        """（任意线程）把玩家移出房间（player_id 是十六进制 ID）：主循环下一轮发 KICK、断开，KICK_BLOCK 秒内不再收它。"""
        self._pending_kicks.append(int(player_id, 16))

    def kick_all(self, reason: int) -> None:
        """（任意线程）给所有在线玩家发 KICK 并断开（不拉黑）：重新生成房间码前调用，让玩家知道旧码作废、别再重连。
        调用方等 KICK 经中继发出后再停桥接（停桥接会同时停 frpc）。"""
        self._pending_kick_all = reason

    def _send_kick(self, pid: int, link: ps.Link | None, reason: int, addr=None) -> None:
        body = p.encode_kick(reason)
        if link is not None:
            self._send_ctrl(link, p.KICK, pid, body)
        elif addr is not None:                     # 还没（或已不再）登记的玩家：直接回给来包的地址
            self._raw_reply(p.KICK, pid, body, addr)

    def _raw_reply(self, ptype: int, pid: int, body: bytes, addr) -> None:
        """回给还没登记的玩家（来包地址），走收到包的那种套接字。"""
        sock = self._reply_sock
        if sock is None:
            return
        try:
            sock.sendto(p.seal(self.key, ptype, pid, body), addr)
        except OSError:
            pass

    def set_world_ports(self, ports) -> None:
        """（任意线程）世界端口可能变了（改了端口、加了洞穴）：主循环下一轮更新，变了就给在线玩家补发 ACK，
        玩家据此重开本机监听、更新进服命令。旧端口上的会话没流量后按 SESSION_IDLE 自然回收。"""
        self._pending_ports = tuple(ports)

    def set_password(self, password: str) -> None:
        """（任意线程）服务器密码可能变了（重新开服后）：主循环下一轮更新，变了就给在线玩家补发 ACK。"""
        self._pending_password = password

    def set_server_state(self, state: str) -> None:
        """（任意线程）专服状态变了（未开服 / 开服中 / 可以进游戏）：主循环下一轮随名单发给好友。"""
        self._pending_server = state

    def _roster_members(self) -> list:
        return [(f"{pid:08x}", self.names.get(pid, ""), link.current, self._path_status(link)[
                 "direct_rtt_ms" if link.current == ps.DIRECT else "relay_rtt_ms"])
                for pid, link in self.players.items()]

    def _send_roster(self, now: float) -> None:
        """名单（不含延迟）变了立即发，否则每 ROSTER_INTERVAL 秒补发一次。"""
        members = self._roster_members()
        # 带上密码指纹：改密码后补发的 ACK 丢了，玩家核对指纹不一致会重新 JOIN 拿新密码；密码变了也立即发
        password_fp = p.password_fingerprint(self.key, self.password)
        sig = (self.server_state, tuple(m[:3] for m in members), password_fp)
        if sig == self._roster_sig and now - self._roster_at < ROSTER_INTERVAL:
            return
        self._roster_sig, self._roster_at = sig, now
        body = p.encode_roster(self.key, self.server_state, members, password_fp=password_fp)
        for pid, link in self.players.items():
            self._send_ctrl(link, p.ROSTER, pid, body)

    def set_room_info(self, room: str, host_name: str) -> None:
        """（任意线程）房间名或房主名字可能变了：主循环下一轮更新，变了就给在线玩家补发 ACK。"""
        self._pending_info = (room, host_name)

    def _on_addr_changed(self) -> None:
        now = time.monotonic()
        if self.direct_only:
            # 没有中继告诉玩家新地址：玩家的防火墙只放行旧地址，房间码也写着旧地址，只能重新复制房间码。
            # 不清直连状态（否则立即判掉线），等 DIRECT_ONLY_DROP 自然超时；本机地址只是临时没了又回来时还能接上
            self.log("local IPv6 changed: direct-only room code is no longer valid, copy it again")
            return
        for pid, link in self.players.items():     # 经中继补发 ACK，告诉玩家新地址
            link.reset_direct(now, "host address changed")
            self._send_ack(link, pid)

    def _links(self) -> list:
        return list(self.players.values())

    def _challenge(self, pid: int, via: str, src: tuple, now: float, on_ok) -> None:
        """没验证过的来源：经 via（中继 / IPv4 直连口 / IPv6 直连口）往它发带随机数的 PING，等它回同样载荷的 PONG
        （见 _check_challenge）。同一来源按 CHALLENGE_INTERVAL 重发同一个挑战；on_ok 用最新一次的（如最新的 JOIN 内容）。
        经中继时 src 是本机 frpc 的地址（每个玩家一个）。"""
        key = (pid, via, src)
        entry = self._challenges.get(key)
        if entry is None:
            if len(self._challenges) >= MAX_CHALLENGES:
                return
            body = p.encode_ping(p.PATH_DIRECT, time.perf_counter()) + secrets.token_bytes(8)
            entry = self._challenges[key] = [body, 0.0, now, on_ok]
            where = "via relay" if via == VIA_RELAY else f"from {mask_ip(src[0])}"
            self.log(f"{self._who(pid)} verifying {where}")
        entry[3] = on_ok
        if now - entry[1] < CHALLENGE_INTERVAL:
            return
        entry[1] = now
        sock = {VIA_RELAY: self.relay_sock, VIA_V4: self.direct_sock4, VIA_V6: self.direct_sock}[via]
        if sock is None:
            return
        try:
            sock.sendto(p.seal(self.key, p.PING, pid, entry[0]), (src[0], src[1], 0, 0) if via == VIA_V6 else src)
        except OSError:
            pass

    def _check_challenge(self, pkt: p.Packet, via: str, src: tuple, now: float) -> bool:
        """是对某个挑战的正确回应：调用通过后的处理，返回 True（这个包不再按普通 PONG 处理）。"""
        if pkt.ptype != p.PONG:
            return False
        key = (pkt.player_id, via, src)
        entry = self._challenges.get(key)
        if entry is None or pkt.body != entry[0]:
            return False
        del self._challenges[key]
        self.log(f"{self._who(pkt.player_id)} verified")
        entry[3](now)
        return True

    def _v4_verified(self, pid: int, src: tuple, now: float) -> None:
        """公网 IPv4 来源验证通过：以后收这个来源的包；IPv6 直连没在用时回包也改发这里。"""
        link = self.players.get(pid)
        if link is None:
            return
        self._v4_src[pid] = src
        d = link.direct
        if d.addr is None or _is_v4(d.addr) or not d.usable(now):
            d.addr = src

    def _drop(self, pid: int, why: str) -> None:
        link = self.players.pop(pid, None)
        self.names.pop(pid, None)
        self._v4_src.pop(pid, None)
        if link:
            self.log(f"{self._who(pid)} gone ({why})")
        for key in [k for k in self.sessions if k[0] == pid]:
            sock, _ = self.sessions.pop(key)
            self._session_key.pop(sock, None)
            sock.close()

    def _sockets(self) -> list:
        socks = ([self.relay_sock] if self.relay_sock else []) + list(self._session_key)
        return socks + [s for s in (self.direct_sock, self.direct_sock4) if s is not None]

    def _on_join(self, pkt: p.Packet, addr, now: float, size: int, via_direct: bool) -> None:
        """JOIN：登记或更新玩家并回 ACK。经中继：直连信息按玩家报告的；仅 IPv6 经直连：以实际来包地址和端口为准
        （报告的地址里没有来包地址时补上，直连只接受候选地址的包）。"""
        ep = p.decode_join(pkt.body, self.key)
        if ep is None:
            return
        pid = pkt.player_id
        if self.blocked.get(pid, 0.0) > now:
            self._send_kick(pid, None, p.KICK_REMOVED, addr)   # 被移出的：再告诉一次，不回 ACK
            return
        if self.names.get(pid) != ep.name:
            self._roster_sig = None                # 新玩家或改了名：下一轮立即发名单
        self.names[pid] = ep.name
        link = self.players.get(pid)
        if link is None:
            link = self.players[pid] = self._new_link(pid)
            link.created_at = now
            how = " (direct)" if via_direct else ""
            self.log(f"{self._who(pid)} join{how} v{ep.version} ipv6={[mask_ipv6(a) for a in ep.addrs]}")
        if via_direct and ":" not in addr[0]:
            # 不建隧道、经公网 IPv4 口进来（来源已验证）：玩家报告的 IPv6 照常记为候选（房主往那边打洞），
            # 回包先走这个 IPv4 来源；IPv6 打通后以 IPv6 为准
            src = (addr[0], addr[1])
            link.set_peer(ep.addrs, ep.direct_port, now, "player address changed")
            self._v4_src[pid] = src
            d = link.direct
            if d.addr is None or _is_v4(d.addr) or not d.usable(now):
                d.addr = src
            link.on_rx(d, now, size)
        elif via_direct:
            ip, port = addr[0], addr[1]
            addrs = tuple(ep.addrs) + (() if ip in ep.addrs else (ip,))
            link.set_peer(addrs, port, now, "player address changed")
            link.direct.addr = (ip, port, 0, 0)
            link.on_rx(link.direct, now, size)
        else:
            link.set_peer(ep.addrs, ep.direct_port, now, "player address changed")
            link.relay.addr = addr
            link.on_rx(link.relay, now, size)
        self._send_ack(link, pid)
        self._send_addr4(link, pid)

    def _readable(self, s) -> None:
        if s is self.relay_sock:
            self._on_relay()
        elif s is self.direct_sock:
            self._on_direct()
        elif s is self.direct_sock4:
            self._on_direct4()
        else:
            self._on_session(s)

    def _on_relay(self) -> None:
        while True:
            try:
                data, addr = self.relay_sock.recvfrom(65535)
            except OSError:
                return
            pkt = p.open_packet(self.key, data)
            if pkt is None:
                continue
            now = time.monotonic()
            link = self.players.get(pkt.player_id)
            if self._check_challenge(pkt, VIA_RELAY, addr, now):
                continue
            if pkt.ptype == p.JOIN:
                if link is None:
                    # 不认识的玩家 ID：经中继挑战，回得上才登记（中继节点等重放离线玩家的旧 JOIN 不会出幽灵成员）
                    self._challenge(pkt.player_id, VIA_RELAY, addr, now, lambda t, k=pkt, a=addr, n=len(data):
                                    self._on_join(k, a, t, n, via_direct=False))
                    continue
                self._on_join(pkt, addr, now, len(data), via_direct=False)
                continue
            if link is None:
                # 认证通过但不认识（如房主刚重启）：回 BYE 让玩家立即重新 JOIN，不用等中继超时
                if pkt.ptype != p.BYE:
                    try:
                        self.relay_sock.sendto(p.seal(self.key, p.BYE, pkt.player_id), addr)
                    except OSError:
                        pass
                continue
            link.relay.addr = addr                 # frpc 的本地端口可能因会话重建而变
            link.on_rx(link.relay, now, len(data))
            self._dispatch(link, link.relay, pkt, now, lambda t, b, l=link, i=pkt.player_id:
                           self._send(l, l.relay, self.relay_sock, t, i, b))

    def _on_direct(self) -> None:
        while True:
            try:
                data, addr = self.direct_sock.recvfrom(65535)
            except (OSError, AttributeError):
                return
            pkt = p.open_packet(self.key, data)
            if pkt is None:
                continue
            link = self.players.get(pkt.player_id)
            try:
                ip = _norm_ip(addr[0])
            except ValueError:
                continue
            now = time.monotonic()
            if self._check_challenge(pkt, VIA_V6, (ip, addr[1]), now):
                continue
            if self.direct_only:
                if pkt.ptype == p.JOIN:            # 仅 IPv6：JOIN 直接从直连进来（已过 HMAC 认证）
                    src = (ip, addr[1])
                    if link is None or link.direct.addr is None or tuple(link.direct.addr[:2]) != src:
                        # 新玩家，或在线玩家从新地址 JOIN（换了网，或别人重放它的旧 JOIN）：验证通过才登记、改地址
                        self._challenge(pkt.player_id, VIA_V6, src, now, lambda t, k=pkt, a=src, n=len(data):
                                        self._on_join(k, a, t, n, via_direct=True))
                        continue
                    self._on_join(pkt, src, now, len(data), via_direct=True)
                    continue
                if link is None:
                    # 认证通过但不认识（房主刚重启、已超时移出）：回 BYE 让它立即重新 JOIN；
                    # 打洞阶段的 HELLO 不回（它本来就在 JOIN）
                    if pkt.ptype in (p.DATA, p.PING):
                        self._raw_reply(p.BYE, pkt.player_id, b"", (ip, addr[1], 0, 0))
                    continue
            if link is None or ip not in link.candidates or addr[1] != link.peer_port:
                continue                           # 直连只接受 JOIN 里报告过的地址
            link.direct.addr = (ip, addr[1], 0, 0)
            link.on_rx(link.direct, now, len(data))
            self._dispatch(link, link.direct, pkt, now, lambda t, b, l=link, i=pkt.player_id:
                           self._send(l, l.direct, self.direct_sock, t, i, b))

    def _on_direct4(self) -> None:
        """公网 IPv4 直连口：玩家在 NAT 后面，来包地址事先不知道。隧道牵线的房间只认已经经中继 JOIN 过的玩家 ID；
        不建隧道的房间 JOIN 就从这里进来。来源都要先通过验证（_challenge），之后回包发往这个来源。
        IPv6 直连在用时不改回包地址（IPv6 优先），IPv4 的包照收。"""
        while True:
            try:
                data, addr = self.direct_sock4.recvfrom(65535)
            except (OSError, AttributeError):
                return
            if not self.public_v4:
                continue                           # 已撤回：路上迟到的包不再把回包地址拉回 IPv4
            pkt = p.open_packet(self.key, data)
            if pkt is None or pkt.ptype not in (p.HELLO, p.PING, p.PONG, p.DATA, p.BYE, p.JOIN):
                continue
            now = time.monotonic()
            src = (addr[0], addr[1])
            if self._check_challenge(pkt, VIA_V4, src, now):
                continue
            link = self.players.get(pkt.player_id)
            if pkt.ptype == p.JOIN:
                if not self.direct_only:
                    continue                       # 隧道牵线的房间 JOIN 只走中继
                if link is None or self._v4_src.get(pkt.player_id) != src:
                    # 新玩家或新来源：验证通过才登记（防重放出幽灵成员、防把在线玩家的回包引走）
                    self._challenge(pkt.player_id, VIA_V4, src, now, lambda t, k=pkt, a=src, n=len(data):
                                    self._on_join(k, a, t, n, via_direct=True))
                else:
                    self._on_join(pkt, src, now, len(data), via_direct=True)
                continue
            if link is None:
                # 不建隧道：认证通过但不认识（房主刚重启、已超时移出），回 BYE 让它立即重新 JOIN
                if self.direct_only and pkt.ptype in (p.DATA, p.PING):
                    try:
                        self.direct_sock4.sendto(p.seal(self.key, p.BYE, pkt.player_id), src)
                    except OSError:
                        pass
                continue                           # 隧道牵线：不认识的等它经中继重新 JOIN
            if self._v4_src.get(pkt.player_id) != src:
                # 没验证过的来源（第一次连上、玩家 NAT 换了映射，或别人重放的旧包）：先挑战，期间不收它的包
                self._challenge(pkt.player_id, VIA_V4, src, now,
                                lambda t, i=pkt.player_id, a=src: self._v4_verified(i, a, t))
                continue
            d = link.direct
            if d.addr is None or _is_v4(d.addr) or not d.usable(now):
                d.addr = src
            link.on_rx(d, now, len(data))
            self._dispatch(link, d, pkt, now, lambda t, b, l=link, i=pkt.player_id, a=src:
                           self._send(l, l.direct, None, t, i, b, a))

    def _dispatch(self, link: ps.Link, path: ps.Path, pkt: p.Packet, now: float, reply) -> None:
        if pkt.ptype in (p.PING, p.PONG):
            self._ping_pong(link, path, pkt, reply)
        elif pkt.ptype == p.DATA:
            data = p.decode_data(pkt.body)
            if data:
                link.on_peer_data(now, via_relay=path is link.relay)
                self._deliver(pkt.player_id, *data, now)
        elif pkt.ptype == p.BYE:
            self._drop(pkt.player_id, "bye")

    def _deliver(self, pid: int, game_port: int, client_port: int, payload: bytes, now: float) -> None:
        if game_port not in self.world_ports:
            return
        key = (pid, game_port, client_port)
        entry = self.sessions.get(key)
        if entry is None:
            sock = _udp(socket.AF_INET, ("127.0.0.1", 0))
            sock.connect((self.target_ip, game_port))
            entry = self.sessions[key] = [sock, now]
            self._session_key[sock] = key
        entry[1] = now
        try:
            entry[0].send(payload)
        except OSError:
            pass

    def _on_session(self, sock) -> None:
        key = self._session_key.get(sock)
        link = self.players.get(key[0]) if key else None
        if link is None:
            return
        while True:
            try:
                payload = sock.recv(65535)
            except OSError:
                return
            self.sessions[key][1] = time.monotonic()
            self._send_data(link, self.relay_sock, *key, payload)

    def _tick(self, now: float) -> None:
        password, self._pending_password = self._pending_password, None
        info, self._pending_info = self._pending_info, None
        resend = False
        if password is not None and password != self.password:
            self.password = password
            self.log("server password changed, resending ACK")
            resend = True
        reason, self._pending_kick_all = self._pending_kick_all, None
        if reason is not None:
            for pid, link in list(self.players.items()):
                self._send_kick(pid, link, reason)
                self._drop(pid, "room code reset")
        while self._pending_kicks:
            pid = self._pending_kicks.pop(0)
            link = self.players.get(pid)
            if link is not None:
                self._send_kick(pid, link, p.KICK_REMOVED)
            self.blocked[pid] = now + KICK_BLOCK
            self._drop(pid, "kicked")
            self._roster_sig = None                # 名单立即更新
        for pid in [pid for pid, until in self.blocked.items() if until <= now]:
            del self.blocked[pid]
        ports, self._pending_ports = self._pending_ports, None
        if ports is not None and ports and ports != self.world_ports:
            self.log(f"world ports changed {list(self.world_ports)} -> {list(ports)}, resending ACK")
            self.world_ports = ports
            resend = True
        if info is not None and info != (self.room, self.host_name):
            self.room, self.host_name = info
            resend = True
        v4, self._pending_v4 = self._pending_v4, None
        withdraw = False
        if v4 is not None and v4[0] != self.public_v4:
            withdraw = self._v4_endpoint() is not None and not v4[0]
            self.public_v4 = v4[0]
            self.log(f"public IPv4 -> {mask_ip(self.public_v4) if self.public_v4 else 'none'}")
            resend = True
            if withdraw:                           # 玩家收到撤回就关掉 IPv4 套接字：正走 IPv4 直连的立即退回中继
                self._v4_src.clear()
                for link in self.players.values():
                    if _is_v4(link.direct.addr):
                        link.reset_direct(now, "public IPv4 withdrawn")
        if resend:
            for pid, link in self.players.items():
                self._send_ack(link, pid)
                self._send_addr4(link, pid, withdraw)
        server, self._pending_server = self._pending_server, None
        if server is not None:
            self.server_state = server
        for pid, link in list(self.players.items()):
            # 按新鲜往返（PONG 已核对过时间戳）判断，不按收没收到包：有人重放玩家离线前的包也续不了命
            if self.direct_only:
                dead = now - max(link.direct.last_rt, link.created_at) > DIRECT_ONLY_DROP
            else:
                dead = now - max(link.relay.last_rt, link.direct.last_rt, link.created_at) > ps.RELAY_TIMEOUT
            if dead:
                self._drop(pid, "timeout")
                continue
            self._keepalive(link, self.relay_sock, pid, now)
        if self.punching or self._pending_punches:
            self._tick_punches(now)
        for key in [k for k, e in self._challenges.items() if now - e[2] > CHALLENGE_TTL]:
            del self._challenges[key]
        if self.players:
            self._send_roster(now)
        for key, (sock, last) in list(self.sessions.items()):
            if now - last > SESSION_IDLE:
                sock.close()
                del self.sessions[key]
                self._session_key.pop(sock, None)

    def _shutdown(self) -> None:
        for pid, link in self.players.items():
            self._send(link, link.relay, self.relay_sock, p.BYE, pid)
            self._send(link, link.direct, self.direct_sock, p.BYE, pid)

    def status(self) -> dict:
        players = [dict(id=f"{pid:08x}", name=self.names.get(pid, ""), **self._path_status(link))
                   for pid, link in self.players.items()]
        return {"direct_ready": self.direct_sock is not None, "players": players, "server": self.server_state,
                # 仅 IPv6 房间码要用的本机地址与实际直连端口（端口被占用时会往后顺延）；正在按回码打洞的玩家
                "direct_only": self.direct_only, "local_addrs": list(self.local_addrs), "direct_port": self.direct_port,
                "punching": [f"{pid:08x}" for pid in self.punching],
                # 公网 IPv4：直连口有没有绑上、告诉玩家的地址（界面显示，打码前的原值只在本机用）
                "v4_port": self.v4_port, "v4_ready": self.direct_sock4 is not None,
                "public_v4": self.public_v4 if self.direct_sock4 is not None else None,
                "direct": sum(1 for x in players if x["path"] == ps.DIRECT),
                "relay": sum(1 for x in players if x["path"] == ps.RELAY)}


def _resolve_relay(host: str) -> str | None:
    """中继节点地址：IP 直接用；域名先系统 DNS，失败再问公共 DNS（部分用户解析不了节点域名）。
    系统 DNS 给的是 TUN 代理的假 IP（198.18.0.0/15）时不用，改问公共 DNS。"""
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    from dstools.shared.host_resolve import _FAKE_IP_NETWORK, doh_resolve, system_resolve

    ips = [ip for ip in system_resolve(host) if ipaddress.ip_address(ip) not in _FAKE_IP_NETWORK]
    ips = ips or doh_resolve(host)
    return ips[0] if ips else None


class PlayerBridge(_BridgeBase):
    """玩家桥接：粘贴房间码后启动。本地端口被占用（本机开着专服）时状态里报 listen_errors，
    界面提示改用 127.0.0.2。

    仅 IPv6 房间码：传 host_addrs、host_port（房间码里的房主地址和直连端口），relay_host 留空、relay_port 为 0。
    房主那边拦了连入时要回码：status() 里的 local_addrs、direct_port、me 就是回码的内容。"""

    def __init__(self, key: bytes, relay_host: str, relay_port: int, *, listen_ip: str = "127.0.0.1",
                 direct_port: int = 11010, bind: str = "auto", log=None, on_status=None, detect=None,
                 resolve=None, relay_ip: str = "", name: str = "", host_addrs=(), host_port: int = 0,
                 host_v4: str = "", host_v4_port: int = 0):
        super().__init__(key, direct_port, bind, log, on_status, detect)
        self.direct_only = bool(host_addrs or host_v4)
        self.host_v4, self.host_v4_port = host_v4, host_v4_port   # 不建隧道：房间码里的房主公网 IPv4 或域名
        self._last_v4_resolve = 0.0
        self._last_host_rx = 0.0                   # 最后一次收到房主（认证通过）的包，仅 IPv6 时判断要不要重新 JOIN
        self.player_id = secrets.randbits(32)
        self.name = name                           # 报给房主的名字（房主的成员列表显示）
        self.room = self.host_name = ""            # 房主经 ACK 下发的房间名、房主名字
        self.roster: dict | None = None            # 房主发来的房间名单（服务器状态、成员）
        self._name_dirty = False
        self._password_stale = False               # 名单里的密码指纹和手上的密码对不上：重发 JOIN 拿最新 ACK
        self.kicked: int | None = None             # 收到房主的 KICK（原因）：不再重连，引擎随即退出
        self._last_resolve = 0.0
        self.relay_host, self.relay_port = relay_host, relay_port
        self.relay_ip = relay_ip                   # 房间码里的兜底 IP：域名解析不了时用
        self.password = ""                         # 房主经 ACK 下发的服务器密码（界面拼进服命令时读取）
        self.listen_ip = listen_ip
        self._resolve = resolve or _resolve_relay
        self.link = ps.Link(lambda text: self.log(f"host {text}"), has_relay=not self.direct_only)
        if host_addrs:                             # 房主地址来自房间码：一开始就往它打洞
            self.link.set_peer(tuple(_norm_ip(a) for a in host_addrs), int(host_port), time.monotonic(), "")
        self.relay_sock = None if self.direct_only else _udp(socket.AF_INET, ("0.0.0.0", 0))
        self.joined = False
        self._last_join = 0.0
        self.world_ports: tuple[int, ...] = ()
        self.listeners: dict[int, socket.socket] = {}
        self.listen_errors: dict[int, str] = {}
        self.client_ip: dict[tuple, str] = {}      # (世界端口, 客户端端口) -> 客户端地址，回包按实际来源发

    def _started(self) -> None:
        if self.direct_only:
            v4 = f", public IPv4 {mask_ip(self.host_v4)}:{self.host_v4_port}" if self.host_v4 else ""
            self.log(f"direct-only room, host {[mask_ipv6(a) for a in self.link.candidates]}:{self.link.peer_port}{v4}")
            if self.host_v4:
                self._resolve_host_v4(time.monotonic())
        else:
            self._resolve_now()

    def _has_v4(self) -> bool:
        return bool(self.host_v4)

    def _resolve_host_v4(self, now: float) -> None:
        """不建隧道：房间码里的房主公网 IPv4 或域名（DDNS）解析成 IPv4，记为直连候选；解析不了下次再试。"""
        self._last_v4_resolve = now
        ip = self._resolve(self.host_v4)
        if ip is None:
            self.log(f"cannot resolve host public address {mask_ip(self.host_v4)}")
            return
        self._use_v4_peer((ip, self.host_v4_port), now)

    def _resolve_now(self) -> None:
        """先解析域名（节点换了 IP 也能连上），解析不了再用房间码里的兜底 IP。"""
        self._last_resolve = time.monotonic()
        ip = self._resolve(self.relay_host)
        if ip is None and self.relay_ip:
            self.log(f"cannot resolve relay {self.relay_host}, using fallback IP from room code")
            ip = self.relay_ip
        if ip is None:
            self.log(f"cannot resolve relay {self.relay_host}")
            self.link.relay.addr = None
        else:
            self.link.relay.addr = (ip, self.relay_port)

    def _on_addr_changed(self) -> None:
        self.link.reset_direct(time.monotonic(), "local address changed")
        self.joined = False                        # 立即重新 JOIN，把新地址报给房主
        self._last_join = 0.0

    def set_name(self, name: str) -> None:
        """（任意线程）改名：重新发 JOIN 把新名字报给房主，房主对同一玩家 ID 只更新信息并回 ACK，连接不断。"""
        self.name = name
        self._name_dirty = True                    # 收到房主回的 ACK 前每轮按 JOIN 间隔重发
        self._last_join = 0.0

    def _links(self) -> list:
        return [self.link]

    def _open_listeners(self, ports) -> None:
        for gp in ports:
            if gp in self.listeners:
                continue
            try:
                self.listeners[gp] = _udp(socket.AF_INET, (self.listen_ip, gp))
                self.listen_errors.pop(gp, None)
            except OSError as e:
                if gp not in self.listen_errors:
                    self.log(f"listen {self.listen_ip}:{gp} failed: {e}")
                self.listen_errors[gp] = str(e)

    def _close_listeners(self, ports) -> None:
        """房主不再用的世界端口：关掉本机监听，别占着端口。"""
        for gp in ports:
            sock = self.listeners.pop(gp, None)
            if sock is not None:
                sock.close()
            self.listen_errors.pop(gp, None)
            for key in [k for k in self.client_ip if k[0] == gp]:
                del self.client_ip[key]

    def _sockets(self) -> list:
        socks = ([self.relay_sock] if self.relay_sock else []) + list(self.listeners.values())
        return socks + [s for s in (self.direct_sock, self.direct_sock4) if s is not None]

    def _readable(self, s) -> None:
        if s is self.relay_sock:
            self._on_relay()
        elif s is self.direct_sock:
            self._on_direct()
        elif s is self.direct_sock4:
            self._on_direct4()
        else:
            for gp, ls in self.listeners.items():
                if ls is s:
                    self._on_listener(gp, s)
                    break

    def _reply(self, path: ps.Path, sock):
        return lambda t, b: self._send(self.link, path, sock, t, self.player_id, b)

    def _on_relay(self) -> None:
        while True:
            try:
                data, _ = self.relay_sock.recvfrom(65535)
            except OSError:
                return
            pkt = p.open_packet(self.key, data)
            if pkt is None or pkt.player_id != self.player_id:
                continue
            now = time.monotonic()
            self.link.on_rx(self.link.relay, now, len(data))
            if self._on_control(pkt, now):
                continue
            self._dispatch(self.link.relay, pkt, now, self._reply(self.link.relay, self.relay_sock))

    def _on_control(self, pkt: p.Packet, now: float) -> bool:
        """房主发来的控制消息（ACK、KICK、名单）：有中继时经中继到达，仅 IPv6 时经直连。返回是否已处理。"""
        if pkt.ptype == p.ACK:
            ep = p.decode_ack(pkt.body, self.key)
            if ep is None:
                return True
            self.password = ep.password
            self.room, self.host_name = ep.room, ep.host
            self._name_dirty = self._password_stale = False
            if not self.joined:
                self.log(f"joined, host ipv6={[mask_ipv6(a) for a in ep.addrs]} worlds={list(ep.world_ports)}")
                self.joined = True
            if not self.direct_only:
                self.link.set_peer(ep.addrs, ep.direct_port, now, "host address changed")
            elif ep.addrs and not (set(ep.addrs) <= set(self.link.candidates) and ep.direct_port == self.link.peer_port):
                # 仅 IPv6：房主报的地址就是房间码里的（房间码可能多带一个备用地址）时不动，免得刚连上就清直连状态
                self.link.set_peer(ep.addrs, ep.direct_port, now, "host address changed")
            if self.world_ports and ep.world_ports != self.world_ports:
                self.log(f"world ports changed {list(self.world_ports)} -> {list(ep.world_ports)}")
                self._close_listeners(set(self.world_ports) - set(ep.world_ports))
            self.world_ports = ep.world_ports
            self._open_listeners(ep.world_ports)
            return True
        if pkt.ptype == p.ADDR4:
            self._on_addr4(pkt, now)
            return True
        if pkt.ptype == p.KICK:
            reason = p.decode_kick(pkt.body)
            if reason is not None and self.kicked is None:
                self.log(f"kicked by host (reason {reason})")
                self.kicked = reason
                self.joined = False
                self.stop()                        # 主循环本轮结束后退出，退出时照常给房主发 BYE
            return True
        if pkt.ptype == p.ROSTER:
            roster = p.decode_roster(pkt.body, self.key)
            if roster is not None:
                self.roster = roster
                fp = roster.get("password_fp")
                if (self.joined and not self._password_stale and fp is not None
                        and fp != p.password_fingerprint(self.key, self.password)):
                    self.log("server password out of date, requesting ACK again")
                    self._password_stale = True    # 收到房主回的 ACK 前按 JOIN 间隔重发
                    self._last_join = 0.0
            return True
        return False

    def _on_direct(self) -> None:
        while True:
            try:
                data, addr = self.direct_sock.recvfrom(65535)
            except (OSError, AttributeError):
                return
            pkt = p.open_packet(self.key, data)
            if pkt is None or pkt.player_id != self.player_id:
                continue
            try:
                ip = _norm_ip(addr[0])
            except ValueError:
                continue
            if ip not in self.link.candidates:
                continue
            now = time.monotonic()
            self.link.direct.addr = (ip, addr[1], 0, 0)
            self.link.on_rx(self.link.direct, now, len(data))
            if self.direct_only:
                self._last_host_rx = now
                if self._on_control(pkt, now):
                    continue
            self._dispatch(self.link.direct, pkt, now, self._reply(self.link.direct, self.direct_sock))

    def _on_addr4(self, pkt: p.Packet, now: float) -> None:
        """房主告诉的公网 IPv4：记为直连候选并开 IPv4 套接字主动连过去；撤回时关掉。--bind none（只走中继）时不用。"""
        ep = p.decode_addr4(pkt.body)
        if ep is None or self.bind == "none":
            return
        self._use_v4_peer(ep if ep[0] else None, now)

    def _use_v4_peer(self, peer, now: float) -> None:
        """记下房主公网 IPv4 候选并开 IPv4 套接字（None：撤回并关掉）。"""
        if not self.link.set_v4_peer(peer, now, "host IPv4 changed"):
            return
        if peer is None:
            self.log("host public IPv4 withdrawn")
            if self.direct_sock4 is not None:
                self.direct_sock4.close()
                self.direct_sock4 = None
            return
        self.log(f"host public IPv4 {mask_ip(peer[0])}:{peer[1]}")
        if self.direct_sock4 is None:
            try:
                # 绑通配地址：换网后本机 IPv4 变了也不用重绑
                self.direct_sock4 = _udp(socket.AF_INET, ("0.0.0.0", 0))
            except OSError as e:
                self.log(f"IPv4 socket failed: {e}")

    def _on_direct4(self) -> None:
        """只收来自房主公网 IPv4 的包；IPv6 直连在用时不改回包地址（IPv6 优先）。"""
        while True:
            try:
                data, addr = self.direct_sock4.recvfrom(65535)
            except (OSError, AttributeError):
                return
            src = (addr[0], addr[1])
            if src != self.link.v4_peer:
                continue
            pkt = p.open_packet(self.key, data)
            if pkt is None or pkt.player_id != self.player_id:
                continue
            now = time.monotonic()
            d = self.link.direct
            if d.addr is None or _is_v4(d.addr) or not d.usable(now):
                d.addr = src
            self.link.on_rx(d, now, len(data))
            if self.direct_only:                   # 不建隧道：ACK、名单、KICK 也可能从这条路来
                self._last_host_rx = now
                if self._on_control(pkt, now):
                    continue
            self._dispatch(d, pkt, now, lambda t, b, a=src: self._send(self.link, self.link.direct, None, t,
                                                                         self.player_id, b, a))

    def _dispatch(self, path: ps.Path, pkt: p.Packet, now: float, reply) -> None:
        if pkt.ptype in (p.PING, p.PONG):
            self._ping_pong(self.link, path, pkt, reply)
        elif pkt.ptype == p.DATA:
            data = p.decode_data(pkt.body)
            if data is None:
                return
            gp, cport, payload = data
            self.link.on_peer_data(now, via_relay=path is self.link.relay)
            sock = self.listeners.get(gp)
            if sock is not None:
                try:
                    sock.sendto(payload, (self.client_ip.get((gp, cport), "127.0.0.1"), cport))
                except OSError:
                    pass
        elif pkt.ptype == p.BYE:
            self.log("host said bye, rejoining")
            self.joined = False
            self._last_join = 0.0

    def _on_listener(self, gp: int, sock) -> None:
        while True:
            try:
                payload, addr = sock.recvfrom(65535)
            except OSError:
                return
            self.client_ip[(gp, addr[1])] = addr[0]
            self._send_data(self.link, self.relay_sock, self.player_id, gp, addr[1], payload)

    def _tick(self, now: float) -> None:
        if self.direct_only:
            self._tick_direct_only(now)
            return
        if self.joined and not self.link.relay.usable(now):
            self.log("relay lost, rejoining")
            self.joined = False
            self._resolve_now()                     # 节点可能是 DDNS，IP 会变
        elif not self.joined and self.link.relay.addr is None and now - self._last_resolve >= RESOLVE_RETRY:
            self._resolve_now()                     # 一开始就解析失败（断网、DNS 故障）：定时重试，网络恢复后自己连上
        if (not self.joined or self._name_dirty or self._password_stale) and now - self._last_join >= JOIN_INTERVAL:
            self._last_join = now
            body = p.encode_join(self.key, self.local_addrs if self.direct_sock else [], self.direct_port, self.name)
            self._send(self.link, self.link.relay, self.relay_sock, p.JOIN, self.player_id, body)
        # 没收到 ACK 前中继不 PING；直连照常（候选地址来自上一次 ACK）
        self._keepalive(self.link, self.relay_sock, self.player_id, now, relay_ping=self.joined)

    def _tick_direct_only(self, now: float) -> None:
        """不建隧道：JOIN 直接发往房间码里的房主地址（各 IPv6 和公网 IPv4 都发），HELLO 由保活照常发，房主那边放行后就能连上；
        连上后 DIRECT_ONLY_REJOIN 秒收不到房主的包就重新 JOIN（房主可能重启过或已把它超时移出）。"""
        if self.joined and now - self._last_host_rx > DIRECT_ONLY_REJOIN:
            self.log(f"nothing from host for {DIRECT_ONLY_REJOIN:.0f}s, rejoining")
            self.joined = False
        if (self.host_v4 and not self.joined and self.bind != "none"
                and now - self._last_v4_resolve >= RESOLVE_RETRY):
            self._resolve_host_v4(now)             # 解析失败、或 DDNS 换了 IP 后连不上：定时重新解析
        if ((not self.joined or self._name_dirty or self._password_stale)
                and (self.direct_sock is not None or self.direct_sock4 is not None)
                and now - self._last_join >= JOIN_INTERVAL):
            self._last_join = now
            body = p.encode_join(self.key, self.local_addrs if self.direct_sock else [], self.direct_port, self.name)
            for a in self.link.candidates:
                self._send(self.link, self.link.direct, self.direct_sock, p.JOIN, self.player_id, body,
                           (a, self.link.peer_port, 0, 0))
            if self.link.v4_peer:
                self._send(self.link, self.link.direct, self.direct_sock4, p.JOIN, self.player_id, body,
                           self.link.v4_peer)
        self._keepalive(self.link, None, self.player_id, now, relay_ping=False)

    def _shutdown(self) -> None:
        self._send(self.link, self.link.relay, self.relay_sock, p.BYE, self.player_id)
        self._send(self.link, self.link.direct, self.direct_sock, p.BYE, self.player_id)

    def status(self) -> dict:
        return dict(joined=self.joined, world_ports=list(self.world_ports), listen_ip=self.listen_ip,
                    room=self.room, host_name=self.host_name, roster=self.roster, me=f"{self.player_id:08x}",
                    listening=sorted(self.listeners), listen_errors=dict(self.listen_errors),
                    relay_resolved=self.link.relay.addr is not None,
                    direct_ready=self.direct_sock is not None, direct_only=self.direct_only,
                    # 仅 IPv6 回码的内容：本机地址与实际直连端口（加上 me）
                    local_addrs=list(self.local_addrs), direct_port=self.direct_port, **self._path_status(self.link))
