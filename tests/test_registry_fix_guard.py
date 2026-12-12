"""修复 Mod 登记前的专服检查：专服关服会把开服时的工坊清单写回，运行中修好的登记会被抹掉（12-12 用户日志包）。"""

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _harness import run  # noqa: E402

from dstools.features.mod.resubscribe_log import resubscribe_log_path  # noqa: E402
from dstools.qt import dialogs  # noqa: E402
from dstools.qt.pages.local_service import LocalServicePage  # noqa: E402


def _fake_page(procs, external):
    stopped = []
    page = SimpleNamespace(
        ctx=SimpleNamespace(workshop_registry_blockers=lambda: (procs, external)),
        _restarting_keys=set(),
        window=lambda: None,
        _stop_servers_then=lambda targets, retry: stopped.append((targets, retry)),
    )
    return page, stopped


def _patched_dialogs(choice):
    asked, warned = [], []
    old = dialogs.ask_choice, dialogs.show_warning
    dialogs.ask_choice = lambda *args, **kwargs: asked.append(args) or choice
    dialogs.show_warning = lambda *args, **kwargs: warned.append(args)
    return asked, warned, old


def test_running_servers_stop_first_then_retry() -> None:
    """本程序启动的专服在跑：问是否停服，同意后停服并带上重试，当下不修；取消则写记录。"""
    proc = SimpleNamespace(cluster_name="Cluster_2", shard_name="Master", cluster_path=Path("C:/x/Cluster_2"))
    retry = object()
    for choice in ("stop", "cancel"):
        page, stopped = _fake_page([proc], False)
        asked, warned, old = _patched_dialogs(choice)
        try:
            allowed = LocalServicePage._registry_fix_allowed(page, ["3597225156"], "测试", retry)
        finally:
            dialogs.ask_choice, dialogs.show_warning = old
        assert allowed is False and len(asked) == 1 and not warned
        assert stopped == ([([proc], retry)] if choice == "stop" else []), stopped
    log = resubscribe_log_path().read_text(encoding="utf-8")
    assert "workshop-3597225156" in log and "用户取消" in log and "Cluster_2 / Master" in log, log


def test_external_server_only_warns_and_idle_allows() -> None:
    """别处启动的专服停不了，只说明原因；没有专服在跑时直接放行。"""
    page, stopped = _fake_page([], True)
    asked, warned, old = _patched_dialogs("stop")
    try:
        assert LocalServicePage._registry_fix_allowed(page, ["1"], "测试", None) is False
        page, _ = _fake_page([], False)
        assert LocalServicePage._registry_fix_allowed(page, ["1"], "测试", None) is True
    finally:
        dialogs.ask_choice, dialogs.show_warning = old
    assert len(warned) == 1 and not asked and not stopped


run(globals())
