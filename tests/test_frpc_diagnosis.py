"""frpc 输出诊断：退出码 1 时要能说出原因（实测共用节点 Token 被换、端口被占用排查了一个小时）。"""

from dstools.i18n import t
from dstools.shared.frpc_diagnosis import diagnose, restart_futile, tunnel_hint
from dstools.shared.frpc_restart import MAX_RESTARTS, RESTART_DELAYS, STABLE_SECONDS, FrpcRestartPolicy
from _harness import run  # noqa: E402

# 取自真实日志（2026-10-30，自建节点被共用者重新部署后）
_TOKEN_FAIL = [
    "\x1b[1;34m2026-10-30 22:03:19.199 [I] [client/service.go:311] try to connect to server...",
    "\x1b[0m\x1b[1;33m2026-10-30 22:03:19.280 [W] [client/service.go:322] connect to server error: "
    "token in login doesn't match token from configuration",
    "\x1b[0mlogin to the server failed: token in login doesn't match token from configuration. "
    "With loginFailExit enabled, no additional retries will be attempted",
]
_LOGIN_OK = "2026-10-30 22:12:37.285 [I] [client/service.go:331] [caedd8674438e419] login to server success, get run id [caedd8674438e419]"


def test_token_mismatch_and_recovery() -> None:
    assert diagnose(_TOKEN_FAIL).kind == "token_mismatch"
    # 之后重连成功，旧的失败不再提示
    assert diagnose(_TOKEN_FAIL + [_LOGIN_OK]) is None


def test_session_shutdown_points_to_wrong_control_port() -> None:
    # 真实日志：控制端口被别人改掉，本机 Clash TUN 下表现为 session shutdown 而不是连接被拒绝
    lines = ["\x1b[0m\x1b[1;33m2026-10-30 23:04:08.300 [W] [client/service.go:322] connect to server error: session shutdown",
             "\x1b[0mlogin to the server failed: session shutdown. With loginFailExit enabled, no additional retries will be attempted"]
    assert diagnose(lines).kind == "server_closed"


def test_dns_timeout_is_not_a_node_problem() -> None:
    # 11-22 22:00 空悠夜：本机 DNS 没响应，换节点没用；域名不存在和真正的连接超时仍归节点
    prefix = "2026-11-22 22:00:01.000 [W] [client/service.go:322] connect to server error: dial tcp: "
    assert diagnose([prefix + "lookup cn-gz-3.qwq.fan: i/o timeout"]).kind == "dns_timeout"
    assert diagnose([prefix + "lookup cn-gz-3.qwq.fan on 192.168.1.1:53: server misbehaving"]).kind == "dns_timeout"
    assert diagnose([prefix + "lookup cn-gz-3.qwq.fan: no such host"]).kind == "server_unreachable"
    assert diagnose(["connect to server error: dial tcp 1.2.3.4:7000: i/o timeout"]).kind == "server_unreachable"


def test_port_conflict_while_running_names_the_proxy() -> None:
    lines = [_LOGIN_OK,
             "2026-10-30 22:12:37.307 [I] [client/control.go:165] [caedd8674438e419] [save-a0e01ff4-Caves] start proxy success",
             "2026-10-30 22:12:37.308 [W] [client/control.go:163] [caedd8674438e419] [save-a0e01ff4-Master] start error: port already used"]
    problem = diagnose(lines)
    assert problem.kind == "port_used" and problem.proxy == "save-a0e01ff4-Master"


def test_tunnel_hint_shows_raw_reason_only_after_exit() -> None:
    # 樱花/Lolia：认不出的原因不凭猜测编提示，只在 frpc 退出后给出它自己报的原文（真机 Lolia 拒绝登录）
    rejected = ["\x1b[1;33m2026-10-05 13:52:10.117 [W] [client/service.go:322] connect to server error: 可用流量已耗尽"]
    assert tunnel_hint(rejected, exited=False) == ""
    assert "可用流量已耗尽" in tunnel_hint(rejected, exited=True)
    assert tunnel_hint(_TOKEN_FAIL, exited=False) == t("frpc_hint_tunnel.token_mismatch")


def test_sakura_api_failures_explained() -> None:
    # 真实日志（2026-11-04 樱花服务端故障约半小时，同一个 frpc 前后都正常）：不是 frp 日志格式，原来提示行是空的
    rejected = ["[400] frpc 版本号无效"]
    assert tunnel_hint(rejected, exited=True) == t("frpc_hint_tunnel.sakura_version_rejected", reason="frpc 版本号无效")
    timeout = ['request failed: /tunnel/config Post "https://natfrp-api.globalslb.net/v4/tunnel/config": '
               'net/http: TLS handshake timeout']
    assert tunnel_hint(timeout, exited=True) == t("frpc_hint_tunnel.sakura_unreachable",
                                                  reason="net/http: TLS handshake timeout")
    assert tunnel_hint(["[502] Bad Gateway"], exited=True) == t("frpc_hint_tunnel.sakura_server_error", reason="Bad Gateway")


def test_restart_futile_only_for_config_problems() -> None:
    # 凭据失效、远程端口问题重启没用；樱花服务端临时故障（含版本号被拒）、连不上节点都值得重试
    assert restart_futile(_TOKEN_FAIL)
    assert restart_futile(["[403] 隧道已被禁用"])
    assert not restart_futile(["[400] frpc 版本号无效"])
    assert not restart_futile(["[502] Bad Gateway"])
    assert not restart_futile(["connect to server error: dial tcp 1.2.3.4:7000: i/o timeout"])
    assert not restart_futile(_TOKEN_FAIL + [_LOGIN_OK])


def test_restart_backoff_gives_up_and_resets_after_stable_run() -> None:
    policy = FrpcRestartPolicy()
    delays = [policy.next_delay(3) for _ in range(MAX_RESTARTS)]
    assert delays[:4] == list(RESTART_DELAYS) and delays[-1] == RESTART_DELAYS[-1]
    assert policy.next_delay(3) is None and policy.next_delay(None) is None
    # 跑稳之后再退出算新的一次故障
    assert policy.next_delay(STABLE_SECONDS) == RESTART_DELAYS[0]


if __name__ == "__main__":
    run(globals())
