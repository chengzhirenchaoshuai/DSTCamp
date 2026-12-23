"""回档到指定快照：读快照列表，生成的 Lua 按距上次存档的时间换算 c_rollback 次数（规则 2026-12-23 离线专服实测）。"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _harness import run  # noqa: E402

from dstools.features.local_service import save_snapshots as ss  # noqa: E402

SID = "1D907148F38AD8CA"


def _snapshot(session: Path, slot: int, meta: str, blank: bool = False) -> None:
    session.mkdir(parents=True, exist_ok=True)
    name = f"{slot:010d}"
    (session / name).write_bytes(b"\0" * 64 if blank else b"KLEI     1 local savedata = {}")
    (session / f"{name}.meta").write_text(meta, encoding="utf-8")


def _shard(tmp: str) -> Path:
    shard = Path(tmp) / "Master"
    session = shard / "save" / "session" / SID
    _snapshot(session, 2, "return {clock={},seasons={}}")  # 世界刚生成
    _snapshot(session, 3, 'return {clock={cycles=4,phase="dusk"},seasons={season="autumn",elapseddaysinseason=4}}')
    _snapshot(session, 4, 'return {clock={cycles=5,phase="day"},seasons={season="autumn",elapseddaysinseason=5}}')
    _snapshot(session, 5, 'return {clock={cycles=5,phase="night"},seasons={}}', blank=True)
    (shard / "save" / "shardindex").write_bytes(f'KLEI     1 return {{session_id="{SID}"}}'.encode())
    return shard


def _run_command(command: str, *, current: int, session_id: str = SID, since_save: float,
                 master: bool = True) -> tuple[list[str], list[int]]:
    """在模拟的主世界里执行回档命令，返回 (打印的行, 发给游戏的回滚次数)。"""
    from lupa.lua51 import LuaRuntime

    lua = LuaRuntime(unpack_returned_tuples=True)
    output: list[str] = []
    sent: list[int] = []
    g = lua.globals()
    g.print = lambda *args: output.append("[00:00:01]: " + "\t".join(map(str, args)))
    g.py_send = lambda n: sent.append(int(n))
    lua.execute(f"""
        TheNet = {{}}
        function TheNet:GetCurrentSnapshot() return {current} end
        function TheNet:SendWorldRollbackRequestToServer(n) py_send(n) end
        function GetTime() return 1000 end
        local autosaver = {{}}
        function autosaver:GetLastSaveTime() return {1000 - since_save} end
        TheWorld = {{ismastershard={'true' if master else 'false'}, meta={{session_identifier="{session_id}"}},
                    net={{components={{autosaver=autosaver}}}}}}
    """)
    lua.execute(command)
    return output, sent


def test_list_and_rollback_to_chosen_snapshot() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        listing = ss.list_snapshots(_shard(tmp))
        assert listing.session_id == SID
        assert [s.slot for s in listing.snapshots] == [5, 4, 3, 2]
        newest, day6, day5, fresh = listing.snapshots
        assert newest.damaged and not day6.damaged
        # 游戏里的天数 = cycles + 1，本季天数 = elapseddaysinseason + 1
        assert (day5.day, day5.phase, day5.season, day5.season_day) == (5, "dusk", "autumn", 5)
        assert fresh.fresh and fresh.day == 1

        # 回到快照 4（丢弃 1 份）：存档后不足 30 秒游戏会自动多退一份，所以传 1；≥30 秒传 2
        for since_save, expected in ((10, 1), (29.9, 1), (30, 2), (41, 2)):
            nonce = "abcd1234"
            lines, sent = _run_command(ss.rollback_command(nonce, listing, 4), current=6, since_save=since_save)
            reply = ss.parse_rollback_reply(lines, nonce)
            assert sent == [expected] and reply.status == ss.REPLY_OK and reply.count == expected, (since_save, sent)
        # 回到最新一份：只重新载入（c_rollback(0)），与距存档多久无关
        for since_save in (5, 50):
            _lines, sent = _run_command(ss.rollback_command("abcd1234", listing, 5), current=6, since_save=since_save)
            assert sent == [0]
        # 一次退三份
        _lines, sent = _run_command(ss.rollback_command("abcd1234", listing, 2), current=6, since_save=5)
        assert sent == [3]
        _lines, sent = _run_command(ss.rollback_command("abcd1234", listing, 2), current=6, since_save=31)
        assert sent == [4]

        # 列表过期（拿到列表后又存了一份）或会话不同：不回滚
        for kwargs in ({"current": 7}, {"current": 6, "session_id": "0000000000000000"}):
            lines, sent = _run_command(ss.rollback_command("abcd1234", listing, 4), since_save=40, **kwargs)
            assert sent == [] and ss.parse_rollback_reply(lines, "abcd1234").status == ss.REPLY_STALE, kwargs
        lines, sent = _run_command(ss.rollback_command("abcd1234", listing, 4), current=6, since_save=40,
                                   master=False)
        assert sent == [] and ss.parse_rollback_reply(lines, "abcd1234").status == ss.REPLY_NOT_MASTER
        # 别的请求的结果不算
        assert ss.parse_rollback_reply(lines, "ffff0000") is None


if __name__ == "__main__":
    run(globals())
