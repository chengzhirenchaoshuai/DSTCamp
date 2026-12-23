"""日志包中服务器大日志的折叠与截断；客户端日志包的收录范围。"""

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _harness import run  # noqa: E402

from dstools.features.local_service import log_bundle  # noqa: E402


def test_collapse_repeated_lines_then_keep_head_and_tail() -> None:
    """11-26 用户日志：Mod 同一行连续刷屏 17 万行，折叠后保留第一行、重复次数和最后一次的时间。"""
    spam = "Stale Component Reference: GUID 1, ../mods/workshop-1392778117/scripts/prefabs/items_legion.lua:2662\n"
    lines = ["[00:00:01]: start\n"]
    lines += [f"[00:00:{second:02d}]: {spam}" for second in range(2, 50)]
    lines += ["[00:00:50]: Shutting down"]
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "server_log.txt"
        path.write_text("".join(lines), encoding="utf-8", newline="")
        text = log_bundle._collapse_server_log(path)
        assert text.count("Stale Component") == 1, text
        assert "又连续重复 47 次（最后一次 [00:00:49]）" in text, text
        assert text.startswith("[00:00:01]: start") and text.endswith("Shutting down"), text

        # 不重复的输出折叠不了，超过上限时只留开头与末尾
        path.write_text("".join(f"[00:00:00]: line {i}\n" for i in range(1000)), encoding="utf-8", newline="")
        old = log_bundle._SERVER_LOG_PACKED_BYTES, log_bundle._SERVER_LOG_HEAD_BYTES
        log_bundle._SERVER_LOG_PACKED_BYTES, log_bundle._SERVER_LOG_HEAD_BYTES = 2000, 500
        try:
            text = log_bundle._collapse_server_log(path)
        finally:
            log_bundle._SERVER_LOG_PACKED_BYTES, log_bundle._SERVER_LOG_HEAD_BYTES = old
        assert "line 0\n" in text and "line 999\n" in text and "line 500\n" not in text, text
        assert "中间省略" in text and len(text.encode("utf-8")) < 2200, len(text)


def test_client_bundle_only_collects_client_logs() -> None:
    """客户端日志包（加入别人房间的玩家）：只收客户端日志和最新 2 份备份，Klei 目录里的存档、令牌等一律不收。"""
    import zipfile
    from unittest.mock import patch

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "DoNotStarveTogether"
        (root / "backup" / "client_log").mkdir(parents=True)
        (root / "client_log.txt").write_text("current\n", encoding="utf-8")
        for i in range(4):
            backup = root / "backup" / "client_log" / f"client_log_2026-12-0{i + 1}-10-00-00.txt"
            backup.write_text(f"backup {i}\n", encoding="utf-8")
            os.utime(backup, (1_700_000_000 + i, 1_700_000_000 + i))
        (root / "Cluster_1").mkdir()
        (root / "Cluster_1" / "cluster_token.txt").write_text("secret", encoding="utf-8")
        with patch.object(log_bundle, "_latest_client_log_root", return_value=(root, "Steam")):
            zip_path = log_bundle.create_client_log_bundle(["好友直连（加入房间）：未连接"], "客户端模式", Path(tmp) / "out")
        assert zip_path.name.startswith("DSTCamp_日志_客户端_"), zip_path.name   # 群机器人按 DSTCamp_日志_ 认日志包
        with zipfile.ZipFile(zip_path) as archive:
            names = set(archive.namelist())
            manifest = archive.read("manifest.txt").decode("utf-8")
        assert names == {"manifest.txt", "Client/client_log.txt", "Client/backup/client_log_2026-12-04-10-00-00.txt",
                         "Client/backup/client_log_2026-12-03-10-00-00.txt"}, names
        assert manifest.startswith("DSTCamp 客户端日志包\n") and "好友直连（加入房间）：未连接" in manifest, manifest


def test_frpc_reconnect_summary_in_manifest() -> None:
    # frpc.log 原样格式（12-22 日志包）：首次连接不算重连；进程重启后从头认；超过 3 天的不算
    text = "\n".join([
        "2026-12-15 20:00:00 ==== [樱花 Master] frpc 已启动",
        "[樱花 Master] 2026/12/15 20:00:01 [I] [69/3531672/3a39] 连接节点成功, 运行 ID [3531672-3a39513f]",
        "[樱花 Master] 2026/12/15 21:00:00 [I] [69/3531672/3a39] 正在重试连接节点...",  # 太旧
        "2026-12-22 15:46:19 ==== [樱花 Master] frpc 已启动",
        "[樱花 Master] 2026/12/22 15:46:20 [I] [21/3531672/3a39] 连接节点成功, 运行 ID [3531672-3a39513f]",
        "[樱花 Master] 2026/12/22 20:51:01 [I] [21/3531672/3a39] 正在重试连接节点...",
        "[樱花 Master] 2026/12/22 20:51:01 [I] [21/3531672/3a39] 连接节点成功, 运行 ID [3531672-3a39513f]",
        "2026-12-22 15:46:19 ==== [Lolia Caves] frpc 已启动",
        "[Lolia Caves] 2026-12-22 15:46:20.000 [I] [client/service.go:369] try to connect to server...",
        "[Lolia Caves] 2026-12-22 15:46:20.300 [I] [client/service.go:389] [abc] login to server success",
        "2026-12-22 21:00:00 ==== [Lolia Caves] frpc 意外退出，5 秒后自动重启（第 1 次）",
        "2026-12-22 21:00:05 ==== [Lolia Caves] frpc 意外退出，30 秒后自动重启（第 2 次）",
    ])
    # 专服日志（12-22 日志包原文）：开服 15:46:30，经过 05:04:33 即 20:51:03 经穿透的玩家掉线；
    # 洞穴里走 Steam P2P 的掉线（伪地址端口为 1）不算
    with tempfile.TemporaryDirectory() as tmp:
        master, caves = Path(tmp) / "master.txt", Path(tmp) / "caves.txt"
        master.write_text("[00:00:00]: Current time: Tue Dec 22 15:46:30 2026\n"
                          "[05:04:33]: Connection lost to 127.0.0.1|52606 <6582053479512770047>\n", encoding="utf-8")
        caves.write_text("[00:00:00]: Current time: Tue Dec 22 15:46:30 2026\n"
                         "[05:04:33]: Connection lost to 96.155.4.244|1 <6877660247625376710>\n", encoding="utf-8")
        lines = log_bundle._frpc_reconnect_summary(text, log_bundle._dt.datetime(2026, 12, 22, 22, 8, 2),
                                                   [("Master", master), ("Caves", caves)])
    assert lines[0].startswith("frpc 运行中与节点断开重连（近 3 天）：樱花 Master 1 次；其中 1 次同一时刻"), lines
    assert lines[1] == "  最近：12-22 20:51:01 樱花 Master（掉线 1 人次）", lines
    assert lines[2].startswith("  有掉线的：") and lines[3].startswith("frpc 意外退出（近 3 天）：1 次"), lines
    assert log_bundle._frpc_reconnect_summary(None, log_bundle._dt.datetime(2026, 12, 22)) == []


run(globals())
