"""从 frpc 输出诊断常见故障，供界面给出处理建议。

frpc 失败只有退出码 1，界面只显示"退出码 1"时用户无从下手（实测：共用的自建节点被别人重新部署换了 Token，
排查了一个小时）；映射端口被占用时 frpc 甚至不退出，只在输出里留一行 start error。
匹配的原文取自 frp v0.70.0 源码，已核对 v0.72.0 未变（pkg/auth/token.go、server/ports/ports.go、server/control.go、client/service.go）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def strip_ansi(text: str) -> str:
    """去掉 frpc 输出里的终端颜色代码（如 ESC[1;34m、ESC[0m），纯文本日志框里会显示成方框加 [0m。"""
    return _ANSI.sub("", text)

_LOGIN_OK = re.compile(r"login to server success")
# frpc 每次连节点失败都打这一行（启动时和运行中断线重连都是），原文见 frp v0.70.0 client/service.go loopLoginUntilSuccess
_CONNECT_ERROR = re.compile(r"connect to server error: ")
_RULES = (
    ("token_mismatch", re.compile(r"token in \w+ doesn't match token from configuration")),
    ("proxy_exists", re.compile(r"\[(?P<proxy>[^\]]+)\] start error: proxy \[[^\]]+\] already exists")),
    ("port_used", re.compile(r"\[(?P<proxy>[^\]]+)\] start error: port already used")),
    ("port_unavailable", re.compile(r"\[(?P<proxy>[^\]]+)\] start error: port unavailable")),
    ("port_not_allowed", re.compile(r"\[(?P<proxy>[^\]]+)\] start error: port not allowed")),
    # 本机 DNS 解析不了节点域名（Go 的 DNSError：lookup <域名>[ on <DNS>]: i/o timeout 是 DNS 没响应、
    # server misbehaving 是 DNS 返回出错），和节点无关，换节点没用。11-22 22:00 空悠夜的日志包：
    # lookup cn-gz-3.qwq.fan: i/o timeout，同包里还有大量 Klei 域名 Could not resolve host。
    # no such host 是域名不存在，仍归节点问题；必须排在 server_unreachable 前面
    ("dns_timeout", re.compile(
        r"connect to server error: .*lookup \S+(?: on \S+)?: (i/o timeout|server misbehaving)", re.IGNORECASE)),
    ("server_unreachable", re.compile(
        r"connect to server error: .*(refused|i/o timeout|timed out|no such host|unreachable)", re.IGNORECASE)),
    # 连上了但对方没按 frps 应答就断开。实测：控制端口已被别人重新部署改掉，本机 Clash TUN 先接下 TCP 再断开，
    # 本该是"连接被拒绝"却显示成这样
    ("server_closed", re.compile(r"connect to server error: (session shutdown|EOF)\b")),
)
# 樱花 frpc 向樱花 API 取配置失败时的两种输出，见 _sakura_service_hint
_SAKURA_API_STATUS = re.compile(r"^\[(\d{3})\] (.+)$")
_SAKURA_API_REQUEST_FAILED = re.compile(r"^request failed: .*?: (.+)$")


@dataclass(frozen=True)
class FrpcProblem:
    kind: str  # 见 _RULES 的第一列
    proxy: str = ""  # 端口类问题出错的代理名
    line: str = ""  # frpc 原文（去掉颜色码）


def failure_reason(lines: Iterable[str]) -> str:
    """frpc 最后报的失败原因原文（如 Lolia 拒绝登录时的"可用流量已耗尽"），找不到返回空字符串。"""
    for raw in reversed(list(lines)):
        line = _ANSI.sub("", raw).strip()
        if m := re.search(r"login to the server failed: (.*?)(?:\. With loginFailExit.*)?$", line):
            return m.group(1)
        if m := re.search(r"\[[EW]\] \[[^\]]*\] (.*)$", line):
            return m.group(1)
    return ""


def tunnel_hint(lines: Iterable[str], exited: bool) -> str:
    """樱花/Lolia 的 frpc 提示：认得的故障给处理建议；认不出的只在已退出时给出 frpc 原文，不凭猜测编原因。
    （樱花的 frpc 是闭源改版，报错原文无从核对，所以只匹配 frp 原版就有的那几类。）"""
    from dstools.i18n import t

    lines = list(lines)
    if problem := diagnose(lines):
        return t(f"frpc_hint_tunnel.{problem.kind}")
    if exited and (hint := _sakura_service_hint(lines)):
        return hint
    if exited and (reason := failure_reason(lines)):
        return t("frpc_hint_tunnel.raw", reason=reason)
    return ""


def _sakura_service_hint(lines: list[str]) -> str:
    """樱花 frpc 启动时先向樱花 API 取隧道配置，失败时输出的不是 frp 日志格式（实测 2026-11-04 樱花服务端故障约半小时）：
    被拒绝时是「[400] frpc 版本号无效」这样的状态码 + 说明，连不上时是「request failed: /tunnel/config Post "...": 原因」。
    只看最后一条这类行，不往前翻到旧的失败。"""
    from dstools.i18n import t

    for raw in reversed(lines):
        line = _ANSI.sub("", raw).strip()
        if m := _SAKURA_API_STATUS.match(line):
            status, reason = int(m.group(1)), m.group(2)
            if status >= 500:
                return t("frpc_hint_tunnel.sakura_server_error", reason=reason)
            if "版本" in reason or "version" in reason.lower():
                return t("frpc_hint_tunnel.sakura_version_rejected", reason=reason)
            return t("frpc_hint_tunnel.sakura_rejected", reason=reason)
        if m := _SAKURA_API_REQUEST_FAILED.match(line):
            return t("frpc_hint_tunnel.sakura_unreachable", reason=m.group(1))
    return ""


# 这些故障要用户改设置才能好，frpc 退出后自动重启也是同样结果
_FUTILE_KINDS = frozenset({"token_mismatch", "port_used", "port_unavailable", "port_not_allowed"})


def restart_futile(lines: Iterable[str]) -> bool:
    """frpc 退出的原因重启也解决不了时返回 True：凭据失效、远程端口问题，或樱花 API 明确拒绝（4xx）。
    樱花拒绝 frpc 版本号实测是服务端临时故障，5xx 和连不上樱花也是暂时的，这些都值得重试。"""
    lines = list(lines)
    if (problem := diagnose(lines)) is not None:
        return problem.kind in _FUTILE_KINDS
    for raw in reversed(lines):
        line = _ANSI.sub("", raw).strip()
        if m := _SAKURA_API_STATUS.match(line):
            status, reason = int(m.group(1)), m.group(2)
            return status < 500 and not ("版本" in reason or "version" in reason.lower())
        if _SAKURA_API_REQUEST_FAILED.match(line):
            return False
    return False


def diagnose(lines: Iterable[str]) -> FrpcProblem | None:
    """从最新一行往前找：先遇到登录成功说明之后（含重连后）没再出登录类问题，返回 None；
    映射启动失败的行在登录成功之后，所以会先被找到。"""
    for raw in reversed(list(lines)):
        line = _ANSI.sub("", raw).strip()
        if _LOGIN_OK.search(line):
            return None
        for kind, pattern in _RULES:
            if m := pattern.search(line):
                return FrpcProblem(kind, m.groupdict().get("proxy") or "", line)
    return None


def connect_failures(lines: Iterable[str], count: int = 0) -> int:
    """按输出顺序累计 frpc 连节点连续失败的次数：每次连接失败加一，登录成功清零。
    运行中据此发现"一直重连不上"，再去重新解析节点地址（节点可能换了 IP）。"""
    for raw in lines:
        line = _ANSI.sub("", raw)
        if _LOGIN_OK.search(line):
            count = 0
        elif _CONNECT_ERROR.search(line):
            count += 1
    return count
