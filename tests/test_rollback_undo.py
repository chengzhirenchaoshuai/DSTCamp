"""回档留底与撤销：停服回档移走更新的快照（含玩家目录），撤销时先把回档后新存的移成留底再放回，可反复撤销。"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _harness import run  # noqa: E402

from dstools.features.local_service import rollback_undo as ru  # noqa: E402

SESSIONS = {"Master": "1D907148F38AD8CA", "Caves": "2BDC3ACA6569567A"}
PLAYER = "A7LFUP8UF05O"


def _write_slot(cluster: Path, shard: str, slot: int, content: str) -> None:
    session = cluster / shard / "save" / "session" / SESSIONS[shard]
    for folder in (session, session / PLAYER):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{slot:010d}").write_text(content, encoding="utf-8")
        (folder / f"{slot:010d}.meta").write_text(f"return {{clock={{cycles={slot}}}}}", encoding="utf-8")


def _cluster(tmp: str) -> Path:
    cluster = Path(tmp) / "Cluster_1"
    for shard, is_master in (("Master", "true"), ("Caves", "false")):
        (cluster / shard / "save").mkdir(parents=True)
        (cluster / shard / "server.ini").write_text(f"[SHARD]\nis_master = {is_master}\n", encoding="utf-8")
        (cluster / shard / "save" / "shardindex").write_bytes(
            f'KLEI     1 return {{session_id="{SESSIONS[shard]}"}}'.encode())
        for slot in (2, 3, 4, 5):
            _write_slot(cluster, shard, slot, f"old{slot}")
    return cluster


def _state(cluster: Path) -> dict:
    """各世界、玩家目录里的快照编号与内容。"""
    result = {}
    for shard, session_id in SESSIONS.items():
        session = cluster / shard / "save" / "session" / session_id
        for folder in (session, session / PLAYER):
            for path in sorted(folder.iterdir()):
                if path.is_file() and path.name.isdigit():
                    result[(shard, folder.name, int(path.name))] = path.read_text(encoding="utf-8")
    return result


def test_offline_rollback_and_repeatable_undo() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cluster = _cluster(tmp)
        original = _state(cluster)

        # 停服回到快照 3：两个世界、玩家目录里的 4、5 都移进留底
        undo = ru.rollback_offline(cluster, 3)
        assert sorted({slot for (_s, _f, slot) in _state(cluster)}) == [2, 3]
        assert len(undo.files) == 2 * 2 * 2 * 2  # 2 世界 × (世界+玩家) × 2 份 × (快照+.meta)
        assert (undo.target, undo.newest_slot, undo.newest_day, undo.world_slots) == (3, 5, 6, (4, 5))
        assert ru.latest_usable(cluster) == undo

        # 回档后又玩了一会儿、关服时存了新的 4；撤销后回到回档前，新的 4 成为可再撤销的留底
        for shard in SESSIONS:
            _write_slot(cluster, shard, 4, "new4")
        swapped = ru.restore(cluster, undo)
        assert _state(cluster) == original
        assert not undo.path.exists()
        assert ru.latest_usable(cluster) == swapped and swapped.target == 3
        # 再撤销一次：回到撤销前（只有新的 4）
        ru.restore(cluster, swapped)
        state = _state(cluster)
        assert sorted({slot for (_s, _f, slot) in state}) == [2, 3, 4]
        assert all(state[(shard, folder, 4)] == "new4"
                   for shard, session_id in SESSIONS.items() for folder in (session_id, PLAYER))

        # 世界被重置（会话号变了）后，旧留底不再提供撤销
        (cluster / "Caves" / "save" / "shardindex").write_bytes(b'KLEI     1 return {session_id="0000000000000000"}')
        assert ru.latest_usable(cluster) is None


def test_copy_mode_and_keep_limit() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cluster = _cluster(tmp)
        original = _state(cluster)
        # 运行中回档：只复制，原文件交给专服删
        copied = ru.save_newer(cluster, 4, move=False)
        assert _state(cluster) == original and len(copied.files) == 2 * 2 * 1 * 2
        # 没有更新的快照：不建留底
        assert ru.save_newer(cluster, 5, move=False) is None
        # 只留最近几份；删掉的只是登记过的文件，留底目录里别人放的文件不动
        stray = copied.path / "readme.txt"
        stray.write_text("user file", encoding="utf-8")
        for _ in range(ru.KEEP_SETS):
            ru.save_newer(cluster, 3, move=False)
        assert len(ru.list_sets(cluster)) == ru.KEEP_SETS
        assert stray.is_file() and not (copied.path / ru.MANIFEST_NAME).exists()
        # 专服还没执行回档（原文件原样都在）时不提供撤销；专服删掉更新的快照后才可撤销
        assert ru.latest_usable(cluster) is None
        for path in list(cluster.rglob("000000000[45]*")):
            path.unlink()
        assert ru.latest_usable(cluster) == ru.list_sets(cluster)[0]


if __name__ == "__main__":
    run(globals())
