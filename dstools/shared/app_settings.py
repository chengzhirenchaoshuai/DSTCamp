"""读写 DSTCamp 本地偏好；不处理游戏的 INI/Lua 配置。"""

import json
import os
import time
from pathlib import Path

_SETTINGS_FILE = "settings.json"
_REPLACE_ATTEMPTS = 5
_KEY_DEDICATED_SERVER_PATH = "dedicated_server_path"
_KEY_STEAMCMD_SERVER_PATH = "steamcmd_server_path"
_KEY_CLIENT_RUNTIME_PATH = "client_runtime_path"
_KEY_SERVER_RUNTIME_MODE = "server_runtime_mode"
_KEY_WEGAME_ROOT_PATH = "wegame_root_path"
_KEY_KLEI_ROOT_PATH = "klei_root_path"
_KEY_STEAM_MODS_PATH = "steam_mods_path"
_KEY_STEAMCMD_PATH = "steamcmd_path"
_KEY_STEAM_BACKEND = "steam_backend"
_KEY_STEAMCMD_ACCOUNT = "steamcmd_account"
_KEY_USAGE_SCENARIO_MIGRATED = "usage_scenario_migrated"
_KEY_THEME_NAME = "theme_name"  # 浅色模式的颜色主题（沿用旧键，老用户不用迁移）
_KEY_THEME_NAME_DARK = "theme_name_dark"  # 深色模式的颜色主题；没有这一项表示沿用浅色的
_DEFAULT_THEME_NAME = "gray"
_KEY_COLOR_SCHEME = "color_scheme"
COLOR_SCHEMES = ("system", "light", "dark")  # 跟随系统 / 浅色 / 深色（菜单和设置窗口按这个顺序列出）
_DEFAULT_COLOR_SCHEME = "light"
_KEY_FONT_STYLE_CHOICE = "font_style_choice"
_DEFAULT_FONT_STYLE_CHOICE = "default"
_KEY_FONT_SIZE_LEVEL = "font_size_level"
_DEFAULT_FONT_SIZE_LEVEL = "normal"
_KEY_PLAYER_NOTES = "player_notes"
_KEY_MINIMIZE_ON_CLOSE = "minimize_on_close"
_KEY_REMIND_UPDATE_ENABLED = "remind_update_enabled"
_KEY_CACHE_USE_EXE_DIR = "cache_use_exe_dir"
_KEY_CACHE_DIR = "cache_dir"
_KEY_CUSTOM_BG_FILENAME = "custom_bg_filename"
_KEY_CUSTOM_BG_OPACITY = "custom_bg_opacity"
# 深色模式单独的背景图与不透明度（浅色沿用上面两个旧键，老用户的设置不用迁移）
_KEY_CUSTOM_BG_FILENAME_DARK = "custom_bg_filename_dark"
_KEY_CUSTOM_BG_OPACITY_DARK = "custom_bg_opacity_dark"
_KEY_CUSTOM_BG_DARK_MODE = "custom_bg_dark_mode"
_KEY_CUSTOM_BG_LIGHT_ENABLED = "custom_bg_light_enabled"  # 浅色背景图「使用 / 不使用」，不使用时图片保留
CUSTOM_BG_DARK_MODES = ("follow", "custom", "none")  # 深色模式背景图：沿用浅色 / 单独设置 / 不使用
_KEY_WINDOW_ORNAMENTS = "window_ornaments_enabled"
_KEY_BUTTON_TIERS = "button_tiers_enabled"
_KEY_CLICK_EFFECT = "click_effect"
_KEY_CLICK_EFFECT_COLORS = "click_effect_colors"  # {特效: [浅色, 深色]}，没有该特效=跟随主题
_KEY_COLOR_DIALOG_CUSTOM = "color_dialog_custom_colors"  # 取色窗口里「自定义颜色」16 格，Qt 6 自己不保存
CLICK_EFFECTS = ("off", "ring", "sparks", "ripples", "pixels", "stars")  # 点击特效：关闭 + 各种样式，设置里的顺序
_KEY_LITE_MODE = "lite_mode_enabled"
_KEY_HIDE_LOCAL_SAVES = "hide_local_saves"  # 存档下拉是否隐藏本地存档，默认不隐藏
_KEY_LITE_MODE_PROMPTED = "lite_mode_prompted"
_KEY_APP_MODE = "app_mode"  # 使用模式："full" 完整（开服、管理存档）/ "client" 只加入朋友的房间，见 get_app_mode
APP_MODE_FULL = "full"
APP_MODE_CLIENT = "client"
_KEY_CONNECT_CODE_USE_IP = "connect_code_use_ip"
_DEFAULT_CUSTOM_BG_OPACITY = 0.35
_KEY_WINDOW_POS = "window_pos"
_KEY_WINDOW_SIZE = "window_size"
_KEY_CREATION_WIZARD_SIZE = "creation_wizard_size"
_KEY_BACKUP_RETENTION = "backup_retention"
_DEFAULT_BACKUP_RETENTION = 20
_KEY_BACKUP_INTERVAL_MIN = "backup_interval_minutes"
_DEFAULT_BACKUP_INTERVAL_MIN = 10
_KEY_BACKUP_AUTO_ENABLED = "backup_auto_enabled"
_KEY_SAKURA_TOKEN = "sakura_api_token"
_KEY_SAKURA_LAST_NODE = "sakura_last_node_id"
_KEY_LUAJIT_ENABLED = "luajit_enabled"
_KEY_MOD_LIST_COLUMNS = "mod_list_columns"
MOD_LIST_COLUMN_CHOICES = (1, 2, 3)
_KEY_MOD_CONFIG_SYNC = "mod_config_sync_enabled"
_KEY_LAST_PLATFORM = "last_platform"
_KEY_NAT_SUB_TAB = "nat_sub_tab"
_DEFAULT_NAT_SUB_TAB = "sakura"
_KEY_LAST_CLUSTER_PATH = "last_cluster_path"
_KEY_SELECTED_ACCOUNTS = "selected_accounts"
_KEY_SELFHOST_FRP_SERVER = "selfhost_frp_server"
_KEY_SELFHOST_FRP_MAPPINGS = "selfhost_frp_mappings"
_KEY_SELFHOST_SSH_CONNECTION = "selfhost_ssh_connection"
_KEY_LOLIA_SOURCES = "lolia_sources"
_KEY_LOLIA_LAST_NODE = "lolia_last_node_id"
_KEY_LOLIA_CLIENT_ID = "lolia_oauth_client_id"
_KEY_LOLIA_MAPPINGS = "lolia_mappings"
_KEY_NETBRIDGE_HOSTS = "netbridge_hosts"  # {存档路径: 好友直连房主设置}，见 get_netbridge_host
_KEY_NETBRIDGE_FEATURE = "netbridge_feature_enabled"  # 完整模式是否启用「好友直连」页签，见 get_netbridge_feature_enabled
_KEY_NETBRIDGE_MY_NAME = "netbridge_my_name"  # 好友直连里显示的名字（用户自己设的），见 features/netbridge/identity
_KEY_NETBRIDGE_RANDOM_NAME = "netbridge_random_name"  # 没设名字、读不到 Steam 昵称时用的随机名字（生成后不变）
_KEY_NETBRIDGE_RECENT_ROOMS = "netbridge_recent_rooms"  # 好友直连玩家侧连上过的房间，见 features/netbridge/recent_rooms
_KEY_LOBBY_ACCEL_ENABLED = "lobby_accel_enabled"
_KEY_LOBBY_ACCEL_MIHOMO_PATH = "lobby_accel_mihomo_path"
_KEY_LOBBY_ACCEL_MIHOMO_SHA256 = "lobby_accel_mihomo_sha256"
_KEY_LOBBY_ACCEL_WG_PORT = "lobby_accel_wireguard_port"
_KEY_LOBBY_ACCEL_WG_SERVER_PUBLIC_KEY = "lobby_accel_wireguard_server_public_key"
_KEY_GLOBAL_TOKENS = "global_tokens"
_KEY_TOKEN_HOLDS = "token_holds"
_KEY_AUTO_RESTART_CLUSTERS = "auto_restart_clusters"
_KEY_UPDATE_RESTART_CLUSTERS = "update_restart_clusters"
_KEY_UPDATE_COUNTDOWN_MINUTES = "update_restart_countdown_minutes"
_KEY_UPDATE_WAIT_EMPTY = "update_restart_wait_empty"
_KEY_HANG_RESTART = "hang_restart_enabled"
_KEY_KEEP_AWAKE = "keep_awake_while_serving"
_KEY_AUTOSTART = "autostart_resume_enabled"
_KEY_LAUNCH_RESUME = "launch_resume_enabled"  # 打开软件时恢复上次关闭的服务器
_KEY_LAUNCH_RESUME_DELAY = "launch_resume_delay_seconds"
LAUNCH_RESUME_DELAYS = (0, 5, 10, 30)  # 打开软件后等几秒再恢复（期间状态栏可取消）；0 为立即、不提醒
LAUNCH_RESUME_DELAY_DEFAULT = 10
_KEY_RESUME_SHARDS = "resume_shards"  # {存档路径: [世界名]}：开机恢复开服的范围
_KEY_RESTART_RESUME = "restart_resume"  # {"at": 时间戳, "shards": {存档路径: [世界名]}}：程序重启前停掉、重启后拉回的世界
RESTART_RESUME_MAX_AGE = 10 * 60        # 重启后多久内还拉回（更新失败、隔很久才手动打开时不再自作主张开服）
_KEY_UPDATE_WAIT_EMPTY_MINUTES = "update_restart_wait_empty_minutes"
_KEY_SOUND_LIMIT_DISMISSED = "sound_limit_dismissed"  # {存档路径: 选「不再提醒」时的音效文件数上界}
_KEY_TOKEN_SWITCH_ON_TIMEOUT = "token_switch_on_timeout"
_KEY_TOKEN_SWITCH_AFTER_MINUTES = "token_switch_after_minutes"
_KEY_MOD_PRESETS = "mod_presets"
_KEY_DEDICATED_SERVER_EXTRA_ARGS = "dedicated_server_extra_args"
_KEY_PUBLIC_CONNECT_HOST = "public_connect_host"  # 公网直连代码用的自定义地址（IP 或域名），没有则自动检测
_KEY_SHOW_PUBLIC_CONNECT = "show_public_connect"  # 本机开服时是否显示公网直连代码，默认不显示


def get_settings_dir() -> Path:
    """返回设置文件所在目录：优先 %APPDATA%/DSTCamp，取不到则退回 ~/.dstcamp。"""
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "DSTCamp"
    return Path.home() / ".dstcamp"


# (路径, 修改时间, 大小) -> 文件原文。界面轮询里每秒要读很多次设置，云盘加杀软扫描下每次打开文件都很慢；
# 文件没变就复用原文，只多一次 stat。缓存原文而不是字典：每次重新解析，调用方改返回值不会污染缓存。
_cached_text: tuple[tuple[str, int, int], str] | None = None


def _stat_key(path: Path) -> tuple[str, int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return str(path), st.st_mtime_ns, st.st_size


def load_settings() -> dict:
    """读取设置文件，不存在或损坏都返回空字典（从不抛异常）。"""
    global _cached_text
    path = get_settings_dir() / _SETTINGS_FILE
    key = _stat_key(path)
    if key is None:
        return {}
    try:
        if _cached_text is not None and _cached_text[0] == key:
            text = _cached_text[1]
        else:
            text = path.read_text(encoding="utf-8")
            _cached_text = (key, text)
        return json.loads(text)
    except (OSError, ValueError):
        return {}


def save_settings(data: dict) -> None:
    """写入设置文件：先写临时文件并落盘，再 os.replace() 原子替换，避免崩溃或断电留下半个文件。

    坑：目标文件偶尔被杀软扫描、搜索索引等短暂打开，替换会报 WinError 5（拒绝访问），
    稍等重试几次（最多约 0.5 秒）；仍失败才抛出，原文件保持完好。"""
    settings_dir = get_settings_dir()
    settings_dir.mkdir(parents=True, exist_ok=True)
    path = settings_dir / _SETTINGS_FILE
    tmp_path = path.with_suffix(".tmp")
    # 替换前先落盘：只替换不 fsync 时，断电后可能留下内容全是 NUL 的设置文件
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=2))
        f.flush()
        os.fsync(f.fileno())
    for attempt in range(_REPLACE_ATTEMPTS):
        try:
            os.replace(tmp_path, path)
            return
        except PermissionError:
            if attempt == _REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(0.05 * (attempt + 1))


def get_dedicated_server_path() -> Path | None:
    """用户手动确认过的 Steam 客户端通道专服安装目录（Steam 库里的），未设置返回 None。"""
    raw = load_settings().get(_KEY_DEDICATED_SERVER_PATH)
    return Path(raw) if raw else None


def set_dedicated_server_path(path: Path) -> None:
    """记住用户手动确认过的专用服务器安装目录。"""
    data = load_settings()
    data[_KEY_DEDICATED_SERVER_PATH] = str(path)
    save_settings(data)


def clear_dedicated_server_path() -> None:
    """忘掉手动确认过的专用服务器安装目录（迁移到客户端路径时用）。"""
    data = load_settings()
    if data.pop(_KEY_DEDICATED_SERVER_PATH, None) is not None:
        save_settings(data)


def get_steamcmd_server_path() -> Path | None:
    """SteamCMD 通道的独立专服目录（SteamCMD 安装或用户选的，不在 Steam 库里），未设置返回 None。"""
    raw = load_settings().get(_KEY_STEAMCMD_SERVER_PATH)
    return Path(raw) if raw else None


def set_steamcmd_server_path(path: Path) -> None:
    data = load_settings()
    data[_KEY_STEAMCMD_SERVER_PATH] = str(path)
    save_settings(data)


def get_client_runtime_path() -> Path | None:
    """取用户手动确认过的游戏客户端安装目录（开服程序为游戏客户端时用），没设置过则返回 None。"""
    raw = load_settings().get(_KEY_CLIENT_RUNTIME_PATH)
    return Path(raw) if raw else None


def set_client_runtime_path(path: Path) -> None:
    """记住用户手动确认过的游戏客户端安装目录。"""
    data = load_settings()
    data[_KEY_CLIENT_RUNTIME_PATH] = str(path)
    save_settings(data)


def get_server_runtime_mode() -> str | None:
    """开服程序选项原始值（auto/client/dedicated），没设置过返回 None；取值校验由调用方负责。"""
    raw = load_settings().get(_KEY_SERVER_RUNTIME_MODE)
    return str(raw) if raw else None


def set_server_runtime_mode(value: str) -> None:
    """保存开服程序选项。"""
    data = load_settings()
    data[_KEY_SERVER_RUNTIME_MODE] = value
    save_settings(data)


def get_dedicated_server_extra_args() -> str:
    """返回专用服务器启动时追加的命令行参数。"""
    return str(load_settings().get(_KEY_DEDICATED_SERVER_EXTRA_ARGS, ""))


def get_public_connect_host() -> str:
    """公网直连代码用的自定义地址（IP 或域名）；空字符串表示自动检测本机公网 IP。所有存档共用。"""
    return str(load_settings().get(_KEY_PUBLIC_CONNECT_HOST, "")).strip()


def set_public_connect_host(value: str) -> None:
    """保存公网直连代码的自定义地址；传空字符串恢复自动检测。"""
    data = load_settings()
    value = value.strip()
    if value:
        data[_KEY_PUBLIC_CONNECT_HOST] = value
    else:
        data.pop(_KEY_PUBLIC_CONNECT_HOST, None)
    save_settings(data)


def get_show_public_connect() -> bool:
    """本机开服时是否显示公网直连代码。默认不显示：家庭宽带大多没有公网 IP，代码看着正常却连不上；
    填了自定义地址或本机网卡就有公网 IPv4 时，主页照样显示，不看这个开关。云服务器开服始终显示。"""
    return bool(load_settings().get(_KEY_SHOW_PUBLIC_CONNECT, False))


def set_show_public_connect(value: bool) -> None:
    data = load_settings()
    if value:
        data[_KEY_SHOW_PUBLIC_CONNECT] = True
    else:
        data.pop(_KEY_SHOW_PUBLIC_CONNECT, None)
    save_settings(data)


def set_dedicated_server_extra_args(value: str) -> None:
    """保存专用服务器启动时追加的命令行参数。"""
    data = load_settings()
    value = value.strip()
    if value:
        data[_KEY_DEDICATED_SERVER_EXTRA_ARGS] = value
    else:
        data.pop(_KEY_DEDICATED_SERVER_EXTRA_ARGS, None)
    save_settings(data)


def get_klei_root_override() -> Path | None:
    """用户手动指定的 Steam 版存档根目录（替代自动找到的 文档/Klei/DoNotStarveTogether），未设置返回 None。"""
    raw = load_settings().get(_KEY_KLEI_ROOT_PATH)
    return Path(raw) if raw else None


def set_klei_root_override(path: Path | None) -> None:
    """记住手动指定的存档根目录；传 None 恢复自动查找。"""
    data = load_settings()
    if path:
        data[_KEY_KLEI_ROOT_PATH] = str(path)
    else:
        data.pop(_KEY_KLEI_ROOT_PATH, None)
    save_settings(data)


def get_wegame_root_path() -> Path | None:
    """返回用户确认的 WeGame ``rail_apps`` 目录。"""
    raw = load_settings().get(_KEY_WEGAME_ROOT_PATH)
    return Path(raw) if raw else None


def set_wegame_root_path(path: Path | None) -> None:
    """记住用户手动确认过的 WeGame 安装根目录；传 None 清空。"""
    data = load_settings()
    if path:
        data[_KEY_WEGAME_ROOT_PATH] = str(path)
    else:
        data.pop(_KEY_WEGAME_ROOT_PATH, None)
    save_settings(data)


def get_steamcmd_path() -> Path | None:
    """用户选过的 steamcmd.exe，未设置返回 None。"""
    raw = load_settings().get(_KEY_STEAMCMD_PATH)
    return Path(raw) if raw else None


def set_steamcmd_path(path: Path | None) -> None:
    """记住用户选过的 steamcmd.exe；传 None 清空。"""
    data = load_settings()
    if path:
        data[_KEY_STEAMCMD_PATH] = str(path)
    else:
        data.pop(_KEY_STEAMCMD_PATH, None)
    save_settings(data)


def get_steamcmd_account() -> str:
    """SteamCMD 登录用的 Steam 用户名，空字符串表示匿名；密码从不保存。"""
    return load_settings().get(_KEY_STEAMCMD_ACCOUNT) or ""


def set_steamcmd_account(username: str) -> None:
    data = load_settings()
    if username:
        data[_KEY_STEAMCMD_ACCOUNT] = username
    else:
        data.pop(_KEY_STEAMCMD_ACCOUNT, None)
    save_settings(data)


def get_steam_backend() -> str | None:
    """Steam 通道（见 features/local_service/steam_backend.py），未设置返回 None。"""
    return load_settings().get(_KEY_STEAM_BACKEND)


def set_steam_backend(value: str) -> None:
    data = load_settings()
    data[_KEY_STEAM_BACKEND] = value
    save_settings(data)


def get_usage_scenario_migrated() -> bool:
    """开服场景迁移（见 features/local_service/usage_scenario.py）是否已做过。"""
    return bool(load_settings().get(_KEY_USAGE_SCENARIO_MIGRATED))


def set_usage_scenario_migrated() -> None:
    data = load_settings()
    data[_KEY_USAGE_SCENARIO_MIGRATED] = True
    save_settings(data)


def get_steam_mods_path() -> Path | None:
    """返回 Steam 客户端 Mod 目录的手动覆盖值。"""
    raw = load_settings().get(_KEY_STEAM_MODS_PATH)
    return Path(raw) if raw else None


def set_steam_mods_path(path: Path | None) -> None:
    """记住用户手动确认过的 Steam 客户端 mods 文件夹路径；传 None 清空
    （清空后退回自动识别）。"""
    data = load_settings()
    if path:
        data[_KEY_STEAM_MODS_PATH] = str(path)
    else:
        data.pop(_KEY_STEAM_MODS_PATH, None)
    save_settings(data)


def get_theme_name(dark: bool = False) -> str | None:
    """返回浅色模式的颜色主题名；dark=True 时返回深色模式单独选的主题名，沿用浅色时为 None。
    合法性由主题模块统一校验。"""
    data = load_settings()
    if dark:
        return data.get(_KEY_THEME_NAME_DARK)
    return data.get(_KEY_THEME_NAME, _DEFAULT_THEME_NAME)


def set_theme_name(name: str | None, dark: bool = False) -> None:
    """记住浅色或深色模式选定的颜色主题；深色传 None 表示沿用浅色。下次启动时 qt/theme.py 据此初始化调色板。"""
    data = load_settings()
    if dark and name is None:
        data.pop(_KEY_THEME_NAME_DARK, None)
    else:
        data[_KEY_THEME_NAME_DARK if dark else _KEY_THEME_NAME] = name
    save_settings(data)


def get_color_scheme() -> str:
    """返回深浅色模式（light/dark/system），不合法时为默认的浅色。"""
    value = load_settings().get(_KEY_COLOR_SCHEME, _DEFAULT_COLOR_SCHEME)
    return value if value in COLOR_SCHEMES else _DEFAULT_COLOR_SCHEME


def set_color_scheme(scheme: str) -> None:
    data = load_settings()
    data[_KEY_COLOR_SCHEME] = scheme
    save_settings(data)


def get_font_style_choice() -> str:
    """返回字体样式名；合法性由主题模块统一校验。"""
    return load_settings().get(_KEY_FONT_STYLE_CHOICE, _DEFAULT_FONT_STYLE_CHOICE)


def set_font_style_choice(choice: str) -> None:
    """记住用户选定的字体样式——下次启动时 gui/theme.py 据此初始化。"""
    data = load_settings()
    data[_KEY_FONT_STYLE_CHOICE] = choice
    save_settings(data)


def get_font_size_level() -> str:
    """返回全局字体大小档位；合法性由主题模块统一校验。"""
    return load_settings().get(_KEY_FONT_SIZE_LEVEL, _DEFAULT_FONT_SIZE_LEVEL)


def set_font_size_level(level: str) -> None:
    """记住用户选定的字体大小档位——下次启动时 gui/theme.py 据此初始化。"""
    data = load_settings()
    data[_KEY_FONT_SIZE_LEVEL] = level
    save_settings(data)


def get_last_platform() -> str | None:
    """返回上次选择的存档平台。"""
    return load_settings().get(_KEY_LAST_PLATFORM)


def set_last_platform(name: str) -> None:
    data = load_settings()
    data[_KEY_LAST_PLATFORM] = name
    save_settings(data)


def get_nat_sub_tab() -> str:
    """返回上次选择的内网穿透子页。"""
    return load_settings().get(_KEY_NAT_SUB_TAB, _DEFAULT_NAT_SUB_TAB)


def set_nat_sub_tab(key: str) -> None:
    data = load_settings()
    data[_KEY_NAT_SUB_TAB] = key
    save_settings(data)


def get_last_cluster_path() -> str | None:
    """返回上次选择的存档路径。"""
    return load_settings().get(_KEY_LAST_CLUSTER_PATH)


def set_last_cluster_path(path: str) -> None:
    data = load_settings()
    data[_KEY_LAST_CLUSTER_PATH] = path
    save_settings(data)


def get_selected_account(platform: str) -> tuple[str, str]:
    """返回用户手动选择的游戏账号 ID（按平台 steam/wegame 分开记录）及选择时 Steam 登录的账号 ID；
    没选过返回空串。旧版本只存了账号 ID，选择时的 Steam 账号视为未知。"""
    accounts = load_settings().get(_KEY_SELECTED_ACCOUNTS)
    value = accounts.get(platform) if isinstance(accounts, dict) else None
    if isinstance(value, str):
        return value, ""
    if isinstance(value, dict):
        account, active = value.get("id"), value.get("steam_active")
        return (account if isinstance(account, str) else "", active if isinstance(active, str) else "")
    return "", ""


def set_selected_account(platform: str, account_id: str, steam_active: str = "") -> None:
    data = load_settings()
    accounts = data.get(_KEY_SELECTED_ACCOUNTS)
    accounts = dict(accounts) if isinstance(accounts, dict) else {}
    accounts[platform] = {"id": account_id, "steam_active": steam_active}
    data[_KEY_SELECTED_ACCOUNTS] = accounts
    save_settings(data)


def get_player_note(player_id: str) -> str:
    """按 Klei 玩家标识返回跨存档共享的备注。"""
    return load_settings().get(_KEY_PLAYER_NOTES, {}).get(player_id, "")


def set_player_note(player_id: str, note: str) -> None:
    """记住用户给某个玩家标识设的备注；备注清空为空字符串时删掉这一条，
    不在设置文件里留一堆空值。"""
    data = load_settings()
    notes = data.get(_KEY_PLAYER_NOTES, {})
    if note:
        notes[player_id] = note
    else:
        notes.pop(player_id, None)
    data[_KEY_PLAYER_NOTES] = notes
    save_settings(data)


def get_window_position() -> tuple[int, int] | None:
    """返回主窗口左上角坐标；屏幕范围由 GUI 校验。"""
    raw = load_settings().get(_KEY_WINDOW_POS)
    if not raw or not isinstance(raw, list) or len(raw) != 2:
        return None
    try:
        return int(raw[0]), int(raw[1])
    except (TypeError, ValueError):
        return None


def set_window_position(x: int, y: int) -> None:
    """记住主窗口关闭前的左上角坐标，下次启动还原。"""
    data = load_settings()
    data[_KEY_WINDOW_POS] = [x, y]
    save_settings(data)


def get_window_size() -> tuple[int, int] | None:
    """返回主窗口上次关闭时的宽高（Qt 逻辑像素）；是否放得下由 GUI 校验。"""
    raw = load_settings().get(_KEY_WINDOW_SIZE)
    if not raw or not isinstance(raw, list) or len(raw) != 2:
        return None
    try:
        width, height = int(raw[0]), int(raw[1])
    except (TypeError, ValueError):
        return None
    return (width, height) if width > 0 and height > 0 else None


def set_window_size(width: int, height: int) -> None:
    """记住主窗口关闭前的宽高，下次启动沿用，不用每次重新拖。"""
    data = load_settings()
    data[_KEY_WINDOW_SIZE] = [width, height]
    save_settings(data)


def get_creation_wizard_size() -> tuple[int, int] | None:
    """返回"创建服务器存档"窗口上次关闭时的宽高（Qt 逻辑像素）；是否放得下由 GUI 校验。"""
    raw = load_settings().get(_KEY_CREATION_WIZARD_SIZE)
    if not raw or not isinstance(raw, list) or len(raw) != 2:
        return None
    try:
        width, height = int(raw[0]), int(raw[1])
    except (TypeError, ValueError):
        return None
    return (width, height) if width > 0 and height > 0 else None


def set_creation_wizard_size(width: int, height: int) -> None:
    """记住"创建服务器存档"窗口关闭前的宽高，下次打开沿用。"""
    data = load_settings()
    data[_KEY_CREATION_WIZARD_SIZE] = [width, height]
    save_settings(data)


def get_minimize_on_close() -> bool:
    """关闭窗口（右上角 X）时是否直接最小化到系统托盘而不弹窗确认，
    默认开启。"""
    return load_settings().get(_KEY_MINIMIZE_ON_CLOSE, True)


def set_minimize_on_close(value: bool) -> None:
    data = load_settings()
    data[_KEY_MINIMIZE_ON_CLOSE] = value
    save_settings(data)


def get_remind_update_enabled() -> bool:
    """启动时检测到新版本是否自动弹出更新窗口，默认开启。"""
    return load_settings().get(_KEY_REMIND_UPDATE_ENABLED, True)


def set_remind_update_enabled(value: bool) -> None:
    data = load_settings()
    data[_KEY_REMIND_UPDATE_ENABLED] = value
    save_settings(data)


def get_cache_use_exe_dir() -> bool:
    """是否把可重建缓存改放到 EXE 同级目录；重启后生效。"""
    return load_settings().get(_KEY_CACHE_USE_EXE_DIR, False)




def get_cache_dir_override() -> Path | None:
    """返回用户明确选择的缓存目录；未设置时由资源路径模块决定默认值。"""
    raw = load_settings().get(_KEY_CACHE_DIR)
    return Path(raw) if isinstance(raw, str) and raw.strip() else None


def set_cache_dir_override(path: Path | None) -> None:
    """保存自定义缓存目录，并结束旧版“跟随 EXE”布尔设置的迁移期。"""
    data = load_settings()
    data.pop(_KEY_CACHE_USE_EXE_DIR, None)
    if path is None:
        data.pop(_KEY_CACHE_DIR, None)
    else:
        data[_KEY_CACHE_DIR] = str(Path(path))
    save_settings(data)


def get_custom_bg_filename(dark: bool = False) -> str | None:
    """返回浅色或深色模式持久化背景图的文件名（只看这一套，不回退）。"""
    return load_settings().get(_KEY_CUSTOM_BG_FILENAME_DARK if dark else _KEY_CUSTOM_BG_FILENAME)


def set_custom_bg_filename(name: str | None, dark: bool = False) -> None:
    key = _KEY_CUSTOM_BG_FILENAME_DARK if dark else _KEY_CUSTOM_BG_FILENAME
    data = load_settings()
    if name:
        data[key] = name
    else:
        data.pop(key, None)
    save_settings(data)


def get_backup_retention() -> int:
    """存档备份最多保留份数（5~99，默认 20），全局设置；读取时再夹一次范围防止手改配置文件。"""
    value = load_settings().get(_KEY_BACKUP_RETENTION, _DEFAULT_BACKUP_RETENTION)
    try:
        value = int(value)
    except (TypeError, ValueError):
        return _DEFAULT_BACKUP_RETENTION
    return min(99, max(5, value))


def set_backup_retention(value: int) -> None:
    data = load_settings()
    data[_KEY_BACKUP_RETENTION] = min(99, max(5, int(value)))
    save_settings(data)


def get_backup_interval_minutes() -> int:
    """服务器运行时自动备份的间隔分钟数，范围 2~30，默认 10。"""
    value = load_settings().get(_KEY_BACKUP_INTERVAL_MIN, _DEFAULT_BACKUP_INTERVAL_MIN)
    try:
        value = int(value)
    except (TypeError, ValueError):
        return _DEFAULT_BACKUP_INTERVAL_MIN
    return min(30, max(2, value))


def set_backup_interval_minutes(value: int) -> None:
    data = load_settings()
    data[_KEY_BACKUP_INTERVAL_MIN] = min(30, max(2, int(value)))
    save_settings(data)


def get_backup_auto_enabled() -> bool:
    """是否启用停止后及运行期间的自动备份。"""
    return load_settings().get(_KEY_BACKUP_AUTO_ENABLED, True)


def set_backup_auto_enabled(value: bool) -> None:
    data = load_settings()
    data[_KEY_BACKUP_AUTO_ENABLED] = bool(value)
    save_settings(data)


def get_sakura_token() -> str | None:
    """取用户设置过的 SakuraFrp API Token（从樱花网页后台复制来的凭据），
    没设置过返回 None。"""
    return load_settings().get(_KEY_SAKURA_TOKEN) or None


def set_sakura_token(token: str | None) -> None:
    data = load_settings()
    if token:
        data[_KEY_SAKURA_TOKEN] = token
    else:
        data.pop(_KEY_SAKURA_TOKEN, None)
    save_settings(data)


def get_sakura_last_node_id() -> int | None:
    """记住上次选中的樱花节点 ID，纯 UI 偏好（下次预选），不是隧道映射状态。"""
    raw = load_settings().get(_KEY_SAKURA_LAST_NODE)
    try:
        return int(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


def set_sakura_last_node_id(node_id: int | None) -> None:
    data = load_settings()
    if node_id is not None:
        data[_KEY_SAKURA_LAST_NODE] = int(node_id)
    else:
        data.pop(_KEY_SAKURA_LAST_NODE, None)
    save_settings(data)


def get_window_ornaments_enabled() -> bool:
    """是否显示窗口点缀，默认关闭。"""
    return load_settings().get(_KEY_WINDOW_ORNAMENTS, False)


def set_window_ornaments_enabled(value: bool) -> None:
    data = load_settings()
    data[_KEY_WINDOW_ORNAMENTS] = value
    save_settings(data)


def get_button_tiers_enabled() -> bool:
    """按钮是否分主次（次要按钮用淡底色），默认开启；关掉后所有按钮都是实心主题色。"""
    return load_settings().get(_KEY_BUTTON_TIERS, True) is not False


def set_button_tiers_enabled(value: bool) -> None:
    data = load_settings()
    data[_KEY_BUTTON_TIERS] = bool(value)
    save_settings(data)


def get_click_effect() -> str:
    """在软件里点击时显示的特效（CLICK_EFFECTS 之一），默认光圈；轻量模式下不论选哪种都不显示。"""
    value = load_settings().get(_KEY_CLICK_EFFECT)
    return value if value in CLICK_EFFECTS else "ring"


def set_click_effect(value: str) -> None:
    if value not in CLICK_EFFECTS:
        return
    data = load_settings()
    data[_KEY_CLICK_EFFECT] = value
    save_settings(data)


def _is_hex_color(value) -> bool:
    return (isinstance(value, str) and len(value) == 7 and value[0] == "#"
            and all(c in "0123456789abcdefABCDEF" for c in value[1:]))


def get_click_effect_colors(effect: str) -> tuple[str, str] | None:
    """某个点击特效自选的 (浅色, 深色)，形如 #RRGGBB；没设过或格式不对返回 None（跟随主题）。"""
    table = load_settings().get(_KEY_CLICK_EFFECT_COLORS)
    value = table.get(effect) if isinstance(table, dict) else None
    if isinstance(value, list) and len(value) == 2 and all(_is_hex_color(c) for c in value):
        return value[0], value[1]
    return None


def get_color_dialog_custom_colors() -> list[str]:
    """取色窗口「自定义颜色」各格的 #RRGGBB（按格子顺序）；没存过返回空列表，格式不对的格子跳过。"""
    value = load_settings().get(_KEY_COLOR_DIALOG_CUSTOM)
    if not isinstance(value, list):
        return []
    return [c if _is_hex_color(c) else "" for c in value]


def set_color_dialog_custom_colors(colors: list[str]) -> None:
    colors = [c for c in colors if _is_hex_color(c)]
    data = load_settings()
    if data.get(_KEY_COLOR_DIALOG_CUSTOM) == colors:
        return
    data[_KEY_COLOR_DIALOG_CUSTOM] = colors
    save_settings(data)


def set_click_effect_colors(effect: str, colors: tuple[str, str] | None) -> None:
    """保存某个点击特效的 (浅色, 深色)；None 表示该特效跟随主题。各特效分开保存。"""
    if effect not in CLICK_EFFECTS or effect == "off":
        return
    if colors is not None and not (len(colors) == 2 and all(_is_hex_color(c) for c in colors)):
        return
    data = load_settings()
    table = data.get(_KEY_CLICK_EFFECT_COLORS)
    table = dict(table) if isinstance(table, dict) else {}
    if colors is None:
        table.pop(effect, None)
    else:
        table[effect] = [colors[0], colors[1]]
    if table:
        data[_KEY_CLICK_EFFECT_COLORS] = table
    else:
        data.pop(_KEY_CLICK_EFFECT_COLORS, None)
    save_settings(data)


def get_lite_mode_enabled() -> bool:
    """轻量模式（适合云服务器、远程桌面）：不画背景图和窗口点缀、不播动画、启动不预热 Mod 缓存，默认关闭。"""
    return load_settings().get(_KEY_LITE_MODE, False)


def set_lite_mode_enabled(value: bool) -> None:
    data = load_settings()
    data[_KEY_LITE_MODE] = value
    save_settings(data)


def get_netbridge_feature_enabled() -> bool:
    """完整模式是否启用好友直连，默认启用。关闭后（重启生效）不建「好友直连」页签、不拉起房主桥接；
    各存档的房间设置和牵线隧道原样保留，重新启用即恢复。客户端模式只有加入房间一页，不受它影响。"""
    return bool(load_settings().get(_KEY_NETBRIDGE_FEATURE, True))


def set_netbridge_feature_enabled(value: bool) -> None:
    data = load_settings()
    data[_KEY_NETBRIDGE_FEATURE] = bool(value)
    save_settings(data)


def get_app_mode() -> str | None:
    """使用模式：APP_MODE_FULL（开服、管理存档）或 APP_MODE_CLIENT（只加入朋友的房间）；还没定过返回 None
    （新用户首次启动时选，老用户启动时定为完整模式，见 app.py）。"""
    value = load_settings().get(_KEY_APP_MODE)
    return value if value in (APP_MODE_FULL, APP_MODE_CLIENT) else None


def set_app_mode(mode: str) -> None:
    if mode not in (APP_MODE_FULL, APP_MODE_CLIENT):
        raise ValueError(mode)
    data = load_settings()
    data[_KEY_APP_MODE] = mode
    save_settings(data)


def is_client_mode() -> bool:
    return get_app_mode() == APP_MODE_CLIENT


def get_hide_local_saves() -> bool:
    """存档下拉是否隐藏游戏客户端的本地存档（只开专服的人嫌列表太长可以勾上），默认不隐藏。
    只影响下拉列表，本地存档照常参与端口冲突检查、Mod 清理判断等。"""
    return bool(load_settings().get(_KEY_HIDE_LOCAL_SAVES, False))


def set_hide_local_saves(value: bool) -> None:
    data = load_settings()
    if value:
        data[_KEY_HIDE_LOCAL_SAVES] = True
    else:
        data.pop(_KEY_HIDE_LOCAL_SAVES, None)
    save_settings(data)


def get_connect_code_use_ip() -> bool:
    """Lolia、樱花穿透的连接代码是否把节点域名换成 IP（很多玩家电脑解析不了节点域名），默认开启。
    关闭后用域名：节点 IP 可能变化，长期公布的代码用域名不会失效。不影响开服电脑 frpc 自动选用域名或 IP。"""
    return load_settings().get(_KEY_CONNECT_CODE_USE_IP, True)


def set_connect_code_use_ip(value: bool) -> None:
    data = load_settings()
    data[_KEY_CONNECT_CODE_USE_IP] = value
    save_settings(data)


def get_lite_mode_prompted() -> bool:
    """是否已在服务器系统或远程桌面下提醒过开启轻量模式（只提醒一次）。"""
    return load_settings().get(_KEY_LITE_MODE_PROMPTED, False)


def set_lite_mode_prompted() -> None:
    data = load_settings()
    data[_KEY_LITE_MODE_PROMPTED] = True
    save_settings(data)


def get_custom_bg_light_enabled() -> bool:
    return bool(load_settings().get(_KEY_CUSTOM_BG_LIGHT_ENABLED, True))


def set_custom_bg_light_enabled(enabled: bool) -> None:
    data = load_settings()
    data[_KEY_CUSTOM_BG_LIGHT_ENABLED] = bool(enabled)
    save_settings(data)


def get_custom_bg_dark_mode() -> str:
    """深色模式背景图用哪张：follow 沿用浅色、custom 单独设置、none 不使用。
    没保存过时按有没有深色图判断（设过深色图的视为单独设置）。"""
    data = load_settings()
    mode = data.get(_KEY_CUSTOM_BG_DARK_MODE)
    if mode in CUSTOM_BG_DARK_MODES:
        return mode
    return "custom" if data.get(_KEY_CUSTOM_BG_FILENAME_DARK) else "follow"


def set_custom_bg_dark_mode(mode: str) -> None:
    data = load_settings()
    data[_KEY_CUSTOM_BG_DARK_MODE] = mode
    save_settings(data)


def get_custom_bg_opacity(dark: bool = False) -> float:
    """背景图与主题背景色混合的不透明度（0 全是主题色，1 全是原图），默认 0.35。
    深色模式没单独调过时沿用浅色模式的值。"""
    data = load_settings()
    light = data.get(_KEY_CUSTOM_BG_OPACITY, _DEFAULT_CUSTOM_BG_OPACITY)
    return data.get(_KEY_CUSTOM_BG_OPACITY_DARK, light) if dark else light


def set_custom_bg_opacity(value: float, dark: bool = False) -> None:
    data = load_settings()
    data[_KEY_CUSTOM_BG_OPACITY_DARK if dark else _KEY_CUSTOM_BG_OPACITY] = value
    save_settings(data)


def get_luajit_enabled() -> bool:
    """是否使用全局共享的 LuaJIT 隔离副本。"""
    return load_settings().get(_KEY_LUAJIT_ENABLED, False)


def set_luajit_enabled(value: bool) -> None:
    data = load_settings()
    data[_KEY_LUAJIT_ENABLED] = bool(value)
    save_settings(data)


def get_mod_list_columns() -> int:
    """Mod 管理页列表显示几列（1/2/3），默认 1 列；配置里是非法值时也退回 1。"""
    value = load_settings().get(_KEY_MOD_LIST_COLUMNS, 1)
    return value if value in MOD_LIST_COLUMN_CHOICES else 1


def set_mod_list_columns(value: int) -> None:
    data = load_settings()
    data[_KEY_MOD_LIST_COLUMNS] = value if value in MOD_LIST_COLUMN_CHOICES else 1
    save_settings(data)


def get_mod_config_sync_enabled() -> bool:
    """Mod 配置记忆与游戏客户端 mod_config_data 双向同步，默认开启。"""
    return bool(load_settings().get(_KEY_MOD_CONFIG_SYNC, True))


def set_mod_config_sync_enabled(enabled: bool) -> None:
    data = load_settings()
    data[_KEY_MOD_CONFIG_SYNC] = bool(enabled)
    save_settings(data)


def get_selfhost_frp_server() -> dict | None:
    """自建 frps 服务器连接信息（host/bind_port/token），全局一份供多个存档复用，未配置返回 None。"""
    return load_settings().get(_KEY_SELFHOST_FRP_SERVER) or None


def set_selfhost_frp_server(host: str, bind_port: int, token: str) -> None:
    data = load_settings()
    data[_KEY_SELFHOST_FRP_SERVER] = {"host": host, "bind_port": int(bind_port), "token": token}
    save_settings(data)




def _selfhost_mapping_key(cluster_path: Path, shard_name: str) -> str:
    return f"{cluster_path}::{shard_name}"


def get_selfhost_frp_mapping(cluster_path: Path, shard_name: str) -> int | None:
    """该世界分到的自建 frps 远程端口（自建服务器没有分配 API，只能本地记账，见 frp_selfhost/deploy.py）。"""
    mappings = load_settings().get(_KEY_SELFHOST_FRP_MAPPINGS) or {}
    raw = mappings.get(_selfhost_mapping_key(cluster_path, shard_name))
    try:
        return int(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


def set_selfhost_frp_mapping(cluster_path: Path, shard_name: str, remote_port: int | None) -> None:
    data = load_settings()
    mappings = data.get(_KEY_SELFHOST_FRP_MAPPINGS) or {}
    key = _selfhost_mapping_key(cluster_path, shard_name)
    if remote_port is not None:
        mappings[key] = int(remote_port)
    else:
        mappings.pop(key, None)
    data[_KEY_SELFHOST_FRP_MAPPINGS] = mappings
    save_settings(data)


def get_all_selfhost_frp_ports() -> list[int]:
    """本地记账过的所有已分配远程端口（不分存档）——分配新端口时用来避
    免跟其它存档/世界已经占用的端口撞车。"""
    mappings = load_settings().get(_KEY_SELFHOST_FRP_MAPPINGS) or {}
    ports = []
    for raw in mappings.values():
        try:
            ports.append(int(raw))
        except (TypeError, ValueError):
            continue
    return ports



def get_lolia_source(cluster_path: Path, shard_name: str) -> dict | None:
    """用户给这个世界粘贴过的 Lolia 隧道来源（features/lolia/config.py 的 parse_source
    结果：原版 frpc 配置或快捷启动命令，含节点凭据）。关闭映射后仍保留，方便下次直接开启。"""
    raw = (load_settings().get(_KEY_LOLIA_SOURCES) or {}).get(_selfhost_mapping_key(cluster_path, shard_name))
    return raw if isinstance(raw, dict) and raw.get("kind") in ("config", "cli") else None


def set_lolia_source(cluster_path: Path, shard_name: str, source: dict | None) -> None:
    data = load_settings()
    sources = data.get(_KEY_LOLIA_SOURCES) or {}
    key = _selfhost_mapping_key(cluster_path, shard_name)
    if source is not None:
        sources[key] = source
    else:
        sources.pop(key, None)
    data[_KEY_LOLIA_SOURCES] = sources
    save_settings(data)


def get_lolia_mapping(cluster_path: Path, shard_name: str) -> dict | None:
    """已生效的 Lolia 映射 {"remote_port": int, "host": str, "tunnel": str | None}；没开启返回 None。
    `tunnel` 是 DSTCamp 通过 OAuth 自动创建的隧道名，关闭映射时据此删除；粘贴配置方式为 None。"""
    raw = (load_settings().get(_KEY_LOLIA_MAPPINGS) or {}).get(_selfhost_mapping_key(cluster_path, shard_name))
    if not isinstance(raw, dict):
        return None
    try:
        return {"remote_port": int(raw["remote_port"]), "host": str(raw.get("host", "")),
                "tunnel": raw.get("tunnel") or None}
    except (KeyError, TypeError, ValueError):
        return None


def set_lolia_mapping(cluster_path: Path, shard_name: str, remote_port: int | None, host: str = "",
                      tunnel: str | None = None) -> None:
    data = load_settings()
    mappings = data.get(_KEY_LOLIA_MAPPINGS) or {}
    key = _selfhost_mapping_key(cluster_path, shard_name)
    if remote_port is not None:
        mappings[key] = {"remote_port": int(remote_port), "host": host, "tunnel": tunnel}
    else:
        mappings.pop(key, None)
    data[_KEY_LOLIA_MAPPINGS] = mappings
    save_settings(data)


def get_netbridge_host(cluster_path: Path) -> dict | None:
    """存档的好友直连（房间码）房主设置；从没开过返回 None。

    {"enabled": bool, "key": 32 位十六进制房间密钥, "direct_port": 直连端口,
     "provider": 桥接隧道所在穿透（"lolia"/"selfhost"/"sakura"）或 None, "tunnel": 隧道名或 ID, "host": 节点地址,
     "relay_port": 中继口（= 隧道远程端口）, "node": 节点 ID（自建节点和早期记录为 None）,
     "nodes": {隧道类型: 节点 ID}，这个存档的牵线隧道在 Lolia/樱花上选的节点（关闭后保留，下次开启用），
     "public_v4": 是否把本机公网 IPv4 作为直连候选告诉好友（要在路由器把直连端口的 UDP 转发到本机；仅 IPv6 房间不用）}。
    关闭（enabled 为 False）时密钥和隧道信息都保留，隧道也不删，重新开启复用同一条隧道、房间码不变；
    删除存档时按这里记的隧道删除。"""
    raw = (load_settings().get(_KEY_NETBRIDGE_HOSTS) or {}).get(str(cluster_path))
    if not isinstance(raw, dict):
        return None
    try:
        key = str(raw["key"])
        bytes.fromhex(key)
        relay = raw.get("relay_port")
        nodes = {str(k): int(v) for k, v in (raw.get("nodes") or {}).items() if v is not None}
        return {"enabled": bool(raw.get("enabled")), "key": key, "direct_port": int(raw["direct_port"]),
                "provider": raw.get("provider") or None, "tunnel": raw.get("tunnel") or None,
                "host": str(raw.get("host") or ""), "relay_port": int(relay) if relay else None,
                "node": int(raw["node"]) if raw.get("node") is not None else None, "nodes": nodes,
                "public_v4": bool(raw.get("public_v4"))}
    except (KeyError, TypeError, ValueError):
        return None


def set_netbridge_host(cluster_path: Path, value: dict | None) -> None:
    data = load_settings()
    hosts = data.get(_KEY_NETBRIDGE_HOSTS) or {}
    if value is None:
        hosts.pop(str(cluster_path), None)
    else:
        hosts[str(cluster_path)] = dict(value)
    data[_KEY_NETBRIDGE_HOSTS] = hosts
    save_settings(data)


def get_netbridge_my_name() -> str:
    return str(load_settings().get(_KEY_NETBRIDGE_MY_NAME) or "")


def set_netbridge_my_name(name: str) -> None:
    """设为空字符串时删掉这一项（改回用 Steam 昵称）。"""
    data = load_settings()
    if name:
        data[_KEY_NETBRIDGE_MY_NAME] = name
    else:
        data.pop(_KEY_NETBRIDGE_MY_NAME, None)
    save_settings(data)


def get_netbridge_random_name() -> str:
    return str(load_settings().get(_KEY_NETBRIDGE_RANDOM_NAME) or "")


def set_netbridge_random_name(name: str) -> None:
    data = load_settings()
    data[_KEY_NETBRIDGE_RANDOM_NAME] = name
    save_settings(data)


def get_netbridge_recent_rooms() -> list:
    """「加入好友房间」的最近房间原始列表（校验、排序由 recent_rooms.load 负责）。"""
    raw = load_settings().get(_KEY_NETBRIDGE_RECENT_ROOMS)
    return raw if isinstance(raw, list) else []


def set_netbridge_recent_rooms(rooms: list) -> None:
    data = load_settings()
    if rooms:
        data[_KEY_NETBRIDGE_RECENT_ROOMS] = list(rooms)
    else:
        data.pop(_KEY_NETBRIDGE_RECENT_ROOMS, None)
    save_settings(data)


def get_netbridge_enabled_clusters() -> list[str]:
    """开着好友直连房间的存档路径（房主桥接在 DSTCamp 运行期间常驻）。"""
    hosts = load_settings().get(_KEY_NETBRIDGE_HOSTS) or {}
    return [path for path, raw in hosts.items() if isinstance(raw, dict) and raw.get("enabled")]


def get_netbridge_direct_ports() -> dict[str, int]:
    """各存档已分配的好友直连直连端口（分配新端口时避开）。"""
    result = {}
    for path, raw in (load_settings().get(_KEY_NETBRIDGE_HOSTS) or {}).items():
        try:
            result[path] = int(raw["direct_port"])
        except (KeyError, TypeError, ValueError):
            continue
    return result


def get_lolia_client_id() -> str | None:
    """用户自己创建的 Lolia OAuth 应用 client_id；没填过返回 None（用内置的）。"""
    return load_settings().get(_KEY_LOLIA_CLIENT_ID) or None


def set_lolia_client_id(client_id: str | None) -> None:
    data = load_settings()
    if client_id:
        data[_KEY_LOLIA_CLIENT_ID] = client_id
    else:
        data.pop(_KEY_LOLIA_CLIENT_ID, None)
    save_settings(data)


def get_lolia_last_node_id() -> int | None:
    """记住上次选中的 Lolia 节点 ID，纯 UI 偏好（下次预选）。"""
    raw = load_settings().get(_KEY_LOLIA_LAST_NODE)
    try:
        return int(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


def set_lolia_last_node_id(node_id: int | None) -> None:
    data = load_settings()
    if node_id is not None:
        data[_KEY_LOLIA_LAST_NODE] = int(node_id)
    else:
        data.pop(_KEY_LOLIA_LAST_NODE, None)
    save_settings(data)

def get_selfhost_ssh_connection() -> dict | None:
    """SSH 远程部署对话框记住的上次连接信息（host/port/username）——
    绝不包含密码，密码按用户明确要求从不落盘，每次都要现输。"""
    return load_settings().get(_KEY_SELFHOST_SSH_CONNECTION) or None


def set_selfhost_ssh_connection(host: str, port: int, username: str) -> None:
    data = load_settings()
    data[_KEY_SELFHOST_SSH_CONNECTION] = {"host": host, "port": int(port), "username": username}
    save_settings(data)


def get_lobby_accel_enabled() -> bool:
    """是否启用自建 frps 的实验性大厅加速。"""
    return bool(load_settings().get(_KEY_LOBBY_ACCEL_ENABLED, False))


def set_lobby_accel_enabled(value: bool) -> None:
    data = load_settings()
    data[_KEY_LOBBY_ACCEL_ENABLED] = bool(value)
    save_settings(data)


def get_lobby_accel_mihomo_path() -> Path | None:
    """用户自行提供的 Mihomo 可执行文件；第三方二进制不随设置复制。"""
    raw = load_settings().get(_KEY_LOBBY_ACCEL_MIHOMO_PATH)
    return Path(raw) if raw else None


def get_lobby_accel_mihomo_sha256() -> str | None:
    raw = load_settings().get(_KEY_LOBBY_ACCEL_MIHOMO_SHA256)
    return str(raw).lower() if raw else None


def set_lobby_accel_mihomo_path(path: Path | None, sha256: str | None = None) -> None:
    data = load_settings()
    if path is None:
        data.pop(_KEY_LOBBY_ACCEL_MIHOMO_PATH, None)
        data.pop(_KEY_LOBBY_ACCEL_MIHOMO_SHA256, None)
    else:
        data[_KEY_LOBBY_ACCEL_MIHOMO_PATH] = str(path)
        if sha256:
            data[_KEY_LOBBY_ACCEL_MIHOMO_SHA256] = str(sha256).lower()
        else:
            data.pop(_KEY_LOBBY_ACCEL_MIHOMO_SHA256, None)
    save_settings(data)


def get_lobby_accel_wireguard() -> dict | None:
    data = load_settings()
    public_key = data.get(_KEY_LOBBY_ACCEL_WG_SERVER_PUBLIC_KEY)
    if not public_key:
        return None
    try:
        port = int(data.get(_KEY_LOBBY_ACCEL_WG_PORT, 51820))
    except (TypeError, ValueError):
        return None
    if not 1 <= port <= 65535:
        return None
    return {"port": port, "server_public_key": str(public_key)}


def set_lobby_accel_wireguard(port: int, server_public_key: str) -> None:
    port = int(port)
    if not 1 <= port <= 65535:
        raise ValueError("WireGuard 端口必须在 1..65535")
    data = load_settings()
    data[_KEY_LOBBY_ACCEL_WG_PORT] = port
    data[_KEY_LOBBY_ACCEL_WG_SERVER_PUBLIC_KEY] = server_public_key.strip()
    save_settings(data)


def get_global_tokens() -> list[str]:
    """全局令牌池（所有存档共享）：复制出的服务器存档没有令牌时自动取第一个；启动时再按新旧格式和占用状态
    选择可用项（见 token_scheduler.py）。"""
    tokens = load_settings().get(_KEY_GLOBAL_TOKENS) or []
    return [tok for tok in tokens if isinstance(tok, str) and tok]


def set_global_tokens(tokens: list[str]) -> None:
    data = load_settings()
    data[_KEY_GLOBAL_TOKENS] = list(tokens)
    save_settings(data)


def get_token_holds() -> dict[str, dict]:
    """读取新令牌疑似未在 Klei 端释放的本机记录。

    ``retry_at`` 之前不自动选用；``failures`` 为连续冲突次数，决定下次等待时长；缺这两项的旧记录视为可立即重试。"""
    raw = load_settings().get(_KEY_TOKEN_HOLDS) or {}
    if not isinstance(raw, dict):
        return {}
    result = {}
    for fingerprint, item in raw.items():
        if (
            isinstance(fingerprint, str)
            and isinstance(item, dict)
            and item.get("state") in ("crashed", "conflict")
        ):
            try:
                since = float(item.get("since", 0) or 0)
            except (TypeError, ValueError):
                since = 0.0
            try:
                retry_at = float(item.get("retry_at", 0) or 0)
                failures = int(item.get("failures", 0) or 0)
            except (TypeError, ValueError):
                retry_at, failures = 0.0, 0
            result[fingerprint] = {
                "state": item["state"],
                "cluster_key": str(item.get("cluster_key", "")),
                "cluster_name": str(item.get("cluster_name", "")),
                "since": since,
                "retry_at": retry_at,
                "failures": failures,
            }
    return result


def blocking_token_holds(now: float) -> dict[str, dict]:
    """仍在等待期内（``retry_at`` 未到）的令牌记录；过了等待期的令牌允许再试一次。"""
    return {fingerprint: item for fingerprint, item in get_token_holds().items() if item["retry_at"] > now}


def set_token_hold(
    fingerprint: str, *, state: str, cluster_key: str,
    cluster_name: str, since: float, retry_at: float = 0.0, failures: int = 0,
) -> None:
    if state not in ("crashed", "conflict"):
        raise ValueError(f"unsupported token hold state: {state}")
    data = load_settings()
    holds = get_token_holds()
    holds[fingerprint] = {
        "state": state,
        "cluster_key": cluster_key,
        "cluster_name": cluster_name,
        "since": float(since),
        "retry_at": float(retry_at),
        "failures": int(failures),
    }
    data[_KEY_TOKEN_HOLDS] = holds
    save_settings(data)


def clear_token_hold(fingerprint: str) -> None:
    data = load_settings()
    holds = get_token_holds()
    if fingerprint not in holds:
        return
    del holds[fingerprint]
    if holds:
        data[_KEY_TOKEN_HOLDS] = holds
    else:
        data.pop(_KEY_TOKEN_HOLDS, None)
    save_settings(data)


def _cluster_flag(settings_key: str, cluster_key: str) -> bool:
    raw = load_settings().get(settings_key) or []
    return isinstance(raw, list) and cluster_key in raw


def _set_cluster_flag(settings_key: str, cluster_key: str, enabled: bool) -> None:
    data = load_settings()
    raw = data.get(settings_key)
    keys = [key for key in raw if isinstance(key, str)] if isinstance(raw, list) else []
    keys = [key for key in keys if key != cluster_key]
    if enabled:
        keys.append(cluster_key)
    if keys:
        data[settings_key] = keys
    else:
        data.pop(settings_key, None)
    save_settings(data)


def get_auto_restart_enabled(cluster_key: str) -> bool:
    """存档是否开启崩溃自动重启（按存档单独设置，默认关闭）。"""
    return _cluster_flag(_KEY_AUTO_RESTART_CLUSTERS, cluster_key)


def set_auto_restart_enabled(cluster_key: str, enabled: bool) -> None:
    _set_cluster_flag(_KEY_AUTO_RESTART_CLUSTERS, cluster_key, enabled)


def get_update_restart_enabled(cluster_key: str) -> bool:
    """存档是否开启「有更新时自动更新并重启」（按存档单独设置，默认关闭）。"""
    return _cluster_flag(_KEY_UPDATE_RESTART_CLUSTERS, cluster_key)


def set_update_restart_enabled(cluster_key: str, enabled: bool) -> None:
    _set_cluster_flag(_KEY_UPDATE_RESTART_CLUSTERS, cluster_key, enabled)


UPDATE_COUNTDOWN_MINUTES_RANGE = (0, 30)
UPDATE_COUNTDOWN_MINUTES_DEFAULT = 5


def get_update_countdown_minutes() -> int:
    """有更新自动重启时，有玩家在线先在游戏内倒计时几分钟（0 为立即重启）。"""
    low, high = UPDATE_COUNTDOWN_MINUTES_RANGE
    try:
        return min(max(int(load_settings().get(_KEY_UPDATE_COUNTDOWN_MINUTES, UPDATE_COUNTDOWN_MINUTES_DEFAULT)), low), high)
    except (TypeError, ValueError):
        return UPDATE_COUNTDOWN_MINUTES_DEFAULT


def set_update_countdown_minutes(minutes: int) -> int:
    """保存倒计时分钟数，返回实际保存（夹到合法范围后）的值。"""
    low, high = UPDATE_COUNTDOWN_MINUTES_RANGE
    try:
        value = min(max(int(minutes), low), high)
    except (TypeError, ValueError):
        value = UPDATE_COUNTDOWN_MINUTES_DEFAULT
    data = load_settings()
    data[_KEY_UPDATE_COUNTDOWN_MINUTES] = value
    save_settings(data)
    return value


def get_sound_limit_dismissed(cluster_key: str) -> int | None:
    """存档开服前「音效文件太多」选了不再提醒时记下的文件数上界；没选过为 None。"""
    raw = (load_settings().get(_KEY_SOUND_LIMIT_DISMISSED) or {})
    value = raw.get(cluster_key) if isinstance(raw, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def set_sound_limit_dismissed(cluster_key: str, max_files: int) -> None:
    data = load_settings()
    raw = data.get(_KEY_SOUND_LIMIT_DISMISSED)
    dismissed = dict(raw) if isinstance(raw, dict) else {}
    dismissed[cluster_key] = int(max_files)
    data[_KEY_SOUND_LIMIT_DISMISSED] = dismissed
    save_settings(data)


# 崩溃后换用空闲令牌前的等待分钟数：默认 0 = 有空闲令牌就立即换、马上上线（换下的令牌约半小时后
# 释放、等待标记到期即恢复可用）；想省令牌可调大，让原令牌先等 Klei 释放。
# 上限要小于自动重启总等待 2 小时，否则永远轮不到换令牌
TOKEN_SWITCH_MINUTES_DEFAULT = 0
TOKEN_SWITCH_MINUTES_RANGE = (0, 110)


def get_token_switch_on_timeout() -> bool:
    """自动重启等原令牌超时（get_token_switch_after_minutes()）仍在注册冲突时，是否换用令牌池里的其它令牌（默认开启）。"""
    return load_settings().get(_KEY_TOKEN_SWITCH_ON_TIMEOUT, True) is not False


def set_token_switch_on_timeout(enabled: bool) -> None:
    data = load_settings()
    data[_KEY_TOKEN_SWITCH_ON_TIMEOUT] = bool(enabled)
    save_settings(data)


def _clamp_switch_minutes(value) -> int:
    low, high = TOKEN_SWITCH_MINUTES_RANGE
    try:
        return min(max(int(value), low), high)
    except (TypeError, ValueError):
        return TOKEN_SWITCH_MINUTES_DEFAULT


def get_token_switch_after_minutes() -> int:
    """崩溃后原令牌持续注册冲突多少分钟才换令牌，超出范围的旧值按边界处理。"""
    return _clamp_switch_minutes(load_settings().get(_KEY_TOKEN_SWITCH_AFTER_MINUTES, TOKEN_SWITCH_MINUTES_DEFAULT))


def set_token_switch_after_minutes(minutes: int) -> int:
    """保存换令牌等待分钟数，返回实际保存（夹到合法范围后）的值。"""
    value = _clamp_switch_minutes(minutes)
    data = load_settings()
    data[_KEY_TOKEN_SWITCH_AFTER_MINUTES] = value
    save_settings(data)
    return value


def prune_token_holds(tokens: list[str], expire_before: float | None = None) -> None:
    """删除已不在令牌池中的等待记录；给了 ``expire_before`` 时，更早的记录也删除
    （存档换用别的令牌后，旧令牌的记录永远不会因注册成功而清除）。"""
    from dstools.shared.token_manager import token_fingerprint

    allowed = {token_fingerprint(token) for token in tokens if token}
    data = load_settings()
    holds = {
        fingerprint: item
        for fingerprint, item in get_token_holds().items()
        if fingerprint in allowed and (expire_before is None or item["since"] >= expire_before)
    }
    if holds:
        data[_KEY_TOKEN_HOLDS] = holds
    else:
        data.pop(_KEY_TOKEN_HOLDS, None)
    save_settings(data)


def get_mod_presets() -> list[dict]:
    """取全部 Mod 配置集原始数据（list），转换与校验由 mod/presets.py 负责。"""
    raw = load_settings().get(_KEY_MOD_PRESETS) or []
    return raw if isinstance(raw, list) else []


def set_mod_presets(presets: list[dict]) -> None:
    data = load_settings()
    data[_KEY_MOD_PRESETS] = list(presets)
    save_settings(data)


UPDATE_WAIT_EMPTY_MINUTES_RANGE = (10, 360)
UPDATE_WAIT_EMPTY_MINUTES_DEFAULT = 60


def get_update_wait_empty() -> bool:
    """有更新自动重启时，有玩家在线是否先等玩家都离开（默认否：直接倒计时）。"""
    return load_settings().get(_KEY_UPDATE_WAIT_EMPTY, False) is True


def set_update_wait_empty(enabled: bool) -> None:
    data = load_settings()
    data[_KEY_UPDATE_WAIT_EMPTY] = bool(enabled)
    save_settings(data)


def get_update_wait_empty_minutes() -> int:
    """等玩家都离开最多等几分钟，到时仍有人就改为倒计时重启。"""
    low, high = UPDATE_WAIT_EMPTY_MINUTES_RANGE
    try:
        return min(max(int(load_settings().get(_KEY_UPDATE_WAIT_EMPTY_MINUTES, UPDATE_WAIT_EMPTY_MINUTES_DEFAULT)), low),
                   high)
    except (TypeError, ValueError):
        return UPDATE_WAIT_EMPTY_MINUTES_DEFAULT


def set_update_wait_empty_minutes(minutes: int) -> int:
    low, high = UPDATE_WAIT_EMPTY_MINUTES_RANGE
    try:
        value = min(max(int(minutes), low), high)
    except (TypeError, ValueError):
        value = UPDATE_WAIT_EMPTY_MINUTES_DEFAULT
    data = load_settings()
    data[_KEY_UPDATE_WAIT_EMPTY_MINUTES] = value
    save_settings(data)
    return value


def get_hang_restart_enabled() -> bool:
    """世界卡死（长时间不响应控制台命令）时是否强制结束、按崩溃自动重启（默认开启；存档还要开着崩溃自动重启）。"""
    return load_settings().get(_KEY_HANG_RESTART, True) is not False


def set_hang_restart_enabled(enabled: bool) -> None:
    data = load_settings()
    data[_KEY_HANG_RESTART] = bool(enabled)
    save_settings(data)


def get_keep_awake_enabled() -> bool:
    """专服运行期间是否阻止电脑自动睡眠（默认开启）。"""
    return load_settings().get(_KEY_KEEP_AWAKE, True) is not False


def set_keep_awake_enabled(enabled: bool) -> None:
    data = load_settings()
    data[_KEY_KEEP_AWAKE] = bool(enabled)
    save_settings(data)


def get_autostart_enabled() -> bool:
    """是否开机自动启动 DSTCamp 并恢复开服（默认关闭）。"""
    return load_settings().get(_KEY_AUTOSTART, False) is True


def set_autostart_enabled(enabled: bool) -> None:
    data = load_settings()
    data[_KEY_AUTOSTART] = bool(enabled)
    save_settings(data)


def get_launch_resume_enabled() -> bool:
    """打开软件时是否自动恢复上次关闭的服务器（默认关闭）。"""
    return load_settings().get(_KEY_LAUNCH_RESUME, False) is True


def set_launch_resume_enabled(enabled: bool) -> None:
    data = load_settings()
    data[_KEY_LAUNCH_RESUME] = bool(enabled)
    save_settings(data)


def get_launch_resume_delay() -> int:
    """打开软件后等几秒再恢复上次的服务器，只取 LAUNCH_RESUME_DELAYS 里的档位。"""
    value = load_settings().get(_KEY_LAUNCH_RESUME_DELAY)
    return value if value in LAUNCH_RESUME_DELAYS and not isinstance(value, bool) else LAUNCH_RESUME_DELAY_DEFAULT


def set_launch_resume_delay(seconds: int) -> None:
    data = load_settings()
    data[_KEY_LAUNCH_RESUME_DELAY] = seconds if seconds in LAUNCH_RESUME_DELAYS else LAUNCH_RESUME_DELAY_DEFAULT
    save_settings(data)


def get_resume_shards() -> dict[str, list[str]]:
    """开机恢复开服的范围：最近启动过、且没被用户手动停止的世界（存档路径 -> 世界名）。"""
    raw = load_settings().get(_KEY_RESUME_SHARDS)
    if not isinstance(raw, dict):
        return {}
    return {key: [name for name in names if isinstance(name, str)]
            for key, names in raw.items() if isinstance(key, str) and isinstance(names, list)}


def set_resume_shard(cluster_key: str, shard_name: str, running: bool) -> None:
    """世界启动时记下、被用户手动停止时去掉；内容没变不写文件（每次开服都会调用）。"""
    current = get_resume_shards()
    names = current.get(cluster_key, [])
    if (shard_name in names) == running:
        return
    names = [name for name in names if name != shard_name] + ([shard_name] if running else [])
    if names:
        current[cluster_key] = names
    else:
        current.pop(cluster_key, None)
    _save_resume_shards(current)


def forget_resume_shards(pairs) -> None:
    """用户退出程序时确认停掉的世界（(存档路径, 世界名) 列表）：和手动停止一样，开机不再恢复。"""
    current = get_resume_shards()
    changed = False
    for cluster_key, shard_name in pairs:
        names = current.get(cluster_key, [])
        if shard_name in names:
            names = [name for name in names if name != shard_name]
            changed = True
            if names:
                current[cluster_key] = names
            else:
                current.pop(cluster_key, None)
    if changed:
        _save_resume_shards(current)


def note_exit_stopped_shards(pairs) -> None:
    """退出程序时确认停掉的世界：开了「打开软件时恢复」就保留（下次打开软件或开机时恢复），
    否则和手动停止一样，开机不再恢复。"""
    if not get_launch_resume_enabled():
        forget_resume_shards(pairs)


def _save_resume_shards(current: dict[str, list[str]]) -> None:
    data = load_settings()
    if current:
        data[_KEY_RESUME_SHARDS] = current
    else:
        data.pop(_KEY_RESUME_SHARDS, None)
    save_settings(data)


def set_restart_resume(pairs) -> None:
    """程序自更新、重启前要停掉这些世界（(存档路径, 世界名) 列表）：记下来，重启后拉回。"""
    shards: dict[str, list[str]] = {}
    for cluster_key, shard_name in pairs:
        shards.setdefault(cluster_key, []).append(shard_name)
    data = load_settings()
    if shards:
        data[_KEY_RESTART_RESUME] = {"at": time.time(), "shards": shards}
    else:
        data.pop(_KEY_RESTART_RESUME, None)
    save_settings(data)


def take_restart_resume() -> dict[str, list[str]]:
    """取出并清除重启前记下的世界；超过 RESTART_RESUME_MAX_AGE 的作废。"""
    data = load_settings()
    raw = data.pop(_KEY_RESTART_RESUME, None)
    if raw is None:
        return {}
    save_settings(data)
    if not isinstance(raw, dict) or not isinstance(raw.get("at"), (int, float))             or not 0 <= time.time() - raw["at"] <= RESTART_RESUME_MAX_AGE:
        return {}
    shards = raw.get("shards")
    if not isinstance(shards, dict):
        return {}
    return {key: [name for name in names if isinstance(name, str)]
            for key, names in shards.items() if isinstance(key, str) and isinstance(names, list)}
