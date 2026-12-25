"""Qt 自带界面的翻译：取色窗口、输入框右键菜单、标准按钮等由 Qt 自己画的文字。

界面语言是中文时加载 PySide6 随带的 qtbase_zh_CN.qm（打包脚本 _KEPT_QT_TRANSLATIONS 保留了它），
英文是 Qt 内置原文，卸掉翻译即可。找不到翻译文件时静默保持英文，不影响使用。
"""

from pathlib import Path

from PySide6.QtCore import QLibraryInfo, QTranslator
from PySide6.QtWidgets import QApplication

_QT_CATALOG = {"zh": "qtbase_zh_CN"}
_TRANSLATOR: QTranslator | None = None


def _search_dirs() -> list[str]:
    dirs = [QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)]
    try:
        import PySide6
        # 打包后的 EXE 里 Qt 报的路径可能不对，再按 PySide6 包目录找一次
        dirs.append(str(Path(PySide6.__file__).resolve().parent / "translations"))
    except (ImportError, TypeError):
        pass
    return dirs


def apply(lang: str) -> None:
    """按界面语言装上或卸下 Qt 翻译；建好 QApplication 后、切换语言时调用。"""
    global _TRANSLATOR
    app = QApplication.instance()
    if app is None:
        return
    if _TRANSLATOR is not None:
        app.removeTranslator(_TRANSLATOR)
        _TRANSLATOR = None
    catalog = _QT_CATALOG.get(lang)
    if catalog is None:
        return
    translator = QTranslator(app)
    if any(translator.load(catalog, directory) for directory in _search_dirs()):
        app.installTranslator(translator)
        _TRANSLATOR = translator
