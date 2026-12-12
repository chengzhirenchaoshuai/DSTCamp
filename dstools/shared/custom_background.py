"""自定义界面背景图：把用户选的图片拷进数据目录并记录文件名（裁剪、混合由 qt/background.py 负责）。

浅色、深色模式各有一张（dark 参数区分）。浅色可选使用或不使用，深色可选沿用浅色、单独设置或不使用；
「不使用」只是不显示，图片保留，改回来不用重选（见 effective_bg_path）。
"""

import shutil
from pathlib import Path

from dstools.shared.app_settings import (
    get_custom_bg_dark_mode, get_custom_bg_filename, get_custom_bg_light_enabled, set_custom_bg_filename,
)
from dstools.shared.resource_paths import data_dir

_DATA_NAME = "background"


def _data_dir() -> Path:
    return data_dir(_DATA_NAME, legacy_cache_name=_DATA_NAME)


def _stem(dark: bool) -> str:
    # 浅色沿用旧文件名 custom_bg.*，老用户已选的背景图不用迁移
    return "custom_bg_dark" if dark else "custom_bg"


def get_custom_bg_path(dark: bool = False) -> Path | None:
    """返回浅色或深色模式已保存的背景图路径（只看这一套）；未设置或文件已被删除时返回 None。"""
    name = get_custom_bg_filename(dark)
    if not name:
        return None
    path = _data_dir() / name
    return path if path.exists() else None


def effective_bg_path(dark: bool) -> Path | None:
    """当前模式实际显示的背景图。浅色选了不使用时没有；深色按选项：沿用浅色（跟浅色一样，包括不使用）、
    单独设置（深色图丢了就不显示）、不使用。"""
    light = get_custom_bg_path(False) if get_custom_bg_light_enabled() else None
    if not dark:
        return light
    mode = get_custom_bg_dark_mode()
    if mode == "none":
        return None
    return get_custom_bg_path(True) if mode == "custom" else light


def preview_bg_path(dark: bool) -> tuple[Path | None, bool]:
    """设置窗口缩略图显示哪张图、是否正在使用（不使用时缩略图照常显示但变淡）。"""
    light = get_custom_bg_path(False)
    if not dark:
        return light, light is not None and get_custom_bg_light_enabled()
    mode = get_custom_bg_dark_mode()
    if mode == "follow":
        return light, effective_bg_path(True) is not None
    own = get_custom_bg_path(True)
    if mode == "custom":
        return own, own is not None
    return own or light, False


def set_custom_bg_image(source: Path, dark: bool = False) -> Path:
    """复制一份到数据目录（保留扩展名）并覆盖这一套的旧图，原图移动或删除不影响已选背景。"""
    _clear_saved_file(dark)
    d = _data_dir()
    d.mkdir(parents=True, exist_ok=True)
    dest = d / f"{_stem(dark)}{source.suffix.lower()}"
    shutil.copyfile(source, dest)
    set_custom_bg_filename(dest.name, dark)
    return dest


def _clear_saved_file(dark: bool) -> None:
    d = _data_dir()
    if not d.exists():
        return
    for f in d.glob(f"{_stem(dark)}.*"):  # 只删本模块写入的这一套背景图（custom_bg.* 匹配不到 custom_bg_dark.*）
        try:
            f.unlink()
        except OSError:
            pass
