"""Mod 音效上限统计：范围、去重、未统计与提醒级别。"""

import struct
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _harness import run  # noqa: E402

from dstools.features.mod import sound_limit as sl


def _fev(events: int, salt: int = 0) -> bytes:
    """最小的 FEV 头：10 与 11 两项相加为音效种数；salt 让内容互不相同。"""
    table = struct.pack("<I", 3) + struct.pack("<IIIIII", 10, events - events // 3, 11, events // 3, 12, salt)
    body = b"FEV FMT " + struct.pack("<II", 4, 0x450000) + b"LIST" + b"\0\0\0\0PROJOBCT" + struct.pack("<I", len(table)) + table
    return b"RIFF" + struct.pack("<I", len(body)) + body


def _base(count: int, events: int) -> list[sl.SoundFile]:
    return [sl.SoundFile(f"base{i}.fev", f"base{i}", events if i == 0 else 0) for i in range(count)]


def _mod(root: Path, name: str, files: dict[str, bytes], lua: str, modinfo: str = "") -> Path:
    folder = root / name
    (folder / "sound").mkdir(parents=True)
    for filename, data in files.items():
        (folder / "sound" / filename).write_bytes(data)
    (folder / "modmain.lua").write_text(lua, encoding="utf-8")
    (folder / "modinfo.lua").write_text(modinfo, encoding="utf-8")
    return folder


def test_event_count_and_unknown_format():
    assert sl.parse_event_count(_fev(17)) == 17
    assert sl.parse_event_count(b"not a fev") is None
    assert sl.parse_event_count(_fev(17)[:40]) is None


def test_range_dedupe_and_uncounted():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        same = _fev(5, 99)
        a = _mod(root, "a", {"One.fev": _fev(3, 1), "two.fev": _fev(4, 2), "shared.fev": same},
                 'Asset("SOUNDPACKAGE", "sound/one.fev")\n-- "sound/two.fev"\nx = "sound/shared.fev"')
        b = _mod(root, "b", {"copy.fev": same, "e.fev": _fev(2, 3)}, 'x = "sound/one.fev"')
        server_only = _mod(root, "c", {"c.fev": _fev(9, 4)}, '"c.fev"', "all_clients_require_mod = false")
        report = sl.analyze(_base(58, 6027), {"a": a, "b": b, "c": server_only, "gone": None})
        # 注释里的 two、内容重复的 copy、找不到名字的 e：two 与 e 只进上限，copy 不占名额，c 玩家不加载
        assert (report.min_files, report.max_files) == (60, 62), report
        assert report.max_events == 6027 + 3 + 4 + 5 + 2
        assert report.uncounted == ("gone",)
        assert [(m.mod_id, m.certain, m.total) for m in report.mods] == [("a", 2, 3), ("b", 0, 2)]
        assert sl.analyze([], {"a": a}) is None


def test_warning_levels_at_limits():
    def rep(lo, hi, ev=0):
        return sl.SoundReport(58, 6027, lo, hi, ev)

    assert not rep(120, 120) and rep(121, 121).files_near and rep(128, 128).files_near
    assert rep(128, 129).files_maybe_over and not rep(128, 129).files_over
    assert rep(129, 129).files_over and not rep(129, 129).files_maybe_over
    assert not rep(60, 60, 7899) and rep(60, 60, 8191).events_near and not rep(60, 60, 8191).events_over
    assert rep(60, 60, 8192).events_over


def test_crash_judgement_needs_both_code_and_count():
    over, fine = sl.SoundReport(58, 0, 135, 135, 0), sl.SoundReport(58, 0, 119, 119, 0)
    assert any("很可能" in line for line in sl.log_bundle_lines(over, 1))
    assert not any("判断" in line for line in sl.log_bundle_lines(fine, 1) + sl.log_bundle_lines(over, 0))
    logs = [("Client/a.txt", "[00:00:08]: " + sl.FMOD_FULL_MARKER + ". "), ("Client/b.txt", "ok")]
    assert len(sl.sound_error_lines(logs)) == 1
    xml = "<Data>dontstarve_steam_x64.exe</Data><Data>c0000374</Data>"
    assert sl._is_heap_crash(xml) and not sl._is_heap_crash(xml.replace("steam", "dedicated_server"))


run(globals())
