"""网络体检的结论：要分清本机 DNS 不稳、节点域名自己解析不了、连 Klei 时好时坏，后两者换不换节点说法不同。"""

from dstools.features.local_service.network_check import KLEI_TARGETS, Attempt, TargetResult, problems
from dstools.i18n import t
from _harness import run  # noqa: E402

_OK = Attempt(dns_ms=10, connect_ms=100, dns_ok=True, ok=True)
_DNS_FAIL = Attempt(error="dns")
_TIMEOUT = Attempt(dns_ms=10, dns_ok=True, error="timeout")


def _klei(*attempts: Attempt) -> list[TargetResult]:
    return [TargetResult(host, "", "klei", attempts=list(attempts)) for host, _ in KLEI_TARGETS]


def test_node_domain_vs_local_dns() -> None:
    node = TargetResult("cn-gz-3.example.com", "", "node", port=7000, attempts=[_DNS_FAIL] * 3)
    # Klei 都能解析、只有节点域名不行：是节点域名的问题，不能说成本机 DNS 不稳；也不再重复报节点连不上
    assert problems(_klei(_OK, _OK, _OK) + [node]) == [
        t("netcheck.node_domain", host=node.host, fail=3, total=3)]
    # Klei 也有解析失败：归本机 DNS，连 Klei 时好时坏一起报
    found = problems(_klei(_OK, _DNS_FAIL, _OK) + [node])
    assert found[0] == t("netcheck.dns_local") and t("netcheck.node_domain", host=node.host, fail=3, total=3) not in found
    assert t("netcheck.klei_flaky", ok=10, total=15) in found


def test_node_down_and_all_ok() -> None:
    down = TargetResult("1.2.3.4", "", "node", port=7000, attempts=[_TIMEOUT] * 3)
    assert problems(_klei(_OK, _OK, _OK) + [down]) == [t("netcheck.node_down", host="1.2.3.4", port=7000)]
    assert problems(_klei(_TIMEOUT, _TIMEOUT, _TIMEOUT)) == [t("netcheck.klei_none")]
    assert problems(_klei(_OK, _OK, _OK)) == []
    # 樱花接口不给 frp 服务端口，节点只测解析：解析成功就没问题，不能报连不上
    dns_only = TargetResult("frp-xxx.natfrp.cloud", "", "node", port=None,
                            attempts=[Attempt(dns_ms=10, dns_ok=True, ok=True)] * 3)
    assert problems(_klei(_OK, _OK, _OK) + [dns_only]) == []


if __name__ == "__main__":
    run(globals())
