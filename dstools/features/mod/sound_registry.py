"""开服后从主世界读出各 Mod 实际登记的音效文件，记下来供下次开服前统计（见 sound_limit）。

专服不加载音效，但会真正运行 Mod 代码（加密的也会），登记清单留在 ModManager 各 Mod 的 Assets 和预制体的
assets 里，世界就绪后用控制台命令就能读出来（2026-12-03 真机：47 个 Mod 读出 72 个，含 7 个代码里看不到的 Mod）。
只在玩家电脑上登记的音效和玩家自己另开的 Mod 读不到。

记录按"启动那一刻"的指纹保存：各世界 modoverrides.lua 的内容（Mod 列表与设置）加每个 Mod 的 modinfo/modmain
的大小和修改时间。任何一项变了就不再使用，退回估算，等下次开服重新读。
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from dstools.shared.resource_paths import cache_dir

_VERSION = 1
_NONCE_RE = re.compile(r"^[0-9a-f]{4,32}$")


def plain_id(mod_id: str) -> str:
    return str(mod_id).removeprefix("workshop-")


def query_command(nonce: str) -> str:
    """每个启用的 Mod 打印一行（标记、目录名、以 | 分隔的音效路径），没有音效的也打印；最后一行是 END。

    标记由 Lua 拼接（与 player_commands 相同），专服回显命令时不会被误当成结果行。"""
    if not _NONCE_RE.fullmatch(nonce):
        raise ValueError(f"非法的标记：{nonce!r}")
    return (
        f'local m="DSTCamp".."S:{nonce}" '
        "for _,n in ipairs(ModManager.enabledmods) do local o=ModManager:GetMod(n) if o then local r={} "
        'local function S(a) for _,x in pairs(a or {}) do if type(x)=="table" and x.type=="SOUNDPACKAGE" '
        "then r[#r+1]=tostring(x.file) end end end "
        "S(o.Assets) for _,p in pairs(o.Prefabs or {}) do S(p.assets) end "
        'print(m.."\\t"..n.."\\t"..table.concat(r,"|")) end end '
        'print(m.."\\tEND")'
    )


class RegistryReader:
    """跨多批日志行收集 query_command(nonce) 的结果。"""

    def __init__(self, nonce: str):
        self._marker = f"DSTCampS:{nonce}\t"
        self.mods: dict[str, set[str]] = {}  # 去掉 workshop- 前缀的 Mod -> 小写文件名
        self.done = False

    def feed(self, line: str) -> None:
        index = line.find(self._marker)
        if index < 0 or self.done:
            return
        fields = line[index + len(self._marker):].rstrip("\r\n").split("\t")
        if fields[0].strip() == "END":
            self.done = True
        elif len(fields) >= 2:
            paths = [p for p in fields[1].strip().split("|") if p]
            self.mods[plain_id(fields[0])] = {re.split(r"[/\\]", p)[-1].lower() for p in paths}


def fingerprint(cluster_path: Path, folders: dict[str, Path | None]) -> str:
    """Mod 列表、设置、版本的指纹；folders 为 sound_limit.resolve_mod_folders 的结果。"""
    digest = hashlib.sha1()
    for path in sorted(Path(cluster_path).glob("*/modoverrides.lua")):
        digest.update(path.parent.name.encode("utf-8", "replace") + b"\0")
        try:
            digest.update(path.read_bytes())
        except OSError:
            digest.update(b"?")
    for mod_id, folder in sorted(folders.items()):
        digest.update(f"\0{mod_id}".encode("utf-8", "replace"))
        for name in ("modinfo.lua", "modmain.lua"):
            try:
                stat = (Path(folder) / name).stat() if folder is not None else None
            except OSError:
                stat = None
            digest.update(f"\0{(stat.st_size, stat.st_mtime_ns) if stat else None}".encode())
    return digest.hexdigest()


def launch_fingerprint(cluster_path: Path, ugc_directory: str | None, install_dir: Path) -> str | None:
    """启动专服时的指纹；读不出返回 None（这次开服就不记录），不能影响启动。"""
    from dstools.features.mod.manager import load_mod_overrides
    from dstools.features.mod.sound_limit import resolve_mod_folders
    try:
        ids: set[str] = set()
        for path in Path(cluster_path).glob("*/modoverrides.lua"):
            ids.update(entry.workshop_id.replace("workshop-", "")
                       for entry in load_mod_overrides(path).mods.values() if entry.enabled)
        content_root = Path(ugc_directory) / "content" / "322330" if ugc_directory else None
        return fingerprint(cluster_path, resolve_mod_folders(sorted(ids), content_root, Path(install_dir) / "mods"))
    except Exception:  # noqa: BLE001 只影响音效统计的准确度
        return None


def _record_path(cluster_path: Path) -> Path:
    key = hashlib.sha1(str(cluster_path).casefold().encode("utf-8", "replace")).hexdigest()
    return cache_dir("mod_sounds") / f"{key}.json"


def save(cluster_path: Path, stamp: str, mods: dict[str, set[str]]) -> None:
    path = _record_path(cluster_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"version": _VERSION, "fingerprint": stamp, "mods": {k: sorted(v) for k, v in sorted(mods.items())}}
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def load(cluster_path: Path, stamp: str) -> dict[str, set[str]] | None:
    """指纹相符的记录；没有或对不上返回 None。"""
    try:
        data = json.loads(_record_path(cluster_path).read_text(encoding="utf-8"))
        if data["version"] != _VERSION or data["fingerprint"] != stamp:
            return None
        return {str(k): {str(name) for name in v} for k, v in data["mods"].items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
