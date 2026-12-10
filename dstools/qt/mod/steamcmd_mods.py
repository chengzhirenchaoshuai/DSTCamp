"""SteamCMD 通道的工坊 Mod 下载/更新流程：检查 → 下载缺失和有更新的 → 复查，全程在日志窗口里显示。

与 Steam 客户端通道的 WorkshopUpdateDialog 互不混用；Mod 页更新、启动前补下载缺失 Mod 都走这里。
流程本身在 features/mod/steamcmd_mod_update.py（无人值守的自动更新也用它）。
"""

from __future__ import annotations

import threading

from dstools.features.local_service import steamcmd_updater
from dstools.features.local_service.steam_backend import steamcmd_unavailable_reason
from dstools.features.mod.steamcmd_mod_update import update_steamcmd_mods
from dstools.i18n import t
from dstools.qt import dialogs
from dstools.qt.threads import run_async_with_log


def run_steamcmd_mod_update(parent, workshop_ids, *, on_finished=None) -> None:
    """检查并下载/更新给定的工坊 Mod；没有可用的 SteamCMD 时直接提示原因。"""
    ids = [str(w) for w in dict.fromkeys(workshop_ids) if str(w).isdigit()]
    title = t("steamcmd_mods.title")
    if steamcmd_updater.find_steamcmd() is None:
        dialogs.show_warning(parent, title, t(steamcmd_unavailable_reason()))
        return
    cancel_event = threading.Event()
    dialog = dialogs.LogDialog(parent, title, on_cancel=cancel_event.set)
    dialogs.fit_to_screen(dialog, dialogs.DIALOG_WIDTHS["lg"], 620)
    dialog.show()

    def work(emit):
        result = update_steamcmd_mods(ids, emit, cancel_event=cancel_event)
        return None if result is None else (result.ok_count, len(result.failed))

    def done(result) -> None:
        if result is not None:
            ok, failed = result
            dialog.append(t("steamcmd_mods.done", ok=ok, failed=failed),
                          "result_warning" if failed else "result_success")
        dialog.finish()
        if on_finished is not None:
            on_finished()

    def error(exc: Exception) -> None:
        if isinstance(exc, InterruptedError):
            dialog.append(t("steamcmd_mods.cancelled"), "result_warning")
        else:
            dialog.append(t("steamcmd_mods.error", detail=f"{type(exc).__name__}: {exc}"), "result_error")
        dialog.finish()
        if on_finished is not None:
            on_finished()  # 中途出错时可能已有部分 Mod 下载完成

    run_async_with_log(work, dialog.append, done, error)
