"""单选窗口的选项卡：开服场景、切换程序、首次启动的使用模式等"二选一"窗口共用。"""

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QButtonGroup, QFrame, QHBoxLayout, QLabel, QRadioButton, QStyle, QVBoxLayout

from dstools.i18n import t
from dstools.qt import dialogs
from dstools.qt.theme import theme


def _faded(key: str, alpha: int) -> str:
    """主题色按透明度淡化后的样式表写法。"""
    color = theme.color(key)
    return f"rgba({color.red()}, {color.green()}, {color.blue()}, {alpha})"


class OptionCard(QFrame):
    """单选窗口里的一张选项卡：单选标题（后面可跟一个小标签，右侧可带"推荐"）、要点列表、可选的一行补充说明，
    右下角可放一个状态文字（与最后一条要点同行，不额外占高度），整张卡片可点。
    选中与否只换边框和底色，边框宽度不变，切换时内容不跳动。"""

    def __init__(self, title: str, points: str, hint: str = "", *, recommended: bool, tag: str = "",
                 corner: str = "", corner_color: str = "TEXT_MUTED"):
        super().__init__()
        self.setObjectName("optionCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 8, 14, 9)
        layout.setSpacing(4)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.radio = QRadioButton(title)
        self.radio.setFont(theme.font("FONT_SIZE_MD", bold=True))
        head.addWidget(self.radio)
        if tag:
            tag_label = QLabel(tag)
            tag_label.setFont(theme.font("FONT_SIZE_SM"))
            tag_label.setStyleSheet(f"color: {theme.hex('TEXT_MUTED')};")
            head.addWidget(tag_label)
        head.addStretch(1)
        if recommended:
            badge = QLabel(t("local.scenario_recommended"))
            badge.setFont(theme.font("FONT_SIZE_SM", bold=True))
            badge.setStyleSheet(f"color: {theme.hex('ACCENT')}; border: 1px solid {theme.hex('ACCENT')}; "
                                "border-radius: 9px; padding: 1px 10px; background: transparent;")
            head.addWidget(badge)
        layout.addLayout(head)

        # 要点与说明对齐到标题文字起点（跳过单选圆点）
        style = self.radio.style()
        indent = (style.pixelMetric(QStyle.PixelMetric.PM_ExclusiveIndicatorWidth)
                  + style.pixelMetric(QStyle.PixelMetric.PM_RadioButtonLabelSpacing))
        details = QVBoxLayout()
        details.setContentsMargins(indent, 0, 0, 0)
        details.setSpacing(1)
        point_list = points.split("\n")
        self._details: list[QLabel] = []  # 不可选时整体换成原因说明
        for index, point in enumerate(point_list):
            row = QHBoxLayout()
            row.setSpacing(6)
            dot = QLabel("•")
            dot.setFont(theme.font("FONT_SIZE_BASE"))
            dot.setStyleSheet(f"color: {theme.hex('ACCENT')}; background: transparent;")
            dot.setAlignment(Qt.AlignmentFlag.AlignTop)
            text = QLabel(point)
            text.setWordWrap(True)
            text.setFont(theme.font("FONT_SIZE_BASE"))
            text.setStyleSheet("background: transparent;")
            row.addWidget(dot)
            row.addWidget(text, 1)
            self._details += [dot, text]
            if corner and index == len(point_list) - 1:
                corner_label = QLabel(corner)
                corner_label.setFont(theme.font("FONT_SIZE_SM"))
                corner_label.setStyleSheet(f"color: {theme.hex(corner_color)}; background: transparent;")
                row.addWidget(corner_label, 0, Qt.AlignmentFlag.AlignBottom)
            details.addLayout(row)
        if hint:
            hint_label = QLabel(hint)
            hint_label.setWordWrap(True)
            hint_label.setFont(theme.font("FONT_SIZE_SM"))
            hint_label.setStyleSheet(f"color: {theme.hex('TEXT_MUTED')}; background: transparent;")
            details.addWidget(hint_label)
            self._details.append(hint_label)
        self._blocked_label = QLabel(self)
        self._blocked_label.setWordWrap(True)
        self._blocked_label.setFont(theme.font("FONT_SIZE_BASE"))
        self._blocked_label.setStyleSheet(f"color: {_faded('TEXT_MUTED', 150)}; background: transparent;")
        self._blocked_label.hide()
        details.addWidget(self._blocked_label)
        layout.addLayout(details)

    def set_blocked(self, reason: str) -> None:
        """reason 不为空时这一项不可选，要点换成原因；为空恢复可选。调用方负责改选别的卡片。"""
        self.radio.setEnabled(not reason)
        self.setCursor(Qt.CursorShape.ArrowCursor if reason else Qt.CursorShape.PointingHandCursor)
        for label in self._details:
            label.setVisible(not reason)
        self._blocked_label.setText(reason)
        self._blocked_label.setVisible(bool(reason))

    def set_selected(self, selected: bool) -> None:
        if not self.radio.isEnabled():  # 不可选：空心、淡边框、淡字，与不可用按钮一致
            border, background, title = _faded("CARD_BORDER", 150), "transparent", _faded("TEXT_MUTED", 120)
        elif selected:
            border, background, title = theme.hex("PRIMARY"), theme.hex("PRIMARY_LIGHT"), theme.hex("ACCENT")
        else:
            border, background, title = theme.hex("CARD_BORDER"), theme.hex("CARD_BG"), theme.hex("HEADING")
        self.setStyleSheet(f"QFrame#optionCard {{ border: 2px solid {border}; border-radius: 10px; "
                           f"background: {background}; }}")
        self.radio.setStyleSheet(f"color: {title};")

    def mousePressEvent(self, event) -> None:
        self.radio.click()
        super().mousePressEvent(event)


class OptionCardsDialog(dialogs.Dialog):
    """选项卡单选窗口的公共部分（开服场景、切换程序、使用模式共用）：卡片互斥选中、选中样式、显示后收紧高度。"""

    def _add_cards(self, cards: list, current) -> None:
        """cards 为 [(选项值, OptionCard)]，按顺序加入正文，选中 current 对应的一张。"""
        group = QButtonGroup(self)
        self._cards = dict(cards)
        for value, card in cards:
            group.addButton(card.radio)
            card.radio.toggled.connect(self._restyle_cards)
            card.radio.setChecked(value == current)
            self.body.addWidget(card)
        self._restyle_cards()

    def _selected(self):
        return next(value for value, card in self._cards.items() if card.radio.isChecked())

    def _restyle_cards(self) -> None:
        for card in self._cards.values():
            card.set_selected(card.radio.isChecked())

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # 自动换行的文字首次排版按较窄宽度估高，窗口底部多出空白：显示后按实际宽度收紧到内容高度
        QTimer.singleShot(0, self._fit_height)

    def _fit_height(self) -> None:
        layout = self.layout()
        if layout.hasHeightForWidth():
            self.resize(self.width(), layout.heightForWidth(self.width()))
