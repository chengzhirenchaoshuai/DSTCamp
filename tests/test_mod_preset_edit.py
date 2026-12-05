"""「编辑配置集」的保存规则：哪些条目写入、保留、移除。"""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dstools.features.mod import presets  # noqa: E402
from dstools.models import ModEntry  # noqa: E402
from tests._harness import run  # noqa: E402


def _entry(wid: str, enabled: bool, **options) -> ModEntry:
    return ModEntry(workshop_id=wid, enabled=enabled, configuration_options=options)


def test_edit_keeps_unlisted_and_disabled_entries():
    original = presets.ModPreset("集", {
        "workshop-1": {"enabled": True, "configuration_options": {"a": 1}},   # 改了配置
        "workshop-2": {"enabled": True, "configuration_options": {}},         # 被关掉 → 移除
        "workshop-3": {"enabled": False, "configuration_options": {"b": 2}},  # 带配置不启用，仍关着 → 保留
        "workshop-4": {"enabled": True, "configuration_options": {"c": 3}},   # 编辑窗口没列出 → 原样保留
    }, source_platform="steam", description="旧说明")
    mod_data = {
        "workshop-1": _entry("workshop-1", True, a=9),
        "workshop-2": _entry("workshop-2", False),
        "workshop-3": _entry("workshop-3", False, b=2),
        "workshop-5": _entry("workshop-5", True, d=4),  # 新启用 → 加入
        "workshop-6": _entry("workshop-6", False),      # 不相干的已安装 Mod → 不加入
    }
    edited = presets.build_edited_preset(original, "新名", "新说明", mod_data, {}, client_mods_disabled=False)
    assert (edited.name, edited.description, edited.source_platform) == ("新名", "新说明", "steam")
    assert edited.mods == {
        "workshop-1": {"enabled": True, "configuration_options": {"a": 9}},
        "workshop-3": {"enabled": False, "configuration_options": {"b": 2}},
        "workshop-4": {"enabled": True, "configuration_options": {"c": 3}},
        "workshop-5": {"enabled": True, "configuration_options": {"d": 4}},
    }
    # 原配置集没带"禁用客户端 Mod"开关、编辑后仍关闭：继续不带；打开过就带上
    assert edited.client_mods_disabled is None
    assert presets.build_edited_preset(original, "新名", "", mod_data, {}, True).client_mods_disabled is True


if __name__ == "__main__":
    run(globals())
