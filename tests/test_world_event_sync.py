"""保存主世界时把活动设置同步到其他世界（游戏不同步，实测只写主世界时洞穴没有活动）。"""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dstools.features.world import page_data  # noqa: E402
from dstools.features.world.event_sync import EVENT_KEYS  # noqa: E402
from dstools.features.world.reader import load_leveldata  # noqa: E402
from dstools.models import SaveSource  # noqa: E402
from dstools.shared.discovery import _build_cluster  # noqa: E402
from tests._harness import run  # noqa: E402


def _write_shard(cluster_dir: Path, name: str, is_master: bool, overrides: str) -> Path:
    shard = cluster_dir / name
    shard.mkdir()
    (shard / "server.ini").write_text(f"[SHARD]\nis_master = {'true' if is_master else 'false'}\n", encoding="utf-8")
    path = shard / "leveldataoverride.lua"
    path.write_text(f'return {{id="X", name="x", desc="", location="{"forest" if is_master else "cave"}", '
                    f'overrides={{{overrides}}}}}', encoding="utf-8")
    return path


def _save_master(cluster_dir: Path, master: Path, key: str, value: str) -> None:
    cluster = _build_cluster(cluster_dir, SaveSource.SERVER)
    data = page_data.WorldPageData(page_data.STATUS_OK, is_server=True, shard_name="Master", path=master,
                                   preset=load_leveldata(master).preset, location="forest", is_master_world=True)
    next(o for o in data.preset.overrides if o.key == key).value = value
    page_data.save_world_page(data, cluster)


def test_master_events_sync_to_other_shards_and_disable_writes_default():
    with TemporaryDirectory() as tmp:
        cluster_dir = Path(tmp) / "Cluster_1"
        cluster_dir.mkdir()
        master = _write_shard(cluster_dir, "Master", True, 'hallowed_nights="default", day="longday"')
        # 洞穴里有存档残留式的旧值，还有非活动设置，都要保留或被主世界的值覆盖
        caves = _write_shard(cluster_dir, "Caves", False, 'year_of_the_knight="enabled", wormlights="often"')

        _save_master(cluster_dir, master, "hallowed_nights", "enabled")
        master_ov = load_leveldata(master).preset.raw["overrides"]
        caves_ov = load_leveldata(caves).preset.raw["overrides"]
        assert caves_ov["hallowed_nights"] == "enabled"
        # 主世界没写的活动按 default 同步（删键关不掉，须显式写 default），主世界自己也补上
        assert caves_ov["year_of_the_knight"] == "default" and master_ov["year_of_the_knight"] == "default"
        assert all(caves_ov[key] == master_ov[key] for key in EVENT_KEYS)
        assert caves_ov["wormlights"] == "often" and "day" not in caves_ov

        _save_master(cluster_dir, master, "hallowed_nights", "default")
        assert load_leveldata(caves).preset.raw["overrides"]["hallowed_nights"] == "default"


run(globals())
