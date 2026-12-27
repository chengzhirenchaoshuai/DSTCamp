"""本地存档的日志诊断：最近一次运行（离线）与游戏客户端正在开的存档（实时）。"""

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _harness import run  # noqa: E402

from dstools.features.local_service.local_save_diagnostics import (
    LocalSaveWatcher, parse_launch_args, scan_shard_log,
)
from dstools.models import Cluster, SaveSource, Shard

# 2026-12-03 真机本地存档日志的形态（路径里的反斜杠在日志中成对出现；这里另加了带空格的目录）
_HEAD = [
    "[00:00:00]: Current time: Thu Dec 03 22:58:18 2026",
    "[00:00:00]: Command Line Arguments: -monitor_parent_process 7596 -persistent_storage_root APP:Klei/ "
    "-conf_dir DoNotStarveTogether -cluster Cluster_4 -ownerdir 280257116 "
    "-ugc_directory F:\\\\My Games\\\\steamapps\\\\workshop -shard Master -token pds-g^KU_x ",
    "[00:00:03]: modoverrides.lua enabling workshop-123\t",
    "[00:00:03]: modoverrides.lua enabling workshop-456\t",
    "[00:00:04]: Loading mod: workshop-123 (Show Me (中文)) Version:1.0",
    "[00:01:18]: About to start a server with the following settings:",
    "[00:02:59]: Telling Client our new session identifier: 45980EE0D2E20F46",
]
_SHUTDOWN = ["[00:16:18]: HttpClient2 discarded 0 callbacks.", "[00:16:18]: Shutting down"]


def _scan(lines):
    return scan_shard_log("Master", Path("server_log.txt"), lines, is_master=True)


def test_local_save_log_diagnosis() -> None:
    args = parse_launch_args(_HEAD)
    assert args["cluster"] == "Cluster_4" and args["shard"] == "Master"
    assert args["ugc_directory"] == "F:\\My Games\\steamapps\\workshop"
    assert "token" not in args

    clean = _scan(_HEAD + _SHUTDOWN)
    assert clean.world_ready and clean.ended_normally and clean.report is None
    assert clean.started_at == "Thu Dec 03 22:58:18 2026"
    # 启用了却没加载上的 Mod 在世界就绪后列出
    assert clean.failed_mods == ("workshop-456",)
    assert clean.mod_names == {"123": "Show Me (中文)"}

    crashed = _scan(_HEAD + [
        "[00:05:00]: [string \"../mods/workshop-123/modmain.lua\"]:7: attempt to index a nil value",
        "LUA ERROR stack traceback:",
        "    ../mods/workshop-123/modmain.lua:7 in (local) fn",
    ])
    assert not crashed.ended_normally
    assert crashed.report is not None and crashed.report.category == "mod_conflict"
    assert crashed.report.related_mods == ("workshop-123",)

    # 客户端临时令牌的冲突、没有退出码时的"原因不明"都不报
    conflict = _scan(_HEAD + ["[Http] Curl failed[1] with HTTP_500. Response: E_ROWID_EXIST",
                              "[Error] Master Server Broadcast Error: E_ROWID_EXIST"] + _SHUTDOWN)
    assert conflict.report is None
    starting = _scan(_HEAD[:4])
    assert not starting.world_ready and not starting.ended_normally and starting.report is None


def test_live_watch_client_hosted_save() -> None:
    client = (7596, 1, "dontstarve_steam_x64.exe")  # 与日志头里的 -monitor_parent_process 一致
    server = (200, 7596, "dontstarve_dedicated_server_nullrenderer_x64.exe")
    error = ["[00:05:00]: [string \"../mods/workshop-123/modmain.lua\"]:7: attempt to index a nil value",
             "LUA ERROR stack traceback:", "    ../mods/workshop-123/modmain.lua:7 in (local) fn"]
    with tempfile.TemporaryDirectory() as tmp:
        clusters = []
        for name in ("Cluster_1", "Cluster_2"):
            (Path(tmp) / name / "Master").mkdir(parents=True)
            clusters.append(Cluster(name, Path(tmp) / name, source=SaveSource.LOCAL,
                                    shards=[Shard("Master", Path(tmp) / name / "Master")]))
        old_log = clusters[0].path / "Master" / "server_log.txt"
        log = clusters[1].path / "Master" / "server_log.txt"

        def write(path, lines, mode="w"):
            with path.open(mode, encoding="utf-8", newline="\n") as stream:
                stream.write("".join(line + "\n" for line in lines))

        # 同一个客户端之前开过、已带错误正常关掉的存档：不再报旧问题
        write(old_log, _HEAD + error + _SHUTDOWN)
        os.utime(old_log, (time.time() - 100, time.time() - 100))
        write(log, _HEAD[:6])
        watcher = LocalSaveWatcher()

        def step(processes=(client, server)):
            return [(e.kind, e.cluster.name, e) for e in watcher.step(clusters, list(processes))]

        def kinds(events):
            return [(kind, name) for kind, name, _e in events]

        events = step()
        # 旧存档不接上；正在开的先带上已有日志，再报开始运行
        assert kinds(events) == [("attached", "Cluster_2"), ("started", "Cluster_2")]
        assert events[0][2].lines[-1] == _HEAD[5]
        write(log, _HEAD[6:], "a")
        events = step()
        assert kinds(events) == [("lines", "Cluster_2"), ("finding", "Cluster_2")]
        assert events[0][2].lines == tuple(_HEAD[6:])
        assert (events[1][2].run.failed_mods, events[1][2].run.report) == (("workshop-456",), None)
        write(log, error, "a")
        events = step()
        assert kinds(events) == [("lines", "Cluster_2"), ("finding", "Cluster_2")]
        finding = events[1][2].run
        assert finding.report.category == "mod_conflict"
        assert finding.mod_display["workshop-123"].endswith(("（Show Me (中文)）", "(Show Me (中文))"))
        write(log, error, "a")
        assert kinds(step()) == [("lines", "Cluster_2")]  # 每次运行只报一次
        assert step() == []  # 没有新内容时什么都不发
        # 回主菜单后重开：新日志原地重写
        write(log, ["[00:00:00]: Current time: Fri Dec 04 10:00:00 2026"] + _HEAD[1:4])
        events = step()
        assert kinds(events) == [("started", "Cluster_2"), ("lines", "Cluster_2")] and events[0][2].restart
        # 专服退出（客户端没有专服子进程了）：不再监视，没有明确错误时不报
        assert kinds(step((client,))) == [("detached", "Cluster_2")]
        assert step((client,)) == []

if __name__ == "__main__":
    run(globals())
