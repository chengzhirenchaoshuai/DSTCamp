"""桥接引擎：房主与玩家两端的套接字收发与事件循环（单线程 select）。

- 房主（HostBridge）：中继口 127.0.0.1:<中继端口> 由一条 frp UDP 隧道映射到公网节点；直连口绑定本机稳定
  IPv6。每个玩家按玩家 ID 区分，每个（玩家, 世界端口, 客户端源端口）对应一个本地 UDP 会话，转发给专服。
- 玩家（PlayerBridge）：只知道房间码里的中继地址。经中继 JOIN，拿到房主 IPv6 与世界端口后同时打洞；
  在 <监听地址>:<各世界端口>（与房主同号：下洞穴时客户端按进服 IP + 目标世界端口重连）收游戏的包。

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
_SELECT_TIMEOUT = 0.1


def mask_ipv6(addr: str) -> str:
    """日志里的 IPv6 只留前两段（能看出运营商、看不出具体用户）。"""
    parts = str(addr).split(":")
    return ":".join(parts[:2]) + ":…" if len(parts) > 2 else str(addr)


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
        self._latest_addrs = None          # 检测线程最近一次的结果（整体替换，主循环只读）
        self._retry = threading.Event()    # 界面线程请求手动重试直连，主循环下一轮处理
        self._stop = threading.Event()
        self._next_status = 0.0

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
        if relay_ping and link.relay_ping_due(now):
            link.relay.last_ping = now
            self._send(link, link.relay, relay_sock, p.PING, pid, p.encode_ping(p.PATH_RELAY, time.perf_counter()))

    def _ping_pong(self, link: ps.Link, path: ps.Path, pkt: p.Packet, reply) -> None:
        if pkt.ptype == p.PING:
            reply(p.PONG, pkt.body)
        elif pkt.ptype == p.PONG:
            ping = p.decode_ping(pkt.body)
            if ping:
                link.on_pong(path, time.monotonic(), (time.perf_counter() - ping[1]) * 1000)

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
                # 走中继时已尝试直连多少秒（None：在走直连，或对方没有 IPv6 不会尝试）；对方有没有报告 IPv6
                "trying_s": round(time.monotonic() - trying) if trying is not None else None,
                "peer_ipv6": bool(link.candidates),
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
            self.direct_sock = None
            self.log("stopped")

    # 子类实现
    def _started(self): ...
    def _sockets(self) -> list: ...
    def _readable(self, s): ...
    def _tick(self, now: float): ...
    def _shutdown(self): ...
    def status(self) -> dict: ...


class HostBridge(_BridgeBase):
    """房主桥接：开服时随专服启动。中继口绑定失败（端口被占用）会在构造时抛 OSError。"""

    def __init__(self, key: bytes, relay_port: int, world_ports, *, target_ip: str = "127.0.0.1",
                 direct_port: int = 11010, bind: str = "auto", log=None, on_status=None, detect=None,
                 password: str = "", room: str = "", host_name: str = ""):
        super().__init__(key, direct_port, bind, log, on_status, detect)
        self.world_ports = tuple(world_ports)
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
        self.relay_sock = _udp(socket.AF_INET, ("127.0.0.1", relay_port))
        self.players: dict[int, ps.Link] = {}
        self.sessions: dict[tuple, list] = {}       # (玩家ID, 世界端口, 客户端端口) -> [套接字, 最后活动]
        self._session_key: dict[socket.socket, tuple] = {}

    def _who(self, pid: int) -> str:
        return f"player {pid:08x}"

    def _new_link(self, pid: int) -> ps.Link:
        who = self._who(pid)
        return ps.Link(lambda text: self.log(f"{who} {text}"))

    def _send_ack(self, link: ps.Link, pid: int) -> None:
        body = p.encode_ack(self.key, self.local_addrs if self.direct_sock else [], self.direct_port,
                            self.world_ports, self.password, self.room, self.host_name)
        self._send(link, link.relay, self.relay_sock, p.ACK, pid, body)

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
            self._send(link, link.relay, self.relay_sock, p.KICK, pid, body)
        elif addr is not None:                     # 还没（或已不再）登记的玩家：直接回给来包的地址
            try:
                self.relay_sock.sendto(p.seal(self.key, p.KICK, pid, body), addr)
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
            self._send(link, link.relay, self.relay_sock, p.ROSTER, pid, body)

    def set_room_info(self, room: str, host_name: str) -> None:
        """（任意线程）房间名或房主名字可能变了：主循环下一轮更新，变了就给在线玩家补发 ACK。"""
        self._pending_info = (room, host_name)

    def _on_addr_changed(self) -> None:
        now = time.monotonic()
        for pid, link in self.players.items():     # 经中继补发 ACK，告诉玩家新地址
            link.reset_direct(now, "host address changed")
            self._send_ack(link, pid)

    def _links(self) -> list:
        return list(self.players.values())

    def _drop(self, pid: int, why: str) -> None:
        link = self.players.pop(pid, None)
        self.names.pop(pid, None)
        if link:
            self.log(f"{self._who(pid)} gone ({why})")
        for key in [k for k in self.sessions if k[0] == pid]:
            sock, _ = self.sessions.pop(key)
            self._session_key.pop(sock, None)
            sock.close()

    def _sockets(self) -> list:
        socks = [self.relay_sock] + list(self._session_key)
        return socks + ([self.direct_sock] if self.direct_sock else [])

    def _readable(self, s) -> None:
        if s is self.relay_sock:
            self._on_relay()
        elif s is self.direct_sock:
            self._on_direct()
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
            if pkt.ptype == p.JOIN:
                ep = p.decode_join(pkt.body, self.key)
                if ep is None:
                    continue
                if self.blocked.get(pkt.player_id, 0.0) > now:
                    self._send_kick(pkt.player_id, None, p.KICK_REMOVED, addr)   # 被移出的：再告诉一次，不回 ACK
                    continue
                if self.names.get(pkt.player_id) != ep.name:
                    self._roster_sig = None            # 新玩家或改了名：下一轮立即发名单
                self.names[pkt.player_id] = ep.name
                if link is None:
                    link = self.players[pkt.player_id] = self._new_link(pkt.player_id)
                    self.log(f"{self._who(pkt.player_id)} join v{ep.version} ipv6={[mask_ipv6(a) for a in ep.addrs]}")
                link.set_peer(ep.addrs, ep.direct_port, now, "player address changed")
                link.relay.addr = addr
                link.on_rx(link.relay, now, len(data))
                self._send_ack(link, pkt.player_id)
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
            if link is None or ip not in link.candidates or addr[1] != link.peer_port:
                continue                           # 直连只接受 JOIN 里报告过的地址
            now = time.monotonic()
            link.direct.addr = (ip, addr[1], 0, 0)
            link.on_rx(link.direct, now, len(data))
            self._dispatch(link, link.direct, pkt, now, lambda t, b, l=link, i=pkt.player_id:
                           self._send(l, l.direct, self.direct_sock, t, i, b))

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
        if resend:
            for pid, link in self.players.items():
                self._send_ack(link, pid)
        server, self._pending_server = self._pending_server, None
        if server is not None:
            self.server_state = server
        for pid, link in list(self.players.items()):
            if not link.relay.usable(now) and not link.direct.usable(now):
                self._drop(pid, "timeout")
                continue
            self._keepalive(link, self.relay_sock, pid, now)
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
    界面提示改用 127.0.0.2。"""

    def __init__(self, key: bytes, relay_host: str, relay_port: int, *, listen_ip: str = "127.0.0.1",
                 direct_port: int = 11010, bind: str = "auto", log=None, on_status=None, detect=None,
                 resolve=None, relay_ip: str = "", name: str = ""):
        super().__init__(key, direct_port, bind, log, on_status, detect)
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
        self.link = ps.Link(lambda text: self.log(f"host {text}"))
        self.relay_sock = _udp(socket.AF_INET, ("0.0.0.0", 0))
        self.joined = False
        self._last_join = 0.0
        self.world_ports: tuple[int, ...] = ()
        self.listeners: dict[int, socket.socket] = {}
        self.listen_errors: dict[int, str] = {}
        self.client_ip: dict[tuple, str] = {}      # (世界端口, 客户端端口) -> 客户端地址，回包按实际来源发

    def _started(self) -> None:
        self._resolve_now()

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
        socks = [self.relay_sock] + list(self.listeners.values())
        return socks + ([self.direct_sock] if self.direct_sock else [])

    def _readable(self, s) -> None:
        if s is self.relay_sock:
            self._on_relay()
        elif s is self.direct_sock:
            self._on_direct()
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
            if pkt.ptype == p.ACK:
                ep = p.decode_ack(pkt.body, self.key)
                if ep is None:
                    continue
                self.password = ep.password
                self.room, self.host_name = ep.room, ep.host
                self._name_dirty = self._password_stale = False
                if not self.joined:
                    self.log(f"joined, host ipv6={[mask_ipv6(a) for a in ep.addrs]} worlds={list(ep.world_ports)}")
                    self.joined = True
                self.link.set_peer(ep.addrs, ep.direct_port, now, "host address changed")
                if self.world_ports and ep.world_ports != self.world_ports:
                    self.log(f"world ports changed {list(self.world_ports)} -> {list(ep.world_ports)}")
                    self._close_listeners(set(self.world_ports) - set(ep.world_ports))
                self.world_ports = ep.world_ports
                self._open_listeners(ep.world_ports)
                continue
            if pkt.ptype == p.KICK:
                reason = p.decode_kick(pkt.body)
                if reason is not None and self.kicked is None:
                    self.log(f"kicked by host (reason {reason})")
                    self.kicked = reason
                    self.joined = False
                    self.stop()                    # 主循环本轮结束后退出，退出时照常给房主发 BYE
                continue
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
                continue
            self._dispatch(self.link.relay, pkt, now, self._reply(self.link.relay, self.relay_sock))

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
            self._dispatch(self.link.direct, pkt, now, self._reply(self.link.direct, self.direct_sock))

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

    def _shutdown(self) -> None:
        self._send(self.link, self.link.relay, self.relay_sock, p.BYE, self.player_id)
        self._send(self.link, self.link.direct, self.direct_sock, p.BYE, self.player_id)

    def status(self) -> dict:
        return dict(joined=self.joined, world_ports=list(self.world_ports), listen_ip=self.listen_ip,
                    room=self.room, host_name=self.host_name, roster=self.roster, me=f"{self.player_id:08x}",
                    listening=sorted(self.listeners), listen_errors=dict(self.listen_errors),
                    relay_resolved=self.link.relay.addr is not None,
                    direct_ready=self.direct_sock is not None, **self._path_status(self.link))
