"""好友直连玩家侧的「最近房间」：连上过的房间码按最近使用排在前面，附用户自己填的备注，下拉框里一键切换。

每条记录 ``{"code": 房间码原文, "alias": 备注, "last": 最后连上的时间戳, "fail": 上次连接是否没连上,
"custom": 备注是不是用户自己填的}``，存在 settings.json（同房主侧的房间密钥）。
用户自己填的备注优先显示，房主改房间名不影响；没自己填时备注取房主的房间名，房主改名后跟着变。
同一个房间（中继节点、端口、密钥相同；兜底 IP 不算）只留一条：房主重新复制的房间码兜底 IP 可能变了，
新连上时换成新的房间码原文、保留原备注。房间码等同进房凭证，只存本机，不进日志和日志包。
"""

from dstools.features.netbridge import room_code
from dstools.i18n import t

MAX_ROOMS = 10
MAX_ALIAS = 24


def clean_alias(alias: str) -> str:
    """备注去掉首尾空白、换行，限制长度（下拉框一行放得下）。"""
    return " ".join(str(alias or "").split())[:MAX_ALIAS]


def load(raw) -> list[dict]:
    """从设置里读出的原始列表：丢掉解析不了的房间码和重复的房间，按最近使用排序。"""
    rooms, seen = [], []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        try:
            code = room_code.decode(str(item.get("code") or ""))
            last = float(item.get("last") or 0)
        except (room_code.RoomCodeError, TypeError, ValueError):
            continue
        if any(code.same_room(other) for other in seen):
            continue
        seen.append(code)
        # 旧记录没有 custom：分不清是不是自己填的，按自己填的处理（保持现在看到的名字）
        rooms.append({"code": str(item["code"]).strip(), "alias": clean_alias(item.get("alias")), "last": last,
                      "fail": bool(item.get("fail")), "custom": bool(item.get("custom", True))})
    rooms.sort(key=lambda r: r["last"], reverse=True)
    return rooms[:MAX_ROOMS]


def find(rooms: list[dict], code: room_code.RoomCode) -> int:
    """同一个房间在列表里的位置，没有返回 -1。"""
    for index, room in enumerate(rooms):
        try:
            if room_code.decode(room["code"]).same_room(code):
                return index
        except room_code.RoomCodeError:
            continue
    return -1


def default_alias(rooms: list[dict]) -> str:
    """没填备注时的默认名：「好友房间 N」，N 取没被占用的最小编号。"""
    used = {room["alias"] for room in rooms}
    n = 1
    while t("netjoin.room_default", n=n) in used:
        n += 1
    return t("netjoin.room_default", n=n)


def remember(rooms: list[dict], code_text: str, alias: str, now: float, custom: bool = True) -> list[dict]:
    """连上房间后记下来，返回新列表（最近的在最前，超出上限丢最旧的）。custom：alias 是不是用户自己填的
    （False 表示自动取的房主房间名）。已有同一个房间：换成这次的房间码原文、更新时间；alias 非空时改用新备注，
    否则保留原备注。"""
    code = room_code.decode(code_text)
    rooms = [dict(room) for room in rooms]
    index = find(rooms, code)
    alias = clean_alias(alias)
    if index >= 0:
        old = rooms.pop(index)
        if not alias:
            alias, custom = old["alias"], old.get("custom", True)
    if not alias:
        alias, custom = default_alias(rooms), False
    rooms.insert(0, {"code": code_text.strip(), "alias": alias, "last": now, "fail": False, "custom": custom})
    return rooms[:MAX_ROOMS]


def follow_room_name(rooms: list[dict], code: room_code.RoomCode, room_name: str) -> list[dict] | None:
    """房主的房间名变了：没自己填备注的房间，备注跟着改成新房间名（不改顺序）。不用改时返回 None。"""
    index = find(rooms, code)
    name = clean_alias(room_name)
    if index < 0 or not name or rooms[index].get("custom", True) or rooms[index]["alias"] == name:
        return None
    rooms = [dict(room) for room in rooms]
    rooms[index]["alias"] = name
    return rooms


def mark_failed(rooms: list[dict], code: room_code.RoomCode) -> list[dict] | None:
    """这次连这个房间没连上：标记「上次没连上」（下拉框里提示，下次连上时 remember 清掉），不改顺序。
    不在列表里或已标记过返回 None（不用保存）。"""
    index = find(rooms, code)
    if index < 0 or rooms[index].get("fail"):
        return None
    rooms = [dict(room) for room in rooms]
    rooms[index]["fail"] = True
    return rooms
