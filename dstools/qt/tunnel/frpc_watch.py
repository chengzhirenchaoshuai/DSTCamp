"""樱花、Lolia、自建三种穿透面板共用的 frpc 监督接线（调度逻辑在 shared/frpc_restart.py）。"""

from __future__ import annotations

import time
from pathlib import Path

from dstools.i18n import t
from dstools.qt.theme import theme
from dstools.qt.widgets import AutoHideLabel
from dstools.shared.frpc_restart import where_text
from dstools.shared.tunnel_drops import reconnect_summary

_RECONNECT_REFRESH_SECONDS = 60  # 「近 1 小时」会随时间过期，没有新重连时也隔这么久重算一次


class ReconnectLabel(AutoHideLabel):
    """frpc 状态行下面的重连统计：没有重连时隐藏；近 1 小时重连多到要给建议时用警告色。"""

    def __init__(self):
        super().__init__()
        self.setWordWrap(True)
        self._warn: bool | None = None
        self._refreshed_at = 0.0

    def refresh(self, ctx, entries) -> None:
        """``entries`` 为 (存档路径, 世界名, 显示用世界名)；一个存档一个 frpc 时世界名为空。"""
        texts, warn = [], False
        for path, shard, label in entries:
            text, need = reconnect_summary(ctx.tunnel_drops.recent(path, shard), label)
            if text:
                texts.append(text)
                warn |= need
        self._refreshed_at = time.monotonic()
        if warn != self._warn:  # setStyleSheet 较重，颜色变了才设
            self._warn = warn
            self.setStyleSheet(f"color: {theme.hex('WARNING' if warn else 'TEXT_MUTED')};")
        text = "\n".join(texts)
        if text != self.text():
            self.setText(text)

    def due(self) -> bool:
        return time.monotonic() - self._refreshed_at >= _RECONNECT_REFRESH_SECONDS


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
