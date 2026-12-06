"""设置里隐藏本地存档：存档下拉不再显示，但正在运行的本地存档照样显示。"""

from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _harness import run  # noqa: E402

from dstools.models import Cluster, SaveSource
from dstools.qt.context import AppContext
from dstools.shared.app_settings import set_show_local_saves


def test_hidden_local_saves_keep_running_and_full_list() -> None:
    server = Cluster("Server_1", Path("C:/saves/Server_1"))
    idle = Cluster("Cluster_1", Path("C:/klei/123/Cluster_1"), source=SaveSource.LOCAL, account_id="123")
    running = Cluster("Cluster_2", Path("C:/klei/123/Cluster_2"), source=SaveSource.LOCAL, account_id="123")
    ctx = AppContext.__new__(AppContext)
    ctx.clusters = lambda: [server, idle, running]
    ctx.manager = SimpleNamespace(running=lambda: [SimpleNamespace(cluster_path=running.path)])

    assert ctx.visible_clusters() == [server, idle, running]
    set_show_local_saves(False)
    try:
        assert ctx.visible_clusters() == [server, running]
    finally:
        set_show_local_saves(True)


if __name__ == "__main__":
    run(globals())
