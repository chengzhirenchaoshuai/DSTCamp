"""UPnP 查 WAN 地址：设备描述与 SOAP 应答解析、来源校验、地址分类（不联网）。"""

from _harness import run

from dstools.shared import upnp_wan

DESCRIPTION = b"""<?xml version="1.0"?>
<root xmlns="urn:schemas-upnp-org:device-1-0">
  <URLBase>http://192.168.1.1:5000/</URLBase>
  <device><serviceList>
    <service><serviceType>urn:schemas-upnp-org:service:Layer3Forwarding:1</serviceType>
      <controlURL>/l3f</controlURL></service>
  </serviceList><deviceList><device><deviceList><device><serviceList>
    <service><serviceType>urn:schemas-upnp-org:service:WANPPPConnection:1</serviceType>
      <controlURL>ctl/PPP</controlURL></service>
    <service><serviceType>urn:schemas-upnp-org:service:WANIPConnection:2</serviceType>
      <controlURL>http://10.0.0.9/evil</controlURL></service>
  </serviceList></device></deviceList></device></deviceList></device>
</root>"""


def test_wan_services_resolve_and_reject_foreign_host():
    services = upnp_wan.wan_services(DESCRIPTION, "http://192.168.1.1:5000/rootDesc.xml")
    # 相对地址按 URLBase 拼接；指向别的主机的 controlURL 丢弃；非 WAN 服务不收
    assert services == [("urn:schemas-upnp-org:service:WANPPPConnection:1", "http://192.168.1.1:5000/ctl/PPP")]


def test_parse_external_ip():
    template = ('<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>'
                '<u:GetExternalIPAddressResponse xmlns:u="urn:schemas-upnp-org:service:WANIPConnection:1">'
                '<NewExternalIPAddress>{}</NewExternalIPAddress></u:GetExternalIPAddressResponse></s:Body></s:Envelope>')
    assert upnp_wan.parse_external_ip(template.format("100.66.1.2").encode()) == "100.66.1.2"
    assert upnp_wan.parse_external_ip(template.format("0.0.0.0").encode()) == ""   # 未拨号
    assert upnp_wan.parse_external_ip(template.format("").encode()) == ""


def test_location_must_be_responder():
    assert upnp_wan._location_trusted("http://192.168.1.1:5000/rootDesc.xml", "192.168.1.1")
    assert not upnp_wan._location_trusted("http://192.168.1.2/rootDesc.xml", "192.168.1.1")
    assert not upnp_wan._location_trusted("http://8.8.8.8/rootDesc.xml", "8.8.8.8")


def test_wan_kind():
    assert upnp_wan.wan_kind("100.64.0.1") == "cgnat"
    assert upnp_wan.wan_kind("192.168.0.2") == "private"
    assert upnp_wan.wan_kind("10.1.2.3") == "private"
    assert upnp_wan.wan_kind("1.2.3.4") == "public"
    assert upnp_wan.wan_kind("abc") == "invalid"


run(globals())
