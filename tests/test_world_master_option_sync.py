"""保存主世界时把全部主世界选项同步到其他世界（游戏客户端开服时会复制，按文件配置的专服没有这一步）。"""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dstools.features.world import page_data  # noqa: E402
from dstools.features.world.catalog_resolver import MASTER_ONLY_VANILLA_KEYS  # noqa: E402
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


def test_master_options_sync_to_other_shards():
    with TemporaryDirectory() as tmp:
        cluster_dir = Path(tmp) / "Cluster_1"
        cluster_dir.mkdir()
        master = _write_shard(cluster_dir, "Master", True,
                              'hallowed_nights="default", beefaloheat="often", wormlights="default"')
        # 洞穴里有存档残留式的旧值，还有洞穴自己的设置，前者被主世界的值覆盖，后者保留
        caves = _write_shard(cluster_dir, "Caves", False,
                             'year_of_the_knight="enabled", ghostenabled="none", wormlights="often"')

        _save_master(cluster_dir, master, "hallowed_nights", "enabled")
        master_ov = load_leveldata(master).preset.raw["overrides"]
        caves_ov = load_leveldata(caves).preset.raw["overrides"]
        assert caves_ov["hallowed_nights"] == "enabled" and caves_ov["beefaloheat"] == "often"
        # 主世界缺的项按游戏缺项时的实际取值同步（删键恢复不了，须显式写出），不一定是 "default"
        assert caves_ov["year_of_the_knight"] == "default" and caves_ov["ghostenabled"] == "always"
        assert all(caves_ov[key] == master_ov[key] for key in MASTER_ONLY_VANILLA_KEYS)
        assert caves_ov["wormlights"] == "often"

        _save_master(cluster_dir, master, "hallowed_nights", "default")
        assert load_leveldata(caves).preset.raw["overrides"]["hallowed_nights"] == "default"


run(globals())
