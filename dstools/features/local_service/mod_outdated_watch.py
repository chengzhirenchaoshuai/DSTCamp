"""从专服聊天日志里发现"Mod 已过期、新玩家进不来"（不依赖界面）。

依据（2026-12-10 用专服程序字符串和本机 1531 条历史日志核对）：
- 专服定时自查启用的工坊 Mod，过期时每个世界各自约每 120 秒写一行
  ``[Mod Warning] <名字> is out of date and needs to be updated for new users to be able to join the server.``，
  并在游戏内广播，直到重启；带不带 -ugc_directory 都会报。
- 这一行**只写进 server_chat_log.txt**，server_log.txt 和 stdout（DSTCamp 控制台）里没有，所以要尾随聊天日志。
- <名字> 是 modinfo 里的 name，不是工坊 ID；开服日志 ``Loading mod: workshop-<ID> (<名字>) Version:...``
  能把名字对回工坊 ID（名字里可以带括号）。
- 游戏开服时把旧聊天日志备份后原地截断，文件变短时要从头读。
- 历史日志里 1197 条能对上 server_log 的警告**全部出现在世界运行时**，空服暂停（Sim paused）期间一条没有：
  没人在线时专服不自查，偏偏这时玩家进不来最常见。所以另用 Web API 兜底：开服时记下工坊清单里各 Mod 的
  更新时间（即加载的版本），运行中定时查工坊，更新时间更新就算过期。
- 坑（2026-12-10 离线专服实测）：专服关服时把它开服时读到的工坊清单写回磁盘（只把 timetouched 改成开服时刻），
  SteamCMD 在它运行期间下载的更新在清单里被改回旧版本；文件仍是新版，下次开服加载的也是新版
  （日志 Loading mod ... Version 为证）。只看清单会把已是最新的 Mod 误判为过期，所以"加载的版本"取清单时间
  与 Mod 文件夹里最新文件修改时间的较大者：Steam/SteamCMD 在下载时写文件，文件时间总晚于该版本的发布时间。
- 离线专服（offline_cluster）查不了工坊详情（workshop_log：Updating workshop item details failed with
  Access Denied），运行中也不报 [Mod Warning]；聊天日志这一路只对联网专服有效，实测样本来自历史日志。
"""

from __future__ import annotations

import os
import re
from pathlib import Path

MOD_WARNING_RE = re.compile(r"\[Mod Warning\] (.+?) is out of date and needs to be updated")
# "(.*)" 贪婪匹配到最后一个 ") Version:"，名字里的括号（如 "Show Me (中文)"）保持完整
MOD_LOADING_NAME_RE = re.compile(r"Loading mod: workshop-(\d+) \((.*)\) Version:")
CHAT_LOG_NAME = "server_chat_log.txt"
_MAX_READ = 1 << 20  # 单次最多读 1 MB，聊天刷屏时分几轮读完


def parse_mod_warning(line: str) -> str | None:
    """一行聊天日志若是 Mod 过期警告，返回 Mod 名字，否则 None。"""
    match = MOD_WARNING_RE.search(line)
    return match.group(1).strip() if match else None


def parse_mod_loading_name(line: str) -> tuple[str, str] | None:
    """开服日志里 Mod 加载行的（名字, 工坊 ID），不是这种行时返回 None。"""
    match = MOD_LOADING_NAME_RE.search(line)
    return (match.group(2).strip(), match.group(1)) if match else None


def chat_log_path(cluster_path: Path, shard_name: str) -> Path:
    return Path(cluster_path) / shard_name / CHAT_LOG_NAME


class LogTail:
    """尾随一个会被游戏原地截断重写的日志文件，每次只返回新写入的完整行。

    第一次读取只记下当前位置、不返回旧内容（调用方在世界就绪后才开始尾随，此时游戏已截断过）；
    文件变短说明被截断重写了，从头开始读。"""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._pos: int | None = None

    def read_new(self) -> list[str]:
        try:
            size = self.path.stat().st_size
        except OSError:
            return []
        if self._pos is None:
            self._pos = size
            return []
        if size < self._pos:
            self._pos = 0
        if size == self._pos:
            return []
        try:
            with self.path.open("rb") as stream:
                stream.seek(self._pos)
                data = stream.read(min(size - self._pos, _MAX_READ))
        except OSError:
            return []
        cut = data.rfind(b"\n")
        if cut < 0:
            return []  # 最后一行还没写完，下次再读
        self._pos += cut + 1
        return data[:cut].decode("utf-8", "replace").splitlines()


def resolve_outdated(names, name_to_id: dict[str, str]) -> tuple[set[str], set[str]]:
    """把过期警告里的 Mod 名字对回工坊 ID，返回（工坊 ID 集合, 对不上的名字集合）。"""
    ids: set[str] = set()
    unknown: set[str] = set()
    for name in names:
        wid = name_to_id.get(name)
        if wid:
            ids.add(wid)
        else:
            unknown.add(name)
    return ids, unknown


def outdated_by_remote(loaded_times: dict[int, int], remote: dict) -> dict[str, str]:
    """开服时加载的版本比工坊上旧的 Mod：{工坊 ID: 标题}。

    loaded_times 是开服时清单里的更新时间；remote 是 workshop_webapi.fetch_remote_items 的结果。
    清单里没有的（本地 Mod）和仅客户端 Mod（专服不加载）不算。"""
    result: dict[str, str] = {}
    for wid, item in remote.items():
        loaded = loaded_times.get(int(wid)) if str(wid).isdigit() else None
        if loaded and not getattr(item, "client_only", False) and item.time_updated > loaded:
            result[str(wid)] = item.title or f"workshop-{wid}"
    return result


def _newest_file_mtime(folder: Path) -> int:
    newest = 0.0
    stack = [folder]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                    elif entry.is_file(follow_symlinks=False):
                        newest = max(newest, entry.stat(follow_symlinks=False).st_mtime)
        except OSError:
            continue
    return int(newest)


def loaded_version_times(content_root: Path, workshop_ids, acf_times: dict[int, int]) -> dict[int, int]:
    """开服时各工坊 Mod 已加载版本的时间：清单更新时间与文件夹里最新文件修改时间取较大者（原因见模块说明）。
    没有文件夹也不在清单里的不返回。"""
    result: dict[int, int] = {}
    for wid in workshop_ids:
        text = str(wid).removeprefix("workshop-")
        if not text.isdigit():
            continue
        number = int(text)
        folder = Path(content_root) / text
        newest = _newest_file_mtime(folder) if folder.is_dir() else 0
        stamp = max(acf_times.get(number, 0), newest)
        if stamp:
            result[number] = stamp
    return result


def restart_loads_newer(content_root: Path, loaded_times: dict[int, int], workshop_ids,
                        acf_times: dict[int, int]) -> bool | None:
    """更新重启前判断重启能不能换上新版本：本地现有版本（算法同 loaded_version_times）比运行中的专服
    开服时加载的新，重启才有用。

    任一 Mod 本地变新返回 True；全部能比较且都没变新返回 False（Steam 说已是最新、其实还没拉到这次
    工坊变更，重启了还是同一版本，只会白踢玩家）；有比较不了的（开服时没记下版本、不是工坊 Mod）返回 None。"""
    ids = [int(text) for text in (str(w).removeprefix("workshop-") for w in workshop_ids) if text.isdigit()]
    if not ids or any(wid not in loaded_times for wid in ids):
        return None
    local = loaded_version_times(content_root, ids, acf_times)
    return any(local.get(wid, 0) > loaded_times[wid] for wid in ids)
