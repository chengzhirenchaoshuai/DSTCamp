"""好友直连房主侧的准备工作：设置初始化、直连端口分配、桥接隧道建立/删除、生成房间码。

桥接隧道与游戏隧道并存（游戏隧道照旧，不装 DSTCamp 的玩家也能直接连），另占一个隧道名额。
中继口一律等于隧道的远程端口（同 Lolia 游戏映射"本地端口 = 远程端口"），不另外分配：
- Lolia：远程端口由 Lolia 分配，建隧道要用 OAuth 登录（粘贴配置的方式建不了）；
- 自建节点：没有分配接口，远程端口在本地记账（与游戏映射同一本账，世界名记作 __netbridge__），
  要在服务器防火墙放行这个 UDP 端口；
- 樱花：远程端口由樱花随机分配，建好后把本地端口改成它；frpc 用樱花自己的客户端按 Token:隧道ID 启动，
  不写本地配置。免费账号只有 2 条隧道，带洞穴的存档开了游戏映射就没有名额了。

不建隧道（provider 为 PROVIDER_DIRECT，reference/ipv6直连实施方案.md 第十三、十五节）：没有中继口、
节点和 frpc，房间码直接写房主本机的稳定 IPv6 和实际直连端口（取自运行中桥接的状态），开了公网 IPv4 直连时
还带公网 IPv4 或域名；地址变了就要重新复制。PROVIDERS 只列三种隧道，不建隧道不在其中。

隧道相关函数会联网，必须在工作线程调用。
"""

import ipaddress
from pathlib import Path

from dstools.features.cluster_config.config_manager import (
    get_cluster_option, get_shard_option, load_cluster_config, load_shard_config,
)
from dstools.features.frp_selfhost.client import build_frpc_toml
from dstools.features.lolia import api as lolia_api
from dstools.features.lolia import config as lolia_config
from dstools.features.netbridge import ipv6_addr, room_code
from dstools.features.sakura import api as sakura_api
from dstools.i18n import t
from dstools.shared import app_settings
from dstools.shared.discovery import list_shards
from dstools.shared.resource_paths import data_dir
from dstools.shared.server_ports import stable_path_key

DEFAULT_DIRECT_PORT = 11010
PROVIDER_LOLIA = "lolia"
PROVIDER_SELFHOST = "selfhost"
PROVIDER_SAKURA = "sakura"
PROVIDERS = (PROVIDER_LOLIA, PROVIDER_SELFHOST, PROVIDER_SAKURA)
PROVIDER_DIRECT = "direct"      # 不建隧道（IPv6 / 公网 IPv4，不在 PROVIDERS 里）
# 樱花账号信息里取不到隧道上限时按免费账号算
_SAKURA_FALLBACK_MAX_TUNNELS = 2
# 隧道备注里的"世界名"：参与哈希区分存档，用不可能是真实世界文件夹名的写法
_BRIDGE_SHARD = "__netbridge__"
# 桥接 frpc 配置（各种隧道共用一个文件名）放在 Lolia 游戏映射的 frpc 配置目录里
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


def regenerate_key(cluster) -> dict:
    """换一个新的房间密钥：旧房间码立即作废（牵线隧道、节点、端口不变），返回新设置。"""
    settings = dict(ensure_host_settings(cluster))
    settings["key"] = room_code.new_key().hex()
    app_settings.set_netbridge_host(cluster.path, settings)
    return app_settings.get_netbridge_host(cluster.path)


def is_direct(settings: dict | None) -> bool:
    """这个存档的房间是不是仅 IPv6（不建隧道）。"""
    return bool(settings) and settings.get("provider") == PROVIDER_DIRECT


def prepare_direct_bridge(public_v4: bool = False) -> dict:
    """不建隧道：没有隧道要建，返回与 prepare_*_bridge 相同结构的隧道信息（全部为空）。
    本机没有稳定的公网 IPv6、也没开公网 IPv4 直连（public_v4）时抛 ValueError（可直接显示的原因）。"""
    if not public_v4 and not ipv6_addr.stable_ipv6():
        raise ValueError(t("netbridge.reason_no_ipv6"))
    return {"tunnel": None, "host": "", "relay_port": None, "node": None}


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
        # 换节点要先建新的再删旧的，建的那一刻多占 1 个名额：满了 Lolia 只回「隧道数量已达到限制」，先拦下来说清楚
        if mine and len(tunnels) + 1 > max_count:
            raise lolia_config.LoliaError(t("netbridge.lolia_migrate_full", used=len(tunnels), max=max_count))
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
    return {"tunnel": tunnel["name"], "host": host, "relay_port": port, "node": int(node_id)}


def prepare_selfhost_bridge(cluster, server_used_ports=frozenset(), local_used_ports=frozenset()) -> dict:
    """（工作线程）给这个存档的桥接分配自建节点远程端口（已分配过就沿用）并写好 frpc 配置。

    server_used_ports 是经 SSH 查到的服务器上已占用的端口（查不了时为空）；local_used_ports 是本机各服务器存档的
    世界端口：本地中继口等于远程端口，而自建节点的号段与世界端口重叠（游戏映射把世界端口改成远程端口）。
    没配置自建节点时抛 ValueError。"""
    server = app_settings.get_selfhost_frp_server()
    if not server:
        raise ValueError(t("selfhost.server_not_configured"))
    port = app_settings.get_selfhost_frp_mapping(cluster.path, _BRIDGE_SHARD)
    if port is None:
        used = (set(app_settings.get_all_selfhost_frp_ports()) | set(server_used_ports) | set(local_used_ports)
                | {server["bind_port"]})
        port = server["bind_port"] + 1
        while port in used:
            port += 1
        app_settings.set_selfhost_frp_mapping(cluster.path, _BRIDGE_SHARD, port)
    name = f"{cluster.path.name}-{stable_path_key(cluster.path, length=8)}-netbridge"
    text = build_frpc_toml(server["host"], server["bind_port"], server["token"],
                           [{"name": name, "type": "udp", "local_port": port, "remote_port": port}])
    path = bridge_frpc_config_path(cluster)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return {"tunnel": None, "host": server["host"], "relay_port": port, "node": None}


def selfhost_bridge_port(cluster_path) -> int | None:
    """这个存档的桥接在自建节点上占的远程端口（检查服务器防火墙时要一起放行）。"""
    return app_settings.get_selfhost_frp_mapping(cluster_path, _BRIDGE_SHARD)


def prepare_sakura_bridge(cluster, node_id: int) -> dict:
    """（工作线程）在所选樱花节点上建（或复用）这个存档的桥接隧道。

    返回 {"tunnel": 隧道ID, "host": 节点地址, "relay_port"}；Token 缺失、节点不可用、名额不够时抛 ValueError，
    接口出错抛 SakuraApiError（文案都可直接显示）。同名隧道在别的节点上时迁移过来（隧道 ID 不变）。"""
    token = app_settings.get_sakura_token()
    if not token:
        raise ValueError(t("sakura.token_missing"))
    user = sakura_api.get_user_info(token)
    node = sakura_api.list_nodes(token).get(str(node_id))
    level = (user.get("group") or {}).get("level", 0)
    if node is None or not sakura_api.node_supports_udp(node) or not sakura_api.node_accepts_new_tunnel(node) \
            or node.get("vip", 0) > level:
        raise ValueError(t("netbridge.sakura_node_unavailable", node=(node or {}).get("name") or node_id))
    name = sakura_api.sanitize_tunnel_name(cluster.path.name, _BRIDGE_SHARD, cluster.source.value,
                                           cluster.platform.value, cluster_identity=stable_path_key(cluster.path))
    tunnels = sakura_api.list_tunnels(token)
    tunnel = next((x for x in tunnels if x.get("name") == name), None)
    if tunnel is None:
        max_count = int(user.get("tunnels") or _SAKURA_FALLBACK_MAX_TUNNELS)
        if len(tunnels) + 1 > max_count:
            raise ValueError(t("netbridge.sakura_exhausted", max=max_count))
        tunnel = sakura_api.create_tunnel(token, name=name, type="udp", node=int(node_id), local_ip="127.0.0.1",
                                          local_port=_PLACEHOLDER_LOCAL_PORT,
                                          note=f"DSTCamp: {cluster.path.name}/{_BRIDGE_SHARD}")
    elif sakura_api.tunnel_node_id(tunnel) != int(node_id):
        sakura_api.migrate_tunnel(token, tunnel["id"], int(node_id))
        tunnel = next((x for x in sakura_api.list_tunnels(token) if x.get("id") == tunnel["id"]), tunnel)
    remote = str(tunnel.get("remote") or "")
    if not remote.isdigit() or not 1 <= int(remote) <= 65535:
        raise sakura_api.SakuraApiError(f"invalid remote port for {name}: {remote}")
    sakura_api.edit_tunnel(token, int(tunnel["id"]), local_ip="127.0.0.1", local_port=int(remote))
    return {"tunnel": int(tunnel["id"]), "host": node.get("host", ""), "relay_port": int(remote), "node": int(node_id)}


def delete_bridge(cluster, settings: dict, remote: bool = True, keep_config: bool = False) -> None:
    """（工作线程）按隧道类型删除桥接：本地 frpc 配置、自建节点端口记账，remote 时再删账号上的隧道
    （Lolia、樱花）。没登录 Lolia / 没有樱花 Token 时抛出可直接显示的原因，本地照样清掉。

    keep_config：换隧道类型时清理旧隧道用——各类型共用一个配置文件，新隧道已经写好了，不能删。"""
    provider = settings.get("provider")
    if provider == PROVIDER_DIRECT:
        return                                  # 仅 IPv6：没有隧道和 frpc 配置（共用的配置文件也不是它的，不删）
    if not keep_config:
        bridge_frpc_config_path(cluster).unlink(missing_ok=True)
    if provider == PROVIDER_SELFHOST:
        app_settings.set_selfhost_frp_mapping(cluster.path, _BRIDGE_SHARD, None)
    elif provider == PROVIDER_SAKURA:
        if remote and settings.get("tunnel"):
            delete_sakura_bridge(int(settings["tunnel"]))
    else:
        delete_lolia_bridge(cluster, settings.get("tunnel") if remote else None, keep_config)


def find_bridges(cluster) -> tuple[list[dict], list[str]]:
    """（工作线程）在三种穿透上找这个存档的所有牵线隧道（Lolia 按备注、樱花按隧道名、自建节点按记账的端口），
    包括换隧道类型 / 换节点时没删成的旧隧道。返回 ([{"provider", "tunnel"}], [查询失败的说明])；
    没登录 Lolia、没樱花 Token 的平台直接跳过（查不了，也没法删）。"""
    found, errors = [], []
    if lolia_api.is_logged_in():
        try:
            remark = lolia_bridge_remark(cluster)
            found += [{"provider": PROVIDER_LOLIA, "tunnel": x["name"]} for x in lolia_api.list_tunnels()
                      if (x.get("remark") or "").strip() == remark]
        except Exception as exc:                  # 网络、接口错误：报给调用方，不影响查别的平台
            errors.append(f"Lolia：{exc}")
    token = app_settings.get_sakura_token()
    if token:
        try:
            name = sakura_api.sanitize_tunnel_name(cluster.path.name, _BRIDGE_SHARD, cluster.source.value,
                                                   cluster.platform.value, cluster_identity=stable_path_key(cluster.path))
            found += [{"provider": PROVIDER_SAKURA, "tunnel": int(x["id"])} for x in sakura_api.list_tunnels(token)
                      if x.get("name") == name]
        except Exception as exc:
            errors.append(f"{t('netbridge.provider_sakura')}：{exc}")
    port = selfhost_bridge_port(cluster.path)
    if port:
        found.append({"provider": PROVIDER_SELFHOST, "tunnel": port})
    return found, errors


def delete_found_bridges(cluster, bridges: list[dict], keep_config: bool) -> list[str]:
    """（工作线程）删除 find_bridges 找到的隧道，返回删不掉的说明。keep_config：正在用的隧道还要它的配置文件。"""
    failures = []
    if not keep_config:
        bridge_frpc_config_path(cluster).unlink(missing_ok=True)
    for bridge in bridges:
        provider, tunnel = bridge["provider"], bridge["tunnel"]
        try:
            if provider == PROVIDER_SELFHOST:
                app_settings.set_selfhost_frp_mapping(cluster.path, _BRIDGE_SHARD, None)
            elif provider == PROVIDER_SAKURA:
                delete_sakura_bridge(int(tunnel))
            else:
                delete_lolia_bridge(cluster, str(tunnel), keep_config=True)
        except Exception as exc:
            failures.append(f"{t(f'netbridge.provider_{provider}')}：{exc}")
    return failures


def bridge_node_id(provider: str, cluster) -> int | None:
    """这个存档的牵线隧道要用的节点：在好友直连页给这个存档选过就用它，没选过沿用「内网穿透」页当前选的节点。"""
    settings = app_settings.get_netbridge_host(cluster.path) if cluster is not None else None
    chosen = (settings or {}).get("nodes", {}).get(provider)
    if chosen is not None:
        return chosen
    if provider == PROVIDER_LOLIA:
        return app_settings.get_lolia_last_node_id()
    if provider == PROVIDER_SAKURA:
        return app_settings.get_sakura_last_node_id()
    return None


def remember_bridge_node(cluster, provider: str, node_id: int) -> None:
    """记下这个存档的牵线隧道在这种穿透上选的节点（存档还没有房主设置时一并建好）。"""
    settings = ensure_host_settings(cluster)
    settings["nodes"] = {**settings.get("nodes", {}), provider: int(node_id)}
    app_settings.set_netbridge_host(cluster.path, settings)


def provider_status(provider: str, cluster=None, tunnel=None) -> dict:
    """（工作线程）一种隧道在当前账号/服务器上的情况，供"牵线隧道"下拉框显示：
    {"ready": 能否直接开启, "reason": 不能时的原因, "used"/"max": 已用/上限条数（自建节点 max 为 None，
    used 是已分配的端口数）, "node_id"/"node_name": 这个存档牵线隧道的节点——给了 tunnel（桥接隧道名或 ID）且
    找得到时是它实际所在的节点，否则是 bridge_node_id() 选的节点, "traffic_left": 账号剩余流量（字节；自建节点
    没有额度为 None）}。查询失败时 ready 为 False、reason 为错误。
    仅 IPv6 只看本机有没有稳定的公网 IPv6（没有名额、节点、流量）。"""
    try:
        if provider == PROVIDER_DIRECT:
            ok = bool(ipv6_addr.stable_ipv6())
            return {"ready": ok, "reason": "" if ok else t("netbridge.reason_no_ipv6"), "used": None, "max": None,
                    "node_id": None, "node_name": "", "traffic_left": None}
        if provider == PROVIDER_LOLIA:
            if not lolia_api.is_logged_in():
                return {"ready": False, "reason": t("netbridge.reason_not_logged_in")}
            user, tunnels, nodes = lolia_api.get_user_info(), lolia_api.list_tunnels(), lolia_api.list_nodes()
            bridge = next((x for x in tunnels if tunnel and x.get("name") == tunnel), None)
            node_id = _int_or_none((bridge or {}).get("node_id")) or bridge_node_id(provider, cluster)
            node = next((n for n in nodes if str(n.get("id")) == str(node_id)), None)
            return {"ready": node_id is not None, "reason": "" if node_id is not None else t("netbridge.reason_no_node"),
                    "used": len(tunnels), "max": int(user.get("max_tunnel_count") or 0),
                    "node_id": node_id, "node_name": (node or {}).get("name") or (str(node_id) if node_id else ""),
                    "traffic_left": lolia_api.available_traffic(user)}
        if provider == PROVIDER_SAKURA:
            token = app_settings.get_sakura_token()
            if not token:
                return {"ready": False, "reason": t("netbridge.reason_no_token")}
            user, tunnels = sakura_api.get_user_info(token), sakura_api.list_tunnels(token)
            bridge = next((x for x in tunnels if tunnel and str(x.get("id")) == str(tunnel)), None)
            node_id = (sakura_api.tunnel_node_id(bridge) if bridge else None) or bridge_node_id(provider, cluster)
            node = sakura_api.list_nodes(token).get(str(node_id)) if node_id is not None else None
            return {"ready": node_id is not None, "reason": "" if node_id is not None else t("netbridge.reason_no_node"),
                    "used": len(tunnels), "max": int(user.get("tunnels") or _SAKURA_FALLBACK_MAX_TUNNELS),
                    "node_id": node_id, "node_name": (node or {}).get("name") or (str(node_id) if node_id else ""),
                    "traffic_left": _sakura_traffic_left(user)}
        if not app_settings.get_selfhost_frp_server():
            return {"ready": False, "reason": t("netbridge.reason_not_configured")}
        return {"ready": True, "reason": "", "used": len(app_settings.get_all_selfhost_frp_ports()), "max": None,
                "node_id": None, "node_name": "", "traffic_left": None}
    except Exception as exc:                      # 网络、接口错误都只影响显示，原样给出原因
        return {"ready": False, "reason": str(exc) or type(exc).__name__}


def _sakura_traffic_left(user: dict) -> int | None:
    """樱花账号剩余流量（字节）：用户信息的 traffic 是 [今日已用, 总剩余]；格式不对时为 None（不提醒）。"""
    traffic = user.get("traffic")
    try:
        return int(traffic[1])
    except (TypeError, ValueError, IndexError):
        return None


def lolia_node_options() -> tuple[dict, bool]:
    """（工作线程）选牵线隧道节点用：({节点ID: 节点}（只含支持 UDP 的）, 账号是否已实名)。"""
    nodes = {int(n["id"]): n for n in lolia_api.list_nodes() if lolia_api.node_supports_udp(n)}
    return nodes, bool(lolia_api.get_user_info().get("has_kyc"))


def sakura_node_options() -> tuple[dict, int, dict]:
    """（工作线程）选牵线隧道节点用：({节点ID字符串: 节点}, 账号等级, {节点ID: 负载%}（取不到为空））。"""
    token = app_settings.get_sakura_token()
    if not token:
        raise ValueError(t("sakura.token_missing"))
    user, nodes = sakura_api.get_user_info(token), sakura_api.list_nodes(token)
    try:
        loads = sakura_api.get_node_loads(token)
    except sakura_api.SakuraApiError:
        loads = {}                                # 负载只是参考信息，取不到不影响选节点
    return nodes, (user.get("group") or {}).get("level", 0), loads


def _int_or_none(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def delete_sakura_bridge(tunnel_id: int) -> None:
    """（工作线程）删除樱花上的桥接隧道；已在控制台删掉的忽略。"""
    token = app_settings.get_sakura_token()
    if not token:
        raise ValueError(t("save.delete_mapping_not_logged_in"))
    try:
        sakura_api.delete_tunnel(token, [tunnel_id])
    except sakura_api.SakuraApiError:
        if any(x.get("id") == tunnel_id for x in sakura_api.list_tunnels(token)):
            raise


def delete_lolia_bridge(cluster, tunnel_name: str | None, keep_config: bool = False) -> None:
    """（工作线程）删除本地 frpc 配置和桥接隧道；隧道已不存在时忽略。

    先删本地配置：没登录 Lolia（退出了登录）或接口出错时，本地也不留残余，账号上的隧道由调用方提示手动删。"""
    if not keep_config:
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
    """各世界的 server_port（主世界在前）：玩家本地要按同号端口监听，下洞穴时客户端按它重连。
    现扫存档目录而不用 cluster.shards：存档对象是扫描时建的，开着房间时加了洞穴，旧对象里没有新世界。
    主世界以外按端口号排序（不按文件夹名）：只有「主世界在前」有意义（进服命令连主世界），改世界文件夹名时
    端口列表不变，不会被当成端口改了去打扰好友。"""
    master, others = [], []
    for shard_path in list_shards(Path(cluster.path)):
        port = get_shard_option(load_shard_config(shard_path), "NETWORK", "server_port")
        if port:
            (master if shard_path.name == "Master" else others).append(int(port))
    ports = master[:1] + sorted(set(others) - set(master[:1]))
    return tuple(ports)


def server_password(cluster) -> str:
    """存档的服务器密码（cluster.ini）；读不了时当作没有。房主桥接经 ACK 加密下发给玩家，房间码里不放。"""
    try:
        return str(get_cluster_option(load_cluster_config(cluster.path), "NETWORK", "cluster_password") or "")
    except (OSError, ValueError):
        return ""


def room_name(cluster) -> str:
    """房间名：存档的服务器名（cluster.ini 的 cluster_name），读不到时用存档文件夹名。经 ACK 下发给玩家显示。"""
    try:
        name = str(get_cluster_option(load_cluster_config(cluster.path), "NETWORK", "cluster_name") or "").strip()
    except (OSError, ValueError):
        name = ""
    return name or cluster.path.name


def room_code_of(settings: dict, relay_ip: str = "", direct_addrs=(), direct_port: int = 0, direct_v4: str = "",
                 direct_v4_port: int = 0) -> room_code.RoomCode:
    """这个存档当前的房间码内容。relay_ip 是调用方解析好的节点 IPv4（兜底用；解析不了或不是 IPv4 时不带）。
    只放连上房主必需的：节点域名、中继端口、房间密钥；改密码、改世界端口、节点换 IP 都不影响。
    不建隧道：direct_addrs、direct_port 取运行中桥接状态里的本机地址和实际直连端口（端口被占用时会顺延，
    不能用设置里的）；direct_v4、direct_v4_port 是公网 IPv4（或 DDNS 域名）与转发的端口；两样都没有时抛 ValueError。"""
    if is_direct(settings):
        return room_code.direct(direct_addrs, direct_port, bytes.fromhex(settings["key"]), direct_v4, direct_v4_port)
    host = settings["host"]
    try:
        fallback = relay_ip if relay_ip != host and ipaddress.ip_address(relay_ip).version == 4 else ""
    except ValueError:
        fallback = ""
    return room_code.RoomCode(host, int(settings["relay_port"]), bytes.fromhex(settings["key"]), fallback)


def build_room_code(settings: dict, relay_ip: str = "", direct_addrs=(), direct_port: int = 0, direct_v4: str = "",
                    direct_v4_port: int = 0) -> str:
    return room_code.encode(room_code_of(settings, relay_ip, direct_addrs, direct_port, direct_v4, direct_v4_port))
