"""无人值守时的工坊 Mod 更新（不依赖界面）：崩溃自动拉起前、有更新自动重启前调用，不弹窗，过程写日志。

- SteamCMD 通道：SteamCMD 没有订阅和自动更新，按 Web API 查一遍启用的 Mod，缺失和有更新的下载；
- Steam 客户端通道：Steam 会自己下载订阅的更新，但约 45 分钟才拉一次工坊变更（Steam\\logs\\workshop_log.txt
  实测），所以对已知过期的 Mod（专服报出的 [Mod Warning]）主动让 Steam 下载；没有已知过期的不调用 Steam。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable


@dataclass
class ModUpdateOutcome:
    updated: list[str] = field(default_factory=list)  # 实际下载/更新了的（工坊 ID）
    failed: list[str] = field(default_factory=list)   # 需要更新但没更新成功的
    error: str = ""                                   # 整体失败的原因（找不到 SteamCMD、检查失败等）

    @property
    def ok(self) -> bool:
        return not self.error and not self.failed


def update_mods_unattended(enabled_ids, *, steamcmd_channel: bool, known_outdated=(), fallback_ids=(),
                           log: Callable[[str], None]) -> ModUpdateOutcome:
    """更新存档启用的工坊 Mod 中需要更新的部分，在后台线程调用。

    fallback_ids：Steam 客户端通道下专服报了过期、但名字对不上工坊 ID 时，改让 Steam 逐个核对这些 Mod
    （调用方传存档启用且已订阅的），否则重启后可能还是旧版。"""
    ids = [str(w) for w in dict.fromkeys(enabled_ids) if str(w).isdigit()]
    if steamcmd_channel:
        return _update_steamcmd(ids, log)
    targets = [str(w) for w in dict.fromkeys(known_outdated) if str(w).isdigit()]
    if not targets:
        targets = [str(w) for w in dict.fromkeys(fallback_ids) if str(w).isdigit()]
    if not targets:
        return ModUpdateOutcome()
    return _update_steam_client(targets, log)


def _update_steamcmd(ids: list[str], log) -> ModUpdateOutcome:
    from dstools.features.mod.steamcmd_mod_update import update_steamcmd_mods
    if not ids:
        return ModUpdateOutcome()
    try:
        result = update_steamcmd_mods(ids, log, only_outdated=True)
    except FileNotFoundError:
        return ModUpdateOutcome(error="找不到可用的 SteamCMD")
    except Exception as exc:  # 无人值守流程不能因更新出错卡住，原因交给调用方记录
        return ModUpdateOutcome(error=f"{type(exc).__name__}: {exc}")
    if result is None:
        return ModUpdateOutcome(error="SteamCMD 检查或登录失败")
    return ModUpdateOutcome(updated=[w for w in result.targets if w not in result.failed], failed=list(result.failed))


def _update_steam_client(ids: list[str], log) -> ModUpdateOutcome:
    from dstools.features.mod.workshop_api import update_workshop_items
    log(f"让 Steam 下载更新：{'、'.join('workshop-' + w for w in ids)}")
    try:
        batch = update_workshop_items([int(w) for w in ids])
    except Exception as exc:
        return ModUpdateOutcome(error=f"{type(exc).__name__}: {exc}")
    outcome = ModUpdateOutcome()
    for item in batch.results:
        wid = str(item.workshop_id)
        if not item.completed:
            outcome.failed.append(wid)
            log(f"workshop-{wid} 更新失败：{item.error or '原因未知'}")
        elif item.up_to_date:
            log(f"workshop-{wid} 已是最新")
        else:
            outcome.updated.append(wid)
            log(f"workshop-{wid} 已更新")
    return outcome
