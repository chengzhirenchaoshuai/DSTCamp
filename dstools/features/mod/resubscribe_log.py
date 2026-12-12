"""「文件在、Steam 清单没登记」的修复记录，日志包会收录。

用户反馈"修了还是不行"时，光看日志包里的清单只知道现在没登记，不知道修没修过、修的时候哪一步出错、
修完当下清单里有没有。这里每次修复（含因专服在运行而没修的）追加一行，修完立即读一次清单记下结果。
"""

from __future__ import annotations

import datetime as _dt
from pathlib import Path

from dstools.shared.resource_paths import data_dir

_LOG_MAX_BYTES = 256 * 1024


def resubscribe_log_path() -> Path:
    return data_dir("mod_repair") / "resubscribe.log"


def registration_summary(ids, installed_ids: set[int] | None) -> str:
    """修完后的清单核对结果，写进记录用。``installed_ids`` 为 None 表示清单读不到。"""
    if installed_ids is None:
        return "清单读不到"
    numbers = [int(wid) for wid in ids]
    ok = [f"workshop-{wid}" for wid in numbers if wid in installed_ids]
    bad = [f"workshop-{wid}" for wid in numbers if wid not in installed_ids]
    parts = []
    if ok:
        parts.append("已登记 " + "、".join(ok))
    if bad:
        parts.append("仍未登记 " + "、".join(bad))
    return "；".join(parts) or "无"


def record_registration_fix(source: str, ids, detail: str) -> None:
    """追加一行：时间、入口、Mod、经过与结果；写失败不影响修复本身。"""
    mods = "、".join(f"workshop-{int(wid)}" for wid in ids)
    stamp = _dt.datetime.now().isoformat(sep=" ", timespec="seconds")
    line = f"{stamp}  {source}  {mods}  {detail}\n"
    path = resubscribe_log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file() and path.stat().st_size > _LOG_MAX_BYTES:
            # 超过上限只保留后半部分，避免无限增长
            kept = path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
            path.write_text("".join(kept[len(kept) // 2:]), encoding="utf-8", newline="\n")
        with path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(line)
    except OSError:
        pass
