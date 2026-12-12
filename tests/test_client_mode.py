"""客户端模式（只加入朋友的房间）：主窗口只建加入房间这一页，开服相关的页和它们的监督逻辑一个都不建。"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from _harness import run  # noqa: E402


def test_client_mode_builds_only_join_page():
    from PySide6.QtCore import QEvent, QObject
    from PySide6.QtWidgets import QApplication, QWidget

    from dstools.qt.app import create_window
    from dstools.shared import app_settings

    class ShownWindows(QObject):
        """记录显示出来的顶层窗口：控件没挂父控件就 setVisible(True) 会当独立小窗口闪一下。"""
        def __init__(self):
            super().__init__()
            self.names = []

        def eventFilter(self, obj, event):
            if event.type() == QEvent.Type.Show and isinstance(obj, QWidget) and obj.isWindow():
                self.names.append(type(obj).__name__)
            return False

    app = QApplication.instance() or QApplication([])
    app_settings.set_app_mode(app_settings.APP_MODE_CLIENT)
    shown = ShownWindows()
    app.installEventFilter(shown)
    window = create_window(app)
    app.removeEventFilter(shown)
    try:
        # 主窗口构造完才 show()，构造期间不能有任何窗口弹出来（启动时一闪而过的小窗口）
        assert shown.names == [], shown.names
        # 本地服务器页、内网穿透页在完整模式下启动就建（带专服 / frpc 监督），客户端模式不能建
        assert set(window.pages) == {"client"}, set(window.pages)
        assert window.tabbar.isHidden() and window.cluster_bar.isHidden()
        assert window.menu_strip._refresh_action not in window.actions()   # F5 不再刷新存档列表
        # 设置窗口只有常规和外观，开服、联机、存储与系统这些开服用的分类不出现
        from dstools.qt.settings_window import SettingsWindow
        settings = SettingsWindow(window)
        try:
            assert settings._categories == ("general", "appearance"), settings._categories
            assert settings._nav.count() == settings._stack.count() == 2
        finally:
            settings.deleteLater()
        window.goto_tab("sakura")                    # 其它模块请求跳页签时静默忽略，不建页
        assert set(window.pages) == {"client"}
    finally:
        window.quit_app()


run(globals())
