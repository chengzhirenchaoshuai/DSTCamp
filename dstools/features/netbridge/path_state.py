"""路径状态机：直连与中继两条路径的保活、劣化判定与首选路径选择（纯逻辑，时间由调用方传入）。

规则全部来自 P0 真机实测（reference/ipv6直连实施方案.md 第四、十二节）：

- 直连能不能用以 PONG 为准，不以"收到包"为准：收到包只证明对方到我这个方向通，单向不通时
  按收包判断会在"恢复 → 切回 → 丢包"之间反复。
- 快速劣化：走直连时连续发出 ≥10 个游戏包、1 秒内直连上一个包都没收到，且这段时间对方也没有
  经中继发来游戏包（两端切换时刻有先后），先补发一个 PING 确认，等 max(0.5 秒, 3 倍平均往返)
  仍无回音才判劣化。不补发确认时，下洞穴（换世界那一刻专服暂停回包）会被误判。
- 劣化后只有收到 PONG 才解除；切回直连要求往返正常满稳定窗口，且 3 秒内收到过 PONG。
  已在走直连时只看往返是否超时（5 秒）和是否劣化，PONG 晚到一点不切换。
- 稳定窗口退避：基础 3 秒，60 秒内每多劣化一次翻倍，最长 60 秒（手机热点上直连会反复断）。
- 跟随对方：自己在走直连，看到对方的游戏包从直连改回中继，说明对方已判直连坏了，跟着切换；
  对方改走直连后 1.5 秒内中继上迟到的包不算。
- 任一方地址变了：清空直连状态（保留退避记录），先走中继，重新打洞。
- 走中继期间一直在打洞（HELLO 每 0.5 秒），打通并稳定后自动切回；手动重试（retry_direct）额外清掉退避记录。
- 房主公网 IPv4（v4_peer）是直连的另一个候选：与 IPv6 共用同一条直连路径和全部判定规则，只是对端地址的族不同
  （IPv4 地址是二元组，IPv6 是四元组）；哪个先通就用哪个，IPv6 优先。
- 没有中继（仅 IPv6，has_relay=False）：首选路径始终是直连、不切换，没有退避；直连断了只是暂时收发不通，
  两端继续 HELLO/PING，地址没变就能自己恢复。直连通不通看 direct.usable / round_trip_ok。
"""

from collections import deque

HELLO_INTERVAL = 0.5        # 直连未通时的打洞发包间隔
PING_INTERVAL = 2.0         # 往返正常时每条路径的 PING 间隔
FAST_PING_INTERVAL = 0.5    # 直连往返未确认（刚打通、劣化中）时加快 PING
DIRECT_TIMEOUT = 5.0        # 直连多久没收包/没往返算断
RELAY_TIMEOUT = 15.0        # 中继多久没收包算断（玩家重新 JOIN，房主两条都断才算玩家掉线）
STABLE_WINDOW = 3.0
STABLE_MAX = 60.0
FLAP_MEMORY = 60.0
STABLE_FRESH = 3.0          # 切回直连时要求这么久内收到过 PONG
FAST_FAIL_PKTS = 10
FAST_FAIL_SECS = 1.0
PROBE_WAIT_MIN = 0.5        # 疑似劣化补发 PING 后至少等这么久
FOLLOW_GRACE = 1.5

DIRECT, RELAY = "direct", "relay"


class Path:
    """一条路径的收发时间、往返与计数。"""

    def __init__(self, timeout: float):
        self.timeout = timeout
        self.addr = None             # 已确认的对端地址
        self.last_rx = 0.0
        self.last_rt = 0.0           # 最后一次收到 PONG
        self.up_at = 0.0             # 本轮往返连通开始时间
        self.last_tx = 0.0
        self.last_ping = 0.0
        self.rtts = deque(maxlen=20)  # 毫秒
        self.ups = 0
        self.rx = self.tx = self.bytes_rx = self.bytes_tx = 0
        self.tx_since_rx = 0         # 上次收包以来发出的游戏包数
        self.degraded = False
        self.fail_times = []
        self.probe_at = None         # 疑似劣化时补发 PING 的时间

    def usable(self, now: float) -> bool:
        """对方到我这个方向最近有包（决定继续 PING 还是重新打洞）。"""
        return self.last_rx > 0 and now - self.last_rx < self.timeout

    def round_trip_ok(self, now: float) -> bool:
        return self.last_rt > 0 and now - self.last_rt < self.timeout and not self.degraded

    def stable_window(self, now: float) -> float:
        recent = sum(1 for t in self.fail_times if now - t < FLAP_MEMORY)
        return min(STABLE_WINDOW * 2 ** max(recent - 1, 0), STABLE_MAX)

    def stable(self, now: float) -> bool:
        return (self.round_trip_ok(now) and now - self.last_rt < STABLE_FRESH
                and now - self.up_at >= self.stable_window(now))

    def avg_rtt(self) -> float | None:
        return sum(self.rtts) / len(self.rtts) if self.rtts else None

    def note_tx(self, now: float, size: int) -> None:
        self.tx += 1
        self.bytes_tx += size
        self.last_tx = now

    def note_rx(self, now: float, size: int) -> bool:
        """返回是否从"收不到"变为"收得到"。"""
        came_up = not self.usable(now)
        self.last_rx = now
        self.rx += 1
        self.bytes_rx += size
        self.tx_since_rx = 0
        self.probe_at = None
        return came_up

    def note_rtt(self, now: float, rtt_ms: float) -> bool:
        """收到 PONG。返回是否本轮往返刚连通（含劣化后恢复）。"""
        self.rtts.append(rtt_ms)
        fresh = not (self.last_rt > 0 and now - self.last_rt < self.timeout) or self.degraded
        if fresh:
            self.up_at = now
            self.ups += 1
            self.degraded = False
        self.last_rt = now
        return fresh

    def mark_degraded(self, now: float) -> None:
        self.degraded = True
        self.probe_at = None
        self.fail_times = [t for t in self.fail_times if now - t < FLAP_MEMORY] + [now]


class Link:
    """与一个对端（房主视角：一个玩家；玩家视角：房主）的两条路径与首选路径。

    log(text) 收到英文事件描述（日志要能经 SSH 等不支持中文的环境查看）。
    """

    def __init__(self, log=None, has_relay: bool = True):
        self.log = log or (lambda _text: None)
        self.has_relay = has_relay    # False：仅 IPv6，没有中继可退
        self.direct = Path(DIRECT_TIMEOUT)
        self.relay = Path(RELAY_TIMEOUT)
        self.candidates = ()          # 对端报告的 IPv6（直连只接受来自这些地址的包）
        self.peer_port = 0
        self.v4_peer = None           # 玩家视角：房主公网 IPv4 的 (地址, 端口)，主动连过去；房主视角不用
        self.current = RELAY if has_relay else DIRECT
        self.switched_at = 0.0
        self.switches = 0
        self.last_relay_data = 0.0    # 对方最近一次经中继发来游戏包
        self.peer_path = RELAY        # 对方最近的游戏包走哪条路
        self.peer_path_at = 0.0
        self.trying_since = None      # 从何时起走中继、在尝试打通直连（对方报告了 IPv6 才算）；界面据此提示"仍在尝试"
        self.data_rx = self.data_tx = self.oversize = self.max_wire = 0
        self.created_at = 0.0         # 房主视角：玩家通过验证、登记的时间（在线判断的起点）

    # ---- 收包 ----
    def on_rx(self, path: Path, now: float, size: int) -> None:
        if path.note_rx(now, size):
            self.log(f"{self._name(path)} rx up")

    def on_pong(self, path: Path, now: float, rtt_ms: float) -> None:
        recovered = path.degraded
        if path.note_rtt(now, rtt_ms):
            self.log(f"{self._name(path)} round-trip up{' (recovered)' if recovered else ''}")

    def on_peer_data(self, now: float, via_relay: bool) -> None:
        """记录对方游戏包走的路；对方从直连改回中继而我们还在走直连时跟着切换。"""
        self.data_rx += 1
        if not via_relay:
            if self.peer_path != DIRECT:
                self.peer_path, self.peer_path_at = DIRECT, now
            return
        self.last_relay_data = now
        if self.peer_path == DIRECT and now - self.peer_path_at > FOLLOW_GRACE:
            self.peer_path, self.peer_path_at = RELAY, now
            if self.current == DIRECT and not self.direct.degraded:
                self._degrade(now, "peer switched to relay")
                self.choose(now)

    def on_data_sent(self, wire: int, limit: int) -> None:
        self.data_tx += 1
        self.max_wire = max(self.max_wire, wire)
        if wire > limit:
            self.oversize += 1
        if self.current == DIRECT:
            self.direct.tx_since_rx += 1

    # ---- 定时 ----
    def update(self, now: float) -> bool:
        """检查快速劣化并选择路径；返回 True 表示要立即在直连上补发一个确认用的 PING。"""
        d = self.direct
        want_probe = False
        quiet = now - max(d.last_rx, self.last_relay_data)
        if (self.current == DIRECT and not d.degraded and d.tx_since_rx >= FAST_FAIL_PKTS
                and quiet > FAST_FAIL_SECS):
            if d.probe_at is None:
                d.probe_at = now
                want_probe = True
            elif now - d.probe_at > max(PROBE_WAIT_MIN, 3 * (d.avg_rtt() or 0) / 1000):
                self._degrade(now, f"{d.tx_since_rx} pkts sent, nothing back for {quiet:.1f}s")
        self.choose(now)
        if self.current == RELAY and (self.candidates or self.v4_peer):
            if self.trying_since is None:
                self.trying_since = now
        else:
            self.trying_since = None
        return want_probe

    def choose(self, now: float) -> None:
        if not self.has_relay:
            return
        d = self.direct
        keep = self.current == DIRECT and d.round_trip_ok(now)
        want = DIRECT if keep or d.stable(now) or (d.round_trip_ok(now) and not self.relay.usable(now)) else RELAY
        if want != self.current:
            self.current = want
            self.switched_at = now
            self.switches += 1
            self.log(f"path -> {want} (switch #{self.switches})")

    def direct_ping_due(self, now: float) -> bool:
        d = self.direct
        interval = PING_INTERVAL if d.round_trip_ok(now) else FAST_PING_INTERVAL
        return d.usable(now) and now - d.last_ping >= interval

    def hello_due(self, now: float) -> bool:
        d = self.direct
        return bool(self.candidates or self.v4_peer) and not d.usable(now) and now - d.last_tx >= HELLO_INTERVAL

    def relay_ping_due(self, now: float) -> bool:
        return self.relay.addr is not None and now - self.relay.last_ping >= PING_INTERVAL

    def set_peer(self, addrs, port: int, now: float, why: str) -> bool:
        """更新对端报告的直连信息；变了就清空直连状态（保留退避记录）。返回是否变化。"""
        addrs = tuple(addrs)
        if (addrs, port) == (self.candidates, self.peer_port):
            return False
        had = bool(self.candidates) or self.peer_port
        self.candidates, self.peer_port = addrs, port
        if had:
            self.reset_direct(now, why)
        return True

    def set_v4_peer(self, peer, now: float, why: str) -> bool:
        """更新房主公网 IPv4 候选（None 表示撤回）。正在用旧的 IPv4 直连时清空直连状态。返回是否变化。"""
        peer = tuple(peer) if peer else None
        if peer == self.v4_peer:
            return False
        old, self.v4_peer = self.v4_peer, peer
        addr = self.direct.addr
        if old and addr is not None and len(addr) == 2:
            self.reset_direct(now, why)
        return True

    def reset_direct(self, now: float, why: str) -> None:
        fails = self.direct.fail_times
        self.direct = Path(DIRECT_TIMEOUT)
        self.direct.fail_times = fails
        self.log(f"direct reset ({why})")
        self.choose(now)

    def retry_direct(self, now: float) -> bool:
        """手动重试直连：清空直连状态和退避记录（不用等翻倍的稳定窗口），立即重新打洞。
        已在走直连时不动（免得点一下反而断开），返回是否重试了。"""
        if self.current == DIRECT:
            return False
        self.direct = Path(DIRECT_TIMEOUT)
        self.trying_since = None
        self.log("direct retry requested (backoff cleared)")
        self.choose(now)
        return True

    def _degrade(self, now: float, why: str) -> None:
        self.direct.mark_degraded(now)
        self.log(f"direct degraded ({why}); next stable window {self.direct.stable_window(now):.0f}s")

    def _name(self, path: Path) -> str:
        return DIRECT if path is self.direct else RELAY
