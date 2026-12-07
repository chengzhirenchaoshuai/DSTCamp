"""好友直连房主侧的准备工作：设置初始化、直连端口分配、桥接隧道建立/删除、生成房间码。

桥接隧道与游戏隧道并存（游戏隧道照旧，不装 DSTCamp 的玩家也能直接连），另占一个隧道名额。
目前只支持 Lolia：中继口直接用隧道的远程端口（与 Lolia 游戏映射"本地端口 = 远程端口"一致），
不用另外分配。建隧道要用 OAuth 登录（粘贴配置的方式建不了）。

隧道相关函数会联网，必须在工作线程调用。
"""

from pathlib import Path

from dstools.features.cluster_config.config_manager import (
    get_cluster_option, get_shard_option, load_cluster_config, load_shard_config,
)
from dstools.features.lolia import api as lolia_api
from dstools.features.lolia import config as lolia_config
from dstools.features.netbridge import room_code
from dstools.i18n import t
from dstools.shared import app_settings
from dstools.shared.resource_paths import data_dir
from dstools.shared.server_ports import stable_path_key

DEFAULT_DIRECT_PORT = 11010
PROVIDER_LOLIA = "lolia"
# 隧道备注里的"世界名"：参与哈希区分存档，用不可能是真实世界文件夹名的写法
_BRIDGE_SHARD = "__netbridge__"
# 与 Lolia 游戏映射的 frpc 配置放在同一个数据目录
_LOLIA_FRPC_DATA_NAME = "lolia_frpc_config"
# 建隧道时先随便填一个本地端口，建好后改成远程端口
_PLACEHOLDER_LOCAL_PORT = 11030


def ensure_host_settings(cluster) -> dict:
    """取存档的房主设置，没有就新建：随机房间密钥，直连端口从 11010 起避开其它存档已分配的，
    也避开这个存档自己的世界端口（直连口绑 IPv6、专服绑 IPv4，系统里不冲突，但同号容易混淆）。"""
    cluster_path = cluster.path
    current = app_settings.get_netbridge_host(cluster_path)
    if current is not None:
        return current
    used = {port for path, port in app_settings.get_netbridge_direct_ports().items() if path != str(cluster_path)}
    used |= set(world_ports(cluster))
    port = DEFAULT_DIRECT_PORT
    while port in used:
        port += 1
    value = {"enabled": False, "key": room_code.new_key().hex(), "direct_port": port,
             "provider": None, "tunnel": None, "host": "", "relay_port": None}
    app_settings.set_netbridge_host(cluster_path, value)
    return app_settings.get_netbridge_host(cluster_path)


def bridge_frpc_config_path(cluster) -> Path:
    return data_dir(_LOLIA_FRPC_DATA_NAME) / f"{cluster.path.name}__{stable_path_key(cluster.path)}__netbridge.toml"


def lolia_bridge_remark(cluster) -> str:
    return lolia_api.make_remark(cluster.path.name, _BRIDGE_SHARD, cluster.source.value, cluster.platform.value,
                                 stable_path_key(cluster.path))


def prepare_lolia_bridge(cluster, node_id: int) -> dict:
    """（工作线程）在所选节点上建（或复用）这个存档的 Lolia 桥接隧道，写好 frpc 配置。

    返回 {"tunnel", "host", "relay_port"}；账号没绑 QQ、没流量、隧道名额不够时抛 LoliaError（文案可直接显示）。
    同一存档的旧桥接隧道不在所选节点上时，新隧道建好后删掉旧的（Lolia 不能改隧道节点）。"""
    user = lolia_api.get_user_info()
    if not user.get("has_qq"):
        raise lolia_config.LoliaError(t("lolia.qq_required"))
    if lolia_api.available_traffic(user) <= 0:
        raise lolia_config.LoliaError(t("lolia.no_traffic"))
    node = next((n for n in lolia_api.list_nodes() if str(n.get("id")) == str(node_id)), None)
    if node is None or not lolia_api.node_supports_udp(node):   # 离线或不支持 UDP
        raise lolia_config.LoliaError(t("netbridge.node_unavailable", node=(node or {}).get("name") or node_id))
    remark = lolia_bridge_remark(cluster)
    tunnels = lolia_api.list_tunnels()
    mine = [x for x in tunnels if (x.get("remark") or "").strip() == remark]
    tunnel = next((x for x in mine if str(x.get("node_id")) == str(node_id)), None)
    if tunnel is None:
        max_count = int(user.get("max_tunnel_count") or 0)
        if len(tunnels) - len(mine) + 1 > max_count:
            raise lolia_config.LoliaError(t("lolia.tunnels_exhausted", need=1, used=len(tunnels), max=max_count))
        tunnel = lolia_api.create_udp_tunnel(node_id, _PLACEHOLDER_LOCAL_PORT, remark)
    relay_port = int(tunnel["remote_port"])
    if tunnel.get("local_port") != relay_port:
        lolia_api.edit_tunnel(tunnel["name"], local_port=relay_port)
    config = lolia_config.parse_toml(lolia_api.get_frpc_config_text(tunnel["name"]))
    toml_text, port, host = lolia_config.local_config_from(config)
    path = bridge_frpc_config_path(cluster)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(toml_text, encoding="utf-8")
    for old in mine:
        if old.get("name") != tunnel.get("name"):
            try:
                lolia_api.delete_tunnel(old["name"])
            except lolia_config.LoliaError:
                pass                     # 删不掉的旧隧道只是多占名额，不影响使用
    return {"tunnel": tunnel["name"], "host": host, "relay_port": port}


def delete_lolia_bridge(cluster, tunnel_name: str | None) -> None:
    """（工作线程）删除本地 frpc 配置和桥接隧道；隧道已不存在时忽略。

    先删本地配置：没登录 Lolia（退出了登录）或接口出错时，本地也不留残余，账号上的隧道由调用方提示手动删。"""
    bridge_frpc_config_path(cluster).unlink(missing_ok=True)
    if not tunnel_name:
        return
    if not lolia_api.is_logged_in():
        raise lolia_config.LoliaError(t("save.delete_mapping_not_logged_in"))
    try:
        lolia_api.delete_tunnel(tunnel_name)
    except lolia_config.LoliaError:
        if any(x.get("name") == tunnel_name for x in lolia_api.list_tunnels()):
            raise


def world_ports(cluster) -> tuple[int, ...]:
    """各世界的 server_port（主世界在前）：玩家本地要按同号端口监听，下洞穴时客户端按它重连。"""
    ports = []
    shards = sorted(cluster.shards, key=lambda s: s.name != "Master")
    for shard in shards:
        port = get_shard_option(load_shard_config(shard.path), "NETWORK", "server_port")
        if port and int(port) not in ports:
            ports.append(int(port))
    return tuple(ports)


def build_room_code(cluster, settings: dict, relay_host: str) -> str:
    """生成房间码。relay_host 由调用方先解析（发给玩家的尽量是 IP：很多玩家电脑解析不了节点域名）。"""
    password = get_cluster_option(load_cluster_config(cluster.path), "NETWORK", "cluster_password") or ""
    code = room_code.RoomCode(relay_host, int(settings["relay_port"]), bytes.fromhex(settings["key"]),
                              world_ports(cluster), str(password))
    return room_code.encode(code)
