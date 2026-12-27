"""本地存档最近一次运行的离线日志诊断。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _harness import run  # noqa: E402

from dstools.features.local_service.local_save_diagnostics import parse_launch_args, scan_shard_log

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


if __name__ == "__main__":
    run(globals())
