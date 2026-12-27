"""本地存档的日志诊断：整份日志扫描与游戏客户端正在开的存档的实时监视。"""

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _harness import run  # noqa: E402

from dstools.features.local_service.local_save_diagnostics import (
    LocalSaveWatcher, parse_launch_args, running_inside_client, scan_shard_log,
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


def _clusters(root: Path, names):
    """Klei 根目录/<账号 ID>/<存档>/Master 的本地存档。"""
    clusters = []
    for name in names:
        path = root / "280257116" / name
        (path / "Master").mkdir(parents=True)
        clusters.append(Cluster(name, path, source=SaveSource.LOCAL, shards=[Shard("Master", path / "Master")]))
    return clusters


def _append(path: Path, lines, mode="a") -> None:
    with path.open(mode, encoding="utf-8", newline="\n") as stream:
        stream.write("".join(line + "\n" for line in lines))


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
        clusters = _clusters(Path(tmp), ("Cluster_1", "Cluster_2"))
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


def test_live_watch_world_inside_client() -> None:
    """不带洞穴的存档：世界跑在客户端进程里，日志在 Klei 根目录的 client_log.txt（2026-12-27 真机日志的形态）。"""
    client = (7596, 1, "dontstarve_steam_x64.exe")
    session = "1641593A891FA202"
    run_lines = [
        "[00:01:00]: About to start a server with the following settings:",
        "[00:01:00]:   Dedicated: false",
        "[00:01:00]: lua_close took 0.17 seconds",
        "[00:01:00]: cGame::StartPlaying",  # 开服时的重新加载，不是回主菜单
        "[00:01:03]: modoverrides.lua enabling workshop-123\t",
        "[00:01:03]: modoverrides.lua enabling workshop-456\t",
        "[00:01:04]: Loading mod: workshop-123 (Show Me (中文)) Version:1.0",
        f"[00:01:07]: Loading world: session/{session}/0000000089",
    ]
    ready = [f"[00:01:26]: Telling Client our new session identifier: {session}"]
    back_to_menu = ["[00:04:39]: Removing server from lobby", "[00:04:40]: cGame::StartPlaying"]
    error = ["[00:02:00]: [string \"../mods/workshop-123/modmain.lua\"]:7: attempt to index a nil value",
             "LUA ERROR stack traceback:", "    ../mods/workshop-123/modmain.lua:7 in (local) fn"]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "DoNotStarveTogether"
        clusters = _clusters(root, ("Cluster_5", "Cluster_6"))
        (clusters[0].path / "Master" / "save" / "session" / session).mkdir(parents=True)
        log = root / "client_log.txt"
        # DSTCamp 启动前这个客户端已开过一次、带错误回了主菜单：不接上、不报旧问题
        _append(log, ["[00:00:00]: System Memory:", "[00:00:02]: cGame::StartPlaying"]
                + run_lines + ready + error + back_to_menu, "w")
        watcher = LocalSaveWatcher()

        def step(processes=(client,)):
            return [(e.kind, e.cluster.name, e) for e in watcher.step(clusters, list(processes))]

        def kinds(events):
            return [(kind, name) for kind, name, _e in events]

        assert step() == [] and not watcher.watching
        # 再开：按会话 ID 认出存档，先带上已有日志再报开始运行
        _append(log, run_lines)
        events = step()
        assert kinds(events) == [("attached", "Cluster_5"), ("started", "Cluster_5")]
        assert events[0][2].lines[-1] == run_lines[-1] and events[0][2].run.shard_name == "Master"
        assert events[0][2].log_key.startswith(str(clusters[0].path))
        _append(log, ready)
        events = step()
        assert kinds(events) == [("lines", "Cluster_5"), ("finding", "Cluster_5")]
        assert events[1][2].run.failed_mods == ("workshop-456",)
        _append(log, error)
        events = step()
        assert kinds(events) == [("lines", "Cluster_5"), ("finding", "Cluster_5")]
        assert events[1][2].run.report.category == "mod_conflict"
        # 回主菜单：不再监视
        _append(log, back_to_menu)
        assert kinds(step()) == [("lines", "Cluster_5"), ("detached", "Cluster_5")]
        assert not watcher.watching and step() == []
        # 客户端退出后重开、轮换出新日志：开新世界（还没有会话文件夹）按刚改写的 cluster.ini 认存档
        assert step(()) == []
        (clusters[1].path / "cluster.ini").write_text("[GAMEPLAY]\n", encoding="utf-8")
        _append(log, ["[00:00:00]: System Memory: new"] + run_lines[:2], "w")
        assert kinds(step()) == [("attached", "Cluster_6"), ("started", "Cluster_6")]
        # 客户端退出：结束这次运行
        assert kinds(step(())) == [("detached", "Cluster_6")]
        # 带错误的旧日志还没轮换、新客户端进程已出现：不当成新内容
        _append(log, ["[00:00:00]: System Memory: old"] + run_lines + ready + error, "w")
        watcher = LocalSaveWatcher()
        assert step(()) == [] and step() == []
        # 复制出来的存档会话 ID 相同：取 cluster.ini 刚被游戏改写的
        (clusters[1].path / "Master" / "save" / "session" / session).mkdir(parents=True)
        for age, cluster in zip((100, 0), clusters):
            (cluster.path / "cluster.ini").write_text("[GAMEPLAY]\n", encoding="utf-8")
            os.utime(cluster.path / "cluster.ini", (time.time() - age,) * 2)
        _append(log, ["[00:00:00]: System Memory: newer"] + run_lines, "w")
        assert kinds(step()) == [("attached", "Cluster_6"), ("started", "Cluster_6")]


def test_save_open_inside_client_counts_as_running() -> None:
    """不带洞穴的存档没有专服进程，改动前的检测要能从客户端日志认出它正开着。"""
    start = ["[00:01:00]: About to start a server with the following settings:", "[00:01:00]:   Dedicated: false",
             "[00:01:00]: cGame::StartPlaying"]
    session = "1641593A891FA202"
    loading = [f"[00:01:07]: Loading world: session/{session}/0000000089"]
    with tempfile.TemporaryDirectory() as tmp:
        clusters = _clusters(Path(tmp), ("Cluster_1", "Cluster_2"))
        for age, cluster in zip((100, 0), clusters):
            ini = cluster.path / "cluster.ini"
            ini.write_text("[GAMEPLAY]\n", encoding="utf-8")
            os.utime(ini, (time.time() - age,) * 2)
        log = Path(tmp) / "client_log.txt"

        def running():
            return [running_inside_client(cluster) for cluster in clusters]

        assert running() == [False, False]  # 没有日志
        _append(log, ["[00:00:00]: System Memory:"] + start, "w")
        assert running() == [False, True]  # 还没读到会话 ID：按刚改写的 cluster.ini
        (clusters[0].path / "Master" / "save" / "session" / session).mkdir(parents=True)
        _append(log, loading)
        assert running() == [True, False]  # 按会话 ID
        _append(log, ["[00:04:39]: Removing server from lobby"])
        assert running() == [False, False]  # 回到主菜单


if __name__ == "__main__":
    run(globals())
