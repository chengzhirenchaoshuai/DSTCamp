"""日志包里的「Steam 工坊登记状态」：存档启用的每个工坊 Mod 在清单 appworkshop_322330.acf 里的登记情况。

带 ``-ugc_directory`` 时专服只认清单 ``WorkshopItemsInstalled`` 里登记过的目录，没登记的 Mod 被静默跳过、
日志里一个字都不提（见 ``missing_mods`` 模块说明）。12-08 用户两个 Mod 重新订阅、重启 Steam 后仍加载失败，
日志包里没有清单，看不出 Steam 那边是没订阅、没下载完还是没登记，所以把这部分状态写进日志包。
订阅只写账号个数，不写 Steam AccountID。
"""

from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass
from pathlib import Path

from dstools.features.mod.workshop_acf import AcfSections, WorkshopAcfError, read_acf_sections, workshop_acf_path

# 只认顶格的 name：缩进的多半是表里或函数里的局部字段（实测有 Mod 在表里写 name = "Title"）
_NAME_RE = re.compile(r'^name\s*=\s*"((?:\\.|[^"\\])*)"', re.MULTILINE)
# manifest 摘要里每类最多列出的 ID 数，完整列表在 mod_registry.txt
_SUMMARY_MAX_IDS = 10


@dataclass(frozen=True)
class ModRegistryRow:
    workshop_id: str
    name: str
    shards: tuple[str, ...]
    content: str  # "V2" / "V1" / ""（内容目录没有可加载的文件）
    server_copy: bool  # 专服 mods/workshop-<id> 有副本：按 MODS_ROOT 兜底加载，与清单无关
    installed: dict[str, str] | None  # 清单 WorkshopItemsInstalled 条目，没登记为 None
    details: dict[str, str] | None  # 清单 WorkshopItemDetails 条目

    @property
    def verdict(self) -> str:
        if self.server_copy:
            return "专服 mods 目录有副本，按副本加载"
        if not self.content:
            return "没下载，专服会跳过"
        if self.installed is None:
            return "未登记，专服会跳过"
        return "正常"

    @property
    def problem(self) -> bool:
        return self.verdict.endswith("专服会跳过")


def _content_kind(folder: Path) -> str:
    try:
        if (folder / "modinfo.lua").is_file():
            return "V2"
        if any(p.is_file() for p in folder.glob("*_legacy.bin")):
            return "V1"
    except OSError:
        pass
    return ""


def _modinfo_name(folder: Path) -> str:
    """modinfo.lua 里字面量写的名称；按语言动态拼的名称读不出来，留空即可（只为方便人看）。"""
    try:
        with (folder / "modinfo.lua").open("r", encoding="utf-8", errors="replace") as stream:
            match = _NAME_RE.search(stream.read(64 * 1024))
    except OSError:
        return ""
    return match.group(1).strip() if match else ""


def _fmt_time(value: str) -> str:
    if not value.isdigit() or value == "0":
        return "未知"
    try:
        return _dt.datetime.fromtimestamp(int(value)).strftime("%Y-%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return value


def collect_rows(enabled: dict[str, list[str]], content_root: Path, server_mods_root: Path | None,
                 acf: AcfSections | None) -> list[ModRegistryRow]:
    """``enabled`` 为 {纯数字 ID: [启用它的世界]}；有问题的排前面，其余按 ID。"""
    rows = []
    for wid, shards in enabled.items():
        folder = content_root / wid
        copy = server_mods_root / f"workshop-{wid}" if server_mods_root is not None else None
        server_copy = copy is not None and (copy / "modinfo.lua").is_file()
        name = _modinfo_name(folder) or (_modinfo_name(copy) if server_copy else "")
        rows.append(ModRegistryRow(
            wid, name, tuple(shards), _content_kind(folder), server_copy,
            acf.installed.get(wid) if acf else None, acf.details.get(wid) if acf else None))
    rows.sort(key=lambda r: (not r.problem, int(r.workshop_id)))
    return rows


def _row_line(row: ModRegistryRow, steamcmd: bool) -> str:
    name = f"（{row.name}）" if row.name else ""
    parts = [f"workshop-{row.workshop_id}{name}", f"世界={'、'.join(row.shards)}",
             f"文件={row.content or '无'}"]
    if row.installed is not None:
        parts.append(f"登记=是（{row.installed.get('size', '?')} 字节，版本 {_fmt_time(row.installed.get('timeupdated', ''))}）")
    else:
        parts.append("登记=否")
    if not steamcmd:  # SteamCMD 的清单不记 subscribedby（实测），写了也没意义
        subscribers = (row.details or {}).get("subscribedby", "")
        count = len([s for s in subscribers.split(",") if s.strip()])
        parts.append(f"订阅={count} 个账号" if count else ("订阅=无（详情里没有订阅者）" if row.details else "订阅=清单无记录"))
    latest = (row.details or {}).get("latest_timeupdated", "")
    current = (row.installed or {}).get("timeupdated", "")
    if latest.isdigit() and current.isdigit() and int(latest) > int(current):
        parts.append(f"有新版本 {_fmt_time(latest)} 未下载")
    if row.server_copy:
        parts.append("专服副本=有")
    return " | ".join(parts) + f" → {row.verdict}"


def build_report(enabled: dict[str, list[str]], ugc_directory: Path | None, server_mods_root: Path | None,
                 *, steamcmd: bool = False, other_libraries=()) -> tuple[str, str]:
    """返回 (manifest 摘要一行, mod_registry.txt 全文)。"""
    header = ["Steam 工坊登记状态", "",
              "专服带 -ugc_directory 时只加载清单 WorkshopItemsInstalled 里登记过的 Mod；文件在但没登记的会被"
              "静默跳过，服务器日志里一个字都不提。订阅只写账号个数，不写 Steam 账号 ID。", ""]
    if not enabled:
        return "Steam 工坊登记：存档没有启用工坊 Mod", "\n".join(header + ["存档没有启用工坊 Mod。"]) + "\n"
    if ugc_directory is None:
        return ("Steam 工坊登记：未找到工坊目录（专服不带 -ugc_directory，Mod 走专服自己的下载）",
                "\n".join(header + ["未找到工坊目录，专服不带 -ugc_directory 启动，不按清单判断。"]) + "\n")
    content_root = Path(ugc_directory) / "content" / "322330"
    acf_path = workshop_acf_path(content_root)
    header.append(f"工坊目录：{ugc_directory}" + ("（SteamCMD）" if steamcmd else ""))
    acf: AcfSections | None = None
    try:
        acf = read_acf_sections(acf_path)
        mtime = _dt.datetime.fromtimestamp(acf_path.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
        header.append(f"清单：{acf_path}（修改时间 {mtime}；Steam 运行中可能延后写盘，退出 Steam 时一定写）")
        header.append("清单顶层：" + " ".join(f"{k}={acf.top.get(k, '?')}" for k in ("NeedsUpdate", "NeedsDownload"))
                      + f"，已登记 {len(acf.installed)} 个、详情 {len(acf.details)} 个")
    except FileNotFoundError:
        header.append(f"清单：{acf_path} 不存在")
    except (OSError, WorkshopAcfError) as exc:
        header.append(f"清单：{acf_path} 读取失败（{exc}）")
    others = [str(p) for p in other_libraries]
    header.append("其他含饥荒工坊内容的 Steam 库：" + ("、".join(others) if others else "无"))
    header += ["", "格式：ID（名称） | 启用世界 | 内容目录 | 清单登记 | 订阅 | 结论", ""]

    rows = collect_rows(enabled, content_root, server_mods_root, acf)
    text = "\n".join(header + [_row_line(r, steamcmd) for r in rows]) + "\n"
    if acf is None:
        return f"Steam 工坊登记：清单读不到，无法判断（启用 {len(rows)} 个），详见 mod_registry.txt", text
    unregistered = [f"workshop-{r.workshop_id}" for r in rows if r.verdict.startswith("未登记")]
    missing = [f"workshop-{r.workshop_id}" for r in rows if r.verdict.startswith("没下载")]

    def listed(ids: list[str]) -> str:
        if not ids:
            return ""
        more = "等" if len(ids) > _SUMMARY_MAX_IDS else ""
        return f"（{'、'.join(ids[:_SUMMARY_MAX_IDS])}{more}）"

    summary = (f"Steam 工坊登记：启用 {len(rows)} 个，未登记 {len(unregistered)} 个{listed(unregistered)}，"
               f"没下载 {len(missing)} 个{listed(missing)}")
    return summary + "；详见 mod_registry.txt", text
