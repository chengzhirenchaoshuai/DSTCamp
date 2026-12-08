"""客户端模式（只加入朋友的房间）：主窗口只建加入房间这一页，开服相关的页和它们的监督逻辑一个都不建。"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from _harness import run  # noqa: E402


def test_client_mode_builds_only_join_page():
    from PySide6.QtWidgets import QApplication

    from dstools.qt.app import create_window
    from dstools.shared import app_settings

    app = QApplication.instance() or QApplication([])
    app_settings.set_app_mode(app_settings.APP_MODE_CLIENT)
    window = create_window(app)
    try:
        # 本地服务器页、内网穿透页在完整模式下启动就建（带专服 / frpc 监督），客户端模式不能建
        assert set(window.pages) == {"client"}, set(window.pages)
        assert window.tabbar.isHidden() and window.cluster_bar.isHidden()
        assert window.menu_strip._buttons["menu.file"].isHidden()
        assert window.menu_strip._refresh_action not in window.actions()   # F5 不再刷新存档列表
        window.goto_tab("sakura")                    # 其它模块请求跳页签时静默忽略，不建页
        assert set(window.pages) == {"client"}
    finally:
        window.quit_app()


run(globals())
