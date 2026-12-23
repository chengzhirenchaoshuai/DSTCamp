"""专服控制台的暂停与玩家操作：拼装发给专服的 Lua 命令，解析它们打印的结果。

均已对照本机游戏脚本（databundles/scripts.zip）核对：
- 暂停：TheNet:SetServerPaused(bool)（mainfunctions.lua 的 SetServerPaused 也是调它）。状态变化时引擎回调
  OnServerPauseDirty，打印 "Server Paused" / "Server Unpaused"；玩家开地图等自动暂停打印 "Server Autopaused"，
  不算手动暂停。真机日志里主世界暂停时洞穴同一秒也打印 "Server Paused"，暂停会同步到所有世界，只发给主世界即可。
  空服暂停（pause_when_empty）打印的是 "Sim paused"，与这里无关。
  坑：只有管理员在线时游戏才接受暂停，否则命令被静默忽略、不报错（真机实测：用别人的令牌开服、自己不在
  adminlist 时无效，加入管理员后有效）。令牌主人进服时自动是管理员（日志 admin=1，未在 adminlist 里）。
  复活、杀死不受此限制。管理员是否在线用 TheNet:GetClientTable() 查：每项带 admin 字段；专服自身也在表里且
  admin=1，要按 performance 字段排除（与本体 c_listplayers 的写法一致）。
- 复活：游戏没有 c_revive；c_godmode 对鬼魂是复活、对活人却是切换无敌，不能直接用。改为按 userid 找到玩家，
  鬼魂发 "respawnfromghost"、尸体发 "respawnfromcorpse"（与 c_godmode 相同，事件不带参数也能处理）。
- 杀死：游戏没有 c_kill；Health:Kill() 对无敌玩家无效，优先用能绕过无敌的 ForceKill()。
- 每个世界的 AllPlayers 只有在本世界的玩家，所以按玩家所在世界发命令。
- 踢出、封禁：与游戏内 /kick、/ban 相同（builtinusercommands.lua），TheNet:Kick/Ban 收的 clientid 就是 userid。
  离线专服实测：各世界的内存黑名单互不同步，主世界那份是准的。从世界执行 Ban 会转交主世界，由主世界记下并把
  存档根目录的 blocklist.txt 按它的内存名单整份重写（格式见 cluster_config/admin_manager.py）；关服不重写。
  运行中只改文件不发命令的话，下一次游戏内封禁会按内存名单写回。运行中增删黑名单的发送顺序见
  qt/pages/server_config.py 的 _blocklist_command。
  不能踢管理员：游戏内 /kick、/ban 对管理员直接拒绝（usercommands.lua 的 cantargetadmin）；真机对令牌主人
  执行 TheNet:Kick 无效（专服自身的 ClientObject 也用令牌主人的 userid），界面对管理员禁用移出。
"""

import re
from dataclasses import dataclass

# 只把格式明确的 userid 拼进 Lua，玩家名字只读不拼，杜绝注入
_USERID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_NONCE_RE = re.compile(r"^[0-9a-f]{4,32}$")
_PAUSE_LINE_RE = re.compile(r"\bServer (Paused|Unpaused|Autopaused)\b")

# 输出行的标记。Lua 里拼接生成（"DSTCamp".."P:"），命令文本本身不含完整标记，
# 专服回显命令时也不会被误当成结果行
_MARK_PREFIX = "DSTCampP:"
_ADMIN_MARK_PREFIX = "DSTCampA:"
_SOUND_MARK_PREFIX = "DSTCampS:"  # features/mod/sound_registry.py 的音效登记查询
_HEART_MARK_PREFIX = "DSTCampH:"  # features/local_service/hang_watch.py 的卡死探测心跳
_ROLLBACK_MARK_PREFIX = "DSTCampR:"  # features/local_service/save_snapshots.py 的回档结果
# 专服把执行的命令记成 RemoteCommandInput: "..."，DSTCamp 自动发的查询都含这段拼接
_QUERY_ECHO_MARK = '"DSTCamp".."'
# 主世界日志里玩家进服、离开的行：出现时重新查询管理员是否在线
_PLAYER_PRESENCE_RE = re.compile(r"\[ClientObject\] Initialized \(authenticated\)|\[Shard\] \(\S+\) disconnected from")

PLAYER_ALIVE = "alive"
PLAYER_GHOST = "ghost"
PLAYER_CORPSE = "corpse"
PLAYER_DEAD = "dead"
REVIVABLE_STATES = (PLAYER_GHOST, PLAYER_CORPSE)


ROLE_OWNER = "owner"  # 开服令牌的主人：专服自身也用这个 userid
ROLE_ADMIN = "admin"


@dataclass(frozen=True)
class OnlinePlayer:
    userid: str
    name: str
    prefab: str
    state: str  # PLAYER_* 之一；未知取值原样保留
    role: str = ""  # ROLE_OWNER、ROLE_ADMIN 或空（普通玩家）

    @property
    def removable(self) -> bool:
        """能否踢出/封禁：游戏内 /kick、/ban 不能对管理员用（cantargetadmin），这里保持一致。"""
        return not self.role


def pause_command(paused: bool) -> str:
    return f"TheNet:SetServerPaused({'true' if paused else 'false'})"


def parse_pause_line(line: str) -> bool | None:
    """一行日志对应的手动暂停状态：Paused→True，Unpaused/Autopaused→False，无关的行→None。"""
    match = _PAUSE_LINE_RE.search(line)
    if match is None:
        return None
    return match.group(1) == "Paused"


def _check_userid(userid: str) -> str:
    if not _USERID_RE.fullmatch(userid):
        raise ValueError(f"非法的玩家 ID：{userid!r}")
    return userid


def _find_player(userid: str) -> str:
    """Lua 片段：在本世界按 userid 找玩家，结果放在局部变量 p（找不到为 nil）。"""
    return (f'local p for _,v in ipairs(AllPlayers) do if v.userid=="{_check_userid(userid)}" '
            "then p=v end end")


def list_players_command(nonce: str) -> str:
    """打印本世界全部玩家，每人一行（标记、userid、名字、角色、状态、身份以 \\t 分隔），最后一行是 END。

    身份取自 TheNet:GetClientTable()：带 performance 的一项是专服自身，它的 userid 就是令牌主人。"""
    if not _NONCE_RE.fullmatch(nonce):
        raise ValueError(f"非法的标记：{nonce!r}")
    return (
        f'local m="DSTCamp".."P:{nonce}" local r={{}} '
        "for _,c in ipairs((TheNet~=nil and TheNet:GetClientTable()) or {}) do "
        'if c.performance~=nil then r[c.userid]="owner" elseif c.admin and r[c.userid]==nil then r[c.userid]="admin" end '
        "end "
        "for _,p in ipairs(AllPlayers) do "
        'local h=p.components.health '
        'local s=(p:HasTag("playerghost") and "ghost") or (p:HasTag("corpse") and "corpse") '
        'or ((h~=nil and h:IsDead()) and "dead") or "alive" '
        'local n=string.gsub(tostring(p.name),"[\\t\\r\\n]"," ") '
        'print(m.."\\t"..tostring(p.userid).."\\t"..n.."\\t"..tostring(p.prefab).."\\t"..s.."\\t"..(r[p.userid] or "")) '
        "end "
        'print(m.."\\tEND")'
    )


def parse_player_lines(lines, nonce: str) -> tuple[list[OnlinePlayer], bool]:
    """从日志行里取出 list_players_command(nonce) 的结果，返回（玩家列表, 是否已读到 END）。"""
    marker = f"{_MARK_PREFIX}{nonce}\t"
    players: list[OnlinePlayer] = []
    done = False
    for line in lines:
        index = line.find(marker)
        if index < 0:
            continue
        fields = line[index + len(marker):].rstrip("\r\n").split("\t")
        if fields[0] == "END":
            done = True
            break
        if len(fields) >= 4:
            role = fields[4].strip() if len(fields) >= 5 else ""
            players.append(OnlinePlayer(fields[0], fields[1], fields[2], fields[3].strip(),
                                        role if role in (ROLE_OWNER, ROLE_ADMIN) else ""))
    return players, done


def admin_query_command(nonce: str) -> str:
    """打印一行：标记、在线管理员数、在线玩家数（不含专服自身），以 \\t 分隔。"""
    if not _NONCE_RE.fullmatch(nonce):
        raise ValueError(f"非法的标记：{nonce!r}")
    return (
        f'local m="DSTCamp".."A:{nonce}" local a,n=0,0 '
        "for _,c in ipairs(TheNet:GetClientTable() or {}) do "
        "if c.performance==nil then n=n+1 if c.admin then a=a+1 end end end "
        'print(m.."\\t"..a.."\\t"..n)'
    )


def parse_admin_line(lines, nonce: str) -> tuple[int, int] | None:
    """取出 admin_query_command(nonce) 的结果（在线管理员数, 在线玩家数）；还没读到时返回 None。"""
    marker = f"{_ADMIN_MARK_PREFIX}{nonce}\t"
    for line in lines:
        index = line.find(marker)
        if index < 0:
            continue
        fields = line[index + len(marker):].split("\t")
        try:
            return int(fields[0]), int(fields[1])
        except (IndexError, ValueError):
            return None
    return None


def is_player_presence_line(line: str) -> bool:
    """主世界日志里是否是玩家进服/离开的行（据此重新查询管理员是否在线）。"""
    return _PLAYER_PRESENCE_RE.search(line) is not None


def is_query_output(line: str) -> bool:
    """是不是 DSTCamp 自动查询的结果行或命令回显（控制台不显示它们）。"""
    return (_MARK_PREFIX in line or _ADMIN_MARK_PREFIX in line or _SOUND_MARK_PREFIX in line
            or _HEART_MARK_PREFIX in line or _ROLLBACK_MARK_PREFIX in line or _QUERY_ECHO_MARK in line)


def revive_command(userid: str) -> str:
    """复活一名鬼魂或尸体状态的玩家；活着的玩家不受影响。"""
    return (f"{_find_player(userid)} if p then "
            'if p:HasTag("playerghost") then p:PushEvent("respawnfromghost") '
            'elseif p:HasTag("corpse") then p:PushEvent("respawnfromcorpse") end end')


def revive_all_command() -> str:
    """复活本世界所有鬼魂和尸体状态的玩家。"""
    return ("for _,p in ipairs(AllPlayers) do "
            'if p:HasTag("playerghost") then p:PushEvent("respawnfromghost") '
            'elseif p:HasTag("corpse") then p:PushEvent("respawnfromcorpse") end end')


def kill_command(userid: str) -> str:
    """杀死一名活着的玩家；开了无敌也有效（ForceKill），已是鬼魂的不受影响。"""
    return (f"{_find_player(userid)} "
            'if p and not p:HasTag("playerghost") and p.components.health~=nil '
            "and not p.components.health:IsDead() then local h=p.components.health "
            "if h.ForceKill then h:ForceKill() else h:Kill() end end")


def kick_command(userid: str) -> str:
    """把玩家踢出服务器（断开连接，对方可以马上重新加入）。与游戏内 /kick 相同，userid 即 clientid。"""
    return f'TheNet:Kick("{_check_userid(userid)}")'


def ban_command(userid: str) -> str:
    """封禁玩家：断开连接并加入黑名单（与游戏内 /ban 相同）。对不在线的 ID 也有效。"""
    return f'TheNet:Ban("{_check_userid(userid)}")'


def unban_command(userid: str) -> str:
    """解封：从运行中专服的内存黑名单里删掉这个 ID（与游戏「服务器管理 → 封禁」页删除一条的做法相同）。"""
    return ('local l={} for _,v in ipairs(TheNet:GetBlacklist() or {}) do '
            f'if v.userid~="{_check_userid(userid)}" then table.insert(l,v) end end TheNet:SetBlacklist(l)')
