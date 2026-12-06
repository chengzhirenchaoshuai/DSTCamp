"""开服电脑网络体检：连 Klei 服务器（登录授权、大厅、皮肤）和穿透节点是否稳定。

群里排查最多的两类网络问题都在开服电脑这边，换穿透节点没用：
- 连不上 Klei：开服报令牌无效、玩家进服或上下洞授权失败、皮肤失效；
- 本机 DNS 不稳：服务器日志里成片的 Could not resolve host，frpc 报 lookup …: i/o timeout。
每个目标测几轮（Klei 测 DNS 解析 + HTTPS 请求，节点测 DNS 解析 + TCP 连接），时好时坏也能看出来。

域名取自真实服务器日志里出过错的 CURL 目标；请求不走系统代理设置，与游戏（libcurl）一致，
TUN 虚拟网卡照样生效。结果写到 data/network_check/latest.txt，日志包会收录。
"""

from __future__ import annotations

import datetime as _dt
import http.client
import ipaddress
import socket
import ssl
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path

from dstools.i18n import t

# (域名, 用途文案键)
KLEI_TARGETS: tuple[tuple[str, str], ...] = (
    ("login.kleientertainment.com", "netcheck.purpose_login"),
    ("lobby-v2.klei.com", "netcheck.purpose_lobby"),
    ("lobby-v2-ap-east-1.klei.com", "netcheck.purpose_lobby_ap_east"),
    ("lobby-v2-ap-southeast-1.klei.com", "netcheck.purpose_lobby_ap_southeast"),
    ("items.kleientertainment.com", "netcheck.purpose_items"),
)
ROUNDS = 3
_TIMEOUT = 8.0
_ROUND_GAP = 1.0
_CANCEL_POLL = 0.2  # 等探测结果时多久看一次是否已停止
# 日志包只收这么久以内的体检结果，太旧的反映不了出问题时的网络
REPORT_MAX_AGE_SECONDS = 3 * 24 * 3600


@dataclass
class Attempt:
    """一轮检测：dns_ok 为 False 时不再连接；ok 表示这一轮整体成功。"""
    dns_ms: float | None = None
    connect_ms: float | None = None
    error: str = ""
    dns_ok: bool = False
    ok: bool = False


@dataclass
class TargetResult:
    host: str
    purpose: str
    kind: str  # "klei" / "node"
    port: int | None = 443  # 节点为 None 时只测解析（樱花接口不给 frp 服务端口）
    attempts: list[Attempt] = field(default_factory=list)

    @property
    def ok_count(self) -> int:
        return sum(a.ok for a in self.attempts)

    @property
    def dns_fail_count(self) -> int:
        return sum(not a.dns_ok for a in self.attempts)


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _short_error(exc: BaseException) -> str:
    if isinstance(exc, socket.gaierror):
        return t("netcheck.err_dns")
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return t("netcheck.err_timeout")
    if isinstance(exc, ConnectionRefusedError):
        return t("netcheck.err_refused")
    if isinstance(exc, ssl.SSLError):
        return t("netcheck.err_ssl", reason=exc.reason or type(exc).__name__)
    text = str(exc).strip()
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def _resolve(host: str, port: int, attempt: Attempt) -> bool:
    if _is_ip(host):
        attempt.dns_ok = True
        return True
    start = time.perf_counter()
    try:
        socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        attempt.error = _short_error(exc)
        return False
    attempt.dns_ms = (time.perf_counter() - start) * 1000
    attempt.dns_ok = True
    return True


def _probe_https(host: str) -> Attempt:
    """解析域名后发一个 HEAD /；收到任何 HTTP 状态码都算连得上（不关心路径存不存在）。"""
    attempt = Attempt()
    if not _resolve(host, 443, attempt):
        return attempt
    conn = http.client.HTTPSConnection(host, 443, timeout=_TIMEOUT, context=ssl.create_default_context())
    start = time.perf_counter()
    try:
        conn.request("HEAD", "/", headers={"User-Agent": "DSTCamp-network-check"})
        conn.getresponse().read()
    except (OSError, http.client.HTTPException) as exc:
        attempt.error = _short_error(exc)
        return attempt
    finally:
        conn.close()
    attempt.connect_ms = (time.perf_counter() - start) * 1000
    attempt.ok = True
    return attempt


def _probe_tcp(host: str, port: int | None) -> Attempt:
    """穿透节点测 frp 服务端口能否建立 TCP 连接；不知道端口时只测解析。"""
    attempt = Attempt()
    if not _resolve(host, port or 0, attempt):
        return attempt
    if port is None:
        attempt.ok = True
        return attempt
    start = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=_TIMEOUT):
            pass
    except OSError as exc:
        attempt.error = _short_error(exc)
        return attempt
    attempt.connect_ms = (time.perf_counter() - start) * 1000
    attempt.ok = True
    return attempt


def _target_text(r: TargetResult) -> str:
    if r.kind != "node":
        return r.host
    return f"{r.host}:{r.port}" if r.port else t("netcheck.report_dns_only", host=r.host)


def _progress_text(r: TargetResult, a: Attempt) -> str:
    if a.ok:
        return t("netcheck.progress_ok", target=_target_text(r), purpose=r.purpose,
                 dns=_fmt_ms(a.dns_ms), conn=_fmt_ms(a.connect_ms))
    return t("netcheck.progress_fail", target=_target_text(r), purpose=r.purpose, error=a.error)


def run_check(nodes: list[tuple[str, str, int | None]] | None = None, rounds: int = ROUNDS,
              on_progress=None, cancel: threading.Event | None = None) -> list[TargetResult] | None:
    """测 Klei 各服务和穿透节点（nodes 为 (说明, 地址, frp 服务端口或 None)），每轮各目标并发，轮与轮之间稍停。

    on_progress(text, ok) 实时报告进度：每轮开始一行（ok 为 None），每个目标测完一行（按完成先后）。
    在调用 run_check 的线程里回调，不在线程池里。
    cancel 被置位后不再报告进度、不等还没测完的目标，立即返回 None（用户关了体检窗口）。"""
    cancel = cancel or threading.Event()
    targets = [TargetResult(host, t(key), "klei") for host, key in KLEI_TARGETS]
    seen = set()
    for label, host, port in nodes or ():
        port = int(port) if port else None
        if host and (host, port) not in seen:
            seen.add((host, port))
            targets.append(TargetResult(host, label, "node", port=port))
    report = on_progress or (lambda _text, _ok: None)
    pool = ThreadPoolExecutor(max_workers=len(targets))
    try:
        for index in range(rounds):
            if index and cancel.wait(_ROUND_GAP):
                return None
            if cancel.is_set():
                return None
            report(t("netcheck.progress_round", index=index + 1, total=rounds), None)
            futures = {pool.submit(_probe_https, x.host) if x.kind == "klei" else pool.submit(_probe_tcp, x.host, x.port): x
                       for x in targets}
            done_attempts = {}
            pending = set(futures)
            while pending:
                finished, pending = wait(pending, timeout=_CANCEL_POLL, return_when=FIRST_COMPLETED)
                if cancel.is_set():
                    return None
                for future in finished:
                    target = futures[future]
                    done_attempts[id(target)] = attempt = future.result()
                    report(_progress_text(target, attempt), attempt.ok)
            # 结果按目标顺序存，与完成先后无关
            for target in targets:
                target.attempts.append(done_attempts[id(target)])
        return targets
    finally:
        # 停止时不等还在连接的目标（最长要等超时），让它们在线程池里自己结束
        pool.shutdown(wait=not cancel.is_set(), cancel_futures=True)


def problems(results: list[TargetResult]) -> list[str]:
    """按群里常见的几种情况列出发现的问题；每条都写明换节点有没有用。没问题返回空列表。"""
    klei = [r for r in results if r.kind == "klei"]
    nodes = [r for r in results if r.kind == "node"]
    out: list[str] = []
    total = sum(len(r.attempts) for r in klei)
    klei_ok = sum(r.ok_count for r in klei)
    if any(r.dns_fail_count for r in klei):
        out.append(t("netcheck.dns_local"))
    else:
        # Klei 的域名都能解析、只有节点域名不行：多是节点域名自己的解析问题（如 CNAME 到家宽 DDNS）
        out += [t("netcheck.node_domain", host=n.host, fail=n.dns_fail_count, total=len(n.attempts))
                for n in nodes if n.dns_fail_count]
    if klei_ok == 0:
        out.append(t("netcheck.klei_none"))
    elif klei_ok < total:
        out.append(t("netcheck.klei_flaky", ok=klei_ok, total=total))
    for node in nodes:
        # 全部解析失败的节点上面已经说过，这里只看解析成功后连不连得上；只测解析的节点没有这一项
        if node.port is None:
            continue
        if node.ok_count == 0 and node.dns_fail_count < len(node.attempts):
            out.append(t("netcheck.node_down", host=node.host, port=node.port))
        elif 0 < node.ok_count < len(node.attempts):
            out.append(t("netcheck.node_flaky", host=node.host, port=node.port,
                         ok=node.ok_count, total=len(node.attempts)))
    return out


def conclusions(results: list[TargetResult]) -> list[str]:
    """报告里的结论：有问题列问题，没有就说正常。"""
    has_nodes = any(r.kind == "node" for r in results)
    return problems(results) or [t("netcheck.all_ok_nodes" if has_nodes else "netcheck.all_ok")]


def _fmt_ms(value: float | None) -> str:
    return "-" if value is None else f"{value:.0f}ms"


def format_report(results: list[TargetResult], when: _dt.datetime | None = None) -> str:
    when = when or _dt.datetime.now()
    lines = [t("netcheck.report_time", time=when.isoformat(timespec="seconds")), "", t("netcheck.report_conclusion")]
    lines += [f"  - {line}" for line in conclusions(results)]
    rounds = max((len(r.attempts) for r in results), default=0)
    lines += ["", t("netcheck.report_detail", rounds=rounds)]
    for r in results:
        lines.append("  " + t("netcheck.report_target", target=_target_text(r), purpose=r.purpose,
                              ok=r.ok_count, total=len(r.attempts)))
        for index, a in enumerate(r.attempts, 1):
            if a.ok:
                lines.append("    " + t("netcheck.report_round_ok", index=index,
                                          dns=_fmt_ms(a.dns_ms), conn=_fmt_ms(a.connect_ms)))
            else:
                lines.append("    " + t("netcheck.report_round_fail", index=index, error=a.error))
    return "\n".join(lines) + "\n"


def result_path() -> Path:
    from dstools.shared.resource_paths import data_dir

    return data_dir("network_check") / "latest.txt"


def save_report(text: str) -> Path:
    path = result_path()
    path.parent.mkdir(parents=True, exist_ok=True)  # data_dir() 不建目录
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def recent_report_path() -> Path | None:
    """日志包用：最近 REPORT_MAX_AGE_SECONDS 内的体检结果，没有或太旧返回 None。"""
    path = result_path()
    try:
        if time.time() - path.stat().st_mtime <= REPORT_MAX_AGE_SECONDS:
            return path
    except OSError:
        pass
    return None
