"""Mod 音效上限统计：范围、去重、未统计与提醒级别。"""

import struct
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _harness import run  # noqa: E402

from dstools.features.local_service.player_commands import is_query_output
from dstools.features.mod import sound_limit as sl
from dstools.features.mod import sound_registry as sr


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


def test_registered_list_replaces_estimate():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        a = _mod(root, "a", {"hidden.fev": _fev(3, 1), "unused.fev": _fev(4, 2)}, "encrypted")
        b = _mod(root, "b", {"b.fev": _fev(5, 3)}, "encrypted")
        report = sl.analyze(_base(58, 6000), {"workshop-1": a, "b": b}, {"1": {"hidden.fev"}})
        # a 按清单算（没登记的排除），b 不在清单里仍是估算
        assert (report.min_files, report.max_files, report.max_events) == (59, 60, 6008) and report.measured


def test_registry_lines_and_fingerprint():
    command = sr.query_command("0a1b2c3d")
    reader = sr.RegistryReader("0a1b2c3d")
    mark = "[00:06:29]: DSTCampS:0a1b2c3d\t"
    lines = [f'[00:06:29]: RemoteCommandInput: "{command}"', mark + "workshop-12\tsound/A.fev|sound/b.fev\t",
             mark + "local mod\t\t", mark.replace("0a1b", "ffff") + "workshop-9\tsound/x.fev"]
    for line in lines + [mark + "END\t"]:
        assert is_query_output(line)
        reader.feed(line)
    assert reader.done and reader.mods == {"12": {"a.fev", "b.fev"}, "local mod": set()}
    with tempfile.TemporaryDirectory() as tmp:
        cluster, mod = Path(tmp) / "C", _mod(Path(tmp), "m", {}, "x")
        overrides = cluster / "Master" / "modoverrides.lua"
        overrides.parent.mkdir(parents=True)
        overrides.write_text("return {}", encoding="utf-8")
        stamp = sr.fingerprint(cluster, {"12": mod})
        sr.save(cluster, stamp, reader.mods)
        assert sr.load(cluster, stamp) == reader.mods
        overrides.write_text("return {1}", encoding="utf-8")  # 设置变了
        changed = sr.fingerprint(cluster, {"12": mod})
        assert changed != stamp and sr.load(cluster, changed) is None
        (mod / "modmain.lua").write_text("updated", encoding="utf-8")  # 版本变了
        assert sr.fingerprint(cluster, {"12": mod}) != changed


def test_warning_levels_at_limits():
    def rep(lo, hi, ev=0):
        return sl.SoundReport(58, 6027, lo, hi, ev)

    assert not rep(120, 120) and rep(121, 121).files_near and rep(128, 128).files_near
    assert rep(128, 129).files_maybe_over and not rep(128, 129).files_over
    assert rep(129, 129).files_over and not rep(129, 129).files_maybe_over
    assert not rep(60, 60, 7899) and rep(60, 60, 8191).events_near and not rep(60, 60, 8191).events_over
    assert rep(60, 60, 8192).events_over
    assert rep(130, 130).files_text("～") == "130" and rep(110, 135).files_text("～") == "110～135"


def test_crash_judgement_needs_both_code_and_count():
    over, fine = sl.SoundReport(58, 0, 135, 135, 0), sl.SoundReport(58, 0, 119, 119, 0)
    assert any("很可能" in line for line in sl.log_bundle_lines(over, 1))
    assert not any("判断" in line for line in sl.log_bundle_lines(fine, 1) + sl.log_bundle_lines(over, 0))
    logs = [("Client/a.txt", "[00:00:08]: " + sl.FMOD_FULL_MARKER + ". "), ("Client/b.txt", "ok")]
    assert len(sl.client_sound_lines(logs)) == 1


def test_client_log_fmod_limit_mods():
    # 行格式取自真机日志（reference/fmod_limit_plugin/ingame8k）；重载 Mod 后第二遍是「之前已放开」
    lifted = ("[00:00:03]: [fmod_limit]\t128 个音效文件 已放开\t\r\n"
              "[00:00:03]: [fmod_limit]\t8192 种音效 已放开（上限 16383，已用 2906 格）\t\r\n"
              "[00:01:10]: [fmod_limit]\t128 个音效文件 之前已放开\t\r\n"
              "[00:02:00]: " + sl.FMOD_FULL_MARKER + "\r\n"
              "[00:00:05]: [SBSnd] 推迟 workshop-1（世界 forest）：a.fev\r\n")
    no_jit = "[00:00:03]: [fmod_limit]\t未生效：拿不到 ffi，需要启用 LuaJIT 模组\t\r\n"
    changed = "[00:00:03]: [fmod_limit]\t128 个音效文件 未生效：第 3 字节不同（应为 7F，实际 90），游戏可能更新过\t\r\n"
    a, full, sbsnd = sl.client_sound_lines([("Client/a.txt", lifted)])
    assert "闪退不是音效文件数造成的" in a and "已放开到 16383" in a
    assert full.endswith("超过 16383") and "推迟了 1 次" in sbsnd
    (b,) = sl.client_sound_lines([("Client/b.txt", no_jit)])
    (c,) = sl.client_sound_lines([("Client/c.txt", changed)])
    assert "没生效（拿不到 ffi" in b and "没生效（第 3 字节不同" in c
    xml = "<Data>dontstarve_steam_x64.exe</Data><Data>c0000374</Data>"
    assert sl._is_heap_crash(xml) and not sl._is_heap_crash(xml.replace("steam", "dedicated_server"))


run(globals())
