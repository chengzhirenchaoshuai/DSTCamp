"""Lolia 映射：服务端配置改写成本地原版 frpc 配置。"""

import tomllib

from dstools.features.lolia import config as lolia_config
from _harness import run  # noqa: E402

_SERVER_TOML = '''serverAddr = "node.example"
serverPort = 7000
[auth]
method = "token"
token = "a\\"b"
[transport.tls]
enable = true
[[proxies]]
name = "p1"
type = "udp"
localIP = "192.168.1.2"
localPort = 10999
remotePort = 23456
[proxies.transport]
bandwidthLimit = "10MB"
[[proxies]]
name = "p2"
type = "udp"
localPort = 10998
remotePort = 23457
'''


def test_rewrites_local_ports_and_round_trips() -> None:
    merged = lolia_config.parse_toml(_SERVER_TOML)
    local, ports = lolia_config.build_local_config(merged, {"Master": "p1", "Caves": "p2"})
    assert ports == {"Master": 23456, "Caves": 23457}
    back = tomllib.loads(lolia_config.dump_toml(local))
    assert back == local
    assert back["proxies"][0]["localIP"] == "127.0.0.1" and back["proxies"][0]["localPort"] == 23456
    assert back["proxies"][0]["transport"] == {"bandwidthLimit": "10MB"}
    # 原版 frpc 需要手动补空 SNI（官方 FAQ）
    assert back["transport"]["tls"] == {"enable": True, "serverName": " "}


def test_rejects_non_udp_and_duplicate_tunnels() -> None:
    for names in ({"Master": "p1", "Caves": "p1"}, {"Master": "missing"}):
        try:
            lolia_config.build_local_config(lolia_config.parse_toml(_SERVER_TOML), names)
        except lolia_config.LoliaError:
            pass
        else:
            raise AssertionError(f"expected LoliaError for {names}")
    tcp = lolia_config.parse_toml(_SERVER_TOML.replace('type = "udp"', 'type = "tcp"', 1))
    try:
        lolia_config.build_local_config(tcp, {"Master": "p1"})
    except lolia_config.LoliaError:
        pass
    else:
        raise AssertionError("expected LoliaError for tcp tunnel")


def _single(name: str, port: int) -> str:
    # 结构照真机从控制台复制的「原版 frpc 配置」：user + metadatas.token 认证、单条代理
    return (f"serverAddr = 'n.example'\nserverPort = 10721\nuser = '11754'\n"
            f"[metadatas]\ntoken = 'T1'\n"
            f"[[proxies]]\nname = '{name}'\ntype = 'udp'\nlocalIP = '127.0.0.1'\n"
            f"localPort = 1\nremotePort = {port}\n")


def test_paste_sources_and_prepare_shard() -> None:
    assert lolia_config.parse_source("./frpc -t 27699:abc") == {"kind": "cli", "id": 27699, "token": "abc"}
    source = lolia_config.parse_source(_single("a", 25006))
    assert source["kind"] == "config"
    text, port, host = lolia_config.prepare_shard(source)
    assert port == 25006 and host == "n.example"
    proxy = tomllib.loads(text)["proxies"][0]
    assert proxy["localPort"] == 25006 and proxy["localIP"] == "127.0.0.1"
    # 真机 frpc 输出（带 ANSI 颜色码）：Lolia 拒绝登录时要能提取出原因
    log = ["\x1b[1;33m2026-10-05 13:52:10.117 [W] [client/service.go:322] connect to server error: 可用流量已耗尽",
           "\x1b[0mlogin to the server failed: 可用流量已耗尽. With loginFailExit enabled, no additional retries will be attempted"]
    assert lolia_config.frpc_failure_reason(log) == "可用流量已耗尽"
    assert lolia_config.frpc_failure_reason(log[:1]) == "connect to server error: 可用流量已耗尽"


def test_oauth_pkce_callback_and_remark() -> None:
    import base64
    import hashlib
    from dstools.features.lolia import api as lolia_api

    verifier, challenge = lolia_api.make_pkce()
    assert 43 <= len(verifier) <= 128
    assert challenge == base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    assert lolia_api.parse_callback("/callback?code=abc&state=s1", "s1") == "abc"
    for bad in ("/callback?code=abc&state=other", "/callback?error=access_denied&state=s1"):
        try:
            lolia_api.parse_callback(bad, "s1")
        except lolia_api.LoliaAuthError:
            pass
        else:
            raise AssertionError(f"expected LoliaAuthError for {bad}")
    remark = lolia_api.make_remark("Cluster_1", "Master", "server", "steam", "k1")
    assert remark == lolia_api.make_remark("Cluster_1", "Master", "server", "steam", "k1")
    assert remark != lolia_api.make_remark("Cluster_1", "Caves", "server", "steam", "k1")
    tunnels = [{"name": "x", "remark": "其它隧道"}, {"name": "y", "remark": remark}]
    assert lolia_api.find_tunnel(tunnels, remark)["name"] == "y"


def test_node_grouping_and_stable_order() -> None:
    from dstools.features.lolia import api as lolia_api

    nodes = [{"name": "美国-1", "region_code": "US"}, {"name": "中国香港-10", "region_code": "HK"},
             {"name": "中国香港-2", "region_code": "HK"}, {"name": "阿里云广州-1", "region_code": "CN"},
             {"name": "日本-1", "region_code": "JP"}]
    ordered = sorted(nodes, key=lambda n: lolia_api.node_sort_key(n, True))
    # 大陆 → 港澳台 → 日韩 → 其他海外；组内名称自然排序（2 在 10 前）
    assert [n["name"] for n in ordered] == ["阿里云广州-1", "中国香港-2", "中国香港-10", "日本-1", "美国-1"]
    assert lolia_api.node_sort_key(nodes[3], True) < lolia_api.node_sort_key(nodes[3], False)


def test_node_address_falls_back_to_public_dns() -> None:
    from dstools.shared import host_resolve

    original = host_resolve.system_resolve, host_resolve.doh_resolve
    try:
        host_resolve.doh_resolve = lambda _host: ["1.2.3.4"]
        # 本机 DNS 解析不了：frpc 和玩家代码都改用公共 DNS 查到的 IP
        host_resolve.system_resolve = lambda _host: []
        assert host_resolve.resolve_for_frpc("node.example") == "1.2.3.4"
        assert host_resolve.resolve_for_players("node.example") == "1.2.3.4"
        # 本机能解析但得到的是 TUN 假 IP：frpc 照用域名，玩家代码不能写假 IP
        host_resolve.system_resolve = lambda _host: ["198.18.0.5"]
        assert host_resolve.resolve_for_frpc("node.example") == "node.example"
        assert host_resolve.resolve_for_players("node.example") == "1.2.3.4"
        # 全都查不到时：玩家代码退回域名，frpc 一侧返回 None（运行中重新解析据此不重启）
        host_resolve.doh_resolve = lambda _host: []
        assert host_resolve.resolve_for_players("node.example") == "node.example"
        host_resolve.system_resolve = lambda _host: []
        assert host_resolve.resolve_for_frpc("node.example") is None
        # 设置里关掉「连接代码使用节点 IP」：玩家代码用域名，frpc 一侧不受影响
        from dstools.shared import app_settings

        host_resolve.doh_resolve = lambda _host: ["1.2.3.4"]
        app_settings.set_connect_code_use_ip(False)
        assert host_resolve.resolve_for_players("node.example") == "node.example"
        assert host_resolve.resolve_for_frpc("node.example") == "1.2.3.4"
    finally:
        host_resolve.system_resolve, host_resolve.doh_resolve = original

    text = lolia_config.dump_toml(lolia_config.parse_toml(_SERVER_TOML))
    swapped = lolia_config.with_server_addr(text, "1.2.3.4")
    assert tomllib.loads(swapped) == {**tomllib.loads(text), "serverAddr": "1.2.3.4"}
    assert lolia_config.with_server_addr(swapped, "1.2.3.4") == swapped


if __name__ == "__main__":
    run(globals())
