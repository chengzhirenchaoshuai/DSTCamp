"""SteamCMD 通道的工坊 Mod 下载/更新流程（不依赖界面）：检查 → 下载缺失和有更新的 → 复查。

Mod 页更新、启动前补下载缺失 Mod 由 qt/mod/steamcmd_mods.py 套上日志窗口调用；
无人值守的自动更新直接调用，进度写进自动重启日志。
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from typing import Callable

from dstools.features.local_service import steamcmd_updater
from dstools.features.mod.steamcmd_mod_status import SteamcmdModState, inspect_steamcmd_mods
from dstools.i18n import t
from dstools.shared.app_settings import get_steamcmd_account

# workshop_log 的结果行（实测）：Download item <ID> result : OK / File Not Found
_RESULT_RE = re.compile(r"Download item (\d+) result : (.+)$")
# 复查后仍未装好/不是最新的再整体重下几轮（大 Mod 超时、断线等原因不看输出文字，只看复查结果）
_DOWNLOAD_ROUNDS = 2
_STATE_KEYS = {
    SteamcmdModState.MISSING: "steamcmd_mods.state_missing",
    SteamcmdModState.OUTDATED: "steamcmd_mods.state_outdated",
    SteamcmdModState.UNVERIFIED: "steamcmd_mods.state_unverified",
}


def mod_label(workshop_id: str, title: str) -> str:
    return f"workshop-{workshop_id}" + (f"（{title}）" if title else "")


@dataclass
class SteamcmdUpdateResult:
    targets: list[str] = field(default_factory=list)  # 本次需要下载的（缺失、有更新、核对不了的）
    failed: list[str] = field(default_factory=list)   # 下载后复查仍不是最新的
    titles: dict[str, str] = field(default_factory=dict)

    @property
    def ok_count(self) -> int:
        return len(self.targets) - len(self.failed)


def update_steamcmd_mods(workshop_ids, emit: Callable[[str], None], *,
                         cancel_event: threading.Event | None = None,
                         only_outdated: bool = False) -> SteamcmdUpdateResult | None:
    """检查并下载/更新给定的工坊 Mod，过程逐行交给 emit；检查失败或登录失效时返回 None。

    only_outdated=True 时只下载缺失和确认有更新的，不把"核对不了是否最新"的交给 SteamCMD
    （无人值守时每次重启前都会调用，不为查不到的不公开 Mod 每次重下一遍）。
    找不到 SteamCMD 时抛 FileNotFoundError；取消抛 InterruptedError。"""
    ids = [str(w) for w in dict.fromkeys(workshop_ids) if str(w).isdigit()]
    steamcmd = steamcmd_updater.find_steamcmd()
    if steamcmd is None:
        raise FileNotFoundError("steamcmd.exe")
    account = get_steamcmd_account()
    emit(t("steamcmd_mods.checking", count=len(ids),
           account=account or t("local.steamcmd_account_anonymous")))
    try:
        statuses = inspect_steamcmd_mods(ids)
    except OSError as exc:
        emit(t("steamcmd_mods.check_failed", detail=str(exc)))
        return None
    result = SteamcmdUpdateResult(titles={wid: status.title for wid, status in statuses.items()})
    titles = result.titles
    if only_outdated:
        result.targets = [wid for wid, status in statuses.items() if status.needs_download]
    else:
        result.targets = [wid for wid, status in statuses.items() if status.can_download]
    for wid in result.targets:
        emit(f"· {mod_label(wid, titles[wid])}：{t(_STATE_KEYS[statuses[wid].state])}")
    client_only = [wid for wid, status in statuses.items() if status.state is SteamcmdModState.CLIENT_ONLY]
    if client_only:
        emit(t("steamcmd_mods.client_only_skipped", mods="、".join(mod_label(w, titles[w]) for w in client_only)))
    if not result.targets:
        emit(t("steamcmd_mods.all_current"))
        return result

    emit(t("steamcmd_mods.downloading", count=len(result.targets)))
    results: dict[str, str] = {}

    def on_line(line: str) -> None:
        match = _RESULT_RE.search(line)
        if match:
            wid, outcome = match.groups()
            results[wid] = outcome.strip()
            emit(t("steamcmd_mods.item_result", mod=mod_label(wid, titles.get(wid, "")), result=outcome.strip()))

    failed = list(result.targets)
    for round_no in range(_DOWNLOAD_ROUNDS):
        results.clear()
        if round_no:
            emit(t("steamcmd_mods.retrying", count=len(failed),
                   mods="、".join(mod_label(w, titles.get(w, "")) for w in failed)))
        try:
            steamcmd_updater.download_workshop_items(steamcmd, failed, on_line=on_line, account=account,
                                                     cancel_event=cancel_event)
        except steamcmd_updater.SteamcmdLoginError:
            emit(t("local.steamcmd_login_expired", user=account))
            return None
        # 以复查结果为准：下载"成功"但仍不是最新的也算失败
        try:
            after = inspect_steamcmd_mods(failed)
        except OSError as exc:
            emit(t("steamcmd_mods.check_failed", detail=str(exc)))
            return None
        # Web API 查不到的没有更新时间可比，以 SteamCMD 本轮的下载结果为准（实测已是最新时也报 OK）
        failed = [wid for wid in failed if after[wid].state is not SteamcmdModState.CURRENT
                  and not (after[wid].state is SteamcmdModState.UNVERIFIED and results.get(wid) == "OK")]
        if not failed:
            break
    if failed:
        emit(t("steamcmd_mods.failed_list", mods="、".join(mod_label(w, titles.get(w, "")) for w in failed)))
    result.failed = failed
    return result
