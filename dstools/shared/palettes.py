"""各颜色主题的调色板（纯数据）。新增颜色键须全部主题同时添加（测试会校验键一致）。

ORNAMENT / ORNAMENT_ACCENT：窗口点缀外框描边的浅色段 / 左上角最浓处。
"""

# 浅色主题共用的语义色（各主题取值相同）。半透明的键只存颜色，透明度由用到的地方决定。
_LIGHT_SHARED = {
    "ON_PRIMARY": "#FFFFFF",  # 压在主色、错误色等实心色块上的文字与图形
    "INPUT_BG": "#FFFFFF",  # 输入框、下拉框、列表、日志框底色（样式表里按 200/255 半透明）
    "OVERLAY": "#FFFFFF",  # 假透明截图上的压淡层、导出图片横幅上的高光
    "WARNING": "#8d6e00", "WARNING_BG": "#FBF3DC",  # 警告文字 / V1 标签底色
    "INFO": "#607d8b",  # 中性说明横幅
    "EMPHASIS": "#ff9800",  # 世界设置里"最多/最快"一档的强调色
    "CONTROL_OFF": "#bdbdbd",  # 开关关闭、Mod 停用、无链接
    "CONTROL_ON_DISABLED": "#a5d6a7", "CONTROL_OFF_DISABLED": "#e0e0e0",  # 禁用状态的开关
    "DISABLED_BG": "#cfd8dc", "DISABLED_FG": "#90a4ae",  # Mod 面板锁定的配置按钮
    "TOOLTIP_BG": "#ffffe0", "TOOLTIP_TEXT": "#2e3438", "TOOLTIP_BORDER": "#b0b0a0",
}

THEMES = {
    "gray": {
        "PRIMARY": "#8A97A3", "PRIMARY_DARK": "#6B7A87", "PRIMARY_LIGHT": "#E7ECEF",
        "BG_SOFT": "#F4F6F7", "ACCENT": "#5C7A89", "TEXT": "#2E3438", "TEXT_MUTED": "#565E65",
        "CARD_BG": "#FDFEFE", "CARD_BG_ALT": "#EFF3F4", "CARD_BORDER": "#D6DEE1",
        "SHADOW": "#C9D3D6", "ERROR": "#c62828", "SUCCESS": "#2E7D32", "HEADING": "#33393D",
        "BANNER_BG": "#fff3cd", "BANNER_TEXT": "#856404",
        "ORNAMENT": "#B9C3CA", "ORNAMENT_ACCENT": "#5C7A89",
        **_LIGHT_SHARED,
        "FONT_SIZE_XL": 18, "FONT_SIZE_LG": 15, "FONT_SIZE_MD": 12,
        "FONT_SIZE_BASE": 11, "FONT_SIZE_SM": 10, "FONT_SIZE_XS": 9,
    },
    "mint": {
        "PRIMARY": "#6FCF97", "PRIMARY_DARK": "#57BF84", "PRIMARY_LIGHT": "#D7F5E4",
        "BG_SOFT": "#E8F8F0", "ACCENT": "#2D9CDB", "TEXT": "#2F3E46", "TEXT_MUTED": "#525F63",
        "CARD_BG": "#FFFFFF", "CARD_BG_ALT": "#F4FBF7", "CARD_BORDER": "#CFEEDD",
        "SHADOW": "#C9E4D8", "ERROR": "#c62828", "SUCCESS": "#2E7D32", "HEADING": "#37474f",
        "BANNER_BG": "#fff3cd", "BANNER_TEXT": "#856404",
        "ORNAMENT": "#9BDDB8", "ORNAMENT_ACCENT": "#3FAE74",
        **_LIGHT_SHARED,
        "FONT_SIZE_XL": 18, "FONT_SIZE_LG": 15, "FONT_SIZE_MD": 12,
        "FONT_SIZE_BASE": 11, "FONT_SIZE_SM": 10, "FONT_SIZE_XS": 9,
    },
    "sky": {
        "PRIMARY": "#4FB0E8", "PRIMARY_DARK": "#3596D1", "PRIMARY_LIGHT": "#D6EEFB",
        "BG_SOFT": "#EBF7FD", "ACCENT": "#1E7FC2", "TEXT": "#24384A", "TEXT_MUTED": "#4D606B",
        "CARD_BG": "#FFFFFF", "CARD_BG_ALT": "#F3FAFE", "CARD_BORDER": "#CBE7F7",
        "SHADOW": "#BFDDEE", "ERROR": "#c62828", "SUCCESS": "#2E7D32", "HEADING": "#2C4A63",
        "BANNER_BG": "#fff3cd", "BANNER_TEXT": "#856404",
        "ORNAMENT": "#A9DCF5", "ORNAMENT_ACCENT": "#3A9BD9",
        **_LIGHT_SHARED,
        "FONT_SIZE_XL": 18, "FONT_SIZE_LG": 15, "FONT_SIZE_MD": 12,
        "FONT_SIZE_BASE": 11, "FONT_SIZE_SM": 10, "FONT_SIZE_XS": 9,
    },
    "twilight": {
        "PRIMARY": "#3E5BA8", "PRIMARY_DARK": "#2C437F", "PRIMARY_LIGHT": "#DCE2F3",
        "BG_SOFT": "#EDF0F8", "ACCENT": "#6C5FD3", "TEXT": "#232B40", "TEXT_MUTED": "#535A6B",
        "CARD_BG": "#FFFFFF", "CARD_BG_ALT": "#F4F6FB", "CARD_BORDER": "#D3DAEE",
        "SHADOW": "#C3CCE4", "ERROR": "#c62828", "SUCCESS": "#2E7D32", "HEADING": "#26335A",
        "BANNER_BG": "#fdecc8", "BANNER_TEXT": "#7a5a12",
        "ORNAMENT": "#8FA3D6", "ORNAMENT_ACCENT": "#23356E",
        **_LIGHT_SHARED,
        "FONT_SIZE_XL": 18, "FONT_SIZE_LG": 15, "FONT_SIZE_MD": 12,
        "FONT_SIZE_BASE": 11, "FONT_SIZE_SM": 10, "FONT_SIZE_XS": 9,
    },
    "campfire": {
        "PRIMARY": "#E8A33D", "PRIMARY_DARK": "#C9822A", "PRIMARY_LIGHT": "#FBE7C6",
        "BG_SOFT": "#FBF2E3", "ACCENT": "#D9534F", "TEXT": "#4A3728", "TEXT_MUTED": "#685A4A",
        "CARD_BG": "#FFFFFF", "CARD_BG_ALT": "#FDF6EC", "CARD_BORDER": "#F0DBB4",
        "SHADOW": "#E8D2A0", "ERROR": "#c62828", "SUCCESS": "#2E7D32", "HEADING": "#6B4A28",
        "BANNER_BG": "#fde3df", "BANNER_TEXT": "#a3392f",
        "ORNAMENT": "#F2B54A", "ORNAMENT_ACCENT": "#E0583A",
        **_LIGHT_SHARED,
        "FONT_SIZE_XL": 18, "FONT_SIZE_LG": 15, "FONT_SIZE_MD": 12,
        "FONT_SIZE_BASE": 11, "FONT_SIZE_SM": 10, "FONT_SIZE_XS": 9,
    },
    "sakura": {
        "PRIMARY": "#F27CA0", "PRIMARY_DARK": "#D85F87", "PRIMARY_LIGHT": "#FBD9E4",
        "BG_SOFT": "#FFF0F5", "ACCENT": "#9B6FB3", "TEXT": "#4A2E39", "TEXT_MUTED": "#70545F",
        "CARD_BG": "#FFFFFF", "CARD_BG_ALT": "#FFF5F8", "CARD_BORDER": "#F5C4D3",
        "SHADOW": "#F0B8CB", "ERROR": "#c62828", "SUCCESS": "#2E7D32", "HEADING": "#7A3B54",
        "BANNER_BG": "#fff3cd", "BANNER_TEXT": "#856404",
        "ORNAMENT": "#F9B3CA", "ORNAMENT_ACCENT": "#E0507F",
        **_LIGHT_SHARED,
        "FONT_SIZE_XL": 18, "FONT_SIZE_LG": 15, "FONT_SIZE_MD": 12,
        "FONT_SIZE_BASE": 11, "FONT_SIZE_SM": 10, "FONT_SIZE_XS": 9,
    },
}
THEME_NAMES = ["gray", "mint", "sky", "twilight", "campfire", "sakura"]  # 菜单里出现的顺序

# ── 深色模式 ─────────────────────────────────────────────────────────────
# 与颜色主题正交：每个颜色主题有一套深色版。中性色（底色、卡片、文字、边框、状态色）各主题共用，
# 只有主色、强调色和点缀描边随主题。取色时核对过对比度：正文/卡片 11.5，次要文字/卡片 6.3，
# 白字/主色 ≥ 4.4，强调色/卡片 ≥ 5.7，状态色/卡片 ≥ 4.6。
# PRIMARY_LIGHT 在深色下是"带主题色调的深色块"（悬停、选中、未选页签、禁用按钮的底），
# CONTROL_ON_DISABLED 取主色与卡片色各半。
_DARK_SHARED = {
    "BG_SOFT": "#1C1F22", "TEXT": "#E2E5E8", "TEXT_MUTED": "#A4ACB3",
    "CARD_BG": "#26292D", "CARD_BG_ALT": "#2C3035", "CARD_BORDER": "#3B4046",
    "SHADOW": "#121416", "ERROR": "#EF6461", "SUCCESS": "#5CB860", "HEADING": "#EEF0F2",
    "BANNER_BG": "#3A3220", "BANNER_TEXT": "#F0C674",
    "ON_PRIMARY": "#FFFFFF", "INPUT_BG": "#16181B", "OVERLAY": "#202327",
    "WARNING": "#D9B040", "WARNING_BG": "#3A3220", "INFO": "#97A9B3", "EMPHASIS": "#FFA53D",
    "CONTROL_OFF": "#5A6168", "CONTROL_OFF_DISABLED": "#383C41",
    "DISABLED_BG": "#3A3F45", "DISABLED_FG": "#7A838B",
    "TOOLTIP_BG": "#30343A", "TOOLTIP_TEXT": "#E2E5E8", "TOOLTIP_BORDER": "#4A5057",
}

_DARK_ACCENTS = {
    "gray": {"PRIMARY": "#5E6F7D", "PRIMARY_DARK": "#4E5D69", "PRIMARY_LIGHT": "#343C43", "ACCENT": "#8EB2C3",
             "CONTROL_ON_DISABLED": "#424C55", "ORNAMENT": "#4A5560", "ORNAMENT_ACCENT": "#8EB2C3"},
    "mint": {"PRIMARY": "#2E8452", "PRIMARY_DARK": "#256D44", "PRIMARY_LIGHT": "#22392D", "ACCENT": "#62B3E8",
             "CONTROL_ON_DISABLED": "#2A563F", "ORNAMENT": "#2F5E45", "ORNAMENT_ACCENT": "#6FCF97"},
    "sky": {"PRIMARY": "#2A79AE", "PRIMARY_DARK": "#226592", "PRIMARY_LIGHT": "#1F3445", "ACCENT": "#72BCEE",
            "CONTROL_ON_DISABLED": "#28516D", "ORNAMENT": "#2B4F68", "ORNAMENT_ACCENT": "#4FB0E8"},
    "twilight": {"PRIMARY": "#4A62B2", "PRIMARY_DARK": "#3D5199", "PRIMARY_LIGHT": "#2A3150", "ACCENT": "#A79EF2",
                 "CONTROL_ON_DISABLED": "#38456F", "ORNAMENT": "#3A4A7A", "ORNAMENT_ACCENT": "#8FA3D6"},
    "campfire": {"PRIMARY": "#A9691C", "PRIMARY_DARK": "#8E5817", "PRIMARY_LIGHT": "#3E3122", "ACCENT": "#F2827E",
                 "CONTROL_ON_DISABLED": "#674924", "ORNAMENT": "#6B4E26", "ORNAMENT_ACCENT": "#F2B54A"},
    "sakura": {"PRIMARY": "#B84A72", "PRIMARY_DARK": "#9E3D61", "PRIMARY_LIGHT": "#43293A", "ACCENT": "#C9A2E2",
               "CONTROL_ON_DISABLED": "#6F394F", "ORNAMENT": "#6E3A50", "ORNAMENT_ACCENT": "#F27CA0"},
}

# 字号与浅色版相同，直接沿用
DARK_THEMES = {
    name: {**{k: v for k, v in THEMES[name].items() if k.startswith("FONT_SIZE_")}, **_DARK_SHARED, **accents}
    for name, accents in _DARK_ACCENTS.items()
}
