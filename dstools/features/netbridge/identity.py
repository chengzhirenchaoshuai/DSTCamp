"""好友直连里显示的「我的名字」：房主的名字显示在玩家那边，玩家的名字显示在房主的成员列表里。

依次取：用户自己设的名字 → Steam 昵称（调用方传入当前账号的昵称，没有时读最近登录的 Steam 账号）→
随机名字（第一次用到时生成并记住，之后不变，免得每次连房换一个名字）。
"""

import secrets

from dstools.features.netbridge.protocol import clip_text
from dstools.i18n import t
from dstools.shared import app_settings
from dstools.shared.steam_discovery import read_steam_persona_name

SOURCE_CUSTOM, SOURCE_STEAM, SOURCE_RANDOM = "custom", "steam", "random"
MAX_NAME = 16          # 界面上限（字符）；协议里另按 UTF-8 字节截断


def clean_name(name: str) -> str:
    """去掉换行和多余空白，限制长度。"""
    return clip_text(" ".join(str(name or "").split())[:MAX_NAME])


def random_name() -> str:
    """记住的随机名字；还没有就生成一个存起来。"""
    name = app_settings.get_netbridge_random_name()
    if not name:
        name = t("netbridge.random_name", n=1000 + secrets.randbelow(9000))
        app_settings.set_netbridge_random_name(name)
    return name


def my_name(steam_name: str | None = None) -> tuple[str, str]:
    """返回 (名字, 来源)。steam_name 是当前账号的 Steam 昵称；为 None 时读最近登录的 Steam 账号。"""
    custom = clean_name(app_settings.get_netbridge_my_name())
    if custom:
        return custom, SOURCE_CUSTOM
    if steam_name is None:
        steam_name = read_steam_persona_name() or ""
    steam = clean_name(steam_name)
    if steam:
        return steam, SOURCE_STEAM
    return random_name(), SOURCE_RANDOM
