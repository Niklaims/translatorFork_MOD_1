"""RanobeLib Uploader package.

Публичные объекты отдаются лениво через ``__getattr__``: пакетный импорт
(например, ``from ranobelib.constants import BROWSER_ARGS``) не должен
запускать тяжёлый импорт GUI-модуля ``main_window``.
"""
import sys
from pathlib import Path

__all__ = ["main", "RanobeUploaderApp"]


def _ensure_package_dir_on_sys_path() -> None:
    package_dir = str(Path(__file__).resolve().parent)
    if package_dir not in sys.path:
        sys.path.insert(0, package_dir)


def __getattr__(name):
    if name == "main":
        _ensure_package_dir_on_sys_path()
        from .main import main
        return main
    if name == "RanobeUploaderApp":
        _ensure_package_dir_on_sys_path()
        from main_window import RanobeUploaderApp
        return RanobeUploaderApp
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
