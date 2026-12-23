"""樱花、Lolia、自建三种穿透面板共用的 frpc 监督接线（调度逻辑在 shared/frpc_restart.py）。"""

from __future__ import annotations

import time
from pathlib import Path

from dstools.i18n import t
from dstools.shared.frpc_restart import where_text


def settle_drops(widget, ctx, tunnel: str) -> bool:
    """结算这种穿透里已到时的 frpc 重连（见 shared/tunnel_drops.py）：同时有经穿透的玩家掉线时
    记入 frpc 日志并发托盘通知。返回是否结算了重连（状态行的重连统计要刷新）。"""
    settled = ctx.tunnel_drops.pop_settled(tunnel)
    for item in settled:
        if not item.dropped:
            continue
        at = time.strftime("%H:%M:%S", time.localtime(item.wall))
        item.proc.note(f"{at} 与节点的连接断开后自动重连，同时 {item.dropped} 名经穿透进来的玩家掉线")
        where = where_text(cluster_name(ctx, item.cluster_path), item.shard)
        tray_notify(widget, t("tunnel_drop.tray", where=where, tunnel=t(tunnel), time=at, count=item.dropped))
    return bool(settled)


def tray_notify(widget, text: str) -> None:
    """无人值守提醒走主窗口的托盘通知（窗口在前台时不弹，界面上已经看得到）。"""
    if notify := getattr(widget.window(), "tray_notify", None):
        notify(t("tab.sakura").strip(), text)


def find_cluster(ctx, path):
    """按存档路径找存档对象；存档已不在列表里时返回 None。"""
    return next((c for c in ctx.clusters() if str(c.path) == str(path)), None)


def cluster_name(ctx, path) -> str:
    cluster = find_cluster(ctx, path)
    return cluster.name if cluster is not None else Path(path).name
