"""内网穿透节点选择弹窗（樱花、Lolia 共用）：可滚动卡片网格，支持分组标题、第三行彩色标记、悬停备注，
不满足条件（VIP 等级、实名等）的节点淡化且不可点。
"""

import html
from dataclasses import dataclass, field

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QGridLayout, QLabel, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from dstools.features.lolia import api as lolia_api
from dstools.features.sakura import api as sakura_api
from dstools.i18n import t
from dstools.qt import dialogs
from dstools.qt.theme import theme

_GRID_COLS = 3
_CARD_MIN_HEIGHT = 64


@dataclass
class NodeChoice:
    node_id: int
    name: str
    detail: str
    eligible: bool = True
    group: str = ""          # 分组标题（含数量），为空不分组
    badges: list[tuple[str, str]] = field(default_factory=list)  # [(文字, 调色板颜色键)]
    tooltip: str = ""        # 悬停提示（节点备注）


def lolia_choices(nodes: dict, has_kyc: bool) -> list[NodeChoice]:
    """Lolia 节点卡片：按地区分组、组内按名称固定排序（features/lolia/api.py 的 node_sort_key），
    卡片上补充流量倍率、高负载标记，悬停显示节点备注。nodes 为 {节点ID: 节点}（只含支持 UDP 的）。"""
    rows = []
    for node_id, node in nodes.items():
        eligible = has_kyc or not node.get("need_kyc")
        rows.append((lolia_api.node_sort_key(node, eligible), node_id, node, eligible))
    rows.sort(key=lambda r: r[0])
    counts = {}
    for _key, _nid, node, _ok in rows:
        region = lolia_api.node_region(node)
        counts[region] = counts.get(region, 0) + 1
    choices = []
    for _key, node_id, node, eligible in rows:
        load = node.get("load")
        detail = t("lolia.node_tag", bandwidth=node.get("bandwidth", "--"),
                   load=f"{load:.0f}%" if isinstance(load, (int, float)) else "--")
        if not eligible:
            detail += " · " + t("lolia.node_tag_kyc")  # 已实名时大陆节点全都需要实名，不再逐个标注
        badges = []
        ratio = node.get("traffic_ratio")
        if isinstance(ratio, (int, float)) and ratio != 1:
            # 倍率 >1 更费流量（流量要靠签到获取），<1 更省
            badges.append((t("lolia.node_ratio", ratio=f"{ratio:g}"), "ERROR" if ratio > 1 else "SUCCESS"))
        if isinstance(load, (int, float)) and load >= 80:
            badges.append((t("lolia.node_high_load"), "ERROR"))
        region = lolia_api.node_region(node)
        group = t("lolia.node_group", name=t(f"lolia.region_{region}"), count=counts[region])
        choices.append(NodeChoice(node_id, str(node.get("name", node_id)), detail, eligible,
                                  group=group, badges=badges, tooltip=str(node.get("remark") or "")))
    return choices


def sakura_rows(nodes: dict, level: int) -> list[tuple[int, dict, bool]]:
    """樱花可选节点 [(节点ID, 节点, 等级够不够)]：只留支持 UDP、能新建隧道的，按 node_sort_key 排好。"""
    rows = [(int(node_id), node, node.get("vip", 0) <= level) for node_id, node in nodes.items()
            if sakura_api.node_supports_udp(node) and sakura_api.node_accepts_new_tunnel(node)]
    rows.sort(key=lambda item: sakura_api.node_sort_key(item[1], item[2]))
    return rows


def sakura_choices(rows: list, loads: dict) -> list[NodeChoice]:
    """樱花节点卡片：按中国大陆 / 海外及港澳台分组（rows 来自 sakura_rows），卡片上补充实时负载、
    "可穿透公开游戏"和高负载标记，悬停显示节点说明。"""
    mainland_count = sum(1 for _nid, node, _ok in rows if sakura_api.node_is_mainland(node))
    overseas_count = len(rows) - mainland_count
    choices = []
    for node_id, node, eligible in rows:
        load = loads.get(node_id)
        detail = (t("sakura.node_tag_free") if node.get("vip", 0) == 0
                  else t("sakura.node_tag_vip", level=node.get("vip")))
        if load is not None:
            detail = t("sakura.node_tag_load", tag=detail, load=f"{load:.0f}%")
        badges = []
        if sakura_api.node_allows_public_game(node):
            badges.append((t("sakura.node_public_game"), "SUCCESS"))
        if load is not None and round(load) >= 80:  # 与卡片上显示的整数一致
            badges.append((t("sakura.node_high_load"), "ERROR"))
        group = (t("sakura.node_group_mainland", count=mainland_count) if sakura_api.node_is_mainland(node)
                 else t("sakura.node_group_overseas", count=overseas_count))
        # 官方说明用 " | " 分隔多条提示，悬停时分行显示
        tooltip = "\n".join(p.strip() for p in str(node.get("description") or "").split("|") if p.strip())
        choices.append(NodeChoice(node_id, str(node.get("name", node_id)), detail, eligible,
                                  group=group, badges=badges, tooltip=tooltip))
    return choices


class _NodeCard(QPushButton):
    """卡片式按钮：内部两到三行标签（标签不接收鼠标事件，点击落到按钮上）。"""

    def __init__(self, choice: NodeChoice, selected: bool):
        super().__init__()
        self.setObjectName("nodeCard")
        self.setProperty("selected", selected)
        self.setEnabled(choice.eligible)
        self.setCursor(Qt.CursorShape.PointingHandCursor if choice.eligible else Qt.CursorShape.ArrowCursor)
        # 按钮默认纵向固定高度；放开后同一行的卡片统一拉到该行最高的那张，不参差
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(2)
        name = QLabel(choice.name)
        name.setObjectName("nodeCardName")
        name.setFont(theme.font("FONT_SIZE_BASE", bold=True))
        detail = QLabel(choice.detail)
        detail.setObjectName("nodeCardDetail")
        detail.setFont(theme.font("FONT_SIZE_SM"))
        labels = [name, detail]
        if choice.badges:
            badges = QLabel(" · ".join(
                f'<span style="color:{theme.hex(key)};">{html.escape(text)}</span>' for text, key in choice.badges))
            badges.setTextFormat(Qt.TextFormat.RichText)
            badges.setFont(theme.font("FONT_SIZE_SM", bold=True))
            labels.append(badges)
        for label in labels:
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            label.setEnabled(choice.eligible)
            layout.addWidget(label)
        if choice.tooltip:
            self.setToolTip(choice.tooltip)

    # 不能用 setMinimumHeight() 固定下限（布局不再撑高，第三行会被截断），按内部布局实际需要给尺寸提示
    def sizeHint(self) -> QSize:
        hint = self.layout().sizeHint()
        return QSize(hint.width(), max(_CARD_MIN_HEIGHT, hint.height()))

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()


class NodePickerDialog(dialogs.Dialog):
    def __init__(self, parent, title: str, choices: list[NodeChoice], current_id: int | None):
        super().__init__(parent, title, "lg")
        self.result_id: int | None = None
        self.setStyleSheet(self._style())
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.viewport().setAutoFillBackground(False)
        grid_widget = QWidget()
        grid = QGridLayout(grid_widget)
        grid.setContentsMargins(2, 2, 8, 2)  # 右侧给滚动条留位置
        grid.setSpacing(10)
        row, col, group = 0, 0, None
        for choice in choices:
            if choice.group and choice.group != group:
                group = choice.group
                if col:
                    row, col = row + 1, 0
                header = QLabel(choice.group)
                header.setProperty("heading", True)
                header.setFont(theme.font("FONT_SIZE_MD", bold=True))
                if row:
                    header.setContentsMargins(0, 8, 0, 0)  # 与上一组拉开距离
                grid.addWidget(header, row, 0, 1, _GRID_COLS)
                row += 1
            card = _NodeCard(choice, choice.node_id == current_id)
            card.clicked.connect(lambda _c=False, nid=choice.node_id: self._select(nid))
            grid.addWidget(card, row, col)
            col += 1
            if col == _GRID_COLS:
                row, col = row + 1, 0
        for col in range(_GRID_COLS):
            grid.setColumnStretch(col, 1)
        grid.setRowStretch(grid.rowCount(), 1)
        area.setWidget(grid_widget)
        # QScrollArea.setWidget() 会把内容控件设为自动填充背景，用的是系统默认灰
        # （#efefef），盖住了弹窗的主题底色；关掉填充让主题背景透出来
        grid_widget.setAutoFillBackground(False)
        hint = self.text_label(t("dlg.node_picker_hint"), size_key="FONT_SIZE_BASE")
        hint.setStyleSheet(f"color: {theme.hex('PRIMARY_DARK')};")
        self.body.addWidget(hint)
        self.body.addWidget(area, 1)
        cancel = dialogs.style_button(QPushButton(t("dlg.cancel_btn")), "secondary")
        cancel.clicked.connect(self.reject)
        self.add_footer([cancel], [])
        dialogs.fit_to_screen(self, 760, 560)

    @staticmethod
    def _style() -> str:
        card, alt, border = theme.hex("CARD_BG"), theme.hex("CARD_BG_ALT"), theme.hex("CARD_BORDER")
        accent, light = theme.hex("ACCENT"), theme.hex("PRIMARY_LIGHT")
        text, muted = theme.hex("TEXT"), theme.hex("TEXT_MUTED")
        return f"""
            QPushButton#nodeCard {{ background: {card}; border: 1px solid {border}; border-radius: 10px;
                padding: 0px; text-align: left; }}
            QPushButton#nodeCard:hover {{ background: {light}; border-color: {accent}; }}
            QPushButton#nodeCard[selected="true"] {{ background: {light}; border: 2px solid {accent}; }}
            QPushButton#nodeCard:disabled {{ background: {alt}; border: 1px dashed {border}; }}
            QLabel#nodeCardName {{ color: {text}; }}
            QLabel#nodeCardDetail {{ color: {muted}; }}
            QLabel#nodeCardName:disabled, QLabel#nodeCardDetail:disabled {{ color: {muted}; }}
        """

    def _select(self, node_id: int) -> None:
        self.result_id = node_id
        self.accept()
