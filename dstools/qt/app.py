"""Qt 版入口：``python -m dstools.qt.app``。"""

import os
import sys

# 按保存的字体样式选字体引擎：像素字体在 DirectWrite 下关抗锯齿会亚像素粘连，只有 FreeType 能像素完美；
# 但 FreeType 会让雅黑、麦圆体失去 ClearType 而发细，所以只在像素字体下启用。引擎须在 QApplication
# 构造前选定，运行中切换要重启（见 theme.freetype_engine_active()）。setdefault 不覆盖显式指定的 QT_QPA_PLATFORM。
from dstools.shared.app_settings import get_font_style_choice  # noqa: E402  纯 Python，不依赖 Qt

if get_font_style_choice() == "pixel":
    os.environ.setdefault("QT_QPA_PLATFORM", "windows:fontengine=freetype")

from PySide6.QtCore import QLoggingCategory, QTimer
from PySide6.QtWidgets import QApplication

from dstools.qt.context import AppContext
from dstools.qt.theme import theme
from dstools.qt.window import MainWindow


def create_window(app: QApplication) -> MainWindow:
    theme.load_fonts()
    theme.apply_to_app()
    from dstools.qt import click_effect
    click_effect.install()
    return MainWindow(AppContext())


def _application() -> QApplication:
    """取得（必要时创建）QApplication；启动前的确认弹窗和主窗口共用同一个。"""
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)
        app.setQuitOnLastWindowClosed(False)  # 托盘常驻；也避免确认弹窗关闭时误触发退出
        # 垃圾回收只在界面线程做，否则后台任务会跨线程销毁已关闭的弹窗，导致闪退
        from dstools.qt.threads import collect_garbage_in_ui_thread
        collect_garbage_in_ui_thread(app)
        # Qt 自己画的界面（取色窗口、右键菜单等）跟随界面语言
        from dstools.i18n import get_lang
        from dstools.qt import qt_translation
        qt_translation.apply(get_lang())
    return app


def notify_old_instance_busy(server_count: int) -> None:
    """更早的 Tk 版旧实例还在跑专服、无法替用户安全关闭时，提示先手动退出它。"""
    from dstools.i18n import t
    from dstools.qt import dialogs

    _application()
    theme.load_fonts()
    theme.apply_to_app()
    dialogs.show_info(None, t("app.old_instance_title"), t("app.old_instance_msg", count=server_count))


def _ensure_app_mode(new_user: bool) -> None:
    """使用模式还没定时：新用户在主窗口建好之前选一次（窗口按模式装配，选完不用重启）；
    老用户一直用的就是完整功能，直接定为完整模式，不弹窗。"""
    from dstools.shared import app_settings

    if app_settings.get_app_mode() is not None:
        return
    if not new_user:
        app_settings.set_app_mode(app_settings.APP_MODE_FULL)
        return
    from dstools.qt.app_mode_dialog import AppModeDialog

    theme.load_fonts()
    theme.apply_to_app()
    dialog = AppModeDialog()
    dialog.exec()
    app_settings.set_app_mode(dialog.result_mode)


def main() -> int:
    # 最先装上崩溃记录：窗口版没有控制台，之后任何未捕获异常或进程崩溃都写进 data/crash_log/
    from dstools.shared import crash_log

    crash_log.install()
    # 清理上次自动更新留下的临时文件、旧版 EXE 备份等（尽力而为，失败不影响启动）
    from dstools.shared.auto_update import (
        cleanup_stale_update_artifacts,
        clear_download_mark,
        take_update_failure_log,
    )

    from dstools.features.mod.workshop_api import cleanup_stale_worker_dirs

    # 上次自动更新失败时助手已回滚并重启了本程序，先取出失败原因再清理残留
    update_failure = take_update_failure_log()
    clear_download_mark()
    cleanup_stale_update_artifacts()
    cleanup_stale_worker_dirs()
    # 新老用户都靠设置文件是否为空区分，要在任何一步写设置之前取
    from dstools.shared.app_settings import load_settings
    new_user = not load_settings()
    # 开服场景的老用户迁移要在建窗口（会写设置）之前做
    from dstools.features.local_service.usage_scenario import migrate_usage_scenario
    migrate_usage_scenario()
    # Qt 枚举系统字体时，Fixedsys/Terminal 等老式位图字体 DirectWrite 不支持，会刷一串
    # "CreateFontFaceFromHDC() failed" 警告（从终端启动时可见）。不影响任何显示，屏蔽这一类。
    QLoggingCategory.setFilterRules("qt.qpa.fonts.warning=false")
    app = _application()
    _ensure_app_mode(new_user)
    window = create_window(app)
    window.show()
    if update_failure:
        from dstools.i18n import t
        from dstools.qt import dialogs

        QTimer.singleShot(0, lambda: dialogs.show_error(
            window, t("update.title"), t("update.apply_failed", error=update_failure)))
    window.start_update_check()
    # 程序自更新或重启前停掉的服务器：不论模式都取出清掉（切到客户端模式时作废，免得切回来时意外开服）
    from dstools.shared.app_settings import take_restart_resume
    restart_resume = take_restart_resume()
    from dstools.features.local_service.autostart import AUTOSTART_FLAG
    autostarted = AUTOSTART_FLAG in sys.argv[1:]
    if autostarted:
        # 一启动就记一行：日志里完全没有这行，说明开机启动项没生效（被任务管理器禁用、安全软件拦截或没登录 Windows）
        from dstools.features.local_service.auto_restart import append_log, auto_restart_log_path
        append_log(auto_restart_log_path(), "开机恢复",
                   "客户端模式只加入别人的房间，不恢复开服" if window.client_mode
                   else "开机自动启动了 DSTCamp，5 秒后恢复开服")
    if not window.client_mode:
        # 开机自动启动：按当前程序路径同步注册表；带 --autostart 启动时，稍等界面和启动检查起来后恢复开服
        from dstools.features.local_service.autostart import sync_registered
        from dstools.shared.app_settings import get_autostart_enabled
        sync_registered(get_autostart_enabled())
        if autostarted:
            QTimer.singleShot(5000, window.pages["local"].resume_after_boot)
        elif restart_resume:
            QTimer.singleShot(5000, lambda: window.pages["local"].resume_after_restart(restart_resume))
        else:
            # 普通打开软件：开了「打开软件时恢复上次的服务器」就在状态栏倒计时后恢复，期间可取消
            from dstools.shared.app_settings import get_launch_resume_enabled
            if get_launch_resume_enabled():
                QTimer.singleShot(1000, window.start_launch_resume)
    # 延迟到主窗口渲染稳定后再弹开服场景选择、缓存目录警告，避免弹窗抢在窗口还没显示完整前出现
    QTimer.singleShot(500, window.run_startup_checks)
    if window.client_mode:
        # 客户端模式没有 Mod 页：不同步 Mod 配置、不预热 Mod 缓存
        return app.exec()
    # Mod 配置记忆与游戏客户端同步：启动时静默跑一次（结果写 sync.log），打开 Mod 页时再跑并提示
    from dstools.qt.mod.mod_config_sync import set_notify_window, start_sync, sync_if_account_changed
    set_notify_window(window)  # 游戏关闭后自动写入待写入配置时在主窗口轻提示
    QTimer.singleShot(2000, lambda: start_sync(window.ctx))
    # 后台预热 Mod 缓存（图标、版本），新用户首次打开 Mod 页不再等几十秒；排在缓存目录检查和配置同步之后。
    # 轻量模式不预热：云服务器多半只开服，预热要起沙箱子进程，正好跟开服抢 CPU 和磁盘；打开 Mod 页时照常加载
    from dstools.qt.mod import mod_preload
    from dstools.shared.app_settings import get_lite_mode_enabled
    if not get_lite_mode_enabled():
        QTimer.singleShot(3000, lambda: mod_preload.start(window.ctx))
    # 存档栏切换游戏账号后对新账号补同步一次
    window.ctx.env_changed.connect(lambda: sync_if_account_changed(window.ctx))
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
