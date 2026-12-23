"""frpc 重连与经穿透的玩家掉线对时：12-22 日志包里「隔段时间全部退出」就是节点重连造成的。"""

from dstools.i18n import t
from dstools.shared.tunnel_drops import (
    CAUSE_LOCAL_ABORT, CAUSE_LOCAL_DNS, CAUSE_REMOTE, MATCH_WINDOW, TunnelDropWatch, reconnect_summary)
from _harness import run  # noqa: E402

# 樱花 frpc 输出，取自 12-22 日志包（隧道名、运行 ID 原样）
_SAKURA_START = [
    "\x1b[1;34m[I] 正在连接节点 [yd.frp-hen.com, tcp]",
    "[I] [69/3531672/3a39] 连接节点成功, 运行 ID [3531672-3a39513f]",
    "[I] [69/3531672/3a39] [9gv**xyd.dc_37cf8a43284f] 隧道启动成功",
]
_SAKURA_RECONNECT = [
    "[I] [21/3531672/3a39] 正在重试连接节点...",
    "[I] [21/3531672/3a39] 连接节点成功, 运行 ID [3531672-3a39513f]",
    "[I] [21/3531672/3a39] 重试成功",
]
# 专服日志：经 frpc 进来的玩家掉线；洞穴里另一名玩家走 Steam P2P（伪地址端口恒为 1）
_LOST_TUNNEL = "[05:04:33]: Connection lost to 127.0.0.1|52606 <6582053479512770047>"
_LOST_P2P = "[06:10:31]: Connection lost to 96.155.4.244|1 <6877660247625376710>"
# 原版 frp v0.72.0 的输出格式
_FRP_TRY = "2026-12-22 20:51:01.000 [I] [client/service.go:369] try to connect to server..."
_FRP_OK = "2026-12-22 20:51:01.300 [I] [client/service.go:389] [abc] login to server success, get run id [abc]"
_FRP_FAIL = "2026-12-22 20:51:02.000 [W] [client/service.go:381] connect to server error: dial tcp: i/o timeout"


class _Proc:
    pass


def test_sakura_reconnect_matched_with_tunnel_drops() -> None:
    watch = TunnelDropWatch()
    proc = _Proc()
    assert watch.feed_frpc(proc, "frpc_restart.sakura", "C:/c", "Master", _SAKURA_START, now=0) == 0
    # 掉线行可能比 frpc 的重连行先读到
    watch.feed_server("C:/c", "Master", [_LOST_TUNNEL, _LOST_TUNNEL], now=99)
    watch.feed_server("C:/c", "Master", [_LOST_P2P], now=100)
    watch.feed_server("C:/c", "Caves", [_LOST_TUNNEL], now=100)  # 别的世界的掉线不算
    assert watch.feed_frpc(proc, "frpc_restart.sakura", "C:/c", "Master", _SAKURA_RECONNECT, now=100) == 1
    assert watch.pop_settled("frpc_restart.sakura", now=100 + MATCH_WINDOW - 1) == []  # 窗口没结束
    assert watch.pop_settled("frpc_restart.lolia", now=200) == []  # 别的穿透不处理
    [item] = watch.pop_settled("frpc_restart.sakura", now=100 + MATCH_WINDOW)
    assert item.dropped == 2 and item.proc is proc
    assert [r.dropped for r in watch.recent("C:/c", "Master", now=200)] == [2]


def test_frp_reconnect_counted_once_and_not_at_startup() -> None:
    watch = TunnelDropWatch()
    proc = _Proc()
    # 首次启动的 try/login 不算重连
    assert watch.feed_frpc(proc, "frpc_restart.selfhost", "C:/c", "", [_FRP_TRY, _FRP_OK], now=0) == 0
    # 断开后反复重试才连上：只算一次
    assert watch.feed_frpc(proc, "frpc_restart.selfhost", "C:/c", "",
                           [_FRP_TRY, _FRP_FAIL, _FRP_TRY, _FRP_FAIL, _FRP_TRY, _FRP_OK], now=50) == 1
    watch.feed_server("C:/c", "Caves", [_LOST_TUNNEL], now=52)  # 自建一个 frpc 管整个存档，哪个世界都算
    [item] = watch.pop_settled("frpc_restart.selfhost", now=50 + MATCH_WINDOW)
    assert item.dropped == 1
    # 新进程从头认：首次登录不算
    assert watch.feed_frpc(_Proc(), "frpc_restart.selfhost", "C:/c", "", [_FRP_TRY, _FRP_OK], now=60) == 0


def test_reconnect_cause_and_summary() -> None:
    watch = TunnelDropWatch()
    sakura, frp = _Proc(), _Proc()
    watch.feed_frpc(sakura, "frpc_restart.sakura", "C:/c", "Master", _SAKURA_START, now=0)
    # 12-19 21:49:01 日志包原文（地址已隐去）：重连前报本机中止
    watch.feed_frpc(sakura, "frpc_restart.sakura", "C:/c", "Master", [
        "[W] [68/3531672/3a39] [9gv**xyd.dc_37cf8a43284f] UDP 数据连接断开: read tcp x.x.x.x:57541->x.x.x.x:8088: "
        "wsarecv: An established connection was aborted by the software in your host machine.",
    ] + _SAKURA_RECONNECT, now=10)
    watch.feed_frpc(sakura, "frpc_restart.sakura", "C:/c", "Master", _SAKURA_RECONNECT, now=20)
    # 原版 frp 重连时本机 DNS 没响应
    watch.feed_frpc(frp, "frpc_restart.selfhost", "C:/d", "", [_FRP_TRY, _FRP_OK], now=0)
    watch.feed_frpc(frp, "frpc_restart.selfhost", "C:/d", "", [
        _FRP_TRY, "2026-12-22 20:51:02.000 [W] [client/service.go:381] connect to server error: "
                  "dial tcp: lookup frp.example.com: i/o timeout", _FRP_TRY, _FRP_OK], now=10)
    causes = [item.cause for item in watch.pop_settled("frpc_restart.sakura", now=100)]
    assert causes == [CAUSE_LOCAL_ABORT, CAUSE_REMOTE]
    [dns] = watch.pop_settled("frpc_restart.selfhost", now=100)
    assert dns.cause == CAUSE_LOCAL_DNS
    # 只有一次不给建议；两次以上按多数原因给（平局按节点/线路）
    one = reconnect_summary([dns])
    assert one[0] and not one[1] and t("tunnel_drop.cause_local_dns") not in one[0]
    text, warn = reconnect_summary(watch.recent("C:/c", "Master", now=100), "Master")
    assert warn and text.startswith("Master") and text.endswith(t("tunnel_drop.cause_remote"))
    assert reconnect_summary([]) == ("", False)


if __name__ == "__main__":
    run(globals())
