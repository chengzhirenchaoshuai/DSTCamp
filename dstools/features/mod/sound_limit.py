"""统计 Mod 音效占用，判断会不会超过游戏音频程序（FMOD Ex 4.44）的上限（只读，不依赖界面）。

2026-12-03 实测（游戏 765779，单独加载 FMOD 与真游戏各测过）：
* 音效文件（.fev）：128 个正常，加载第 129 个时客户端以 0xC0000374 闪退，与具体是哪个文件无关；
* 音效种数：8191 种正常，到 8192 种时新文件被拒绝，日志出现 FMOD_FULL_MARKER，之后不一定闪退；
* 只放在 Mod 目录里、没有登记的 .fev 不占名额，同一份音效重复加载也不占名额。
专服不加载音效，所以崩的是玩家的客户端，服务器日志里没有报错。

Mod 登记了哪些文件只能看 Lua 文本：文件名出现在 Lua 里的算"确定会用"，找不到的（没登记、名字是拼出来的、
代码加密）算"不确定"，所以结果是一个范围；有开服时读到的登记清单（sound_registry）时按清单算，不再估。
玩家自己另开的客户端 Mod 不在统计内。
"""

from __future__ import annotations

import hashlib
import os
import re
import struct
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from dstools.features.mod.duplicates import _strip_comments_fast
from dstools.features.mod.legacy_v1 import is_legacy_read_cache_path

MAX_FILES = 128
MAX_EVENTS = 8191
# 提醒线：留出的余量，不是实测界线
NEAR_FILES = 121
NEAR_EVENTS = 7900

FMOD_FULL_MARKER = "FMOD Error: Not enough memory or resources"

# .fev 头部 OBCT 计数表里，这两项相加等于 FMOD 报告的音效种数（298 个文件核对，294 个相等，
# 其余 4 个是被裁剪过的官方音效，表里的数偏大），所以只当上限用
_EVENT_FIELDS = (10, 11)
_OBCT_SCAN_BYTES = 256

_NOT_REQUIRED = re.compile(r"\ball_clients_require_mod\s*=\s*(true|false)\b")


@dataclass(frozen=True)
class SoundFile:
    name: str  # 小写文件名
    digest: str
    events: int | None  # 读不出为 None


@dataclass(frozen=True)
class ModSounds:
    mod_id: str
    certain: int  # 文件名出现在 Lua 里
    total: int


@dataclass(frozen=True)
class SoundReport:
    base_files: int
    base_events: int
    min_files: int  # 含游戏自带
    max_files: int
    max_events: int
    mods: tuple[ModSounds, ...] = ()  # 按文件数从多到少
    uncounted: tuple[str, ...] = ()  # 没下载或读不到文件的 Mod
    unreadable_files: int = 0  # 读不出音效种数的文件
    measured: bool = False  # 用了开服时读到的登记清单

    def files_text(self, dash: str) -> str:
        """数量确定时只写一个数，否则写范围。"""
        if self.min_files == self.max_files:
            return str(self.max_files)
        return f"{self.min_files}{dash}{self.max_files}"

    @property
    def files_over(self) -> bool:
        """确定会用的就已超过上限：玩家很可能闪退。"""
        return self.min_files > MAX_FILES

    @property
    def files_maybe_over(self) -> bool:
        return not self.files_over and self.max_files > MAX_FILES

    @property
    def files_near(self) -> bool:
        return NEAR_FILES <= self.max_files <= MAX_FILES

    @property
    def events_over(self) -> bool:
        return self.max_events > MAX_EVENTS

    @property
    def events_near(self) -> bool:
        return NEAR_EVENTS <= self.max_events <= MAX_EVENTS

    def __bool__(self) -> bool:
        """是否需要提醒。"""
        return self.max_files >= NEAR_FILES or self.max_events >= NEAR_EVENTS


def parse_event_count(data: bytes) -> int | None:
    """从 .fev 内容读音效种数；不是 FEV 或结构不认识返回 None。"""
    if data[:4] != b"RIFF" or data[8:12] != b"FEV ":
        return None
    pos = data.find(b"OBCT", 0, _OBCT_SCAN_BYTES)
    if pos < 0 or pos + 12 > len(data):
        return None
    count = struct.unpack_from("<I", data, pos + 8)[0]
    if not 0 < count <= 256 or pos + 12 + 8 * count > len(data):
        return None
    table = dict(struct.unpack_from("<II", data, pos + 12 + 8 * i) for i in range(count))
    if not any(key in table for key in _EVENT_FIELDS):
        return None
    return sum(table.get(key, 0) for key in _EVENT_FIELDS)


def _read_sound(path: Path) -> SoundFile | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    return SoundFile(path.name.lower(), hashlib.sha1(data).hexdigest(), parse_event_count(data))


def read_base_sounds(install_dir: Path | None) -> list[SoundFile]:
    """游戏自带的音效文件（客户端和独立专服目录里都有）；读不到返回空列表。"""
    if install_dir is None:
        return []
    paths = sorted((Path(install_dir) / "data" / "sound").glob("*.fev"))
    return [sound for path in paths if (sound := _read_sound(path)) is not None]


@dataclass
class _ModScan:
    sounds: list[tuple[SoundFile, bool]] = field(default_factory=list)  # (文件, 是否确定会用)
    readable: bool = True


def _required_by_clients(folder: Path) -> bool:
    """modinfo 明确写了 all_clients_require_mod = false（且没有写成 true 的分支）时，玩家进服不会加载它。"""
    try:
        text = (folder / "modinfo.lua").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return True
    values = set(_NOT_REQUIRED.findall(_strip_comments_fast(text)))
    return values != {"false"}


def _scan_mod(folder: Path) -> _ModScan:
    scan = _ModScan()
    fev_paths: list[Path] = []
    lua_paths: list[Path] = []
    try:
        for dirpath, _dirnames, filenames in os.walk(folder):
            for filename in filenames:
                lower = filename.lower()
                if lower.endswith(".fev"):
                    fev_paths.append(Path(dirpath) / filename)
                elif lower.endswith(".lua"):
                    lua_paths.append(Path(dirpath) / filename)
    except OSError:
        scan.readable = False
        return scan
    if not fev_paths or not _required_by_clients(folder):
        return scan
    texts = []
    for path in lua_paths:
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if b".fev" in data.lower():
            texts.append(_strip_comments_fast(data.decode("utf-8", errors="replace")).lower())
    lua = "\n".join(texts)
    for path in sorted(fev_paths):
        sound = _read_sound(path)
        if sound is None:
            scan.readable = False
            continue
        # 前一个字符不是文件名的一部分，免得 ab.fev 被当成 b.fev
        used = re.search(rf"(?<![\w.\-]){re.escape(sound.name)}", lua) is not None
        scan.sounds.append((sound, used))
    return scan


def analyze(base: list[SoundFile], mods: dict[str, Path | None],
            registered: dict[str, set[str]] | None = None) -> SoundReport | None:
    """mods 为 {Mod 键: 目录}，只传同时启用的；游戏自带音效读不到时无从判断，返回 None。

    registered 是开服时读到的 {去前缀的 Mod: 登记的文件名}；不在其中的 Mod（没加载成功等）仍按估算。"""
    if not base:
        return None
    digests = {sound.digest for sound in base}
    names = {sound.name for sound in base}  # 工程名一般等于文件名，同名的第二份会被拒绝、不占名额
    min_names = set(names)
    base_events = sum(sound.events or 0 for sound in base)
    max_files, max_events = len(base), base_events
    unreadable = sum(sound.events is None for sound in base)
    counted: list[ModSounds] = []
    uncounted: list[str] = []
    for mod_id, folder in mods.items():
        if folder is None or is_legacy_read_cache_path(folder) or not Path(folder).is_dir():
            uncounted.append(mod_id)  # 旧格式包的读取缓存只有 modinfo，数不了音效
            continue
        scan = _scan_mod(Path(folder))
        if not scan.readable:
            uncounted.append(mod_id)
        known = (registered or {}).get(str(mod_id).removeprefix("workshop-"))
        if known is not None:  # 没登记的文件不会加载，直接排除
            scan.sounds = [(sound, True) for sound, _used in scan.sounds if sound.name in known]
        for sound, used in scan.sounds:
            if used:
                min_names.add(sound.name)
            if sound.digest in digests:
                continue
            digests.add(sound.digest)
            max_files += 1
            if sound.events is None:
                unreadable += 1
            else:
                max_events += sound.events
        if scan.sounds:
            counted.append(ModSounds(mod_id, sum(used for _s, used in scan.sounds), len(scan.sounds)))
    counted.sort(key=lambda item: (-item.total, item.mod_id))
    return SoundReport(len(base), base_events, min(len(min_names), max_files), max_files, max_events,
                       tuple(counted), tuple(uncounted), unreadable, bool(registered))


def resolve_mod_folders(mod_ids, content_root: Path | None, mods_root: Path | None) -> dict[str, Path | None]:
    """去掉 workshop- 前缀的启用项 → 实际目录，找不到为 None（与 missing_mods 的查找位置相同）。"""
    result: dict[str, Path | None] = {}
    for raw in mod_ids:
        mod_id = str(raw).strip()
        if not mod_id:
            continue
        candidates = []
        if mods_root is not None:
            candidates.append(Path(mods_root) / (f"workshop-{mod_id}" if mod_id.isdigit() else mod_id))
        if content_root is not None and mod_id.isdigit():
            candidates.append(Path(content_root) / mod_id)
        result[mod_id] = next((path for path in candidates if (path / "modinfo.lua").is_file()), None)
    return result


_CRASH_QUERY = ("*[System[Provider[@Name='Application Error'] and (EventID=1000) and "
                "TimeCreated[timediff(@SystemTime) <= {ms}]]]")


def _is_heap_crash(event_xml: str) -> bool:
    text = event_xml.lower()
    return "dontstarve" in text and "dedicated_server" not in text and "c0000374" in text


def recent_client_heap_crashes(days: int = 3) -> int | None:
    """本机最近几天客户端以 0xC0000374 崩溃的次数（Windows 应用程序日志）；读不到返回 None。"""
    try:
        done = subprocess.run(
            ["wevtutil", "qe", "Application", "/q:" + _CRASH_QUERY.format(ms=days * 86400000),
             "/f:xml", "/rd:true", "/c:200"],
            capture_output=True, timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    text = done.stdout.decode("utf-8", errors="replace")
    return sum(_is_heap_crash(part) for part in text.split("</Event>"))


def log_bundle_lines(report: SoundReport | None, heap_crashes: int | None) -> list[str]:
    """写进日志包 manifest 的音效统计与判断（日志包固定用中文，与其余各行一致）。"""
    if report is None:
        return ["Mod 音效：没读到游戏自带音效，未统计"]
    lines = [f"Mod 音效：文件 {report.files_text('～')} 个（上限 {MAX_FILES}，含游戏自带 "
             f"{report.base_files}），种数最多 {report.max_events}（上限 {MAX_EVENTS}，含自带 {report.base_events}）；"
             "不含玩家自己另开的客户端 Mod；" + ("按上次开服读到的登记清单" if report.measured else "按文件估算")]
    if report.mods:
        lines.append("  各 Mod 音效文件数：" + "、".join(f"{m.mod_id}={m.total}" for m in report.mods))
    if report.uncounted:
        lines.append(f"  未统计的 Mod：{'、'.join(report.uncounted)}")
    if report.unreadable_files:
        lines.append(f"  有 {report.unreadable_files} 个音效文件读不出种数")
    crashes = "读取失败" if heap_crashes is None else f"{heap_crashes} 次"
    lines.append(f"  本机客户端最近 3 天 0xC0000374 闪退：{crashes}")
    # 只看错误码不够，别的内存问题也会报它
    if heap_crashes and report.files_over:
        lines.append("  判断：闪退很可能是音效文件过多")
    elif heap_crashes and report.files_maybe_over:
        lines.append("  判断：闪退可能是音效文件过多（有文件不确定是否加载）")
    return lines


# 「放开音效文件上限」模组（FmodLimit，工坊 3850992122）的输出：print("[fmod_limit]", 消息)，参数间是制表符。
# 每次重载 Mod 都会再输出一遍（第二遍是「之前已放开」），按最后一次算。
_FMOD_LIMIT_RE = re.compile(r"\[fmod_limit\]\s+(.+)")
_FMOD_LIMIT_DONE = ("已放开", "之前已放开")
FMOD_LIMIT_EVENTS = 16383  # 该模组开启 8192 选项后的上限
# 「音效包按需加载」模组（工坊 3845878957）把用不到的 .fev 推迟加载，每推迟一个 Mod 输出一行
_SBSND_DEFER = "[SBSnd] 推迟 "


def _fmod_limit_state(text: str) -> tuple[str | None, str | None, bool, str | None]:
    """(128 状态, 未生效原因, 8192 是否已放开, 最后一次音效统计)；没有该模组的输出时 128 状态与原因都是 None。"""
    files_state = reason = stats = None
    events_lifted = False
    for match in _FMOD_LIMIT_RE.finditer(text):
        message = match.group(1).strip()
        if message.startswith("未生效："):  # 整个模组没生效（没有 LuaJIT 等）
            files_state, reason = "failed", message.removeprefix("未生效：").strip()
        elif message.startswith("128 个音效文件 "):
            rest = message.removeprefix("128 个音效文件 ").strip()
            if rest.startswith(_FMOD_LIMIT_DONE):  # 旧版写成「之前已放开（通常是原生插件改的）」
                files_state, reason = "lifted", None
            else:
                files_state, reason = "failed", rest.removeprefix("未生效：").strip()
        elif message.startswith("8192 种音效 "):
            events_lifted = message.removeprefix("8192 种音效 ").startswith(_FMOD_LIMIT_DONE)
        elif message.startswith("当前音效 "):
            stats = message
    return files_state, reason, events_lifted, stats


def client_sound_lines(client_logs: list[tuple[str, str]]) -> list[str]:
    """客户端日志 [(包内路径, 内容)] 里与音效上限有关的情况，各写一行：FMOD 满额报错、
    FmodLimit 是否生效、音效包按需加载推迟了多少个 Mod。日志只截了末尾，开头的输出可能不在里面，没找到不代表没装。"""
    lines = []
    for name, text in client_logs:
        files_state, reason, events_lifted, stats = _fmod_limit_state(text)
        if files_state == "lifted":
            line = (f"{name}：已用「放开音效文件上限」模组（FmodLimit）放开 {MAX_FILES} 个音效文件上限，"
                    "这台电脑的闪退不是音效文件数造成的（其他玩家没装仍会闪退）")
            line += f"；8192 种音效上限已放开到 {FMOD_LIMIT_EVENTS}" if events_lifted else "；8192 种音效上限未放开"
            lines.append(line + (f"；进世界时{stats}" if stats else ""))
        elif files_state == "failed":
            lines.append(f"{name}：装了「放开音效文件上限」模组（FmodLimit）但没生效（{reason}），"
                         f"超过 {MAX_FILES} 个音效文件仍会闪退")
        if FMOD_FULL_MARKER in text:
            limit = FMOD_LIMIT_EVENTS if events_lifted else MAX_EVENTS
            lines.append(f"{name}：有 FMOD 满额报错（{FMOD_FULL_MARKER}），很可能是音效种数超过 {limit}")
        deferred = text.count(_SBSND_DEFER)
        if deferred:
            lines.append(f"{name}：「音效包按需加载」模组推迟了 {deferred} 次 Mod 音效包，"
                         "实际加载的音效文件比上面的统计少")
    return lines
