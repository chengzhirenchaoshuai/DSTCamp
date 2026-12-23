"""无人值守：从聊天日志发现 Mod 过期。"""

import tempfile
from pathlib import Path

from _harness import run


def test_mod_warning_tail_and_name_mapping() -> None:
    """按真实日志格式：只返回新写入的完整行；游戏开服截断后从头读；名字对回工坊 ID（名字带括号也行）。"""
    from dstools.features.local_service.mod_outdated_watch import (
        LogTail, parse_mod_loading_name, parse_mod_warning, resolve_outdated,
    )

    warning = ("[12:51:29]: [Mod Warning] Show Me (中文) is out of date and needs to be updated "
               "for new users to be able to join the server.")
    assert parse_mod_warning(warning) == "Show Me (中文)"
    assert parse_mod_warning("[00:10:31]: [Join Announcement] 莫失莫忘") is None
    assert parse_mod_loading_name(
        "[00:00:03]: Loading mod: workshop-2287303119 (Show Me (中文)) Version:0.65.1\t") == (
        "Show Me (中文)", "2287303119")

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "server_chat_log.txt"
        path.write_text("[00:00:01]: [Mod Warning] Old is out of date and needs to be updated\n", encoding="utf-8")
        tail = LogTail(path)
        assert tail.read_new() == [], "开始尾随前的旧内容不算"
        with path.open("a", encoding="utf-8") as stream:
            stream.write(warning + "\n[12:51:30]: 半行")
        assert [parse_mod_warning(line) for line in tail.read_new()] == ["Show Me (中文)"], "没写完的行留到下次"
        path.write_text(warning + "\n", encoding="utf-8")  # 截断重写，比原来短
        assert len(tail.read_new()) == 1

    ids, unknown = resolve_outdated({"Show Me (中文)", "Tips"}, {"Show Me (中文)": "2287303119"})
    assert ids == {"2287303119"} and unknown == {"Tips"}


def test_outdated_by_remote() -> None:
    """空服暂停时专服不报过期：工坊更新时间比开服时加载的版本新才算过期；本地 Mod、仅客户端 Mod 不算。"""
    from dstools.features.local_service.mod_outdated_watch import outdated_by_remote
    from dstools.features.mod.workshop_webapi import RemoteWorkshopItem

    loaded = {111: 1000, 222: 1000, 333: 1000}
    remote = {"111": RemoteWorkshopItem(1500, "新版"), "222": RemoteWorkshopItem(1000, "没变"),
              "333": RemoteWorkshopItem(1500, "仅客户端", client_only=True), "444": RemoteWorkshopItem(1500, "没加载")}
    assert outdated_by_remote(loaded, remote) == {"111": "新版"}


def test_loaded_version_prefers_newer_files() -> None:
    """专服会把开服时的旧清单写回：清单说旧版、文件其实是新下载的，以较新的文件时间为准，不误报过期。"""
    import os

    from dstools.features.local_service.mod_outdated_watch import loaded_version_times

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "111" / "scripts").mkdir(parents=True)
        (root / "111" / "scripts" / "a.lua").write_text("x", encoding="utf-8")
        os.utime(root / "111" / "scripts" / "a.lua", (2000, 2000))
        (root / "222").mkdir()
        (root / "222" / "modinfo.lua").write_text("x", encoding="utf-8")
        os.utime(root / "222" / "modinfo.lua", (500, 500))
        times = loaded_version_times(root, ["workshop-111", "222", "333", "abc"], {111: 1000, 222: 1000})
        assert times == {111: 2000, 222: 1000}, times

        # 更新重启前：本地文件比开服时加载的新才值得重启；都没变新就不重启；有没记下版本的交给原流程
        from dstools.features.local_service.mod_outdated_watch import restart_loads_newer
        assert restart_loads_newer(root, {111: 2000, 222: 1000}, ["111", "222"], {111: 1000, 222: 1000}) is False
        assert restart_loads_newer(root, {111: 1500, 222: 1000}, ["111", "222"], {111: 1000, 222: 1000}) is True
        assert restart_loads_newer(root, {111: 2000}, ["111", "222"], {}) is None


def test_hang_detector() -> None:
    """连续 3 次心跳没回音且超过 5 分钟才判卡死；有回音就清零；检查间隔过长（睡眠唤醒）重新计时；
    从没回应过心跳的进程（心跳在这个环境下不可用）不判卡死。"""
    from dstools.features.local_service.hang_watch import HangDetector, heartbeat_command, parse_heartbeat
    from dstools.features.local_service.player_commands import is_query_output

    assert parse_heartbeat("[00:01:02]: DSTCampH:7") == 7
    assert parse_heartbeat('RemoteCommandInput: "' + heartbeat_command(7) + '"') is None, "命令回显不算回音"
    assert is_query_output("[00:01:02]: DSTCampH:7"), "心跳结果不在控制台显示"

    det = HangDetector(0.0)
    now = 0.0
    hung = False
    while now <= 600 and not hung:
        send, hung = det.check(now)
        if send:
            det.sent(now)
        if now == 120:
            det.replied(119.5)  # 第 2 次心跳有回音
        if not hung:
            now += 10
    assert hung and 119.5 + 300 <= now <= 119.5 + 300 + 70, now

    det = HangDetector(0.0)
    det.replied(0.5)
    for moment in (60.0, 120.0, 180.0):
        det.check(moment)
        det.sent(moment)
    assert not det.check(1000.0)[1], "两次检查隔了很久（电脑睡眠唤醒）不算无响应"

    det = HangDetector(0.0)
    for moment in range(0, 1200, 60):
        send, hung = det.check(float(moment))
        assert not hung, "从没回应过心跳的不判卡死"
        if send:
            det.sent(float(moment))
        det.replied(0.0)
    assert det.unsupported


def test_exit_stopped_shards_kept_only_with_launch_resume() -> None:
    """退出程序时停掉的世界：关着「打开软件时恢复」等同手动停止（开机也不恢复），开着才留到下次恢复。"""
    from dstools.shared import app_settings

    app_settings.set_resume_shard("C:/a", "Master", True)
    app_settings.set_launch_resume_enabled(False)
    app_settings.note_exit_stopped_shards([("C:/a", "Master")])
    assert app_settings.get_resume_shards() == {}
    app_settings.set_resume_shard("C:/a", "Master", True)
    app_settings.set_launch_resume_enabled(True)
    app_settings.note_exit_stopped_shards([("C:/a", "Master")])
    assert app_settings.get_resume_shards() == {"C:/a": ["Master"]}


if __name__ == "__main__":
    run(globals())
