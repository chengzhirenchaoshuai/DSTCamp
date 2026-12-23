"""frpc.log 与专服日志的离线对时：frpc 运行中和节点断开重连的时刻，以及同一时刻经穿透的玩家掉线。

日志包打包时用（features/local_service/log_bundle.py）；群机器人日志插件原样复制一份分析旧版日志包，
所以这里只依赖标准库、不引用 DSTCamp 其它模块。运行中的实时对时见 shared/tunnel_drops.py（共用这里的标记）。

12-22 用户日志包：服务器日志每行记的是开服后经过的时间（[05:04:33]:），开头有 Current time 记开服时刻，
两者相加就是实际时刻；樱花 frpc 重连的同一秒（误差 4 秒内），经穿透进来的玩家全部
``Connection lost to 127.0.0.1|端口``，5 次都对上。
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

# 樱花 frpc（闭源改版）：正在重试连接节点... / 连接节点成功（日志实见）；
# 原版 frp：try to connect to server... / login to server success（v0.72.0 client/service.go，首次启动也打印）。
# 登录成功过之后再出现重试才算一次重连，断网期间反复重试只算一次
RECONNECT_MARKERS = ("正在重试连接节点", "try to connect to server")
CONNECTED_MARKERS = ("连接节点成功", "login to server success")
MATCH_SECONDS = 15

# frpc.log 的行（见 shared/frpc_log.py）：frpc 输出为「[来源] 时间 ...」，DSTCamp 的标记行为「时间 ==== [来源] 说明」；
# 樱花的时间是 2026/12/22 20:51:01，原版 frp 是 2026-12-22 20:51:01.000
_FRPC_LINE_RE = re.compile(r"^\[(?P<src>[^\]]+)\] (?P<ts>\d{4}[-/]\d{2}[-/]\d{2} \d{2}:\d{2}:\d{2})")
_FRPC_MARK_RE = re.compile(r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) ==== \[(?P<src>[^\]]+)\] (?P<msg>.*)$")
# 游戏映射的 frpc 来源：「樱花 世界名」「Lolia 世界名」「自建」（一个存档一个，管所有世界）；好友直连的牵线隧道不算
_SHARD_SOURCES = ("樱花 ", "Lolia ")
_CLUSTER_SOURCE = "自建"
# 专服日志开头的开服时刻，如 Current time: Tue Dec 22 15:46:30 2026（月份是固定英文缩写）
_CURRENT_TIME_RE = re.compile(r"Current time: \w{3} (\w{3}) +(\d{1,2}) (\d{1,2}):(\d{2}):(\d{2}) (\d{4})")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
# 经本机 frpc 转发进来的玩家掉线，对端是 127.0.0.1；Steam P2P 进来的是伪地址（端口恒为 1），不算
_TUNNEL_LOST_RE = re.compile(r"^\[(\d+):(\d{2}):(\d{2})\]: Connection lost to 127\.0\.0\.1\|\d+", re.MULTILINE)


@dataclass
class Reconnect:
    at: dt.datetime
    source: str  # frpc.log 里的来源，如「樱花 Master」
    dropped: int = 0  # 同一时刻经穿透掉线的人次（对上专服日志后才有）


def _parse_time(text: str) -> dt.datetime | None:
    try:
        return dt.datetime.strptime(text.replace("/", "-"), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def parse_reconnects(frpc_text: str) -> list[Reconnect]:
    """frpc.log 里各游戏映射 frpc 运行中与节点断开重连的时刻（按出现顺序）。"""
    connected: dict[str, bool] = {}
    found = []
    for line in frpc_text.splitlines():
        if m := _FRPC_MARK_RE.match(line):
            if m.group("msg").startswith("frpc 已启动"):
                connected[m.group("src")] = False  # 新进程从头认，首次登录不算重连
            continue
        m = _FRPC_LINE_RE.match(line)
        if m is None or shard_of_source(m.group("src")) is None:
            continue
        src = m.group("src")
        if any(marker in line for marker in CONNECTED_MARKERS):
            connected[src] = True
        elif connected.get(src) and any(marker in line for marker in RECONNECT_MARKERS):
            connected[src] = False
            if (at := _parse_time(m.group("ts"))) is not None:
                found.append(Reconnect(at, src))
    return found


def crash_rounds(frpc_text: str) -> list[dt.datetime]:
    """frpc 运行中意外退出、DSTCamp 开始自动重启的时刻（一轮故障只记第 1 次，见 shared/frpc_restart.py）。"""
    found = []
    for line in frpc_text.splitlines():
        m = _FRPC_MARK_RE.match(line)
        if m and m.group("msg").startswith("frpc 意外退出") and "（第 1 次）" in m.group("msg"):
            if (at := _parse_time(m.group("ts"))) is not None:
                found.append(at)
    return found


def shard_of_source(source: str) -> str | None:
    """frpc 来源对应的世界名；自建一个 frpc 管整个存档，返回空字符串；不是游戏映射返回 None。"""
    if source == _CLUSTER_SOURCE:
        return ""
    for prefix in _SHARD_SOURCES:
        if source.startswith(prefix):
            return source[len(prefix):]
    return None


def server_log_start(text: str) -> dt.datetime | None:
    """专服日志开头记录的开服时刻。"""
    match = _CURRENT_TIME_RE.search(text[:16 * 1024])
    if not match or match.group(1) not in _MONTHS:
        return None
    day, hour, minute, second, year = (int(g) for g in match.groups()[1:])
    try:
        return dt.datetime(year, _MONTHS.index(match.group(1)) + 1, day, hour, minute, second)
    except ValueError:
        return None


def tunnel_drop_times(server_log_text: str) -> list[dt.datetime]:
    """一份专服日志里经穿透进来的玩家掉线的实际时刻；读不出开服时刻返回空列表。"""
    start = server_log_start(server_log_text)
    if start is None:
        return []
    return [start + dt.timedelta(hours=int(h), minutes=int(m), seconds=int(s))
            for h, m, s in _TUNNEL_LOST_RE.findall(server_log_text)]


def match_drops(reconnects: list[Reconnect], drops: dict[str, list[dt.datetime]],
                window: float = MATCH_SECONDS) -> None:
    """按世界把掉线对到前后 ``window`` 秒内的重连上，写进各重连的 ``dropped``。``drops`` 为 世界名 → 掉线时刻。"""
    span = dt.timedelta(seconds=window)
    for item in reconnects:
        shard = shard_of_source(item.source)
        item.dropped = sum(1 for name, times in drops.items() if not shard or name == shard
                           for at in times if abs(at - item.at) <= span)
