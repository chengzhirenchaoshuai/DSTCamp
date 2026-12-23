"""樱花、Lolia、自建三种穿透面板共用的 frpc 监督接线（调度逻辑在 shared/frpc_restart.py）。"""

from __future__ import annotations

from pathlib import Path

from dstools.i18n import t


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
