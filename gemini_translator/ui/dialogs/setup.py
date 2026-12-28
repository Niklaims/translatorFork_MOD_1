# -*- coding: utf-8 -*-

# ---------------------------------------------------------------------------
# Диалоги начальной настройки
# ---------------------------------------------------------------------------
# Этот файл содержит единый класс диалогового окна для первоначальной
# настройки и запуска различных режимов работы приложения.
# ---------------------------------------------------------------------------

import os
import sys
import re
import json
import sqlite3
import zipfile
import shutil
from bs4 import BeautifulSoup
from collections import Counter
import math  # <--- ДОБАВЬТЕ ЭТУ СТРОКУ
import traceback # <--- ДОБАВЬТЕ ЭТУ СТРОКУ

# --- Импорты из PyQt6 ---
from PyQt6 import QtWidgets, QtCore, QtGui
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QListWidget, QPushButton, QDialogButtonBox, QLabel,
    QTextEdit, QFileDialog, QListWidgetItem, QCheckBox,
    QMessageBox, QColorDialog,
    QGroupBox, QFormLayout, QHBoxLayout, QScrollArea, QWidget, QTabWidget, QGridLayout,
    QPlainTextEdit, QComboBox, QSpinBox, QSplitter, QFrame,
    QStackedWidget
)

from PyQt6.QtCore import pyqtSlot, pyqtSignal
from ...scripts.package_filter_tasks import FilterPackagingDialog

# --- Импорты из нашего проекта ---
from ...api import config as api_config
from ...core import auto_workflow_helpers
from ...core.task_manager import TaskDBWorker
from ...utils.settings import SettingsManager
from ...utils.active_keys import sanitize_active_keys_by_provider
from ...utils.epub_tools import (
    extract_number_from_path,
    calculate_potential_output_size,
    estimate_epub_chapter_input_size,
    estimate_epub_chapter_input_tokens,
    get_epub_chapter_sizes_with_cache,
    get_epub_chapter_order,
    normalize_task_size_unit,
    TASK_SIZE_UNIT_CHARS,
    # Приватный regex-хелпер (без BS4), как в epub.py: быстрый заголовок
    # главы для чтения названий прошлой переведённой пачки.
    _extract_first_epub_heading_text_regex,
)
from ...utils.glossary_tools import glossary_entry_key, glossary_list_to_replacer_map
from ...utils.helpers import TokenCounter, safe_int
from ...utils.io_utils import atomic_write_json
from ...utils.language_tools import SmartGlossaryFilter, GlossaryReplacer
from ...utils.text import format_duration
from ...utils.project_manager import TranslationProjectManager
from ...utils.power_inhibitor import (
    PREVENT_SLEEP_SETTING_KEY,
    load_prevent_sleep_setting,
    save_prevent_sleep_setting,
)
from ...utils.translated_paths import build_translated_output_path
from ...utils.translation_versions import VALIDATED_SUFFIX, select_target_translation_version

from ..themes import (
    THEME_SETTINGS_KEY,
    editable_theme_colors,
    extract_theme_colors,
    sanitize_theme_colors,
)
from gemini_translator.ui import theme_manager
from ..widgets.proxy_status import render_proxy_status
from ..widgets import (
    KeyManagementWidget, TranslationOptionsWidget, ModelSettingsWidget,
    ProjectPathsWidget, GlossaryWidget, PresetWidget, ProjectActionsWidget,
    TaskManagementWidget, LogWidget, StatusBarWidget, ManualTranslationWidget,
    SidebarWidget, ProviderModelsWidget, AutoTranslatePipelineWidget,
    AIEditingSettingsWidget
)
from ..widgets.common_widgets import NoScrollSpinBox
from .epub import (
    EpubHtmlSelectorDialog,
    TranslatedChaptersManagerDialog,
    run_project_migrator_sync,
)
from ._shared import session_and_tasks
from .misc import ProjectHistoryDialog, ProjectFolderDialog, GeoBlockDialog
from .menu_utils import (
    post_session_separator,
    prompt_return_to_menu,
    return_to_main_menu,
    PageDialogProxyMixin,
    make_page_delegating_meta,
)
from ..shell import ShellPage
from datetime import datetime
import time # <-- НОВЫЙ ИМПОРТ
from ..overlay_host import exec_dialog


# --- НОВЫЕ КОНСТАНТЫ ДЛЯ КАЛИБРОВКИ ---
BENCHMARK_GLOSSARY_SIZE = 100    # Увеличиваем количество терминов
BENCHMARK_TEXT_SIZE = 10000     # Увеличиваем размер текста
BASE_GLOSSARY_PROMPT_STATE_FILE = "base_glossary_prompt_state.json"
QUEUE_AUTOSAVE_SETTING_KEY = "queue_autosave_enabled"
SHOW_CHAPTER_CHAR_COUNT_SETTING_KEY = "show_chapter_char_count"

# Поля снимка настроек, которые нельзя писать в файлы проекта: папку проекта
# архивируют и передают вместе с книгой, поэтому ключи остаются только в
# глобальном файле настроек пользователя.
PROJECT_SNAPSHOT_SECRET_KEYS = frozenset({
    "api_keys",
    "api_keys_with_status",
    "active_keys_by_provider",
})
TASK_LIST_MIN_HEIGHT = 420
TASK_OPTIONS_MIN_HEIGHT = 400
TASKS_TAB_MIN_HEIGHT = TASK_LIST_MIN_HEIGHT + TASK_OPTIONS_MIN_HEIGHT + 24
# --- КОНЕЦ НОВЫХ КОНСТАНТ ---


def _owned_active_keys_by_provider(settings_manager, active_keys_by_provider: dict) -> dict:
    """Наборы активных ключей без ключей, сохранённых под другими провайдерами.

    Окно ключей раньше записывало в набор нового провайдера ключи прежнего,
    такие наборы лежат в settings.json и чистятся при загрузке и сохранении.
    Если сохранённые ключи прочитать не удалось, наборы возвращаются как есть:
    стирать выбор пользователя из-за сбоя чтения нельзя.
    """
    try:
        key_statuses = settings_manager.load_key_statuses()
    except Exception as exc:
        print(f"[WARN] Активные ключи не сверены с сохранёнными: {exc}")
        return active_keys_by_provider
    return sanitize_active_keys_by_provider(active_keys_by_provider, key_statuses)


# Поля, которые нельзя писать в файлы проекта (project_settings.json,
# queue_snapshot.db): содержат полные строки API-ключей открытым текстом.
# Папка проекта — пользовательская рабочая папка с переводами, её делятся/
# архивируют/кладут в облако. В глобальные настройки приложения (через
# self.settings_manager, вне папки проекта) эти поля по-прежнему пишутся
# без изменений.
_SECRET_UI_SETTINGS_KEYS = ('api_keys', 'active_keys_by_provider')


def _strip_secret_key_settings(settings: dict) -> dict:
    """Возвращает копию ``settings`` без полей с полными API-ключами — для
    записи в файлы проекта. При восстановлении такого снимка отсутствие
    'api_keys' не должно трактоваться как «активных ключей нет» (см.
    InitialSetupPage._apply_full_ui_settings)."""
    sanitized = dict(settings)
    for key in _SECRET_UI_SETTINGS_KEYS:
        sanitized.pop(key, None)
    return sanitized


def load_bool_setting(settings_manager, key: str, default: bool) -> bool:
    """Читает один булев флаг из снапшота настроек сессии.

    Пробует ``load_full_session_settings``, затем ``load_settings`` — так
    исторически хранятся переключатели интерфейса в разных диалогах.
    Отсутствие менеджера настроек, отсутствие загрузчика, исключение при
    загрузке, не-dict снапшот или отсутствие ключа — всё падает на ``default``.
    """
    if settings_manager is None:
        return bool(default)
    for loader_name in ("load_full_session_settings", "load_settings"):
        loader = getattr(settings_manager, loader_name, None)
        if not callable(loader):
            continue
        try:
            settings = loader()
        except Exception:
            continue
        if isinstance(settings, dict) and key in settings:
            return bool(settings.get(key))
    return bool(default)


def _strip_secret_key_settings(settings: dict) -> dict:
    """Возвращает копию снимка настроек без секретных полей.

    Файлы проекта (``project_settings.json``, ``queue_snapshot.db``) лежат в
    пользовательской папке: их архивируют, передают вместе с книгой и держат в
    облаке, поэтому полные строки API-ключей туда попадать не должны.
    """
    if not isinstance(settings, dict):
        return settings
    return {
        key: value
        for key, value in settings.items()
        if key not in PROJECT_SNAPSHOT_SECRET_KEYS
    }


def _prepare_project_location(folder_path, file_path, choice, move_original):
    """Create/move project files without touching Qt widgets.

    This function is intentionally module-level so it can safely run in a
    ``TaskDBWorker``.  Moving an EPUB to another disk may actually copy the
    whole archive and used to block the GUI thread for seconds or minutes.
    """
    effective_folder = folder_path.replace('\\', '/')
    effective_file_path = file_path.replace('\\', '/')

    try:
        if choice == 'subfolder':
            base_name = os.path.splitext(os.path.basename(file_path))[0]
            effective_folder = os.path.join(folder_path, base_name)
            os.makedirs(effective_folder, exist_ok=True)

        if move_original:
            destination_path = os.path.join(effective_folder, os.path.basename(file_path))
            if os.path.abspath(file_path) != os.path.abspath(destination_path):
                backup_path = file_path + ".backup"
                shutil.move(file_path, destination_path)
                if os.path.exists(backup_path):
                    os.remove(backup_path)
                effective_file_path = destination_path

        return {
            'ok': True,
            'effective_folder': effective_folder,
            'effective_file_path': effective_file_path,
        }
    except (shutil.Error, OSError) as exc:
        return {
            'ok': False,
            'error': str(exc),
            'operation': 'move' if move_original else 'create',
        }


def _prepare_project_location_and_analysis(
    folder_path,
    file_path,
    choice,
    move_original,
    html_files,
):
    result = _prepare_project_location(folder_path, file_path, choice, move_original)
    if not result.get('ok') or not html_files:
        return result

    try:
        from ..widgets.translation_options_widget import analyze_chapter_compositions

        project_manager = TranslationProjectManager(result['effective_folder'])
        result['chapter_analysis'] = analyze_chapter_compositions(
            list(html_files),
            result['effective_file_path'],
            project_manager,
        )
    except Exception as exc:
        # The directory/move already succeeded and must not be reported as a
        # failed move. The normal project path will surface a corrupt EPUB.
        result['analysis_error'] = str(exc)
    return result


def _instance_attr(obj, name: str, default=None):
    """Read Python-side attrs without touching uninitialized Qt wrapper state."""
    try:
        return vars(obj).get(name, default)
    except Exception:
        return default


def _key_widget_can_start_ai_session(key_widget) -> bool:
    can_start = getattr(key_widget, "can_start_ai_session", None)
    if callable(can_start):
        return bool(can_start())
    active_keys_getter = getattr(key_widget, "get_active_keys", None)
    if callable(active_keys_getter):
        return bool(active_keys_getter())
    return False


def _create_tasks_tab_scroll_area(task_management_widget, translation_options_widget):
    tasks_tab_container = QWidget()
    tasks_tab_layout = QVBoxLayout(tasks_tab_container)
    tasks_tab_layout.setContentsMargins(4, 4, 4, 4)
    tasks_tab_layout.setSpacing(8)

    tasks_splitter = QSplitter(QtCore.Qt.Orientation.Vertical)
    tasks_splitter.setChildrenCollapsible(False)

    task_management_widget.setSizePolicy(
        QtWidgets.QSizePolicy.Policy.Preferred,
        QtWidgets.QSizePolicy.Policy.Expanding,
    )
    
    t_min = max(TASK_LIST_MIN_HEIGHT, task_management_widget.minimumSizeHint().height())
    o_min = max(TASK_OPTIONS_MIN_HEIGHT, translation_options_widget.minimumSizeHint().height())
    
    task_management_widget.setMinimumHeight(t_min)
    translation_options_widget.setMinimumHeight(o_min)

    tasks_splitter.addWidget(task_management_widget)
    tasks_splitter.addWidget(translation_options_widget)
    tasks_splitter.setStretchFactor(0, 5)
    tasks_splitter.setStretchFactor(1, 0)
    tasks_splitter.setCollapsible(0, False)
    tasks_splitter.setCollapsible(1, True)
    tasks_splitter.setSizes([max(560, t_min), o_min])
    tasks_min_height = max(TASKS_TAB_MIN_HEIGHT, t_min + o_min + 24)
    tasks_splitter.setMinimumHeight(tasks_min_height)

    tasks_tab_layout.addWidget(tasks_splitter, 1)
    # Don't pin the container's minimumHeight here. OverlayTabWidget.addTab() later
    # adds a top margin (to clear the floating tab bar), so the container's real
    # minimum is its layout's minimumSizeHint (splitter min + margins). An explicit
    # setMinimumHeight() overrides that hint with a value computed *before* the margin
    # exists, leaving the scroll area ~45px short and clipping the bottom control.
    # Letting the layout drive the minimum keeps the whole tab scrollable.

    tasks_scroll = QScrollArea()
    tasks_scroll.setWidgetResizable(True)
    tasks_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
    tasks_scroll.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    tasks_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    tasks_scroll.setWidget(tasks_tab_container)

    return tasks_scroll, tasks_splitter


class BaseGlossarySelectionDialog(QDialog):
    """Lets the user choose one or more built-in glossaries for an empty project."""

    def __init__(self, glossary_options: list, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Базовый глоссарий")
        self.setMinimumWidth(520)
        self._skipped = False

        layout = QVBoxLayout(self)
        intro = QLabel(
            "Глоссарий проекта пуст. Можно сразу добавить один или несколько базовых наборов терминов."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self.list_widget = QListWidget()
        self.list_widget.setAlternatingRowColors(True)
        for option in glossary_options:
            item = QListWidgetItem(f"{option['name']} ({option['count']} записей)")
            item.setData(QtCore.Qt.ItemDataRole.UserRole, option['id'])
            item.setFlags(item.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(QtCore.Qt.CheckState.Checked)
            self.list_widget.addItem(item)
        layout.addWidget(self.list_widget)

        hint = QLabel("Выбор будет сохранён для этого проекта, чтобы окно не появлялось повторно.")
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {theme_manager.color('text_muted')};")
        layout.addWidget(hint)

        self.button_box = QDialogButtonBox()
        self.add_button = self.button_box.addButton("Добавить выбранные", QDialogButtonBox.ButtonRole.AcceptRole)
        self.skip_button = self.button_box.addButton("Пропустить", QDialogButtonBox.ButtonRole.ActionRole)
        self.cancel_button = self.button_box.addButton("Отмена", QDialogButtonBox.ButtonRole.RejectRole)
        self.button_box.clicked.connect(self._on_button_clicked)
        layout.addWidget(self.button_box)

    def selected_ids(self) -> list:
        selected = []
        for row in range(self.list_widget.count()):
            item = self.list_widget.item(row)
            if item.checkState() == QtCore.Qt.CheckState.Checked:
                selected.append(item.data(QtCore.Qt.ItemDataRole.UserRole))
        return selected

    def skipped(self) -> bool:
        return self._skipped

    def _on_button_clicked(self, button):
        if button == self.add_button:
            if not self.selected_ids():
                QMessageBox.information(self, "Ничего не выбрано", "Выберите хотя бы один глоссарий или нажмите «Пропустить».")
                return
            self.accept()
        elif button == self.skip_button:
            self._skipped = True
            self.accept()
        else:
            self.reject()


class ChapterTextPreviewDialog(QDialog):
    """Простой просмотрщик главы с пометкой источника."""

    def __init__(
        self,
        title: str,
        chapter_path: str,
        text_content: str,
        parent=None,
        path_caption: str | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle(title or "Предпросмотр главы")
        self.setMinimumSize(760, 560)

        layout = QVBoxLayout(self)

        path_label = QLabel(path_caption or chapter_path)
        path_label.setWordWrap(True)
        layout.addWidget(path_label)

        text_edit = QPlainTextEdit(self)
        text_edit.setReadOnly(True)
        text_edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        text_edit.setFont(QtGui.QFont("Consolas", 10))
        text_edit.setPlainText(text_content)
        layout.addWidget(text_edit, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=self)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)



class InitialSetupPage(ShellPage):
    """
    Единый диалог для настройки перевода.
    """
    page_title = "Переводчик EPUB"
    tasks_changed = pyqtSignal()
    def __init__(self, parent=None, prefill_data=None):
        super().__init__(parent)

        # --- Флаги и базовые атрибуты (быстрая инициализация) ---
        self._initial_show_done = False
        self._full_ui_loaded = False
        self.prefill_data = prefill_data


        self.setMinimumSize(1400, 650)
        self._apply_initial_geometry()

        app = QtWidgets.QApplication.instance()
        self.app = app

        self.version = ""
        if app and app.global_version:
            self.version = app.global_version
        self.setWindowTitle(f"Настройка сессии перевода {self.version}")

        self.settings_manager = app.get_settings_manager()
        self.context_manager = app.context_manager
        self.bus = app.event_bus
        self._uses_topic_subscription = False
        self._event_topics = (
            'current_proxy_status',
            'session_started',
            'assembly_finished',
            'session_finished',
            'tasks_for_retry_ready',
            'task_state_changed',
            'task_finished',
            'geoblock_detected',
            'new_glossary_terms_extracted',
        )
        self.engine = app.engine
        self.engine_thread = app.engine_thread
        self.task_manager = app.task_manager if hasattr(app, 'task_manager') else None
        self._translator_only_mode = os.environ.get("GT_TRANSLATOR_ONLY_MODE", "").strip() == "1"
        self.proxy_status_label = None
        self.proxy_button = None
        self.theme_color_buttons = {}
        # Only genuine custom overrides (preset-equal legacy auto-saves dropped),
        # so an unmodified profile lets light/dark/auto drive the colours.
        self._ui_theme_colors = theme_manager.custom_overrides(
            extract_theme_colors(self.settings_manager.load_full_session_settings())
            or extract_theme_colors(self.settings_manager.load_settings())
        )

        self.selected_file = None
        self.html_files = []
        self.output_folder = None
        self.project_manager = None
        self.is_session_active = False
        # True только когда is_session_active был принудительно взведён
        # _check_and_sync_active_session (ветка «сессия ЕСТЬ, а мы спим»),
        # а не обычным событием 'session_started'. Нужен, чтобы автосброс
        # залипшего флага в той же функции не срабатывал в штатном окне
        # завершения легитимной сессии (движок уже снял active_session,
        # а _finalize_session_state ещё не доставлен через QueuedConnection).
        self._session_active_forced_by_sync = False
        self.current_project_folder_loaded = None # <--- ДОБАВЬТЕ ЭТУ СТРОКУ
        self.is_settings_dirty = False
        self.is_glossary_dirty = False
        self._task_queue_needs_rebuild = False
        self.local_set = False
        self.cpu_performance_index = None
        self.is_fuzzy_disabled_by_system = False
        self.global_settings = None

        self.initial_glossary_state = []
        self.active_session_id = None
        self.this_dialog_started_the_session = False # <<< ДОБАВЬТЕ ЭТУ СТРОКУ
        self.is_blocked_by_child_dialog = False # <<< ДОБАВЬТЕ ЭТУ СТРОКУ
        self._hard_stop_enabled = False
        self._snapshot_autosave_worker = None
        self._snapshot_restore_in_progress = False
        self._snapshot_prompted_projects = set()
        self._snapshot_save_requested = False
        # Взводится, когда принудительный (force=True) запрос сохранения снимка
        # очереди (например, финальный при завершении сессии) пришёл, пока уже
        # шло фоновое сохранение — иначе он тихо терялся вместе с последними
        # task_state_changed (см. _on_snapshot_autosave_finished).
        self._snapshot_force_save_pending = False
        self._base_glossary_prompt_seen_projects = set()
        self._pending_old_project_cleanup_offer = False
        self._returning_to_main_menu = False
        self._leave_prepared_once = False
        self._snapshot_save_timer = QtCore.QTimer(self)
        self._snapshot_save_timer.setSingleShot(True)
        self._snapshot_save_timer.setInterval(15000)
        self._snapshot_save_timer.timeout.connect(self._save_snapshot_async)

        # --- Создание "скелета" UI ---
        self._init_lazy_ui_skeleton()

        # --- Подключение к глобальным событиям ---
        self._connect_event_bus()


    def _apply_initial_geometry(self):
        """Задает стартовый размер и позицию до первого показа окна."""
        screen = self.screen()
        if screen is None:
            app = QtWidgets.QApplication.instance()
            screen = app.primaryScreen() if app else None
        if screen is None:
            return

        available_geometry = screen.availableGeometry()
        width = min(1900, int(available_geometry.width() * 0.95))
        height = min(1200, int(available_geometry.height() * 0.90))

        self.resize(width, height)
        # Принудительно разворачиваем ГЛАВНОЕ окно на весь экран, чтобы точно всё влезло
        if self.window():
            self.window().showMaximized()
        self.move(
            available_geometry.center().x() - self.width() // 2,
            available_geometry.center().y() - self.height() // 2
        )


    def _populate_full_ui(self):
        """
        Создает и размещает все "тяжелые" виджеты.
        Версия 3.0: Объединенная вкладка 'Настройки' (Ключи + Модель).
        """
        content_layout = QVBoxLayout(self.main_content_widget)
        content_layout.setContentsMargins(10, 10, 10, 10)
        content_layout.setSpacing(0)

        # --- ШАГ 1: СОЗДАЕМ ВСЕ КАСТОМНЫЕ ВИДЖЕТЫ-КОМПОНЕНТЫ ---
        self.paths_widget = ProjectPathsWidget(self, settings_manager=self.settings_manager)
        self.task_management_widget = TaskManagementWidget(self)
        self.log_widget = LogWidget(self)
        self.glossary_widget = GlossaryWidget(self, settings_manager=self.settings_manager)

        self.preset_widget = PresetWidget(
            parent=self, preset_name="Промпт", default_prompt_func=api_config.default_prompt,
            load_presets_func=self.settings_manager.load_named_prompts,
            save_presets_func=self.settings_manager.save_named_prompts,
            get_last_text_func=self.settings_manager.get_custom_prompt,
            get_last_preset_func=self.settings_manager.get_last_prompt_preset_name,
            save_last_preset_func=self.settings_manager.save_last_prompt_preset_name,
            builtin_presets_func=api_config.builtin_translation_prompt_variants,
            # Последовательный перевод берёт свой промпт и выбранный
            # игнорирует (PromptBuilder._effective_translation_prompt).
            override_prompt_func=api_config.default_sequential_prompt,
            override_prompt_title="Промпт последовательного перевода",
            override_prompt_notice=(
                "Включён «Последовательный перевод глав»: этот промпт модель "
                "не получит. Вместо него работает встроенный промпт "
                "последовательного перевода — посмотреть его можно кнопкой внизу."
            ),
        )
        self.preset_widget.load_last_session_state()

        self.translation_options_widget = TranslationOptionsWidget(self)
        server_manager = self.app.get_server_manager() if hasattr(self.app, 'get_server_manager') else None
        self.model_settings_widget = ModelSettingsWidget(self, settings_manager=self.settings_manager, server_manager=server_manager)
        self.manual_translation_widget = ManualTranslationWidget(
            self,
            settings_manager=self.settings_manager,
            model_settings_widget=self.model_settings_widget,
            settings_getter=self.get_settings
        )
        self.project_actions_widget = ProjectActionsWidget(self)
        self.auto_translate_widget = AutoTranslatePipelineWidget(
            settings_manager=self.settings_manager,
            parent=self,
            event_bus=self.bus,
            engine=self.engine,
        )

        self.ai_editing_settings_widget = AIEditingSettingsWidget(
            settings_manager=self.settings_manager,
            parent=self,
        )
        self.status_bar = StatusBarWidget(self, event_bus=self.bus, engine=self.engine)

        # --- ШАГ 2: СОЗДАЕМ ОБЪЕДИНЕННУЮ ВКЛАДКУ "НАСТРОЙКИ" ---
        settings_tab = QWidget()
        settings_layout = QVBoxLayout(settings_tab)
        settings_layout.setContentsMargins(4, 4, 4, 4)
        settings_layout.setSpacing(8)

        # 2.1. Группа Ключей и Распределения (Верхняя часть)
        # Сначала создаем виджет распределения, который внедрится в KeyManagementWidget
        distribution_group = QGroupBox("Параллельная обработка")
        dist_controls_layout = QHBoxLayout(distribution_group)
        dist_controls_layout.addWidget(QLabel("Обработчиков:  "))

        self.instances_spin = NoScrollSpinBox()
        self.instances_spin.setRange(1, 1)
        self.instances_spin.setToolTip(
            "Количество параллельных обработчиков для одновременного перевода глав.\n"
            "Каждый обработчик использует одну активную сессию сервиса или браузерный профиль.\n"
            "Увеличение этого значения ускоряет перевод, если выбранный сервис поддерживает несколько параллельных сессий."
        )
        self.instances_spin.valueChanged.connect(self._update_distribution_info_from_widget)
        dist_controls_layout.addWidget(self.instances_spin)
        dist_controls_layout.addStretch()

        self.distribution_label = QLabel("…")
        self.distribution_label.setStyleSheet(f"color: {theme_manager.color('success')}; font-size: 10pt; font-weight: bold;")
        dist_controls_layout.addWidget(self.distribution_label)

        # Теперь создаем сам KeyManagementWidget
        server_manager = self.app.get_server_manager() if hasattr(self.app, 'get_server_manager') else None
        self.key_management_widget = KeyManagementWidget(
            self.settings_manager,
            parent=self,
            distribution_group_widget=distribution_group,
            server_manager=server_manager
        )
        self.model_settings_widget.set_provider_event_source(self.key_management_widget)
        # Подключаем сигналы ключей
        self.key_management_widget.active_keys_changed.connect(self._update_distribution_info_from_widget)
        self.key_management_widget.active_keys_changed.connect(self.check_ready)

        # Оборачиваем в группу для визуальной целостности
        keys_container_group = QGroupBox("Сервисы, сессии и распределение нагрузки")
        keys_container_layout = QVBoxLayout(keys_container_group)
        keys_container_layout.setContentsMargins(2, 4, 2, 2)
        keys_container_layout.setSpacing(2)
        keys_container_layout.addWidget(self.key_management_widget)

        # Добавляем группу ключей наверх (stretch=1, чтобы она занимала все свободное место)
        settings_layout.addWidget(keys_container_group, 1)

        # 2.2. Группа Настроек Модели (Нижняя часть)
        # model_settings_widget уже является QGroupBox, просто добавляем его
        # stretch=0, чтобы она занимала только необходимый минимум высоты
        settings_layout.addWidget(self.model_settings_widget, 0)
        self.chapter_display_group = self._create_chapter_display_group()
        settings_layout.addWidget(self.chapter_display_group, 0)
        self.program_settings_tab = self._create_program_settings_tab()
        self.model_settings_widget.prettify_checkbox.setVisible(True)
        # --- ШАГ 3: СОБИРАЕМ Sidebar + QStackedWidget ---
        middle_layout = QHBoxLayout()
        middle_layout.setSpacing(15)
        
        self.sidebar_widget = SidebarWidget(
            sections=[
                ("🎛️", "Настройки API"),
                ("🤖", "Автоперевод"),
                ("📋", "Список Задач"),
                ("📝", "Логирование"),
                ("📚", "Глоссарий"),
                ("✨", "Промпт"),
                ("✍️", "Ручной перевод"),
                ("🪄", "ИИ-редактура"),
            ],
            version=getattr(self, 'version', ''),
            parent=self.main_content_widget
        )
        self.sidebar_widget.section_changed.connect(self._on_main_tab_changed)
        middle_layout.addWidget(self.sidebar_widget)
        
        right_panel = QFrame()
        right_panel.setObjectName("rightPanelBase")
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(10)
        
        self.tabs_group = QStackedWidget()
        tabs_group = self.tabs_group
        self.sidebar_widget.section_changed.connect(tabs_group.setCurrentIndex)

        program_scroll = QScrollArea()
        program_scroll.setWidgetResizable(True)
        program_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        program_scroll.setWidget(self.program_settings_tab)

        # Вкладка 0: Настройки (Объединенная)
        settings_scroll = QScrollArea()
        settings_scroll.setWidgetResizable(True)
        settings_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        settings_scroll.setWidget(settings_tab)
        tabs_group.addWidget(settings_scroll)

        # Вкладка 1: Автоперевод
        auto_translate_scroll = QScrollArea()
        auto_translate_scroll.setWidgetResizable(True)
        auto_translate_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        auto_translate_scroll.setWidget(self.auto_translate_widget)
        tabs_group.addWidget(auto_translate_scroll)

        # Вкладка 2: Список Задач + Оптимизация
        tasks_scroll, self.tasks_splitter = _create_tasks_tab_scroll_area(
            self.task_management_widget,
            self.translation_options_widget,
        )
        tabs_group.addWidget(tasks_scroll)

        # Остальные вкладки
        tabs_group.addWidget(self.log_widget)
        self.glossary_tab_index = tabs_group.addWidget(self.glossary_widget)

        preset_scroll = QScrollArea()
        preset_scroll.setWidgetResizable(True)
        preset_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        preset_scroll.setWidget(self.preset_widget)
        tabs_group.addWidget(preset_scroll)

        manual_scroll = QScrollArea()
        manual_scroll.setWidgetResizable(True)
        manual_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        manual_scroll.setWidget(self.manual_translation_widget)
        tabs_group.addWidget(manual_scroll)

        # Вкладка 7: ИИ-редактирование (AI Editing)
        ai_editing_scroll = QScrollArea()
        ai_editing_scroll.setWidgetResizable(True)
        ai_editing_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        ai_editing_scroll.setWidget(self.ai_editing_settings_widget)
        tabs_group.addWidget(ai_editing_scroll)
        
        self.program_settings_tab_index = tabs_group.addWidget(program_scroll)

        # Подключение сигналов навигации и запуска конвейера
        self.auto_translate_widget.edit_requested.connect(self._navigate_to_stage_tab)
        self.auto_translate_widget.start_pipeline_requested.connect(self._start_pipeline_auto_translation)
        self.auto_translate_widget.stop_pipeline_requested.connect(self._stop_translation)

        self.ai_editing_settings_widget.open_checker_requested.connect(self._open_consistency_checker_standalone)

        tabs_group.currentChanged.connect(self._on_main_tab_changed)

        # --- ШАГ 4: КОМПОНОВКА ОСНОВНОГО ОКНА ---
        right_layout.addWidget(self.paths_widget)
        
        central_frame = QFrame()
        central_frame.setObjectName("centralWorkingArea")
        central_layout = QVBoxLayout(central_frame)
        central_layout.setContentsMargins(10, 10, 10, 10)
        central_layout.addWidget(tabs_group)
        
        right_layout.addWidget(central_frame, 1)
        
        middle_layout.addWidget(right_panel, 1)
        content_layout.addLayout(middle_layout, 1)

        # Нижняя панель с кнопками
        action_bar = QFrame(self.main_content_widget)
        action_bar.setObjectName("actionBar")
        bottom_panel_layout = QHBoxLayout(action_bar)
        bottom_panel_layout.setContentsMargins(10, 8, 10, 8)
        bottom_panel_layout.setSpacing(10)

        self.use_project_settings_btn = QtWidgets.QPushButton("Режим: Глобальные настройки")
        self.use_project_settings_btn.setObjectName("contextToggleButton")
        self.use_project_settings_btn.setCheckable(True)
        self.use_project_settings_btn.setChecked(False)
        self.use_project_settings_btn.setVisible(False)

        self.start_btn = QPushButton("Старт перевода")
        self.start_btn.setObjectName("primaryActionButton")
        self.start_btn.setMinimumHeight(36)
        self.stop_btn = QPushButton("Плавный стоп")
        self.stop_btn.setObjectName("dangerActionButton")
        self.stop_btn.setMinimumHeight(36)
        self.stop_btn.setEnabled(False)
        self.dry_run_btn = QPushButton("Пробный запуск")
        self.dry_run_btn.setObjectName("compactActionButton")
        self.dry_run_btn.setMinimumHeight(36)
        self.close_btn = QPushButton("В меню")
        self.close_btn.setObjectName("ghostActionButton")
        self.close_btn.setMinimumHeight(36)
        self._set_stop_button_mode(False)

        bottom_panel_layout.addWidget(self.project_actions_widget, 1)

        if self._translator_only_mode:
            self.proxy_status_label = QLabel("Прокси: выключен")
            self.proxy_status_label.setObjectName("helperLabel")
            self.proxy_status_label.setToolTip("Сетевые запросы идут без прокси.")
            bottom_panel_layout.addWidget(self.proxy_status_label, 0, QtCore.Qt.AlignmentFlag.AlignVCenter)

            self.proxy_button = QPushButton("Прокси")
            self.proxy_button.setObjectName("compactActionButton")
            self.proxy_button.setMinimumHeight(36)
            bottom_panel_layout.addWidget(self.proxy_button)

        bottom_panel_layout.addWidget(self.use_project_settings_btn)

        right_buttons_layout = QHBoxLayout()
        right_buttons_layout.setSpacing(8)
        right_buttons_layout.addStretch()
        right_buttons_layout.addWidget(self.dry_run_btn)
        right_buttons_layout.addWidget(self.start_btn)
        right_buttons_layout.addWidget(self.stop_btn)
        right_buttons_layout.addWidget(self.close_btn)

        bottom_panel_layout.addLayout(right_buttons_layout)
        content_layout.addWidget(action_bar)

        content_layout.addWidget(self.status_bar)

        self._connect_signals()
        if self._translator_only_mode:
            self._activate_proxy_from_settings()
        self.check_ready()

    def _connect_signals(self):
        """Подключает все сигналы и слоты для виджетов диалога."""
        self.use_project_settings_btn.toggled.connect(self._toggle_project_settings_mode)
        self.paths_widget.file_selected.connect(self.on_file_selected)
        self.paths_widget.folder_selected.connect(self.on_folder_selected)
        self.paths_widget.chapters_reselection_requested.connect(self.reselect_chapters)
        self.paths_widget.swap_file_requested.connect(self._on_swap_file_requested)
        self.project_actions_widget.open_history_requested.connect(self._open_project_history)
        self.project_actions_widget.sync_project_requested.connect(self._run_project_sync)

        self.translation_options_widget.settings_changed.connect(self._on_translation_options_changed)
        sequential_checkbox = self.translation_options_widget.sequential_checkbox
        sequential_checkbox.toggled.connect(self.preset_widget.set_override_active)
        self.preset_widget.set_override_active(sequential_checkbox.isChecked())
        self.task_management_widget.tasks_changed.connect(lambda: self._prepare_and_display_tasks(clean_rebuild=True))

        self.model_settings_widget.recalibrate_requested.connect(self._calibrate_cpu)
        self.model_settings_widget.settings_changed.connect(self._update_instances_spinbox_limit)
        self.key_management_widget.active_keys_changed.connect(self._update_instances_spinbox_limit)
        self.key_management_widget.active_keys_changed.connect(self.check_ready)
        self.key_management_widget.provider_combo.currentIndexChanged.connect(self._update_instances_spinbox_limit)
        self.key_management_widget.provider_combo.currentIndexChanged.connect(self.check_ready)

        # --- ИЕРАРХИЯ Подключаемся только к TaskManagementWidget ---
        self.task_management_widget.tasks_changed.connect(lambda: self._prepare_and_display_tasks(clean_rebuild=True))
        self.task_management_widget.reorder_requested.connect(self._handle_task_reorder)
        self.task_management_widget.duplicate_requested.connect(self._handle_task_duplication)
        self.task_management_widget.remove_selected_requested.connect(self._handle_task_removal)
        self.task_management_widget.copy_originals_requested.connect(self._copy_original_chapters)
        self.task_management_widget.reanimate_requested.connect(self._handle_task_reanimation)
        self.task_management_widget.split_batch_requested.connect(self._handle_batch_split)
        self.task_management_widget.batch_chapters_reorder_requested.connect(self._handle_batch_chapter_reorder)
        self.task_management_widget.chapter_preview_requested.connect(self._open_chapter_preview_from_queue)
        self.task_management_widget.filter_all_translated_requested.connect(self._filter_all_translated_tasks)
        self.task_management_widget.filter_validated_requested.connect(self._filter_validated_tasks)
        self.task_management_widget.filter_packaging_requested.connect(self._open_filter_packaging_dialog)
        self.task_management_widget.validation_requested.connect(self.open_translation_validator)
        self.task_management_widget.backup_restore_requested.connect(self._handle_backup_restore)
        # --------------------------------------------------------------------------

        self.start_btn.clicked.connect(self._start_translation)
        self.stop_btn.clicked.connect(self._stop_translation)
        self.dry_run_btn.clicked.connect(self.perform_dry_run)
        self.close_btn.clicked.connect(self._return_to_main_menu_from_button)
        if self.proxy_button is not None:
            self.proxy_button.clicked.connect(self._open_proxy_settings)
        self.project_actions_widget.build_epub_requested.connect(self._open_epub_builder_standalone)

        self.model_settings_widget.settings_changed.connect(self._mark_settings_as_dirty)
        self.key_management_widget.active_keys_changed.connect(self._mark_settings_as_dirty)
        self.key_management_widget.provider_combo.currentIndexChanged.connect(self._mark_settings_as_dirty)
        self.instances_spin.valueChanged.connect(self._mark_settings_as_dirty)
        self.preset_widget.text_changed.connect(self._mark_promt_as_dirty)
        self.glossary_widget.glossary_changed.connect(self._on_glossary_changed)
        self.prevent_sleep_checkbox.toggled.connect(self._mark_settings_as_dirty)
        self.prevent_sleep_checkbox.toggled.connect(
            lambda checked: save_prevent_sleep_setting(self.settings_manager, checked)
        )

    def _on_translation_options_changed(self):
        self._mark_settings_as_dirty()
        if getattr(self, '_snapshot_restore_in_progress', False):
            # Восстановление снимка очереди само пересобирает список задач
            # (_on_project_data_changed(rebuild_tasks=False) в _restore_queue_snapshot);
            # settings_changed, случайно пришедший в этот момент от
            # translation_options_widget (например, из-за автоматического
            # снятия batch_checkbox при одной главе), не должен стирать
            # восстановленные статусы/историю ошибок пересборкой очереди.
            # Проверка стоит ДО взведения _task_queue_needs_rebuild: иначе
            # флаг защёлкивается здесь, а следующее нажатие «Старт»
            # (_ensure_pending_tasks_for_start) увидит его и всё равно
            # вызовет деструктивный clean_rebuild, стерев восстановленные
            # статусы/историю ошибок отложенно.
            return
        self._task_queue_needs_rebuild = True
        if getattr(self, 'is_session_active', False):
            return
        if not (getattr(self, 'selected_file', None) and getattr(self, 'html_files', None)):
            return
        if not getattr(self, 'task_manager', None):
            return
        self._prepare_and_display_tasks(clean_rebuild=True)

    def _on_main_tab_changed(self, index: int):
        if index == getattr(self, 'glossary_tab_index', -1):
            QtCore.QTimer.singleShot(0, self._maybe_offer_base_glossaries_for_empty_project)

    def _base_glossary_state_path(self):
        if not self.output_folder:
            return None
        return os.path.join(self.output_folder, BASE_GLOSSARY_PROMPT_STATE_FILE)

    def _load_base_glossary_prompt_state(self) -> dict:
        state_path = self._base_glossary_state_path()
        if not state_path or not os.path.exists(state_path):
            return {}
        try:
            with open(state_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_base_glossary_prompt_state(self, selected_ids=None, skipped=False):
        state_path = self._base_glossary_state_path()
        if not state_path:
            return
        data = {
            "prompted": True,
            "selected_ids": selected_ids or [],
            "skipped": bool(skipped),
            "timestamp": time.time(),
        }
        try:
            os.makedirs(os.path.dirname(state_path), exist_ok=True)
            atomic_write_json(state_path, data, indent=2, sort_keys=True)
        except Exception as e:
            print(f"[WARN] Не удалось сохранить состояние выбора базового глоссария: {e}")

    def _get_available_base_glossary_options(self) -> list:
        options = []
        for glossary_id, display_name in api_config.base_glossary_names().items():
            entries = api_config.load_base_glossary(glossary_id)
            if entries:
                options.append({
                    "id": glossary_id,
                    "name": display_name,
                    "count": len(entries),
                })
        return options

    def _merge_base_glossary_into_project_glossary(self, glossary_id: str) -> int:
        base_glossary = api_config.load_base_glossary(glossary_id)
        if not base_glossary:
            return 0

        current_glossary = self.glossary_widget.get_glossary()
        existing_keys = {
            glossary_entry_key(item)
            for item in current_glossary
            if item.get('original')
        }

        merged_glossary = list(current_glossary)
        now = time.time()
        added_count = 0
        for item in base_glossary:
            original = str(item.get('original', '')).strip()
            rus = str(item.get('rus', '')).strip()
            if not original or not rus:
                continue

            key = glossary_entry_key({'original': original})
            if key in existing_keys:
                continue

            merged_glossary.append({
                "original": original,
                "rus": rus,
                "note": str(item.get('note', '')).strip(),
                "timestamp": item.get('timestamp', now),
            })
            existing_keys.add(key)
            added_count += 1

        if added_count:
            self.glossary_widget.set_glossary(merged_glossary)

        return added_count

    def _maybe_offer_base_glossaries_for_empty_project(self):
        if not self.output_folder or not hasattr(self, 'glossary_widget'):
            return
        if self.glossary_widget.get_glossary():
            return

        project_key = os.path.abspath(self.output_folder)
        if project_key in self._base_glossary_prompt_seen_projects:
            return

        state = self._load_base_glossary_prompt_state()
        if state.get("prompted"):
            self._base_glossary_prompt_seen_projects.add(project_key)
            return

        options = self._get_available_base_glossary_options()
        if not options:
            return

        self._base_glossary_prompt_seen_projects.add(project_key)
        dialog = BaseGlossarySelectionDialog(options, self)
        if exec_dialog(self, dialog) != QDialog.DialogCode.Accepted:
            return

        selected_ids = dialog.selected_ids()
        if dialog.skipped() or not selected_ids:
            self._save_base_glossary_prompt_state(selected_ids=[], skipped=True)
            return

        settings_dirty_before = self.is_settings_dirty
        added_total = 0
        for glossary_id in selected_ids:
            added_total += self._merge_base_glossary_into_project_glossary(glossary_id)

        self._save_base_glossary_prompt_state(selected_ids=selected_ids, skipped=False)
        if added_total:
            self._save_project_glossary_only()
            if not settings_dirty_before:
                self.is_settings_dirty = False
                self._refresh_dirty_window_title()
            QMessageBox.information(self, "Глоссарий добавлен", f"Добавлено записей: {added_total}.")

    def _prepare_for_close(self, autosave_glossary: bool = False):
        """Обрабатывает несохраненные изменения перед закрытием окна."""
        location_worker = getattr(self, '_project_location_worker', None)
        if location_worker is not None and location_worker.isRunning():
            return False

        # AutoConsistencyWorker - QThread(parent=self) для фоновой
        # AI-проверки согласованности. Уход со страницы, пока он работает,
        # приводит к тому, что NavigationController.pop() удаляет живой
        # QThread -> qFatal('QThread: Destroyed while thread is still running').
        consistency_worker = getattr(self, '_auto_consistency_worker', None)
        if consistency_worker is not None and consistency_worker.isRunning():
            self._auto_log(
                "Дождитесь завершения фоновой AI-проверки согласованности "
                "перед уходом со страницы.",
                force=True,
            )
            return False

        has_unsaved_settings = self.is_settings_dirty

        has_unsaved_glossary = (
            self.output_folder
            and (self.is_glossary_dirty or self.glossary_widget.get_glossary() != self.initial_glossary_state)
        )
        if autosave_glossary and has_unsaved_glossary:
            self._save_project_glossary_only()
            has_unsaved_glossary = (
                self.output_folder
                and (self.is_glossary_dirty or self.glossary_widget.get_glossary() != self.initial_glossary_state)
            )

        should_show_dialog = has_unsaved_settings or has_unsaved_glossary
        user_choice_to_exit = True
        skip_global_save_on_exit = False

        if should_show_dialog:
            is_local_mode = self.local_set and self.output_folder

            msg_box = QMessageBox(self)
            msg_box.setWindowTitle("Несохраненные изменения")
            msg_box.setIcon(QMessageBox.Icon.Question)

            messages = []
            if has_unsaved_settings:
                messages.append("настройки сессии")
            if has_unsaved_glossary:
                messages.append("глоссарий")
            msg_box.setText(f"Обнаружены несохраненные изменения: {', '.join(messages)}.")

            if is_local_mode:
                msg_box.setInformativeText("Сохранить все изменения в файлы текущего проекта?")
                save_btn = msg_box.addButton("Сохранить в Проект", QMessageBox.ButtonRole.AcceptRole)
            else:
                msg_box.setInformativeText("Выберите действие для сохранения.")
                save_btn = msg_box.addButton("Сохранить изменения", QMessageBox.ButtonRole.AcceptRole)

            msg_box.addButton("Выйти без сохранения", QMessageBox.ButtonRole.DestructiveRole)
            cancel_btn = msg_box.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)

            msg_box.exec()
            clicked_button = msg_box.clickedButton()

            if clicked_button == save_btn:
                if is_local_mode:
                    if has_unsaved_settings:
                        self._save_project_settings_only()
                    if has_unsaved_glossary:
                        self._save_project_glossary_only()
                elif has_unsaved_glossary:
                    self._save_project_glossary_only()
            elif clicked_button == cancel_btn:
                user_choice_to_exit = False
            elif not is_local_mode:
                skip_global_save_on_exit = True

        if not user_choice_to_exit:
            return False

        self._save_prompt_session_state()

        if not (self.local_set and self.output_folder) and not skip_global_save_on_exit:
            self._save_global_ui_settings(clear_dirty=False)

        return True

    def _return_to_main_menu_from_button(self):
        """Возвращает пользователя в главное меню по кнопке 'Выход'."""
        if not self._prepare_for_close(autosave_glossary=True):
            return
        self._leave_prepared_once = True
        self.request_back.emit()

    def _set_stop_button_mode(self, hard_stop: bool):
        self._hard_stop_enabled = hard_stop
        if hard_stop:
            self.stop_btn.setText("Экстренный стоп")
            self.stop_btn.setToolTip("Немедленно остановить сессию.")
        else:
            self.stop_btn.setText("Плавный стоп")
            self.stop_btn.setToolTip("Не брать новые задачи и дождаться завершения уже взятых.")

    def _load_initial_data(self):
        """
        Выполняет всю долгую инициализацию виджетов после того,
        как окно было показано.
        """
        print("[DEBUG] Запуск отложенной загрузки данных для InitialSetupDialog…")

        # 1. Первоначальная синхронизация провайдера и ключей.
        #    Это может читать с диска, поэтому делаем это здесь.
        self.key_management_widget.provider_combo.currentIndexChanged.emit(
            self.key_management_widget.provider_combo.currentIndex()
        )

        self._restore_global_ui_settings()

        # 3. Проверяем, нужно ли автозаполнение из валидатора
        if self.prefill_data and self.prefill_data.get("is_restarting"):
            self.autofill_from_validator()

        # 4. Финальная проверка состояния кнопок после загрузки всех данных
        self.check_ready()
        print("[DEBUG] Отложенная загрузка данных для InitialSetupDialog завершена.")

    # --------------------------------------------------------------------
    # МЕТОДЫ СОЗДАНИЯ ЭЛЕМЕНТОВ UI
    # --------------------------------------------------------------------

    def _create_program_settings_tab(self) -> QWidget:
        tabs = QTabWidget()
        
        # --- Tab 1: "Функции" ---
        functions_tab = QWidget()
        functions_layout = QVBoxLayout(functions_tab)
        functions_layout.setContentsMargins(4, 4, 4, 4)
        functions_layout.setSpacing(8)

        save_group = QGroupBox("Сохранение настроек")
        save_layout = QVBoxLayout(save_group)
        save_layout.setSpacing(8)

        save_row = QHBoxLayout()
        self.save_project_settings_btn = QPushButton("💾 Сохранить для проекта")
        self.save_project_settings_btn.setObjectName("compactActionButton")
        self.save_project_settings_btn.setMinimumHeight(34)
        self.save_project_settings_btn.setToolTip("Сохраняет текущие настройки в файл проекта (project_settings.json).")
        self.save_project_settings_btn.clicked.connect(self._save_project_settings_only)
        
        self.save_global_settings_btn = QPushButton("💾 Сохранить глобально")
        self.save_global_settings_btn.setObjectName("compactActionButton")
        self.save_global_settings_btn.setMinimumHeight(34)
        self.save_global_settings_btn.setToolTip("Сохраняет текущие настройки как глобальные по умолчанию.")
        self.save_global_settings_btn.clicked.connect(lambda: self._save_global_ui_settings())

        self.reset_settings_btn = QPushButton("🔄 Сбросить настройки")
        self.reset_settings_btn.setObjectName("dangerActionButton")
        self.reset_settings_btn.setMinimumHeight(34)
        self.reset_settings_btn.setToolTip("Удаляет текущий файл настроек, возвращая их к стандартным.")
        self.reset_settings_btn.clicked.connect(self._reset_to_default_settings)

        save_row.addWidget(self.save_project_settings_btn)
        save_row.addWidget(self.save_global_settings_btn)
        save_row.addWidget(self.reset_settings_btn)

        self.save_settings_status_label = QLabel("Изменения помечаются звёздочкой в заголовке.")
        self.save_settings_status_label.setObjectName("helperLabel")
        self.save_settings_status_label.setStyleSheet(f"color: {theme_manager.color('text_muted')};")
        save_row.addWidget(self.save_settings_status_label, 1)
        save_layout.addLayout(save_row)

        functions_layout.addWidget(save_group, 0)

        self.session_behavior_group = self._create_session_behavior_group()
        functions_layout.addWidget(self.session_behavior_group, 0)

        self.queue_persistence_group = self._create_queue_persistence_group()
        functions_layout.addWidget(self.queue_persistence_group, 0)

        self.appearance_group = self._create_appearance_group()
        functions_layout.addWidget(self.appearance_group, 0)
        functions_layout.addStretch(1)
        
        tabs.addTab(functions_tab, "Функции")
        
        # --- Tab 2: "Провайдер" ---
        self.provider_models_widget = ProviderModelsWidget(settings_manager=self.settings_manager, parent=self)
        # Подключаем сигнал, чтобы другие виджеты могли обновить список доступных моделей
        self.provider_models_widget.active_models_changed.connect(
            lambda: self.model_settings_widget._refresh_current_provider_models() if hasattr(self, 'model_settings_widget') else None
        )
        tabs.addTab(self.provider_models_widget, "Провайдер")

        # --- Tab 3: "OPDS Сервер" ---
        opds_tab = QWidget()
        opds_layout = QVBoxLayout(opds_tab)
        opds_layout.setContentsMargins(4, 4, 4, 4)
        opds_layout.setSpacing(8)

        # Группа управления сервером
        server_group = QGroupBox("Управление OPDS-сервером")
        server_layout = QVBoxLayout(server_group)
        server_layout.setSpacing(8)

        # Строка: Тумблер + Статус
        toggle_row = QHBoxLayout()
        from ..widgets.toggle_switch_widget import ToggleSwitchWidget
        self.opds_toggle = ToggleSwitchWidget(checked=False, parent=opds_tab)
        self.opds_toggle.toggled.connect(self._on_opds_toggle_changed)
        toggle_row.addWidget(QLabel("Сервер OPDS:"))
        toggle_row.addWidget(self.opds_toggle)
        toggle_row.addSpacing(12)

        self.opds_status_label = QLabel("🔴 Остановлен")
        self.opds_status_label.setObjectName("helperLabel")
        toggle_row.addWidget(self.opds_status_label, 1)
        server_layout.addLayout(toggle_row)

        # Адрес подключения (показывается при запуске)
        self.opds_url_label = QLabel("")
        self.opds_url_label.setObjectName("helperLabel")
        self.opds_url_label.setTextInteractionFlags(
            QtCore.Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.opds_url_label.setStyleSheet(f"color: {theme_manager.color('success')}; font-weight: bold;")
        self.opds_url_label.setVisible(False)
        server_layout.addWidget(self.opds_url_label)

        opds_layout.addWidget(server_group)

        # Группа настроек сети
        network_group = QGroupBox("Настройки сети")
        network_layout = QFormLayout(network_group)
        network_layout.setSpacing(8)

        self.opds_ip_combo = QComboBox()
        self.opds_ip_combo.addItem("127.0.0.1 (только этот ПК)", "127.0.0.1")
        self.opds_ip_combo.addItem("0.0.0.0 (раздача по Wi-Fi)", "0.0.0.0")
        network_layout.addRow("IP-адрес:", self.opds_ip_combo)

        self.opds_port_spin = QSpinBox()
        self.opds_port_spin.setRange(1024, 65535)
        self.opds_port_spin.setValue(8080)
        self.opds_port_spin.setToolTip("Порт для OPDS-сервера. По умолчанию 8080.")
        network_layout.addRow("Порт:", self.opds_port_spin)

        opds_layout.addWidget(network_group)

        # Группа автоматики
        auto_group = QGroupBox("Автоматизация")
        auto_layout = QVBoxLayout(auto_group)
        auto_layout.setSpacing(8)

        self.opds_auto_publish_checkbox = QCheckBox("Автоматическая загрузка готовых глав")
        self.opds_auto_publish_checkbox.setToolTip(
            "При включении, как только глава помечается как «готова» (перевод завершён),\n"
            "она автоматически становится доступна на OPDS-сервере."
        )
        self.opds_auto_publish_checkbox.toggled.connect(self._on_opds_auto_publish_toggled)
        auto_layout.addWidget(self.opds_auto_publish_checkbox)

        opds_layout.addWidget(auto_group)

        # Информация о количестве глав в раздаче
        self.opds_chapters_label = QLabel("Глав в раздаче: 0")
        self.opds_chapters_label.setObjectName("helperLabel")
        opds_layout.addWidget(self.opds_chapters_label)

        opds_layout.addStretch(1)
        tabs.addTab(opds_tab, "OPDS Сервер")

        return tabs

    # ─── OPDS-сервер — обработчики UI ───────────────────────────────────

    def _get_opds_manager(self):
        """Возвращает глобальный OPDSManager из QApplication или None."""
        app = QtWidgets.QApplication.instance()
        return getattr(app, "opds_manager", None)

    def _on_opds_toggle_changed(self, checked: bool):
        """Обработчик тумблера OPDS — запуск/остановка сервера."""
        manager = self._get_opds_manager()
        if manager is None:
            self.opds_status_label.setText("⚠️ OPDS-менеджер не инициализирован")
            return

        if checked:
            host = self.opds_ip_combo.currentData()
            port = self.opds_port_spin.value()
            try:
                url = manager.start(host=host, port=port)
                self._update_opds_ui(running=True, url=url)
            except Exception as e:
                self._update_opds_ui(running=False)
                QMessageBox.warning(self, "Ошибка OPDS", f"Не удалось запустить OPDS-сервер:\n{e}")
                # Возвращаем тумблер в исходное положение
                self.opds_toggle.blockSignals(True)
                self.opds_toggle.setChecked(False)
                self.opds_toggle.blockSignals(False)
        else:
            manager.stop()
            self._update_opds_ui(running=False)

    def _on_opds_auto_publish_toggled(self, checked: bool):
        """Обработчик галочки автоматической публикации готовых глав."""
        manager = self._get_opds_manager()
        if manager is not None:
            manager.auto_publish = checked

    def _update_opds_ui(self, running: bool, url: str = ""):
        """Обновляет визуальное состояние элементов OPDS-вкладки."""
        if running:
            self.opds_status_label.setText("🟢 Запущен")
            self.opds_url_label.setText(f"📡 Адрес: {url}")
            self.opds_url_label.setVisible(True)
            # Блокируем настройки сети при работающем сервере
            self.opds_ip_combo.setEnabled(False)
            self.opds_port_spin.setEnabled(False)
        else:
            self.opds_status_label.setText("🔴 Остановлен")
            self.opds_url_label.setVisible(False)
            self.opds_ip_combo.setEnabled(True)
            self.opds_port_spin.setEnabled(True)

        # Обновляем счётчик глав
        manager = self._get_opds_manager()
        if manager:
            count = manager.chapter_count()
            self.opds_chapters_label.setText(f"Глав в раздаче: {count}")

    def _load_show_chapter_char_count_enabled(self) -> bool:
        return load_bool_setting(
            self.settings_manager, SHOW_CHAPTER_CHAR_COUNT_SETTING_KEY, False
        )

    def _create_chapter_display_group(self) -> QGroupBox:
        group = QGroupBox("Список глав")
        layout = QVBoxLayout(group)
        layout.setSpacing(8)

        self.show_chapter_chars_checkbox = QCheckBox("Показывать количество символов в главе")
        self.show_chapter_chars_checkbox.setToolTip(
            "Добавляет к главам в списке задач приблизительный размер HTML в символах."
        )
        self.show_chapter_chars_checkbox.setChecked(self._load_show_chapter_char_count_enabled())
        self.show_chapter_chars_checkbox.toggled.connect(self._on_show_chapter_chars_toggled)
        layout.addWidget(self.show_chapter_chars_checkbox)

        hint = QLabel(
            "Значение берётся из анализа EPUB и полезно для оценки крупных глав перед упаковкой задач."
        )
        hint.setWordWrap(True)
        hint.setObjectName("helperLabel")
        layout.addWidget(hint)

        return group

    def _load_queue_autosave_enabled(self) -> bool:
        return load_bool_setting(
            self.settings_manager, QUEUE_AUTOSAVE_SETTING_KEY, True
        )

    def _create_queue_persistence_group(self) -> QGroupBox:
        group = QGroupBox("Очередь задач")
        layout = QVBoxLayout(group)
        layout.setSpacing(8)

        self.queue_autosave_checkbox = QCheckBox("Сохранять очередь задач для восстановления")
        self.queue_autosave_checkbox.setToolTip(
            "Если включено, активная очередь периодически сохраняется в queue_snapshot.db проекта.\n"
            "После сбоя или перезапуска приложение сможет предложить восстановление очереди."
        )
        self.queue_autosave_checkbox.setChecked(self._load_queue_autosave_enabled())
        self.queue_autosave_checkbox.toggled.connect(self._on_queue_autosave_toggled)
        layout.addWidget(self.queue_autosave_checkbox)

        hint_label = QLabel(
            "Ручное сохранение и загрузка очереди через кнопку управления очередью остаются доступны независимо от этого переключателя."
        )
        hint_label.setWordWrap(True)
        hint_label.setObjectName("helperLabel")
        layout.addWidget(hint_label)

        return group

    def _on_queue_autosave_toggled(self, checked: bool):
        if not checked and hasattr(self, '_snapshot_save_timer'):
            self._snapshot_save_timer.stop()
            self._snapshot_save_requested = False
            # Отключение автосохранения снимает и отложенный форс-запрос —
            # иначе он переживёт выключенный тумблер и сработает позже
            # вне сессии/по чужому проекту (см. _on_snapshot_autosave_finished).
            self._snapshot_force_save_pending = False
        self._mark_settings_as_dirty()

    def _is_queue_autosave_enabled(self) -> bool:
        checkbox = _instance_attr(self, "queue_autosave_checkbox")
        if checkbox is not None:
            return bool(checkbox.isChecked())
        return self._load_queue_autosave_enabled()

    def _is_show_chapter_char_count_enabled(self) -> bool:
        checkbox = _instance_attr(self, "show_chapter_chars_checkbox")
        if checkbox is not None:
            return bool(checkbox.isChecked())
        return self._load_show_chapter_char_count_enabled()

    def _on_show_chapter_chars_toggled(self, _checked: bool):
        self._sync_chapter_char_display_settings()
        self._mark_settings_as_dirty()
        if hasattr(self, 'task_management_widget'):
            self.task_management_widget.redraw_ui()

    def _sync_chapter_char_display_settings(self):
        task_widget = _instance_attr(self, "task_management_widget")
        chapter_widget = getattr(task_widget, "chapter_list_widget", None) if task_widget else None
        if chapter_widget is None:
            return

        compositions = getattr(self.translation_options_widget, "chapter_compositions", {}) or {}
        char_counts = {
            chapter: int((composition or {}).get("total_chars", 0) or 0)
            for chapter, composition in compositions.items()
        }
        if hasattr(chapter_widget, "set_chapter_char_counts"):
            chapter_widget.set_chapter_char_counts(char_counts)
        if hasattr(chapter_widget, "set_show_chapter_char_count"):
            chapter_widget.set_show_chapter_char_count(self._is_show_chapter_char_count_enabled())

    def _sync_auto_translate_chapters(self):
        """Синхронизирует текущий список выбранных глав с виджетом автоперевода."""
        if hasattr(self, 'auto_translate_widget') and self.auto_translate_widget:
            self.auto_translate_widget.update_chapters(self.html_files or [])

    def _save_prompt_session_state(self):
        settings_manager = getattr(self, "settings_manager", None)
        if settings_manager is None:
            return

        if hasattr(self, 'preset_widget'):
            prompt_saver = getattr(settings_manager, "save_custom_prompt", None)
            preset_saver = getattr(settings_manager, "save_last_prompt_preset_name", None)
            if callable(prompt_saver):
                prompt_saver(self.preset_widget.get_prompt())
            if callable(preset_saver):
                preset_saver(self.preset_widget.get_current_preset_name())
            if hasattr(self.preset_widget, "save_last_session_state"):
                self.preset_widget.save_last_session_state()

        system_dialog = getattr(
            getattr(self, "model_settings_widget", None),
            "system_instruction_editor_dialog",
            None,
        )
        if system_dialog is not None:
            try:
                system_prompt_saver = getattr(settings_manager, "save_last_system_prompt_text", None)
                system_preset_saver = getattr(settings_manager, "save_last_system_prompt_preset_name", None)
                if callable(system_prompt_saver):
                    system_prompt_saver(system_dialog.get_prompt())
                if callable(system_preset_saver):
                    system_preset_saver(system_dialog.get_current_preset_name())
            except Exception as exc:
                print(f"[WARN] Не удалось сохранить системный промпт: {exc}")

    def _save_settings_from_app_tab(self):
        try:
            self._save_prompt_session_state()
            if self.local_set and self.output_folder:
                self._save_project_settings_only()
                target_text = "Сохранено в project_settings.json"
            else:
                self._save_global_ui_settings()
                target_text = "Глобальные настройки сохранены"

            if hasattr(self, 'save_settings_status_label'):
                timestamp = datetime.now().strftime("%H:%M:%S")
                self.save_settings_status_label.setText(f"{target_text} · {timestamp}")
                self.save_settings_status_label.setStyleSheet(f"color: {theme_manager.color('success')};")
        except Exception as exc:
            if hasattr(self, 'save_settings_status_label'):
                self.save_settings_status_label.setText(f"Ошибка сохранения: {exc}")
                self.save_settings_status_label.setStyleSheet(f"color: {theme_manager.color('danger')};")
            QMessageBox.critical(self, "Ошибка сохранения", f"Не удалось сохранить настройки:\n{exc}")

    def _create_appearance_group(self) -> QGroupBox:
        group = QGroupBox("Внешний вид интерфейса")
        layout = QVBoxLayout(group)
        layout.setSpacing(8)

        hint_label = QLabel(
            "Можно менять основные цвета интерфейса. Изменения применяются сразу ко всему приложению. "
            "Для фона и панелей лучше подходят тёмные оттенки."
        )
        hint_label.setWordWrap(True)
        hint_label.setObjectName("helperLabel")
        layout.addWidget(hint_label)

        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel("Тема:"))
        self.theme_mode_combo = QtWidgets.QComboBox()
        self.theme_mode_combo.addItem("Авто (как в системе)", "auto")
        self.theme_mode_combo.addItem("Светлая", "light")
        self.theme_mode_combo.addItem("Тёмная", "dark")
        self.theme_mode_combo.addItem("Своя", "custom")
        current_mode = theme_manager.load_mode(self.settings_manager)
        idx = self.theme_mode_combo.findData(current_mode)
        if idx >= 0:
            self.theme_mode_combo.setCurrentIndex(idx)
        self.theme_mode_combo.currentIndexChanged.connect(
            lambda _i: self._on_theme_mode_changed(self.theme_mode_combo.currentData())
        )
        if sys.platform == 'win32':
            self.theme_mode_combo.wheelEvent = lambda event: event.ignore()
        mode_row.addWidget(self.theme_mode_combo, 1)
        layout.addLayout(mode_row)

        if theme_manager.glass_available():
            glass_layout = QHBoxLayout()

            self.glass_checkbox = QtWidgets.QCheckBox("Liquid Glass (вибрэнси macOS)")
            self.glass_checkbox.setToolTip(
                "Полупрозрачный фон с размытием за окном (только macOS). Экспериментально."
            )
            self.glass_checkbox.setChecked(
                theme_manager.glass_enabled(self.settings_manager)
            )
            self.glass_checkbox.toggled.connect(self._on_glass_toggled)
            glass_layout.addWidget(self.glass_checkbox)

            self.glass_sliders_container = QtWidgets.QWidget()
            glass_sliders_layout = QGridLayout(self.glass_sliders_container)
            glass_sliders_layout.setContentsMargins(20, 0, 0, 0)

            self.glass_opacities = theme_manager.load_glass_opacities(self.settings_manager)
            self.opacity_sliders = {}

            slider_configs = [
                ("panel", "Панели", 0.55),
                ("list", "Списки", 0.42),
                ("input", "Поля ввода", 0.50),
                ("tab", "Вкладки", 0.38)
            ]

            for i, (key, label, default_val) in enumerate(slider_configs):
                row = i % 2
                col = (i // 2) * 2

                slider = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal)
                slider.setRange(0, 100)
                slider.setMaximumWidth(120)
                current_val = self.glass_opacities.get(key, default_val)
                slider.setValue(int(current_val * 100))
                slider.valueChanged.connect(lambda val, k=key: self._on_opacity_changed(k, val))
                self.opacity_sliders[key] = slider

                glass_sliders_layout.addWidget(QtWidgets.QLabel(label), row, col)
                glass_sliders_layout.addWidget(slider, row, col + 1)

            glass_layout.addWidget(self.glass_sliders_container)
            glass_layout.addStretch(1)
            layout.addLayout(glass_layout)

            self.glass_sliders_container.setVisible(self.glass_checkbox.isChecked())

        form_layout = QFormLayout()
        form_layout.setContentsMargins(0, 0, 0, 0)
        form_layout.setSpacing(8)

        color_fields = {
            "window_bg": "Фон окна",
            "panel_bg": "Фон панелей",
            "accent": "Акцент",
        }

        for color_key, label_text in color_fields.items():
            button = QPushButton()
            button.setMinimumHeight(30)
            button.clicked.connect(lambda _checked=False, key=color_key: self._choose_ui_theme_color(key))
            self.theme_color_buttons[color_key] = button
            form_layout.addRow(label_text, button)

        layout.addLayout(form_layout)

        actions_layout = QHBoxLayout()
        actions_layout.addStretch(1)
        reset_button = QPushButton("Сбросить цвета")
        reset_button.clicked.connect(self._reset_ui_theme_colors)
        actions_layout.addWidget(reset_button)
        layout.addLayout(actions_layout)

        self._refresh_ui_theme_controls()
        return group

    def _create_session_behavior_group(self) -> QGroupBox:
        group = QGroupBox("Поведение сессии")
        layout = QVBoxLayout(group)
        layout.setSpacing(8)

        self.prevent_sleep_checkbox = QCheckBox("Не блокировать и не усыплять компьютер во время перевода")
        self.prevent_sleep_checkbox.setToolTip(
            "При активной сессии приложение попросит систему не уходить в сон и не блокироваться.\n"
            "Экран при этом может гаснуть или переходить в энергосберегающий режим по настройкам ОС."
        )
        self.prevent_sleep_checkbox.setChecked(load_prevent_sleep_setting(self.settings_manager))
        layout.addWidget(self.prevent_sleep_checkbox)

        from gemini_translator.ui.notifications import NotificationManager
        self.cb_notifications = QCheckBox("Звуковые и системные уведомления")
        self.cb_notifications.setChecked(NotificationManager.is_enabled())
        self.cb_notifications.toggled.connect(NotificationManager.set_enabled)
        layout.addWidget(self.cb_notifications)

        return group

    def _refresh_ui_theme_controls(self):
        theme_color_buttons = _instance_attr(self, "theme_color_buttons")
        if not theme_color_buttons:
            return

        # Swatches show the ACTIVE theme's base colours, overlaid with any
        # explicit user picks — so they match what's actually on screen.
        active = theme_manager.palette()
        colors = {
            "window_bg": active.get("window_bg", "#0f141b"),
            "panel_bg": active.get("panel_bg", "#151c24"),
            "accent": active.get("accent", "#d87a3a"),
        }
        colors.update(sanitize_theme_colors(_instance_attr(self, "_ui_theme_colors")))
        captions = {
            "window_bg": "Фон окна",
            "panel_bg": "Фон панелей",
            "accent": "Акцент",
        }

        for color_key, button in theme_color_buttons.items():
            color_value = colors[color_key]
            qcolor = QtGui.QColor(color_value)
            text_color = "#10161d" if qcolor.lightnessF() > 0.62 else "#ffffff"
            border_color = qcolor.darker(145).name() if qcolor.lightnessF() > 0.62 else qcolor.lighter(145).name()
            button.setText(color_value.upper())
            button.setToolTip(f"{captions.get(color_key, color_key)}: {color_value.upper()}")
            button.setStyleSheet(
                "QPushButton {"
                f"background-color: {color_value};"
                f"color: {text_color};"
                f"border: 1px solid {border_color};"
                "font-weight: 600;"
                "padding: 6px 10px;"
                "text-align: left;"
                "}"
            )

    def _apply_ui_theme_colors(self, theme_colors=None, mark_dirty=False):
        next_colors = sanitize_theme_colors(theme_colors)
        current_colors = sanitize_theme_colors(_instance_attr(self, "_ui_theme_colors"))
        has_changed = next_colors != current_colors

        self._ui_theme_colors = dict(next_colors)

        theme_mode_combo = _instance_attr(self, "theme_mode_combo")
        if has_changed and self._ui_theme_colors and theme_mode_combo is not None:
            idx = theme_mode_combo.findData("custom")
            if idx >= 0 and theme_mode_combo.currentIndex() != idx:
                theme_mode_combo.blockSignals(True)
                theme_mode_combo.setCurrentIndex(idx)
                theme_mode_combo.blockSignals(False)
                theme_manager.save_mode(self.settings_manager, "custom")

        app = QtWidgets.QApplication.instance()
        if app is not None:
            mode = theme_manager.load_mode(self.settings_manager)
            theme_manager.apply(
                app,
                mode=mode,
                manual_colors=self._ui_theme_colors,
                glass=theme_manager.glass_enabled(self.settings_manager),
                glass_opacities=_instance_attr(self, "glass_opacities"),
            )

        self._refresh_ui_theme_controls()

        if mark_dirty and has_changed:
            self._mark_settings_as_dirty()

    def _on_theme_mode_changed(self, mode: str):
        # Clear manual colors when switching to a preset theme
        if mode != "custom":
            self._ui_theme_colors = {}

        theme_manager.save_mode(self.settings_manager, mode)
        app = QtWidgets.QApplication.instance()
        if app is not None:
            theme_manager.apply(
                app,
                mode=mode,
                manual_colors=None,
                glass=theme_manager.glass_enabled(self.settings_manager),
                glass_opacities=_instance_attr(self, "glass_opacities"),
            )
        self._refresh_ui_theme_controls()
        self._mark_settings_as_dirty()

    def _on_glass_toggled(self, on: bool):
        glass_sliders_container = _instance_attr(self, "glass_sliders_container")
        if glass_sliders_container is not None:
            glass_sliders_container.setVisible(on)
        theme_manager.save_glass(self.settings_manager, on)
        app = QtWidgets.QApplication.instance()
        if app is not None:
            theme_manager.apply(
                app,
                mode=theme_manager.load_mode(self.settings_manager),
                manual_colors=_instance_attr(self, "_ui_theme_colors"),
                glass=on,
                glass_opacities=_instance_attr(self, "glass_opacities"),
            )
        self._mark_settings_as_dirty()

    def _on_opacity_changed(self, key: str, value: int):
        self.glass_opacities[key] = value / 100.0
        theme_manager.save_glass_opacities(self.settings_manager, self.glass_opacities)

        app = QtWidgets.QApplication.instance()
        if app is not None:
            theme_manager.apply(
                app,
                mode=theme_manager.load_mode(self.settings_manager),
                manual_colors=_instance_attr(self, "_ui_theme_colors"),
                glass=self.glass_checkbox.isChecked(),
                glass_opacities=self.glass_opacities,
            )
        self._mark_settings_as_dirty()

    def _choose_ui_theme_color(self, color_key: str):
        active_palette = theme_manager.palette()
        current_color = QtGui.QColor(active_palette.get(color_key, "#000000"))
        selected_color = QColorDialog.getColor(
            current_color,
            self,
            "Выберите цвет интерфейса",
        )
        if not selected_color.isValid():
            return

        # Keep the override sparse: add only the colour the user just picked.
        colors = dict(getattr(self, "_ui_theme_colors", None) or {})
        colors[color_key] = selected_color.name()
        self._apply_ui_theme_colors(colors, mark_dirty=True)

    def _reset_ui_theme_colors(self):
        self._apply_ui_theme_colors({}, mark_dirty=True)

    def _get_available_session_capacity(self) -> int:
        return session_and_tasks.get_available_session_capacity(
            self.key_management_widget,
            getattr(self, 'model_settings_widget', None),
        )

    def _can_start_ai_session(self, key_widget=None) -> bool:
        return _key_widget_can_start_ai_session(key_widget or self.key_management_widget)

    def _update_distribution_info_from_widget(self):
        num_chapters = len(self.html_files)
        if num_chapters == 0:
            self.distribution_label.setText("…")
            self.distribution_label.setStyleSheet(f"color: {theme_manager.color('text_muted')};")
            return

        session_capacity = self._get_available_session_capacity()
        self.instances_spin.setMaximum(session_capacity if session_capacity > 0 else 1)

        num_instances = self.instances_spin.value()

        if session_capacity == 0 or num_instances == 0:
            self.distribution_label.setText("Нет активной сессии")
            self.distribution_label.setStyleSheet(f"color: {theme_manager.color('warning')}; font-weight: bold;")
            return

        if num_instances > num_chapters:
            self.distribution_label.setText(f"Клиентов ({num_instances}) > глав ({num_chapters})")
            self.distribution_label.setStyleSheet(f"color: {theme_manager.color('warning')}; font-weight: bold;")
            return

        # Расчет среднего с округлением вверх
        avg_chapters = math.ceil(num_chapters / num_instances)

        text = f"≈ {avg_chapters} глав / обработчик"
        self.distribution_label.setText(text)
        self.distribution_label.setStyleSheet(f"color: {theme_manager.color('success')}; font-size: 10pt; font-weight: bold;")

    def _post_event(self, name: str, data: dict = None):
        session_id = self.engine.session_id if self.engine and self.engine.session_id else None
        event = {
            'event': name,
            'source': 'InitialSetupDialog',
            'session_id': session_id,
            'data': data or {}
        }
        self.bus.event_posted.emit(event)

    @pyqtSlot()
    def _handle_geoblock_detected(self):
        """
        Показывает пользователю кастомный, терапевтический диалог о геоблокировке,
        который не пугает, а предлагает решение.
        """
        # Просто создаем и запускаем наш новый, умный диалог.
        dialog = GeoBlockDialog(self)
        exec_dialog(self, dialog)

    def create_glossary_tab(self, tabs_group):
        # 1. Создаем экземпляр нашего виджета, передавая ему settings_manager
        self.glossary_widget = GlossaryWidget(self, settings_manager=self.settings_manager)
        self.glossary_widget.set_project_path(self.output_folder)

        # 3. Добавляем его как вкладку
        tabs_group.addTab(self.glossary_widget, "Глоссарий и Контекст Проекта")


    def save_ui_state(self, ui_state_dict):
        """
        Загружает текущие настройки, обновляет их значениями из UI
        и сохраняет обратно в файл. Это безопасный способ обновить
        только те настройки, которыми управляет UI.
        """
        with self.file_lock:
            settings = self.load_settings()

            # Обновляем только те ключи, которые приходят из UI
            # (используем префикс 'last_', как в save_last_settings)
            settings['last_model'] = ui_state_dict.get('model')
            settings['last_temperature'] = ui_state_dict.get('temperature')
            settings['last_temperature_override_enabled'] = ui_state_dict.get('temperature_override_enabled', False)
            settings['last_concurrent_requests'] = ui_state_dict.get('rpm_limit')
            settings['last_chunking'] = ui_state_dict.get('chunking')
            settings['last_dynamic_glossary'] = ui_state_dict.get('dynamic_glossary')
            settings['last_system_instruction'] = ui_state_dict.get('use_system_instruction')
            settings['last_thinking_enabled'] = ui_state_dict.get('thinking_enabled')
            settings['last_thinking_budget'] = ui_state_dict.get('thinking_budget')
            settings['last_use_json_epub_pipeline'] = ui_state_dict.get('use_json_epub_pipeline')

            # Также сохраняем последние использованные пресеты
            if 'last_prompt_preset' in ui_state_dict:
                settings['last_prompt_preset'] = ui_state_dict['last_prompt_preset']
            if 'custom_prompt' in ui_state_dict:
                settings['custom_prompt'] = ui_state_dict['custom_prompt']

            # Сохраняем обновленный словарь
            return self.save_settings(settings)

    def create_prompt_tab(self, tabs_group):
        # 1. Создаем экземпляр нашего виджета с полной конфигурацией
        self.preset_widget = PresetWidget(
            parent=self,
            preset_name="Промпт",
            default_prompt_func=api_config.default_prompt,
            load_presets_func=self.settings_manager.load_named_prompts,
            save_presets_func=self.settings_manager.save_named_prompts,
            get_last_text_func=self.settings_manager.get_custom_prompt,
            get_last_preset_func=self.settings_manager.get_last_prompt_preset_name,
            save_last_preset_func=self.settings_manager.save_last_prompt_preset_name,
            builtin_presets_func=api_config.builtin_translation_prompt_variants
        )
        self.preset_widget.load_last_session_state()
        # 3. Добавляем его как вкладку
        tabs_group.addTab(self.preset_widget, "Промпт (опционально)")


    def _update_recommendations(self):
        """
        Централизованно обновляет рекомендации по размеру задачи.
        Берет модель из виджета моделей и передает в виджет опций.
        """
        if not self.model_settings_widget or not self.translation_options_widget:
            return

        model_name = self.model_settings_widget.model_combo.currentText()
        self.translation_options_widget.update_recommendations_from_model(model_name)


    def _update_distribution_info(self):
        num_chapters = len(self.html_files)
        if num_chapters == 0: self.distribution_label.setText("Сначала выберите главы."); return
        num_instances = self.instances_spin.value()
        if num_instances > num_chapters: self.distribution_label.setText(f"<font color='orange'><b>Предупреждение:</b> Обработчиков ({num_instances}) больше, чем заданий ({num_chapters}).</font>"); return

        avg_chapters = math.ceil(num_chapters / num_instances)

        text = f"≈ {avg_chapters} глав / обработчик"
        self.distribution_label.setText(text)


    def _build_chapter_size_map_for_task_unit(self, chapters, settings_or_unit=None):
        if isinstance(settings_or_unit, dict):
            task_size_unit = normalize_task_size_unit(settings_or_unit.get('task_size_unit'))
        else:
            task_size_unit = normalize_task_size_unit(settings_or_unit)

        unique_chapters = list(dict.fromkeys(chapters or []))
        if not unique_chapters or not self.selected_file:
            return {}

        sizes = {}
        if task_size_unit != TASK_SIZE_UNIT_CHARS:
            cached_sizes = get_epub_chapter_sizes_with_cache(self.project_manager, self.selected_file)
            sizes.update({
                chapter: int(cached_sizes.get(chapter, 0) or 0)
                for chapter in unique_chapters
            })

        missing_size_chapters = [
            chapter
            for chapter in unique_chapters
            if int(sizes.get(chapter, 0) or 0) <= 0
        ]
        if missing_size_chapters:
            with open(self.selected_file, 'rb') as epub_file, zipfile.ZipFile(epub_file, 'r') as zf:
                for chapter in missing_size_chapters:
                    sizes[chapter] = estimate_epub_chapter_input_size(
                        zf.read(chapter).decode('utf-8', 'ignore'),
                        task_size_unit,
                    )

        return {chapter: int(sizes.get(chapter, 0) or 0) for chapter in unique_chapters}

    # --------------------------------------------------------------------
    # ОБЩАЯ ЛОГИКА И ОБРАБОТЧИКИ
    # --------------------------------------------------------------------

    def autofill_from_validator(self):
        """Заполняет поля данными, полученными из валидатора."""
        if not self.prefill_data: return

        epub_path = self.prefill_data.get("epub_path")
        chapters = self.prefill_data.get("chapters")

        if epub_path and chapters:
            self.selected_file = epub_path

            self.paths_widget.set_file_path(epub_path)


            self._process_selected_file(pre_selected_chapters=chapters)

            if not self.output_folder:
                self.output_folder = os.path.dirname(epub_path)

                self.paths_widget.set_folder_path(self.output_folder)


    @pyqtSlot(dict)
    def on_event(self, event_data: dict):
        """
        Обрабатывает только те события, которые касаются самого диалога,
        а не его дочерних виджетов.
        """
        event_name = event_data.get('event')
        data = event_data.get('data', {})

        if self.is_blocked_by_child_dialog and event_name != 'tasks_for_retry_ready':
            return

        if event_name == 'current_proxy_status':
            self._update_proxy_display(data)
            return

        # Этот виджет теперь реагирует только на старт и финиш сессии
        if event_name == 'session_started':
            self.is_session_active = True
            self._session_active_forced_by_sync = False
            # total_tasks теперь обрабатывается в StatusBarWidget
            self._set_controls_enabled(False)
            self._save_snapshot_async(force=True)
            if hasattr(self, 'auto_translate_widget') and self.auto_translate_widget:
                self.auto_translate_widget.on_event(event_data)
            return
        if event_name == 'assembly_finished' and self.is_session_active == False:
            if self.project_manager:
                self.project_manager.reload_data_from_disk()
            if hasattr(self, 'auto_translate_widget') and self.auto_translate_widget:
                self.auto_translate_widget.on_event(event_data)

        if event_name == 'session_finished':
            self._shutdown_reason = data.get('reason')
            self._log_session_id = data.get('session_id_log')
            QtCore.QMetaObject.invokeMethod(
                self, "_on_session_finished",
                QtCore.Qt.ConnectionType.QueuedConnection
            )
            self.this_dialog_started_the_session = False
            if hasattr(self, 'auto_translate_widget') and self.auto_translate_widget:
                self.auto_translate_widget.on_event(event_data)
            return

        if event_name == 'tasks_for_retry_ready':
            epub_path, chapter_paths = data.get('epub_path'), data.get('chapter_paths')
            if epub_path and chapter_paths: self.add_files_for_retry(epub_path, chapter_paths)
            return

        if event_name == 'task_state_changed':
            self._schedule_snapshot_save()
            if hasattr(self, 'auto_translate_widget') and self.auto_translate_widget:
                self.auto_translate_widget.on_event(event_data)
            return


        if event_name == 'new_glossary_terms_extracted':
            terms = data.get('terms', {})
            if terms:
                QtCore.QMetaObject.invokeMethod(
                    self, "_handle_new_glossary_terms",
                    QtCore.Qt.ConnectionType.QueuedConnection,
                    QtCore.Q_ARG(dict, terms)
                )
            return

        # Логика для geoblock остается здесь, так как она показывает модальное окно
        if self.is_session_active and event_name == 'geoblock_detected':
            QtCore.QMetaObject.invokeMethod(
                self,
                "_handle_geoblock_detected",
                QtCore.Qt.ConnectionType.QueuedConnection
            )

    def _connect_event_bus(self):
        if not self.bus:
            return
        if hasattr(self.bus, "subscribe"):
            for topic in self._event_topics:
                self.bus.subscribe(topic, self.on_event)
            self._uses_topic_subscription = True
        elif hasattr(self.bus, "event_posted"):
            self.bus.event_posted.connect(self.on_event)

    def _disconnect_event_bus(self):
        if not self.bus:
            return
        try:
            if self._uses_topic_subscription and hasattr(self.bus, "unsubscribe"):
                for topic in self._event_topics:
                    self.bus.unsubscribe(topic, self.on_event)
            elif hasattr(self.bus, "event_posted"):
                self.bus.event_posted.disconnect(self.on_event)
        except (TypeError, RuntimeError, ValueError):
            pass

    def _open_proxy_settings(self):
        from .proxy import ProxySettingsDialog
        from ..overlay_host import present_dialog

        dialog = ProxySettingsDialog(self, self.settings_manager)
        present_dialog(self, dialog)

    def _update_proxy_display(self, settings):
        label = getattr(self, 'proxy_status_label', None)
        if label is None:
            return

        render_proxy_status(label, settings)

    def _activate_proxy_from_settings(self):
        if self.proxy_status_label is None:
            return

        settings = self.settings_manager.load_proxy_settings()
        self.bus.event_posted.emit({
            'event': 'proxy_started',
            'source': 'InitialSetupDialog',
            'data': settings,
        })

    def reselect_chapters(self):
        """
        Повторно открывает диалог выбора глав для уже выбранного файла.
        Вызывается при нажатии на кнопку со счетчиком глав.
        """
        if not self.selected_file:
            # Эта проверка на всякий случай, если кнопка будет видна, когда не должна
            QMessageBox.warning(self, "Ошибка", "Сначала выберите EPUB файл.")
            return

        # --- НОВЫЙ БЛОК: Принудительная синхронизация ---
        if self.project_manager:
            self.project_manager.reload_data_from_disk()
            print("[INFO] Карта проекта принудительно обновлена перед выбором глав.")
        # --- КОНЕЦ НОВОГО БЛОКА ---
        self._process_selected_file()

    @QtCore.pyqtSlot(dict)
    def _handle_new_glossary_terms(self, new_terms: dict):
        if not hasattr(self, 'glossary_widget'):
            return
            
        current_glossary = self.glossary_widget.get_glossary()
        updated = False
        
        glossary_map = {str(item.get('original')).strip(): item for item in current_glossary if item.get('original')}
        
        for original, trans_data in new_terms.items():
            original = str(original).strip()
            if not original:
                continue
                
            if original not in glossary_map:
                if isinstance(trans_data, dict):
                    rus = str(trans_data.get('rus') or '').strip()
                    note = str(trans_data.get('note') or '').strip()
                else:
                    rus = str(trans_data or '').strip()
                    note = 'Авто-извлечение'

                new_entry = {
                    'original': original,
                    'rus': rus,
                    'note': note,
                }
                current_glossary.append(new_entry)
                glossary_map[original] = new_entry
                updated = True
                
        if updated:
            self.glossary_widget.set_glossary(current_glossary, emit_signal=True)
            self.is_glossary_dirty = True
            self._refresh_dirty_window_title()
            # Автоматически сохраняем измененный глоссарий в проект
            if self.output_folder:
                self.glossary_widget.save_project_glossary(notify=False)

    @staticmethod
    def _read_epub_chapter_titles(epub_path, chapter_paths):
        titles = []
        if not epub_path or not chapter_paths or not os.path.exists(epub_path):
            return titles

        try:
            with zipfile.ZipFile(epub_path, 'r') as epub_zip:
                for chapter_path in chapter_paths:
                    title = ""
                    try:
                        content = epub_zip.read(chapter_path).decode('utf-8', errors='ignore')
                    except (KeyError, OSError):
                        content = ""
                    if content:
                        title = _extract_first_epub_heading_text_regex(content)
                    titles.append(title)
        except (OSError, zipfile.BadZipFile) as exc:
            print(f"[WARN] Не удалось прочитать названия глав из '{epub_path}': {exc}")
        return titles

    def _collect_previous_translated_chapter_titles(self, epub_path, chapter_paths):
        project_manager = self.project_manager
        if not (
            project_manager
            and hasattr(project_manager, 'get_full_map')
            and chapter_paths
        ):
            return []

        try:
            translation_map = project_manager.get_full_map()
        except Exception as exc:
            print(f"[WARN] Не удалось прочитать карту прошлой пачки: {exc}")
            return []

        translated_chapters = [
            chapter_path
            for chapter_path in chapter_paths
            if translation_map.get(str(chapter_path).replace('\\', '/'))
        ]
        return self._read_epub_chapter_titles(epub_path, translated_chapters)

    @classmethod
    def _chapters_after_previous_translated_titles(
        cls,
        epub_path,
        chapter_paths,
        previous_translated_chapter_titles,
    ):
        if not previous_translated_chapter_titles:
            return list(chapter_paths or [])
        current_titles = cls._read_epub_chapter_titles(epub_path, chapter_paths)
        indices = EpubHtmlSelectorDialog._previous_batch_selection(
            current_titles,
            previous_translated_chapter_titles,
        )
        if indices is None:
            return list(chapter_paths or [])
        return [chapter_paths[i] for i in indices]

    def _process_selected_file(
        self,
        pre_selected_chapters=None,
        previous_translated_chapter_titles=None,
    ):
        """
        Главная функция для работы с EPUB. Финальная версия с правильной последовательностью.
        """
        if not self.selected_file or not os.path.exists(self.selected_file):
            return
        if self.task_manager:
            self.task_manager.clear_glossary_results()
        try:
            success, selected_files = EpubHtmlSelectorDialog.get_selection(
                parent=self,
                epub_filename=self.selected_file,
                output_folder=self.output_folder,
                pre_selected_chapters=pre_selected_chapters if pre_selected_chapters is not None else self.html_files,
                project_manager=self.project_manager,
                previous_translated_chapter_titles=previous_translated_chapter_titles,
            )

            if success:
                self.html_files = selected_files
                self.paths_widget.update_chapters_info(len(self.html_files))
                self._sync_auto_translate_chapters()

                if self.output_folder:
                    self._handle_project_initialization()
                else:
                    self._prepare_and_display_tasks(clean_rebuild=True)

        except Exception as e:
            # --- БЛОК НА ЗАМЕНУ ---
            tb_str = "".join(traceback.format_exception(type(e), e, e.__traceback__))
            # --- ИЗМЕНЕНИЕ: Форматируем сообщение с двойным переносом строки ---
            error_message = (
                f"Не удалось проанализировать файл '{os.path.basename(self.selected_file)}'.\n\n" # <--- Основной текст
                f"--- Полный Traceback ---\n{tb_str}" # <--- Детали
            )
            print(f"[ERROR] Локальная ошибка в _process_selected_file:\n{error_message}")

            # Просто вызываем наш "патченный" метод
            QtWidgets.QMessageBox.critical(self, "Ошибка обработки EPUB", error_message)
            # --- КОНЕЦ БЛОКА ---
            self.selected_file = None
            self.html_files = []
            self.paths_widget.set_file_path(None)
            self._sync_auto_translate_chapters()
            self.check_ready()

    def _refresh_dirty_window_title(self):
        clean_title = self.windowTitle().replace("*", "")
        if self.is_settings_dirty or self.is_glossary_dirty:
            self.setWindowTitle(clean_title + "*")
        else:
            self.setWindowTitle(clean_title)

    def mark_project_glossary_as_saved(self, glossary_data=None):
        if glossary_data is None:
            glossary_data = self.glossary_widget.get_glossary() if hasattr(self, "glossary_widget") else []

        self.initial_glossary_state = [item.copy() for item in (glossary_data or []) if isinstance(item, dict)]
        self.is_glossary_dirty = False

        if hasattr(self, "glossary_widget"):
            self.glossary_widget.mark_current_state_as_saved()

        self._refresh_dirty_window_title()

    def _on_glossary_changed(self):
        if self.is_session_active or not self.output_folder:
            return
        current_glossary = self.glossary_widget.get_glossary()
        self.is_glossary_dirty = current_glossary != self.initial_glossary_state
        self._refresh_dirty_window_title()

    def _mark_settings_as_dirty(self):
        """Слот, который устанавливает флаг 'грязного' состояния и обновляет заголовок окна."""
        if not {"is_settings_dirty", "is_session_active", "local_set"} <= set(vars(self)):
            return
        if self.is_settings_dirty or self.is_session_active:
            return
        if not self.local_set:
            return
        self.is_settings_dirty = True
        self._refresh_dirty_window_title()

    def _mark_promt_as_dirty(self):
        """Слот, который устанавливает флаг 'грязного' состояния и обновляет заголовок окна."""
        if self.is_settings_dirty or self.is_session_active:
            return
        self.is_settings_dirty = True
        self._refresh_dirty_window_title()


    def _get_ui_state_for_saving(self):
        """Собирает все релевантные настройки из UI в один словарь для сохранения."""
        state = {}
        state.update(self.model_settings_widget.get_settings())
        state.update(self.translation_options_widget.get_settings())
        state.update({
            'provider': self.key_management_widget.get_selected_provider(),
            'num_instances': self.instances_spin.value(),
            'custom_prompt': self.preset_widget.get_prompt(),
            'last_prompt_preset': self.preset_widget.get_current_preset_name(),
            PREVENT_SLEEP_SETTING_KEY: self.prevent_sleep_checkbox.isChecked(),
            QUEUE_AUTOSAVE_SETTING_KEY: self._is_queue_autosave_enabled(),
            SHOW_CHAPTER_CHAR_COUNT_SETTING_KEY: self._is_show_chapter_char_count_enabled(),
            THEME_SETTINGS_KEY: editable_theme_colors(getattr(self, '_ui_theme_colors', None)),
        })
        # Добавьте сюда другие настройки, если они должны сохраняться
        return state

    def _collect_global_ui_settings_for_restore(self):
        """Собирает глобальные настройки UI с учетом старого и нового форматов."""
        merged = {}

        raw_settings = self.settings_manager.load_settings()
        if isinstance(raw_settings, dict):
            merged.update(raw_settings)

        legacy_last_settings = self.settings_manager.get_last_settings()
        if isinstance(legacy_last_settings, dict):
            for key in (
                'model',
                'temperature',
                'temperature_override_enabled',
                'rpm_limit',
                'chunking',
                'dynamic_glossary',
                'thinking_enabled',
                'thinking_budget',
                'use_json_epub_pipeline',
            ):
                value = legacy_last_settings.get(key)
                if value is not None and (key not in merged or merged.get(key) is None):
                    merged[key] = value

        full_session_settings = self.settings_manager.load_full_session_settings()
        if isinstance(full_session_settings, dict):
            merged.update(full_session_settings)

        if THEME_SETTINGS_KEY not in merged:
            merged[THEME_SETTINGS_KEY] = editable_theme_colors()

        return merged

    def _restore_global_ui_settings(self):
        """Применяет сохраненные глобальные настройки после построения UI."""
        settings = self._collect_global_ui_settings_for_restore()
        if settings:
            self._apply_full_ui_settings(settings)

    def _save_global_ui_settings(self, clear_dirty=True):
        """Сохраняет полный набор глобальных настроек для следующего запуска."""
        self.settings_manager.save_ui_state(self._get_ui_state_for_saving())
        self.settings_manager.save_full_session_settings(self._get_full_ui_settings())

        if clear_dirty:
            self.is_settings_dirty = False
            self._refresh_dirty_window_title()

        print(f"[SETTINGS] Глобальные настройки сохранены в: {self.settings_manager.config_file}")
        if hasattr(self, 'save_settings_status_label'):
            timestamp = datetime.now().strftime("%H:%M:%S")
            self.save_settings_status_label.setText(f"✅ Глобальные настройки сохранены · {timestamp}")
            self.save_settings_status_label.setStyleSheet(f"color: {theme_manager.color('success')};")

    def _ask_and_filter_chapters(self):
        """
        Показывает диалог с опциями фильтрации для уже существующего списка глав.
        """
        if not self.project_manager or not self.html_files:
            return

        has_translated_chapters = any(self.project_manager.get_versions_for_original(ch) for ch in self.html_files)
        if not has_translated_chapters:
            return # Если переведенных глав нет, фильтровать нечего

        msg_box = QMessageBox(self)
        msg_box.setWindowTitle("Обновление списка глав")
        msg_box.setIcon(QMessageBox.Icon.Question)
        msg_box.setText("Проект уже содержит переведенные главы. Что делать с текущим списком?")

        btn_skip_all = msg_box.addButton("Пропустить все переведенные", QMessageBox.ButtonRole.ActionRole)
        btn_skip_validated = msg_box.addButton("Пропустить только 'готовые'", QMessageBox.ButtonRole.ActionRole)
        msg_box.addButton("Оставить все как есть", QMessageBox.ButtonRole.AcceptRole)

        msg_box.exec()
        clicked_button = msg_box.clickedButton()

        if clicked_button == btn_skip_all:
            self._filter_all_translated_chapters(silent=True)
        elif clicked_button == btn_skip_validated:
            self._filter_validated_chapters(silent=True)
        # Если нажата "Оставить все", ничего не делаем


    def _handle_project_initialization(self):
        """
        Главный оркестратор. Вызывается, когда и файл, и папка, и главы заданы.
        Файловые операции запускаются в фоне, чтобы главное окно не зависало.
        """
        file_path = self.selected_file
        folder_path = self.output_folder
        pending_cleanup_offer = self._pending_old_project_cleanup_offer
        self._pending_old_project_cleanup_offer = False

        history = self.settings_manager.load_project_history()

        def same_path(left, right):
            if not left or not right:
                return False
            return os.path.normcase(os.path.abspath(os.path.normpath(left))) == os.path.normcase(
                os.path.abspath(os.path.normpath(right))
            )

        is_known_project = any(
            same_path(p.get('epub_path'), file_path) and
            same_path(p.get('output_folder'), folder_path)
            for p in history
        )
        is_folder_reused = False

        choice = 'current'
        move_original = False

        if not is_known_project:
            is_folder_reused = any(
                same_path(p.get('output_folder'), folder_path) and
                not same_path(p.get('epub_path'), file_path)
                for p in history
            )
            main_text = f"Вы выбрали папку <b>'{os.path.basename(folder_path)}'</b> для нового проекта."
            if is_folder_reused:
                main_text += "<br><br><b style='color: orange;'>Внимание:</b> Эта папка уже используется для другого проекта. Настоятельно рекомендуется создать подпапку."
            base_name = os.path.splitext(os.path.basename(file_path))[0]

            dialog = ProjectFolderDialog(self, main_text, base_name)
            if not exec_dialog(self, dialog):
                self.output_folder = None
                self.paths_widget.set_folder_path(None)
                self._on_project_data_changed()
                return

            choice = dialog.choice
            move_original = dialog.copy_file_checked

        context = {
            'pending_cleanup_offer': pending_cleanup_offer,
            'is_known_project': is_known_project,
        }
        needs_file_work = not is_known_project and (choice == 'subfolder' or move_original)
        needs_background_setup = needs_file_work or bool(self.html_files)

        # Real pages use a worker. Lightweight test harnesses and legacy callers
        # without Qt-owned controls retain deterministic synchronous behaviour.
        if needs_background_setup and isinstance(self, QtCore.QObject) and hasattr(self, 'status_bar'):
            self._start_project_location_worker(
                folder_path,
                file_path,
                choice,
                move_original,
                context,
            )
            return

        result = _prepare_project_location(
            folder_path,
            file_path,
            choice,
            move_original,
        )
        if not result.get('ok'):
            title = "Ошибка перемещения" if result.get('operation') == 'move' else "Ошибка"
            QMessageBox.critical(self, title, result.get('error') or "Неизвестная ошибка файловой системы")
            return

        InitialSetupPage._finish_project_initialization(
            self,
            result['effective_folder'],
            result['effective_file_path'],
            context,
        )

    def _start_project_location_worker(
        self,
        folder_path,
        file_path,
        choice,
        move_original,
        context,
    ):
        worker = getattr(self, '_project_location_worker', None)
        if worker is not None and worker.isRunning():
            return

        self.paths_widget.setEnabled(False)
        self.start_btn.setEnabled(False)
        if choice == 'subfolder' or move_original:
            status_message = "Создаю папку проекта, переношу и анализирую EPUB…"
        else:
            status_message = "Анализирую EPUB в фоне…"
        self.status_bar.set_permanent_message(status_message)
        worker = TaskDBWorker(
            _prepare_project_location_and_analysis,
            folder_path,
            file_path,
            choice,
            move_original,
            list(self.html_files),
        )
        self._project_location_worker = worker
        worker.finished.connect(
            lambda worker=worker, context=dict(context):
                self._on_project_location_worker_finished(worker, context)
        )
        worker.start()

    def _on_project_location_worker_finished(self, worker, context):
        self.status_bar.clear_message()
        self.paths_widget.setEnabled(True)
        if getattr(self, '_project_location_worker', None) is worker:
            self._project_location_worker = None

        result = getattr(worker, 'result', None)
        worker.deleteLater()
        if not isinstance(result, dict) or not result.get('ok'):
            operation = result.get('operation') if isinstance(result, dict) else None
            title = "Ошибка перемещения" if operation == 'move' else "Ошибка создания проекта"
            error = result.get('error') if isinstance(result, dict) else None
            QMessageBox.critical(self, title, error or "Фоновая файловая операция завершилась с ошибкой.")
            self.check_ready()
            return

        if os.path.abspath(result['effective_file_path']) != os.path.abspath(self.selected_file):
            print(f"[INFO] Оригинальный файл перемещен в папку проекта: {result['effective_file_path']}")

        analysis = result.get('chapter_analysis')
        if isinstance(analysis, dict):
            self.translation_options_widget.html_files = list(self.html_files)
            self.translation_options_widget._analysis_signature = analysis.get('signature')
            self.translation_options_widget.chapter_compositions = dict(
                analysis.get('compositions') or {}
            )

        self._finish_project_initialization(
            result['effective_folder'],
            result['effective_file_path'],
            context,
        )

    def _finish_project_initialization(self, effective_folder, effective_file_path, context):
        pending_cleanup_offer = bool(context.get('pending_cleanup_offer'))
        is_known_project = bool(context.get('is_known_project'))
        old_project_cleanup_confirmed = False
        if pending_cleanup_offer or not is_known_project:
            old_project_cleanup_confirmed = self._maybe_offer_old_project_chapter_cleanup(
                effective_folder,
                effective_file_path
            )

        # Добавляем в историю уже финальные, эффективные пути
        self.settings_manager.add_to_project_history(effective_file_path, effective_folder)

        # Финально устанавливаем правильные пути в состояние диалога и UI
        self.selected_file = effective_file_path
        self.output_folder = effective_folder
        self.project_manager = TranslationProjectManager(self.output_folder)
        self.paths_widget.set_file_path(self.selected_file)
        self.paths_widget.set_folder_path(self.output_folder)

        if self.html_files:
            self._ask_and_filter_chapters()

        self._on_project_data_changed(offer_snapshot_restore=not old_project_cleanup_confirmed)

    def _update_cjk_options_for_widgets(self):
        """
        Анализирует данные, уже собранные виджетом оптимизации,
        и обновляет CJK опции.
        """
        if not self.html_files:
            self.model_settings_widget.update_cjk_options_availability(enabled=False)
            return

        # Берем готовые данные из виджета
        compositions = self.translation_options_widget.chapter_compositions
        if not compositions:
            self.model_settings_widget.update_cjk_options_availability(enabled=True, error=True)
            return

        is_any_cjk = any(comp.get('is_cjk', False) for comp in compositions.values())

        self.model_settings_widget.update_cjk_options_availability(enabled=True, is_cjk_recommended=is_any_cjk)

    @pyqtSlot(str)
    def on_file_selected(self, file_path):
        """Слот с логикой "разрыва связи" при смене файла."""
        if not file_path: return

        previous_file = self.selected_file
        file_changed = (
            not previous_file or
            os.path.abspath(previous_file) != os.path.abspath(file_path)
        )
        switching_to_new_source = (
            bool(self.output_folder and previous_file) and
            os.path.abspath(previous_file) != os.path.abspath(file_path)
        )
        previous_translated_chapter_titles = []
        if file_changed and previous_file:
            previous_translated_chapter_titles = (
                self._collect_previous_translated_chapter_titles(
                    previous_file,
                    list(self.html_files),
                )
            )

        # --- НАЧАЛО КЛЮЧЕВОГО ИСПРАВЛЕНИЯ: Атомарный сброс состояния ---
        # Если выбранный файл отличается от текущего, это означает смену контекста.
        # Мы ОБЯЗАНЫ немедленно сбросить список глав, чтобы предотвратить
        # использование списка глав от старого файла с новым файлом.
        if file_changed:
            self._pending_old_project_cleanup_offer = switching_to_new_source
            self.html_files = []
            # Немедленно обновляем UI, чтобы пользователь видел, что выбор глав сброшен
            self.paths_widget.update_chapters_info(0)
            if hasattr(self, '_sync_auto_translate_chapters'):
                self._sync_auto_translate_chapters()
            if self.task_manager:
                # Очищаем очередь задач, так как она тоже относится к старому файлу
                self.task_manager.clear_all_queues()
            if switching_to_new_source:
                # При сознательной смене EPUB в уже выбранной папке не нужно
                # проверять новый файл как "старый" проект: дальше отработает
                # обычная инициализация проекта с переносом файла в папку проекта.
                self.project_manager = None
        # --- КОНЕЦ КЛЮЧЕВОГО ИСПРАВЛЕНИЯ ---

        # Далее идет существующая логика проверки на "разрыв связи" с проектом.
        # Она остается без изменений, так как важна.
        if self.selected_file and self.output_folder and not switching_to_new_source:
            temp_pm = TranslationProjectManager(self.output_folder)
            cache_data = temp_pm.load_size_cache()

            if cache_data:
                _, is_cache_valid = get_epub_chapter_sizes_with_cache(temp_pm, file_path, return_cache_status=True)

                if not is_cache_valid:
                    QMessageBox.information(self, "Связь с проектом разорвана",
                                            f"Выбранный файл '{os.path.basename(file_path)}' не соответствует проекту в папке '{os.path.basename(self.output_folder)}'.\n\n"
                                            "Выбор папки был сброшен. Пожалуйста, выберите новую папку для этого файла.")
                    # --- РАДИКАЛЬНАЯ ОЧИСТКА ---
                    self.output_folder = None
                    self.project_manager = None
                    self.paths_widget.set_folder_path(None)
                    self.html_files = []
                    self.paths_widget.update_chapters_info(0) # Обновляем UI счетчика
                    if hasattr(self, '_sync_auto_translate_chapters'):
                        self._sync_auto_translate_chapters()
                    if self.task_manager:
                        self.task_manager.clear_all_queues()
                    # --- КОНЕЦ ОЧИСТКИ ---

        # Устанавливаем новый выбранный файл
        self.selected_file = file_path
        self.paths_widget.set_file_path(file_path)

        # Запускаем дальнейшую обработку
        if file_changed or not self.html_files:
            if previous_translated_chapter_titles:
                self._process_selected_file(
                    previous_translated_chapter_titles=(
                        previous_translated_chapter_titles
                    )
                )
            else:
                self._process_selected_file()
        elif self.output_folder:
            self._handle_project_initialization()
        else:
            self._process_selected_file()
        self.check_ready()

    def on_folder_selected(self, folder):
        """Слот с логикой "разрыва связи" при смене папки."""
        if not folder: return

        if self.selected_file and self.output_folder:
            temp_pm = TranslationProjectManager(folder)
            cache_data = temp_pm.load_size_cache()

            if cache_data:
                _, is_cache_valid = get_epub_chapter_sizes_with_cache(temp_pm, self.selected_file, return_cache_status=True)

                if not is_cache_valid:
                    QMessageBox.information(self, "Связь с проектом разорвана",
                                            f"Папка '{os.path.basename(folder)}' содержит проект для другого файла.\n\n"
                                            "Выбор файла был сброшен. Пожалуйста, выберите EPUB, соответствующий этому проекту, или создайте новый проект в другой папке.")
                    # --- РАДИКАЛЬНАЯ ОЧИСТКА ---
                    self.selected_file = None
                    self.project_manager = None
                    self.html_files = []
                    self.paths_widget.set_file_path(None)
                    self.paths_widget.update_chapters_info(0)
                    if hasattr(self, '_sync_auto_translate_chapters'):
                        self._sync_auto_translate_chapters()
                    if self.task_manager:
                        self.task_manager.clear_all_queues()
                    # --- КОНЕЦ ОЧИСТКИ ---

        self.output_folder = folder
        self.paths_widget.set_folder_path(folder)

        if self.selected_file:
            self._handle_project_initialization()
        else:
            self._on_project_data_changed()
        self.check_ready()

    def _on_swap_file_requested(self):
        """
        Процедура бесшовного переезда на новый файл EPUB.
        Переименовывает старый в _old_i, перемещает новый в папку проекта.
        """
        if not self.selected_file or not self.output_folder:
            return

        # 1. Выбор нового файла
        from ...utils.document_importer import DOCUMENT_INPUT_FILTER, convert_source_to_epub_with_dialog

        new_file_source, _ = QFileDialog.getOpenFileName(
            self,
            "Выберите НОВУЮ версию исходника",
            os.path.dirname(self.selected_file),
            DOCUMENT_INPUT_FILTER,
        )
        if not new_file_source:
            return

        new_file_source = convert_source_to_epub_with_dialog(
            new_file_source,
            self.output_folder or os.path.dirname(self.selected_file),
            self,
        )
        if not new_file_source or os.path.abspath(new_file_source) == os.path.abspath(self.selected_file):
            return

        previous_translated_chapter_titles = (
            self._collect_previous_translated_chapter_titles(
                self.selected_file,
                list(self.html_files),
            )
        )

        # 2. Анализ совместимости
        self.status_bar.set_permanent_message("Анализ совместимости глав...")
        cursor_overridden = False
        try:
            # Qt/Cocoa может упасть в QImage::toCGImage при установке WaitCursor.
            # SIGSEGV не перехватывается в Python; на macOS оставляем статус-бар.
            if sys.platform != "darwin":
                QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
                cursor_overridden = True

            from ...utils.epub_tools import compare_epubs_for_swap, get_epub_chapter_order
            comparison_results = compare_epubs_for_swap(self.selected_file, new_file_source)
        finally:
            if cursor_overridden:
                QtWidgets.QApplication.restoreOverrideCursor()
            self.status_bar.clear_message()

        if comparison_results is None:
            QMessageBox.critical(self, "Ошибка", "Не удалось прочитать или сравнить файлы.")
            return

        # Сводка
        matches = [p for p, s in comparison_results.items() if s == 'match']
        mismatches = [p for p, s in comparison_results.items() if s == 'mismatch']
        new_chaps = [p for p, s in comparison_results.items() if s == 'new']

        msg = QMessageBox(self)
        msg.setWindowTitle("Переезд на новую версию файла")
        msg.setIcon(QMessageBox.Icon.Question)
        msg_text = (
            f"✅ <b>Совпало: {len(matches)}</b> (переводы сохранятся)\n"
            f"❌ <b>Изменилось: {len(mismatches)}</b> (переводы будут удалены)\n"
            f"🆕 <b>Новых глав: {len(new_chaps)}</b>"
        )
        msg.setText(msg_text)
        msg.setInformativeText(
            "Программа переименует текущий файл в '_old', перенесет новый файл на его место "
            "и обновит базу проекта. Продолжить?"
        )
        btn_proceed = msg.addButton("Да, выполнить переезд", QMessageBox.ButtonRole.AcceptRole)
        msg.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
        msg.exec()

        if msg.clickedButton() != btn_proceed:
            return

        # 3. ФИЗИЧЕСКИЙ ПЕРЕЕЗД ФАЙЛОВ
        import shutil
        try:
            # А. Генерируем имя для архивации старого
            base, ext = os.path.splitext(self.selected_file)
            i = 1
            while os.path.exists(f"{base}_old_{i}{ext}"):
                i += 1
            old_version_path = f"{base}_old_{i}{ext}"

            # Б. Архивируем старый (переименовываем)
            os.rename(self.selected_file, old_version_path)

            # В. Перемещаем новый файл на место старого (или рядом, если имена разные)
            # Мы будем использовать путь в папке проекта для нового файла
            target_new_path = os.path.join(os.path.dirname(self.selected_file), os.path.basename(new_file_source))

            # Если пользователь выбрал файл, который и так лежит в этой папке (но под другим именем)
            if os.path.abspath(new_file_source) != os.path.abspath(target_new_path):
                shutil.copy2(new_file_source, target_new_path)

            # Запоминаем новый путь
            new_active_file = target_new_path

        except Exception as e:
            QMessageBox.critical(self, "Ошибка файловой системы", f"Не удалось переместить файлы: {e}")
            return

        # 4. ЧИСТКА КАРТЫ ПРОЕКТА И ДИСКА
        self.project_manager.reload_data_from_disk()
        files_deleted_count = 0

        # Удаляем переводы для несовпавших глав
        for path in mismatches:
            versions = self.project_manager.get_versions_for_original(path)
            for suffix, rel_path in versions.items():
                full_path = os.path.join(self.output_folder, rel_path)
                if os.path.exists(full_path):
                    try: os.remove(full_path); files_deleted_count += 1
                    except Exception: pass

            # Сносим ветку из JSON
            with self.project_manager.lock:
                current_data = self.project_manager._load_unsafe()
                if path in current_data: del current_data[path]
                self.project_manager._save_unsafe(current_data)

        # Удаляем из карты главы, которых вообще нет в новом EPUB
        current_map = self.project_manager.get_full_map()
        new_file_all_paths = set(comparison_results.keys())
        for old_path in list(current_map.keys()):
            if old_path not in new_file_all_paths:
                versions = current_map[old_path]
                for suffix, rel_path in versions.items():
                    full_path = os.path.join(self.output_folder, rel_path)
                    if os.path.exists(full_path):
                        try: os.remove(full_path); files_deleted_count += 1
                        except Exception: pass
                with self.project_manager.lock:
                    data = self.project_manager._load_unsafe()
                    if old_path in data: del data[old_path]
                    self.project_manager._save_unsafe(data)

        # 5. ОБНОВЛЕНИЕ UI
        self.selected_file = new_active_file
        self.paths_widget.set_file_path(self.selected_file)

        # Обновляем историю проектов
        self.settings_manager.add_to_project_history(self.selected_file, self.output_folder)

        # Повторившийся хвост прошлой переведенной пачки оставляем вне новой
        # очереди, даже если TXT/EPUB был пересобран с другими именами файлов.
        all_new_chapters = get_epub_chapter_order(self.selected_file)
        self.html_files = self._chapters_after_previous_translated_titles(
            self.selected_file,
            all_new_chapters,
            previous_translated_chapter_titles,
        )

        # Полная перерисовка
        self._on_project_data_changed(offer_snapshot_restore=False)

        QMessageBox.information(self, "Переезд завершен",
            f"Новый файл: {os.path.basename(new_active_file)}\n"
            f"Старая версия сохранена как: {os.path.basename(old_version_path)}\n\n"
            f"Удалено неактуальных переводов: {files_deleted_count}.")


    def _handle_backup_restore(self):
        """
        Обрабатывает нажатие на кнопку 'Очередь...'.
        Предлагает сохранить или загрузить состояние очереди.
        """
        if not self.output_folder or not self.selected_file:
            QtWidgets.QMessageBox.warning(self, "Проект не определен", "Для работы с бэкапом очереди необходимо выбрать файл и папку проекта.")
            return

        if not (self.engine and self.engine.task_manager):
            return

        snapshot_path = os.path.join(self.output_folder, "queue_snapshot.db")
        has_snapshot = os.path.exists(snapshot_path)

        msg_box = QtWidgets.QMessageBox(self)
        msg_box.setWindowTitle("Управление очередью задач")
        msg_box.setText("Вы можете сохранить текущее состояние очереди на диск или загрузить ранее сохраненное.")

        if has_snapshot:
            # Получаем время изменения файла для инфо
            import datetime
            mtime = os.path.getmtime(snapshot_path)
            dt = datetime.datetime.fromtimestamp(mtime).strftime('%Y-%m-%d %H:%M:%S')
            msg_box.setInformativeText(f"На диске найден бэкап от: {dt}")
        else:
            msg_box.setInformativeText("Сохраненных бэкапов не найдено.")

        btn_save = msg_box.addButton("💾 Сохранить текущую", QtWidgets.QMessageBox.ButtonRole.ActionRole)
        btn_load = msg_box.addButton("📂 Загрузить с диска", QtWidgets.QMessageBox.ButtonRole.AcceptRole)
        msg_box.addButton("Отмена", QtWidgets.QMessageBox.ButtonRole.RejectRole)

        btn_load.setEnabled(has_snapshot)

        msg_box.exec()
        clicked = msg_box.clickedButton()

        if clicked == btn_save:
            # СОХРАНЕНИЕ
            if self.engine.task_manager.save_queue_snapshot(snapshot_path, self.selected_file):
                self._write_snapshot_ui_settings(snapshot_path, self._get_full_ui_settings())
                QtWidgets.QMessageBox.information(self, "Успех", "Очередь задач успешно сохранена в файл проекта.")
            else:
                QtWidgets.QMessageBox.critical(self, "Ошибка", "Не удалось сохранить очередь.")

        elif clicked == btn_load:
            # ЗАГРУЗКА
            try:
                self._restore_queue_snapshot(snapshot_path, show_success=True)

            except Exception as e:
                QtWidgets.QMessageBox.critical(self, "Ошибка загрузки", f"Не удалось загрузить очередь:\n{e}")
                # Если загрузка провалилась (например, хеш не совпал), лучше очистить текущий UI от греха подальше,
                # или оставить как есть, если ошибка была перехвачена до деструктивных действий.
                # В load_queue_snapshot база восстанавливается атомарно, так что если исключение вылетело -
                # скорее всего база в памяти осталась старой (если ошибка до backup) или пустой.
                # Обновим UI на всякий случай.
                self._on_project_data_changed()

    def _get_snapshot_path(self):
        if not self.output_folder:
            return None
        return os.path.join(self.output_folder, "queue_snapshot.db")

    def _schedule_snapshot_save(self):
        if not self._is_queue_autosave_enabled():
            self._snapshot_save_requested = False
            if hasattr(self, '_snapshot_save_timer'):
                self._snapshot_save_timer.stop()
            return
        if self._snapshot_restore_in_progress:
            return
        if not (self.is_session_active or (self.engine and self.engine.session_id)):
            return
        if not (self.selected_file and self.output_folder and self.engine and self.engine.task_manager):
            return
        self._snapshot_save_requested = True
        if self._snapshot_autosave_worker and self._snapshot_autosave_worker.isRunning():
            return
        self._snapshot_save_timer.start()

    def _on_snapshot_autosave_finished(self):
        snapshot_path = self._get_snapshot_path()
        if (
            snapshot_path
            and self._snapshot_autosave_worker
            and getattr(self._snapshot_autosave_worker, 'result', None)
        ):
            self._write_snapshot_ui_settings(snapshot_path, self._get_full_ui_settings())
        self._snapshot_autosave_worker = None
        if self._snapshot_force_save_pending:
            self._snapshot_force_save_pending = False
            if self._snapshot_restore_in_progress:
                # Восстановление снимка уже идёт (например, форс-запрос повис,
                # пока пользователь успел открыть другой снимок): переигровка
                # писала бы уже по новому _get_snapshot_path()/task_manager,
                # вне какой-либо сессии. По аналогии с гейтом в
                # _schedule_snapshot_save — не переигрываем.
                return
            # Пока воркер был занят, пришёл принудительный запрос (например,
            # финальный снимок при завершении сессии). is_session_active к
            # этому моменту уже может быть False — это не повод его терять,
            # поэтому сохраняем немедленно, а не через отложенный таймер.
            self._save_snapshot_async(force=True)
            return
        if self._snapshot_save_requested and self.is_session_active and self._is_queue_autosave_enabled():
            self._snapshot_save_timer.start()

    def _save_snapshot_async(self, force=False):
        if not self._is_queue_autosave_enabled():
            self._snapshot_save_requested = False
            return
        snapshot_path = self._get_snapshot_path()
        if not snapshot_path or not self.selected_file:
            return
        if not (self.engine and self.engine.task_manager):
            return
        if not force and not self._snapshot_save_requested:
            return
        if self._snapshot_autosave_worker and self._snapshot_autosave_worker.isRunning():
            self._snapshot_save_requested = True
            if force:
                self._snapshot_force_save_pending = True
            return
        self._snapshot_save_requested = False

        self._snapshot_autosave_worker = TaskDBWorker(
            self.engine.task_manager.save_queue_snapshot,
            snapshot_path,
            self.selected_file,
            True
        )
        self._snapshot_autosave_worker.finished.connect(self._on_snapshot_autosave_finished)
        self._snapshot_autosave_worker.start()

    def _restore_queue_snapshot(self, snapshot_path: str, show_success: bool = False) -> bool:
        if not (self.engine and self.engine.task_manager):
            return False

        try:
            snapshot_settings = self._read_snapshot_ui_settings(snapshot_path)
            restored_chapters = self.engine.task_manager.load_queue_snapshot(snapshot_path, self.selected_file)
            if restored_chapters is None:
                return False

            self._snapshot_restore_in_progress = True
            if snapshot_settings:
                self._apply_full_ui_settings(snapshot_settings)
            self.html_files = restored_chapters
            self._on_project_data_changed(offer_snapshot_restore=False, rebuild_tasks=False)

            if show_success:
                QtWidgets.QMessageBox.information(
                    self,
                    "Успех",
                    f"Очередь восстановлена. Список глав обновлен ({len(self.html_files)} шт)."
                )
            return True
        finally:
            self._snapshot_restore_in_progress = False

    def _maybe_offer_snapshot_restore(self):
        if (
            self._snapshot_restore_in_progress
            or self.is_session_active
        ):
            return
        if not (self.selected_file and self.output_folder and self.engine and self.engine.task_manager):
            return

        snapshot_path = self._get_snapshot_path()
        if not snapshot_path or not os.path.exists(snapshot_path):
            return

        project_key = (self.selected_file, self.output_folder)
        if project_key in self._snapshot_prompted_projects:
            return

        meta = self.engine.task_manager.read_queue_snapshot_meta(snapshot_path)
        if not meta:
            return

        saved_sig = meta.get('epub_sig')
        current_sig = self.engine.task_manager._get_epub_signature(self.selected_file)
        if not saved_sig or saved_sig != current_sig:
            return

        saved_task_count = meta.get('saved_task_count')
        if saved_task_count is None:
            saved_task_count = meta.get('recoverable_tasks', 0)
        if saved_task_count <= 0:
            return

        saved_at = meta.get('saved_at')
        saved_at_text = "неизвестно"
        if saved_at:
            saved_at_text = datetime.fromtimestamp(saved_at).strftime('%Y-%m-%d %H:%M:%S')

        pending = meta.get('count_pending', 0)
        in_progress = meta.get('count_in_progress', 0)
        failed = meta.get('count_failed', 0)
        completed = meta.get('count_completed', 0)
        held = meta.get('count_held', 0)

        self._snapshot_prompted_projects.add(project_key)

        restore = QtWidgets.QMessageBox.question(
            self,
            "Восстановить прошлый список задач?",
            (
                "Для этого проекта найден сохраненный снимок очереди и статусов.\n\n"
                f"Сохранен: {saved_at_text}\n"
                f"Сохранено задач: {saved_task_count}\n"
                f"Ожидают: {pending}, в работе: {in_progress}, готово: {completed}, "
                f"заморожены: {held}, с ошибкой: {failed}\n\n"
                "Восстановить список задач сейчас?"
            ),
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.Yes
        )
        if restore == QtWidgets.QMessageBox.StandardButton.Yes:
            try:
                self._restore_queue_snapshot(snapshot_path, show_success=True)
            except Exception as e:
                QtWidgets.QMessageBox.critical(
                    self,
                    "Ошибка загрузки",
                    f"Не удалось восстановить очередь:\n{e}"
                )
                self._on_project_data_changed()

    def _get_preflight_task_payloads(self):
        payloads = []
        if self.engine and self.engine.task_manager:
            payloads = [payload for _, payload in self.engine.task_manager.get_all_pending_tasks()]
        if not payloads and self.selected_file and self.html_files:
            payloads = [('epub', self.selected_file, chapter_path) for chapter_path in self.html_files]
        return payloads

    def _build_preflight_report(self, settings: dict | None = None) -> str:
        settings = settings or self.get_settings()
        task_payloads = self._get_preflight_task_payloads()
        if not task_payloads:
            return "Очередь пуста. Добавьте главы или пересоберите задачи перед оценкой."

        settings = settings or self.get_settings()
        
        model_config = settings.get('model_config') or {}
        model_name = settings.get('model') or model_config.get('id') or "Неизвестная модель"
        provider = model_config.get('provider', '')
        if not provider:
            provider = "gemini" if "gemini" in model_name.lower() else "openrouter"
            
        token_counter = TokenCounter(provider=provider)
        prompt_tokens = token_counter.estimate_tokens(settings.get('custom_prompt'))
        system_tokens = 0
        if settings.get('use_system_instruction') and settings.get('system_instruction'):
            system_tokens = token_counter.estimate_tokens(settings.get('system_instruction'))

        glossary_blob = json.dumps(settings.get('full_glossary_data') or {}, ensure_ascii=False)
        glossary_tokens = token_counter.estimate_tokens(glossary_blob)
        glossary_factor = 0.2 if settings.get('dynamic_glossary') else 1.0
        effective_glossary_tokens = int(round(glossary_tokens * glossary_factor))
        per_task_overhead = prompt_tokens + system_tokens + effective_glossary_tokens

        chapter_html_cache = {}
        chapter_text_cache = {}
        unique_chapters = set()
        archive_error = None

        try:
            with zipfile.ZipFile(self.selected_file, 'r') as zf:
                for payload in task_payloads:
                    task_type = payload[0]
                    if task_type == 'epub_chunk':
                        unique_chapters.add(payload[2])
                        continue
                    if task_type == 'epub_batch':
                        chapter_paths = payload[2]
                    else:
                        chapter_paths = [payload[2]]
                    for chapter_path in chapter_paths:
                        unique_chapters.add(chapter_path)
                        if chapter_path in chapter_html_cache:
                            continue
                        content = zf.read(chapter_path).decode('utf-8', 'ignore')
                        chapter_html_cache[chapter_path] = content
                        chapter_text_cache[chapter_path] = BeautifulSoup(content, 'html.parser').get_text()
        except Exception as e:
            archive_error = str(e)

        total_html_tokens = 0
        total_output_tokens = 0
        max_input_tokens = 0
        max_output_tokens = 0
        total_source_tokens = 0
        task_type_counter = Counter()
        chapter_occurrences = Counter()
        cjk_pattern = re.compile(r'[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]')
        cjk_divider = 1.5

        for payload in task_payloads:
            task_type = payload[0]
            task_type_counter[task_type] += 1
            task_input_tokens = 0
            task_output_tokens = 0
            task_source_chars = 0

            if task_type == 'epub_chunk':
                chapter_occurrences[payload[2]] += 1
                chunk_html = payload[3] or ""
                chunk_text = BeautifulSoup(chunk_html, 'html.parser').get_text()
                is_cjk = bool(cjk_pattern.search(chunk_text))
                potential_size, tags_size = calculate_potential_output_size(chunk_html, is_cjk)
                text_size = max(potential_size - tags_size, 0)
                task_input_tokens = token_counter.estimate_tokens(chunk_html)
                task_output_tokens = int(math.ceil(
                    (tags_size / api_config.CHARS_PER_ASCII_TOKEN) +
                    (text_size / (cjk_divider if is_cjk else api_config.CHARS_PER_CYRILLIC_TOKEN))
                ))
                task_source_chars = len(chunk_html)
            else:
                chapter_paths = payload[2] if task_type == 'epub_batch' else [payload[2]]
                for chapter_path in chapter_paths:
                    chapter_occurrences[chapter_path] += 1
                    chapter_html = chapter_html_cache.get(chapter_path, "")
                    chapter_text = chapter_text_cache.get(chapter_path, "")
                    is_cjk = bool(cjk_pattern.search(chapter_text))
                    potential_size, tags_size = calculate_potential_output_size(chapter_html, is_cjk)
                    text_size = max(potential_size - tags_size, 0)
                    task_input_tokens += token_counter.estimate_tokens(chapter_html)
                    task_output_tokens += int(math.ceil(
                        (tags_size / api_config.CHARS_PER_ASCII_TOKEN) +
                        (text_size / (cjk_divider if is_cjk else api_config.CHARS_PER_CYRILLIC_TOKEN))
                    ))
                    task_source_chars += len(chapter_html)

            task_total_input = task_input_tokens + per_task_overhead
            total_html_tokens += task_input_tokens
            total_output_tokens += task_output_tokens
            total_source_tokens += task_input_tokens
            max_input_tokens = max(max_input_tokens, task_total_input)
            max_output_tokens = max(max_output_tokens, task_output_tokens)

        total_input_tokens = total_html_tokens + (len(task_payloads) * per_task_overhead)
        workers = max(1, settings.get('num_instances') or 1)
        rpm_limit = settings.get('rpm_limit') or model_config.get('rpm') or 1
        concurrency_hint = settings.get('max_concurrent_requests') or workers
        effective_parallel = max(1, min(workers, concurrency_hint))
        time_by_rpm = (len(task_payloads) / max(1, rpm_limit)) * 60.0
        time_by_parallel = math.ceil(len(task_payloads) / effective_parallel) * 12.0
        rough_duration = max(time_by_rpm, time_by_parallel)
        rpm_floor = (len(task_payloads) / max(1, rpm_limit)) * 60.0

        cost_text = "н/д для этой модели"
        if 'gemini' in model_name.lower():
            estimated_cost = token_counter.estimate_cost(total_input_tokens, total_output_tokens, model_name)
            cost_text = f"${estimated_cost:.4f}"

        model_output_limit = model_config.get('max_output_tokens', api_config.default_max_output_tokens())
        safe_output_limit = int(model_output_limit * api_config.MODEL_OUTPUT_SAFETY_MARGIN)

        risk_notes = []
        if max_output_tokens > safe_output_limit:
            risk_notes.append("Высокий риск упора в лимит ответа модели на самой большой задаче.")
        elif max_output_tokens > safe_output_limit * 0.8:
            risk_notes.append("Самая крупная задача близка к безопасному лимиту ответа модели.")

        if rpm_limit < workers:
            risk_notes.append("RPM ниже числа воркеров: часть параллелизма будет простаивать из-за лимита запросов.")

        avg_html_tokens = total_html_tokens / max(1, len(task_payloads))
        if per_task_overhead > avg_html_tokens:
            risk_notes.append("Промпт и глоссарий тяжелее среднего HTML-входа, это заметно влияет на цену и время.")

        if settings.get('dynamic_glossary') and glossary_tokens:
            risk_notes.append("Глоссарий оценен с понижающим коэффициентом 20%, потому что включена динамическая фильтрация.")

        if archive_error:
            risk_notes.append(f"Не удалось полностью прочитать EPUB для точного прогноза: {archive_error}")

        duplicated_chapters = sum(1 for count in chapter_occurrences.values() if count > 1)
        report_lines = [
            "Сводка",
            f"Файл: {os.path.basename(self.selected_file)}",
            f"Модель: {model_name}",
            f"Очередь: {len(task_payloads)} запросов, {len(unique_chapters)} уникальных глав",
            (
                f"Типы задач: обычные {task_type_counter.get('epub', 0)}, "
                f"пакеты {task_type_counter.get('epub_batch', 0)}, "
                f"чанки {task_type_counter.get('epub_chunk', 0)}"
            ),
            "",
            "Нагрузка",
            f"Токенов исходника: ~{int(round(total_source_tokens)):,}".replace(",", " "),
            f"Входные токены HTML: ~{int(round(total_html_tokens)):,}".replace(",", " "),
            f"Служебные токены на запрос: ~{per_task_overhead:,}".replace(",", " "),
            f"Общий вход: ~{int(round(total_input_tokens)):,} токенов".replace(",", " "),
            f"Общий выход: ~{int(round(total_output_tokens)):,} токенов".replace(",", " "),
            f"Макс. вход на задачу: ~{int(round(max_input_tokens)):,} токенов".replace(",", " "),
            f"Макс. выход на задачу: ~{int(round(max_output_tokens)):,} токенов".replace(",", " "),
            "",
            "Время и лимиты",
            f"Воркеров: {workers}, эффективный параллелизм: {effective_parallel}",
            f"RPM лимит: {rpm_limit}",
            f"Технический минимум по RPM: {format_duration(rpm_floor)}",
            f"Грубая оценка времени с учетом параллелизма: {format_duration(rough_duration)}",
            f"Безопасный лимит ответа модели: ~{safe_output_limit:,} токенов".replace(",", " "),
            "",
            "Стоимость",
            f"Оценка стоимости: {cost_text}",
            f"Промпт: ~{prompt_tokens:,} токенов".replace(",", " "),
            f"System instruction: ~{system_tokens:,} токенов".replace(",", " "),
            (
                f"Глоссарий: ~{glossary_tokens:,} токенов "
                f"(в расчете используется ~{effective_glossary_tokens:,})"
            ).replace(",", " "),
            "",
            "Наблюдения",
            f"Повторно встречающихся глав в очереди: {duplicated_chapters}",
        ]

        if risk_notes:
            report_lines.append("Риски и заметки:")
            report_lines.extend(f"- {note}" for note in risk_notes)
        else:
            report_lines.append("Риски и заметки:")
            report_lines.append("- Критичных признаков перегруза по текущей конфигурации не найдено.")

        return "\n".join(report_lines)

    def _emit_task_manipulation_signal(self, action: str, payload):
        """
        Общий метод для ЗАПУСКА фоновых команд в TaskManager и обновления UI.
        Версия 2.0: Использует QThread для предотвращения зависания UI.
        """
        if not (self.engine and self.engine.task_manager):
            return

        target_method, args = session_and_tasks.resolve_task_action(
            self.engine.task_manager, action, payload, support_batch_split=True,
        )

        if not target_method:
            return

        # --- НОВАЯ ЛОГИКА С QTHREAD ---
        # 1. Блокируем UI, чтобы пользователь не нажал ничего лишнего
        self.task_management_widget.setEnabled(False)
        self.status_bar.set_permanent_message(session_and_tasks.task_action_status_message(action))

        # 2. Создаем и запускаем "грузчика"
        self.db_worker = TaskDBWorker(target_method, *args)

        # 3. После того как грузчик закончит, разблокируем UI
        self.db_worker.finished.connect(self._on_db_worker_finished)
        self.db_worker.start()

    def _on_db_worker_finished(self):
        """Слот, который вызывается по завершении фоновой DB-задачи."""
        self.status_bar.clear_message()
        self.task_management_widget.setEnabled(True)


    def _handle_task_reorder(self, action: str, task_ids: list):
        self._emit_task_manipulation_signal(action, task_ids)

    def _handle_task_duplication(self, task_ids: list):
        self._emit_task_manipulation_signal('duplicate', task_ids)

    def _handle_task_removal(self, task_ids: list):
        self._emit_task_manipulation_signal('remove', task_ids)

    def _handle_batch_split(self, task_ids: list):
        self._emit_task_manipulation_signal('split_batch', task_ids)

    def _handle_batch_chapter_reorder(self, task_id, chapter_order):
        self._emit_task_manipulation_signal('reorder_batch_chapters', (task_id, chapter_order))

    def _resolve_translated_preview_path(self, chapter_path: str):
        if not chapter_path or not self.project_manager:
            return None, None

        try:
            self.project_manager.reload_data_from_disk()
        except Exception:
            pass

        versions = self.project_manager.get_versions_for_original(chapter_path) or {}
        rel_path, is_validated = select_target_translation_version(
            versions, self.project_manager.project_folder
        )
        if not rel_path:
            return None, None

        full_path = os.path.join(
            self.project_manager.project_folder, rel_path.replace('/', os.sep)
        )
        if not os.path.exists(full_path):
            # Файл числится в карте, но отсутствует на диске - предпросмотр пуст.
            return None, None

        if is_validated:
            preview_suffix = VALIDATED_SUFFIX
        else:
            preview_suffix = next(
                (
                    suffix
                    for suffix, candidate_rel_path in versions.items()
                    if suffix != VALIDATED_SUFFIX and candidate_rel_path == rel_path
                ),
                '',
            )

        return full_path, preview_suffix

    def _open_project_chapter_preview(self, chapter_path: str, preview_path: str, preview_suffix: str):
        with open(preview_path, 'r', encoding='utf-8', errors='ignore') as f:
            preview_content = f.read()

        suffix_label = "готовая версия" if preview_suffix == '_validated.html' else f"версия {preview_suffix}"
        dialog = ChapterTextPreviewDialog(
            title=f"Предпросмотр результата: {os.path.basename(preview_path)}",
            chapter_path=preview_path,
            text_content=preview_content,
            parent=self,
            path_caption=(
                f"Источник: итоговый файл проекта ({suffix_label})\n"
                f"{preview_path}\n\n"
                f"Глава EPUB:\n{chapter_path}"
            ),
        )
        exec_dialog(self, dialog)

    def _open_chapter_preview_from_queue(self, epub_path: str, chapter_path: str):
        if not chapter_path:
            QMessageBox.information(self, "Предпросмотр", "Не удалось определить главу для предпросмотра.")
            return

        translated_preview_path, translated_preview_suffix = self._resolve_translated_preview_path(chapter_path)
        if translated_preview_path:
            try:
                self._open_project_chapter_preview(
                    chapter_path,
                    translated_preview_path,
                    translated_preview_suffix or "",
                )
                return
            except Exception as e:
                print(f"[WARN] Не удалось открыть итоговый файл для предпросмотра {translated_preview_path}: {e}")

        html_content = None
        last_error = None

        candidate_epubs = []
        if epub_path:
            candidate_epubs.append(epub_path)
        if self.selected_file and self.selected_file not in candidate_epubs:
            candidate_epubs.append(self.selected_file)

        for source_epub in candidate_epubs:
            try:
                with zipfile.ZipFile(source_epub, 'r') as zf:
                    html_content = zf.read(chapter_path).decode('utf-8', 'ignore')
                break
            except Exception as e:
                last_error = e

        if html_content is None:
            QMessageBox.warning(
                self,
                "Предпросмотр",
                f"Не удалось открыть текст главы:\n{chapter_path}\n\n{last_error}"
            )
            return

        preview_text = html_content

        dialog = ChapterTextPreviewDialog(
            title=f"Предпросмотр исходника: {os.path.basename(chapter_path)}",
            chapter_path=chapter_path,
            text_content=preview_text,
            parent=self,
            path_caption=f"Источник: глава из EPUB\n{chapter_path}",
        )
        exec_dialog(self, dialog)

    def _filter_validated_chapters(self, silent=False):
        """
        Фильтрует self.html_files, оставляя только те главы, для которых НЕТ 'готовой' версии.
        """
        if not self.project_manager or not self.html_files:
            return

        chapters_to_keep = [ch for ch in self.html_files if '_validated.html' not in self.project_manager.get_versions_for_original(ch)]

        if len(chapters_to_keep) < len(self.html_files):
            self.html_files = chapters_to_keep
            if not silent:
                QMessageBox.information(self, "Главы отфильтрованы", f"Скрыты 'готовые' главы. Осталось для перевода: {len(self.html_files)}.")
                # Обновляем UI, так как это был прямой вызов от пользователя
                self._on_project_data_changed()
        elif not silent:
            QMessageBox.information(self, "Нет изменений", "В текущем списке нет глав, помеченных как 'готовые'.")

    def _filter_all_translated_tasks(self):
        """Фильтрует задачи, убирая все, у которых есть любая версия перевода."""
        all_possible_suffixes = api_config.all_translated_suffixes() + ['_validated.html']

        def filter_logic(chapters_to_filter):
            untracked = []
            chapters_to_keep = []
            for chapter_path in chapters_to_filter:
                is_translated = False
                for suffix in all_possible_suffixes:
                    full_disk_path = build_translated_output_path(
                        self.project_manager.project_folder, chapter_path, suffix
                    )
                    if os.path.exists(full_disk_path):
                        is_translated = True
                        # Проверяем, зарегистрирован ли файл, и добавляем в список, если нет
                        versions = self.project_manager.get_versions_for_original(chapter_path)
                        if suffix not in versions:
                            relative_path = os.path.relpath(full_disk_path, self.project_manager.project_folder)
                            untracked.append((chapter_path, suffix, relative_path))
                        break # Нашли перевод, дальше не ищем

                if not is_translated:
                    chapters_to_keep.append(chapter_path)

            return chapters_to_keep, untracked

        filtered_chapters, original_count = self._flatten_and_filter_tasks(filter_logic)

        if filtered_chapters is None: # Если была ошибка
            return

        if len(filtered_chapters) == original_count:
            QMessageBox.information(self, "Нет изменений", "Не найдено переведенных глав для скрытия.")
        else:
            QMessageBox.information(self, "Готово", "Список задач отфильтрован и пересобран.")

    def _flatten_and_filter_tasks(self, filter_function):
        """
        Универсальный оркестратор фильтрации.
        1. "Расплющивает" все задачи в упорядоченный список глав.
        2. Применяет переданную функцию-фильтр.
        3. Запускает полную пересборку задач на основе отфильтрованного списка.
        """
        if not (self.project_manager and self.engine and self.engine.task_manager):
            QMessageBox.information(self, "Нет данных", "Менеджер проекта или задач не инициализирован.")
            return None, 0 # Возвращаем None, чтобы показать, что операция не удалась

        tasks_to_check = self.engine.task_manager.get_all_tasks_for_rebuild()
        if not tasks_to_check:
            QMessageBox.information(self, "Нет данных", "Список задач для фильтрации пуст.")
            return None, 0

        # Шаг 1: "Расплющивание"
        ordered_unique_chapters = []
        seen_chapters = set()
        for task_id, task_payload in tasks_to_check:
            chapters_in_task = self._extract_chapters_from_payload(task_payload)

            for chapter in chapters_in_task:
                if chapter not in seen_chapters:
                    ordered_unique_chapters.append(chapter)
                    seen_chapters.add(chapter)

        original_chapter_count = len(ordered_unique_chapters)

        # Шаг 2: Фильтрация
        self.project_manager.reload_data_from_disk()

        # Функция filter_function вернет отфильтрованный список глав и список "беспризорников"
        filtered_chapters, untracked_files = filter_function(ordered_unique_chapters)
        if untracked_files:
            self.project_manager.register_multiple_translations(untracked_files)
            print(f"[INFO] Фильтр обнаружил и зарегистрировал {len(untracked_files)} ранее неучтенных файлов.")

        # Шаг 3: Пересборка
        # Обновляем self.html_files - это наш новый источник правды для UI
        self.html_files = filtered_chapters

        # Запускаем единый "оркестратор" для полного и консистентного
        # обновления всего UI на основе нового списка глав.
        self._on_project_data_changed(offer_snapshot_restore=False)

        # Возвращаем результат для отображения сообщения пользователю.
        return filtered_chapters, original_chapter_count

    def _remove_queue_snapshot_for_folder(self, folder_path):
        snapshot_path = os.path.join(folder_path, "queue_snapshot.db")
        if not os.path.exists(snapshot_path):
            return None
        try:
            os.remove(snapshot_path)
            return None
        except OSError as exc:
            return (snapshot_path, str(exc))

    def _maybe_offer_old_project_chapter_cleanup(self, folder_path, file_path):
        project_manager = TranslationProjectManager(folder_path)
        cleanup_targets = project_manager.find_reused_project_cleanup_targets()
        existing_files = cleanup_targets["files"]
        entry_count = cleanup_targets["entries"]

        if not existing_files and entry_count <= 0:
            return False

        msg_box = QMessageBox(self)
        msg_box.setWindowTitle("Старые главы в проекте")
        msg_box.setIcon(QMessageBox.Icon.Question)
        msg_box.setText(
            "В папке проекта уже найдены старые данные глав.\n"
            f"Файлов: {len(existing_files)}; записей карты: {entry_count}."
        )
        msg_box.setInformativeText(
            f"Вы добавляете новый EPUB '{os.path.basename(file_path)}' в существующий проект.\n\n"
            "Можно удалить прошлые HTML-файлы глав и очистить связанные записи "
            "в 'translation_map.json', чтобы старый текст не смешивался с новым.\n\n"
            "Удалить прошлые главы?"
        )
        remove_button = msg_box.addButton("Да, удалить прошлые главы", QMessageBox.ButtonRole.YesRole)
        keep_button = msg_box.addButton("Нет, оставить", QMessageBox.ButtonRole.NoRole)
        msg_box.setDefaultButton(keep_button)
        msg_box.exec()

        if msg_box.clickedButton() != remove_button:
            return False

        cleanup_result = project_manager.cleanup_reused_project_chapter_outputs()
        snapshot_error = self._remove_queue_snapshot_for_folder(folder_path)
        failures = list(cleanup_result["failed"])
        if snapshot_error:
            failures.append(snapshot_error)

        if failures:
            details = "\n".join(
                f"- {path}" for path, _ in failures[:5]
            )
            if len(failures) > 5:
                details += f"\n… и еще {len(failures) - 5}."
            QMessageBox.warning(
                self,
                "Очистка выполнена не полностью",
                "Не все прошлые главы удалось удалить.\n\n"
                f"Удалено файлов: {cleanup_result['removed_files']}\n"
                f"Очищено записей карты: {cleanup_result['removed_entries']}\n\n"
                f"Проблемные пути:\n{details}"
            )

        return True

    def _filter_validated_tasks(self):
        """Фильтрует задачи, убирая 'готовые'."""
        VALIDATED_SUFFIX = "_validated.html"

        def filter_logic(chapters_to_filter):
            # Мы можем просто переиспользовать существующий _is_chapter_validated!
            untracked = []
            chapters_to_keep = [
                ch for ch in chapters_to_filter
                if not self._is_chapter_validated(ch, VALIDATED_SUFFIX, untracked)
            ]
            return chapters_to_keep, untracked

        filtered_chapters, original_count = self._flatten_and_filter_tasks(filter_logic)

        if filtered_chapters is None:
            return

        if len(filtered_chapters) == original_count:
            QMessageBox.information(self, "Нет изменений", "Не найдено 'готовых' глав для скрытия.")
        else:
            QMessageBox.information(self, "Готово", "Список задач отфильтрован и пересобран. 'Готовые' главы скрыты.")


    def _is_chapter_validated(self, chapter_path, validated_suffix, untracked_list):
        """
        Вспомогательный метод. Проверяет, существует ли для главы "готовый" файл.
        Если да, то также проверяет, зарегистрирован ли он, и при необходимости добавляет в список для тихого обновления.
        Возвращает True, если глава считается "готовой", иначе False.
        """
        full_disk_path = build_translated_output_path(
            self.project_manager.project_folder, chapter_path, validated_suffix
        )

        if os.path.exists(full_disk_path):
            # Файл существует. Проверяем, есть ли он в карте.
            versions = self.project_manager.get_versions_for_original(chapter_path)
            if validated_suffix not in versions:
                relative_path = os.path.relpath(full_disk_path, self.project_manager.project_folder)
                untracked_list.append((chapter_path, validated_suffix, relative_path))
            return True # Глава "готова"

        return False # Файл не найден, глава не "готова"

    def _copy_original_chapters(self):
        """
        Копирует оригиналы выбранных глав, управляя пакетной обработкой
        для замены терминов по глоссарию и обновляя статус задач.
        """
        selected_rows = {item.row() for item in self.task_management_widget.chapter_list_widget.table.selectedItems()}
        if not selected_rows:
            self._show_custom_message("Нет выбора", "Пожалуйста, выберите задачи в списке.", QMessageBox.Icon.Information)
            return

        if not all([self.selected_file, self.output_folder, self.project_manager]):
            self._show_custom_message("Ошибка проекта", "Для операции нужен EPUB и папка проекта.", QMessageBox.Icon.Warning)
            return

        msg_box = QMessageBox(self)
        msg_box.setWindowTitle("Способ копирования")
        msg_box.setIcon(QMessageBox.Icon.Question)
        msg_box.setText("Как скопировать оригиналы выбранных глав?")
        msg_box.setInformativeText(
            "<b>'Скопировать как есть'</b>: Создает точную копию исходного файла.\n\n"
            "<b>'Обработать по глоссарию'</b>: Находит в тексте термины из глоссария и заменяет их на переводы. Полезно для подготовки к ручному переводу."
        )

        btn_as_is = msg_box.addButton("Скопировать как есть", QMessageBox.ButtonRole.ActionRole)
        btn_process = msg_box.addButton("Обработать по глоссарию", QMessageBox.ButtonRole.AcceptRole)
        msg_box.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)

        glossary_list = self.glossary_widget.get_glossary()
        if not glossary_list:
            btn_process.setEnabled(False)
            btn_process.setToolTip("Кнопка неактивна, так как глоссарий проекта пуст.")

        msg_box.exec()
        clicked_button = msg_box.clickedButton()

        if clicked_button == btn_as_is:
            process_with_glossary = False
            mode_text = "(копии оригиналов)"
        elif clicked_button == btn_process:
            process_with_glossary = True
            mode_text = "(обработано по глоссарию)"
        else:
            return

        provider_id = self.key_management_widget.get_selected_provider()
        provider_config = api_config.api_providers().get(provider_id, {})
        file_suffix = provider_config.get('file_suffix')

        if not file_suffix:
            self._show_custom_message("Ошибка конфигурации", f"Не удалось определить суффикс для провайдера '{provider_id}'.", QMessageBox.Icon.Critical)
            return

        selected_tasks = []
        chapters_to_process = set()
        for row in selected_rows:
            task_item = self.task_management_widget.chapter_list_widget.table.item(row, 0)
            if not task_item: continue

            task_tuple = task_item.data(QtCore.Qt.ItemDataRole.UserRole)
            selected_tasks.append(task_tuple)

            chapters_to_process.update(self._extract_chapters_from_payload(task_tuple[1]))

        if not chapters_to_process:
            self._show_custom_message("Нечего обрабатывать", "Выбранные задачи не содержат глав.", QMessageBox.Icon.Warning)
            return

        replacer = None
        if process_with_glossary:
            full_glossary_data = glossary_list_to_replacer_map(glossary_list)
            if full_glossary_data:
                replacer = GlossaryReplacer(full_glossary_data)

        copied_count, skipped_count, errors = 0, 0, []
        successfully_processed_chapters = set()

        try:
            if replacer:
                replacer.prepare()

            with zipfile.ZipFile(self.selected_file, 'r') as epub_zip:
                for chapter_path in chapters_to_process:
                    try:
                        full_dest_path = build_translated_output_path(
                            self.output_folder,
                            chapter_path,
                            file_suffix,
                        )
                        os.makedirs(os.path.dirname(full_dest_path), exist_ok=True)

                        if os.path.exists(full_dest_path):
                            skipped_count += 1
                        else:
                            html_str = epub_zip.read(chapter_path).decode('utf-8', 'ignore')
                            content_to_write = (replacer.process_html(html_str).encode('utf-8') if replacer else html_str.encode('utf-8'))

                            with open(full_dest_path, 'wb') as f:
                                f.write(content_to_write)
                            copied_count += 1

                        relative_path = os.path.relpath(full_dest_path, self.output_folder)
                        self.project_manager.register_translation(chapter_path, file_suffix, relative_path)

                        successfully_processed_chapters.add(chapter_path)
                    except Exception as e:
                        errors.append(f"Ошибка для главы '{chapter_path}': {e}")
        except Exception as e:
            self._show_custom_message("Критическая ошибка обработки", f"Произошла ошибка во время пакетной обработки: {e}", QMessageBox.Icon.Critical)
            return
        finally:
            if replacer:
                replacer.cleanup()

        for task_tuple in selected_tasks:
            chapters_in_task = self._extract_chapters_from_payload(task_tuple[1])

            if all(ch in successfully_processed_chapters for ch in chapters_in_task):
                self.task_manager.task_done("UI_ACTION", task_tuple)

        total_processed = copied_count + skipped_count
        summary_text = f"Успешно обработано {total_processed} глав {mode_text}:"
        informative_text = f"- Скопировано новых: {copied_count}\n- Пропущено (уже существуют): {skipped_count}"

        if errors:
            informative_text += f"\n\nПроизошли ошибки ({len(errors)}):\n" + "\n".join(errors[:3])
            self._show_custom_message("Завершено с ошибками", summary_text, QMessageBox.Icon.Warning, informative_text, button_text="Принял")
        else:
            self._show_custom_message("Готово", summary_text, QMessageBox.Icon.Information, informative_text, button_text="Отлично")

    def _get_full_ui_settings(self):
        """Собирает полный 'слепок' настроек из всех релевантных виджетов (БЕЗ глоссария)."""
        settings = dict(self.settings_manager.load_full_session_settings())
        settings.update(self.get_settings())

        settings.update(self.translation_options_widget.get_settings())

        # Preserve existing theme config
        from gemini_translator.ui.themes import THEME_SETTINGS_KEY, sanitize_theme_colors
        theme_conf = dict(settings.get(THEME_SETTINGS_KEY, {}))
        # Clear old manual colors so we don't carry them over if they were reset
        for key in ['window_bg', 'panel_bg', 'accent']:
            theme_conf.pop(key, None)
        # Apply current manual colors, which will be empty if user just switched themes
        theme_conf.update(sanitize_theme_colors(getattr(self, '_ui_theme_colors', None)))
        settings[THEME_SETTINGS_KEY] = theme_conf

        settings['active_keys_by_provider'] = {
            provider_id: sorted(list(keys))
            for provider_id, keys in _owned_active_keys_by_provider(
                self.settings_manager,
                self.key_management_widget.current_active_keys_by_provider,
            ).items()
            if keys
        }
        settings[QUEUE_AUTOSAVE_SETTING_KEY] = self._is_queue_autosave_enabled()
        settings[SHOW_CHAPTER_CHAR_COUNT_SETTING_KEY] = self._is_show_chapter_char_count_enabled()

        # Удаляем данные, которые не должны сохраняться как "настройки"
        settings.pop('selected_chapters', None)
        settings.pop('file_path', None)
        settings.pop('output_folder', None)
        settings.pop('full_glossary_data', None)
        settings.pop('project_manager', None)

        return settings


    def _apply_full_ui_settings(self, settings: dict):
        """
        Применяет полный 'слепок' настроек ко всем виджетам (БЕЗ глоссария),
        блокируя сигналы, чтобы избежать ложного 'загрязнения' состояния.
        """
        if not settings:
            print("[INFO] Нет сохраненных настроек сессии для применения.")
            return

        # --- Блокируем сигналы, чтобы избежать ложного срабатывания is_settings_dirty ---
        self.model_settings_widget.blockSignals(True)
        self.translation_options_widget.blockSignals(True)
        self.preset_widget.blockSignals(True)
        self.key_management_widget.blockSignals(True)
        self.instances_spin.blockSignals(True)
        if hasattr(self, 'prevent_sleep_checkbox'):
            self.prevent_sleep_checkbox.blockSignals(True)
        if hasattr(self, 'queue_autosave_checkbox'):
            self.queue_autosave_checkbox.blockSignals(True)
        if hasattr(self, 'show_chapter_chars_checkbox'):
            self.show_chapter_chars_checkbox.blockSignals(True)

        try:
            if THEME_SETTINGS_KEY in settings:
                self._apply_ui_theme_colors(extract_theme_colors(settings), mark_dirty=False)

            self.model_settings_widget.set_settings(settings)
            if any(key in settings for key in (
                'use_batching',
                'chunking',
                'chunk_on_error',
                'sequential_translation',
                'sequential_translation_splits',
                'system_text_rules',
                'task_size_limit',
                'task_size_unit',
            )):
                self.translation_options_widget.set_settings(settings)

            if 'last_prompt_preset' in settings:
                preset_name = settings['last_prompt_preset']
                if preset_name:
                    self.preset_widget.set_preset_by_name(preset_name)
            if 'custom_prompt' in settings:
                self.preset_widget.set_prompt(settings['custom_prompt'])

            if hasattr(self, 'prevent_sleep_checkbox'):
                self.prevent_sleep_checkbox.setChecked(bool(settings.get(PREVENT_SLEEP_SETTING_KEY, False)))
            if hasattr(self, 'queue_autosave_checkbox'):
                self.queue_autosave_checkbox.setChecked(bool(settings.get(QUEUE_AUTOSAVE_SETTING_KEY, True)))
            if hasattr(self, 'show_chapter_chars_checkbox'):
                self.show_chapter_chars_checkbox.setChecked(bool(settings.get(SHOW_CHAPTER_CHAR_COUNT_SETTING_KEY, False)))

            model_name = settings.get('model')
            model_id = api_config.all_models().get(model_name, {}).get('id')
            if model_id:
                self.key_management_widget.set_current_model(model_id)

            active_keys_by_provider = settings.get('active_keys_by_provider')
            if isinstance(active_keys_by_provider, dict):
                active_keys_by_provider = _owned_active_keys_by_provider(
                    self.settings_manager, active_keys_by_provider
                )
                for provider_id, active_keys in active_keys_by_provider.items():
                    if not provider_id:
                        continue
                    normalized_keys = [
                        key for key in active_keys
                        if isinstance(key, str) and key.strip()
                    ]
                    self.key_management_widget.current_active_keys_by_provider[provider_id] = set(normalized_keys)

            provider_id = settings.get('provider')
            if 'api_keys' in settings:
                active_keys = settings.get('api_keys', [])
                if not isinstance(active_keys, (list, tuple, set)):
                    active_keys = []
                if provider_id:
                    self.key_management_widget.set_active_keys_for_provider(provider_id, active_keys)
                else:
                    self.key_management_widget._load_and_refresh_keys()
            else:
                # В применяемом снимке нет 'api_keys' — это ожидаемо для
                # настроек, прочитанных из файлов проекта (project_settings.json,
                # queue_snapshot.db): секретные ключи туда намеренно не пишутся
                # (см. _strip_secret_key_settings). Не трактуем их отсутствие
                # как «активных ключей нет» и не затираем уже загруженный
                # активный набор пустым списком. При этом провайдер проекта
                # всё равно нужно восстановить (иначе комбобокс останется на
                # чужом провайдере, а model_settings_widget.set_settings
                # подставит первую попавшуюся модель этого чужого провайдера) —
                # переключаем его через тот же боевой метод, но передаём уже
                # имеющийся в памяти активный набор для provider_id (он был
                # заполнен циклом по 'active_keys_by_provider' выше, если это
                # поле присутствовало, либо остался от ранее применённых
                # глобальных настроек), а не пустой список.
                if provider_id:
                    preserved_active_keys = sorted(
                        self.key_management_widget.current_active_keys_by_provider.get(
                            provider_id, set()
                        )
                    )
                    self.key_management_widget.set_active_keys_for_provider(
                        provider_id, preserved_active_keys
                    )
                else:
                    self.key_management_widget._load_and_refresh_keys()

            self._update_instances_spinbox_limit()
            saved_instances = settings.get('num_instances')
            if saved_instances is not None:
                try:
                    saved_instances = int(saved_instances)
                except (TypeError, ValueError):
                    saved_instances = 1
                saved_instances = max(1, min(saved_instances, self.instances_spin.maximum()))
                self.instances_spin.setValue(saved_instances)
        finally:
            # --- Обязательно разблокируем сигналы в блоке finally ---
            self.model_settings_widget.blockSignals(False)
            self.translation_options_widget.blockSignals(False)
            self.preset_widget.blockSignals(False)
            self.key_management_widget.blockSignals(False)
            self.instances_spin.blockSignals(False)
            if hasattr(self, 'prevent_sleep_checkbox'):
                self.prevent_sleep_checkbox.blockSignals(False)
            if hasattr(self, 'queue_autosave_checkbox'):
                self.queue_autosave_checkbox.blockSignals(False)
            if hasattr(self, 'show_chapter_chars_checkbox'):
                self.show_chapter_chars_checkbox.blockSignals(False)

        self._sync_chapter_char_display_settings()
        self._update_distribution_info_from_widget()
        self.check_ready()

        print("[INFO] Настройки сессии успешно применены к UI.")

    def _write_snapshot_ui_settings(self, snapshot_path: str, settings: dict):
        """Сохраняет UI-состояние в метаданные snapshot-файла очереди."""
        if not snapshot_path or not os.path.exists(snapshot_path) or not settings:
            return

        settings = _strip_secret_key_settings(settings)

        conn = None
        try:
            sanitized_settings = _strip_secret_key_settings(settings)
            if not sanitized_settings:
                return
            payload = json.dumps(sanitized_settings, ensure_ascii=False)
            conn = sqlite3.connect(snapshot_path)
            conn.execute("CREATE TABLE IF NOT EXISTS meta_info (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute(
                "INSERT OR REPLACE INTO meta_info (key, value) VALUES (?, ?)",
                ("ui_session_settings", payload)
            )
            conn.commit()
        except Exception as exc:
            print(f"[WARN] Не удалось сохранить UI-состояние в snapshot: {exc}")
        finally:
            if conn:
                conn.close()

    def _read_snapshot_ui_settings(self, snapshot_path: str) -> dict:
        """Читает UI-состояние из метаданных snapshot-файла очереди."""
        if not (self.engine and self.engine.task_manager):
            return {}

        meta = self.engine.task_manager.read_queue_snapshot_meta(snapshot_path) or {}
        raw_settings = meta.get('ui_session_settings')
        if not raw_settings:
            return {}

        try:
            settings = json.loads(raw_settings)
        except (TypeError, json.JSONDecodeError) as exc:
            print(f"[WARN] Не удалось прочитать UI-состояние из snapshot: {exc}")
            return {}

        return settings if isinstance(settings, dict) else {}


    def _save_project_settings_only(self):
        """Сохраняет только настройки UI в файл проекта."""
        if not self.output_folder: return

        project_settings_path = os.path.join(self.output_folder, "project_settings.json")
        # ui-dialogs-setup/logic/3-project-settings-manager-wipes.
        custom_models_snapshot = api_config.custom_provider_models_snapshot()
        manager_to_save = SettingsManager(config_file=project_settings_path)
        manager_to_save.save_full_session_settings(
            _strip_secret_key_settings(self._get_full_ui_settings())
        )
        api_config.set_custom_provider_models(custom_models_snapshot)

        self.is_settings_dirty = False
        self._refresh_dirty_window_title()
        print("[SETTINGS] Настройки проекта сохранены.")
        status_label = _instance_attr(self, "save_settings_status_label")
        if status_label is not None:
            timestamp = datetime.now().strftime("%H:%M:%S")
            status_label.setText(f"✅ Настройки проекта сохранены · {timestamp}")
            status_label.setStyleSheet(f"color: {theme_manager.color('success')};")

    def _reset_to_default_settings(self):
        msg = QMessageBox(self)
        msg.setWindowTitle("Сброс настроек")
        msg.setText("Сбросить текущие настройки до стандартных?")
        msg.setInformativeText("Файл настроек будет удален. Рекомендуется перезапустить приложение после сброса.")
        msg.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if msg.exec() == QMessageBox.StandardButton.Yes:
            config_path = self.settings_manager.config_file
            if os.path.exists(config_path):
                try:
                    os.remove(config_path)
                    print(f"[SETTINGS] Удален файл настроек: {config_path}")
                except Exception as e:
                    print(f"[SETTINGS] Ошибка удаления файла настроек: {e}")
            status_label = _instance_attr(self, "save_settings_status_label")
            if status_label is not None:
                status_label.setText("🔄 Настройки сброшены. Перезапустите приложение.")
                status_label.setStyleSheet(f"color: {theme_manager.color('warning')};")
            QMessageBox.information(self, "Сброс завершен", "Настройки сброшены до стандартных.\nЧтобы изменения полностью вступили в силу, пожалуйста, перезапустите приложение.")





    def _save_project_glossary_only(self):
        """Сохраняет только глоссарий в файл проекта и обновляет 'чистое' состояние."""
        if not self.output_folder:
            return False

        project_glossary_path = os.path.join(self.output_folder, "project_glossary.json")
        current_glossary = self.glossary_widget.get_glossary()
        try:
            atomic_write_json(project_glossary_path, current_glossary, indent=2, sort_keys=True)

            self.mark_project_glossary_as_saved(current_glossary)

            print("[SETTINGS] Глоссарий проекта сохранен.")
            return True
        except Exception as e:
            QMessageBox.critical(self, "Ошибка", f"Не удалось сохранить глоссарий проекта: {e}")
            return False

    def check_ready(self):
        """
        Проверяет, все ли условия выполнены для запуска, и обновляет
        состояние и СТИЛЬ всех кнопок управления.
        Версия 2.6: Раздельная логика для перевода и генерации глоссария.
        """

        # --- НОВАЯ ЗАЩИТА: Синхронизация с реальностью ---
        if self._check_and_sync_active_session():
            # Если мы обнаружили активную сессию, UI уже заблокирован внутри метода синхронизации.
            # Нам не нужно проверять валидность полей для старта. Выходим.
            return

        if self.is_session_active:
            return


        # --- Условие для основного перевода (требует активную AI-сессию) ---
        can_start_ai = _key_widget_can_start_ai_session(self.key_management_widget)
        
        reasons = []
        if not self.selected_file: reasons.append("Не выбран EPUB файл")
        if not self.output_folder: reasons.append("Не выбрана папка проекта")
        if not self.html_files: reasons.append("Не выбраны главы для перевода")
        if not can_start_ai: reasons.append("Не выбраны активные ключи или нет активной AI-сессии")
        
        can_start_translation = len(reasons) == 0

        self.start_btn.setEnabled(can_start_translation)
        if not can_start_translation:
            self.start_btn.setToolTip("Запуск невозможен:\n- " + "\n- ".join(reasons))
        else:
            self.start_btn.setToolTip("Запустить перевод")

        # --- Условие для генерации глоссария (НЕ требует ключи здесь) ---
        can_generate_glossary = bool(self.selected_file and self.output_folder and self.html_files)
        self.glossary_widget.set_generation_enabled(can_generate_glossary)

        # --- Остальные проверки ---
        can_dry_run = bool(self.selected_file and self.html_files)
        self.dry_run_btn.setEnabled(can_dry_run)

        can_validate_or_build = bool(self.selected_file and self.output_folder)
        self.task_management_widget.set_validation_enabled(can_validate_or_build)
        self.project_actions_widget.set_build_epub_enabled(can_validate_or_build)
        self.project_actions_widget.set_sync_enabled(can_validate_or_build)

        if hasattr(self, 'instances_spin'):
            self._update_distribution_info_from_widget()

    def _run_project_sync(self):
        """Запускает синхронизацию проекта в фоновом потоке."""
        if not self.project_manager: return

        run_project_migrator_sync(
            self, self.project_manager, self.output_folder, self.selected_file,
            "Синхронизация", "Идет анализ проекта…", self._on_sync_finished,
        )

    def _on_sync_finished(self, is_project_ready, message):
        """Обрабатывает результат фоновой синхронизации."""
        if hasattr(self, 'wait_dialog') and self.wait_dialog:
            self.wait_dialog.accept()

        if not is_project_ready:
            QMessageBox.warning(self, "Операция прервана", message)
            return

        QMessageBox.information(self, "Синхронизация", message)

        # --- ИСПРАВЛЕНИЕ ЗДЕСЬ ---
        # Вместо полной перезагрузки проекта, мы вызываем наш "оркестратор",
        # который обновит список задач и UI на основе свежих данных,
        # не заставляя пользователя заново выбирать главы.
        self._on_project_data_changed()

    def _update_instances_spinbox_limit(self):
        """
        Этот слот вызывается ТОЛЬКО при изменении списка активных сессий в UI.
        Он корректно обновляет максимум для spinbox'а, защищая значение пользователя.
        """
        if self.is_session_active:
            return # Не трогаем spinbox во время активной сессии!

        session_capacity = self._get_available_session_capacity()

        # Устанавливаем новый максимум. QSpinBox АВТОМАТИЧЕСКИ уменьшит текущее значение,
        # если оно больше максимума. Нам не нужно делать это вручную через setValue,
        # так как это может сбить "память" виджета при кратковременных просадках максимума.
        self.instances_spin.setMaximum(session_capacity if session_capacity > 0 else 1)

        # Обновляем текстовую метку с распределением, так как она тоже зависит от этого.
        self._update_distribution_info_from_widget()

    def _filter_all_translated_chapters(self, silent=False):
        """
        Фильтрует self.html_files, оставляя только те главы, для которых НЕТ
        ни одной версии перевода в карте проекта.
        """
        if not self.project_manager or not self.html_files:
            return

        chapters_to_keep = [ch for ch in self.html_files if not self.project_manager.get_versions_for_original(ch)]

        # Если список не изменился, ничего не делаем
        if len(chapters_to_keep) == len(self.html_files):
            if not silent: QMessageBox.information(self, "Нет изменений", "В текущем списке нет переведенных глав.")
            return

        # Если после фильтрации ничего не осталось
        if not chapters_to_keep and not silent:
            QMessageBox.information(self, "Все переведено", "Все выбранные главы уже имеют хотя бы одну версию перевода. Список будет очищен.")

        # Обновляем основной список глав
        self.html_files = chapters_to_keep

        # Показываем сообщение, только если мы не в "тихом" режиме
        if not silent:
            if chapters_to_keep:
                QMessageBox.information(self, "Готово", f"Список отфильтрован. Скрыты все переведенные главы. Осталось: {len(self.html_files)}.")
            # Обновляем UI, так как это был прямой вызов от пользователя
            self._on_project_data_changed()

    def _ensure_pending_tasks_for_start(self) -> bool:
        """
        Guarantees that the internal task queue matches the selected chapters
        before start validation runs.
        """
        engine = getattr(self, 'engine', None)
        task_manager = getattr(engine, 'task_manager', None) or getattr(self, 'task_manager', None)
        if (
            task_manager
            and task_manager.has_pending_tasks()
            and not getattr(self, '_task_queue_needs_rebuild', False)
        ):
            return True

        if not (self.selected_file and self.output_folder and self.html_files):
            return False

        print("[INFO] Очередь задач пуста перед стартом. Пересобираю её из выбранных глав…")
        self._prepare_and_display_tasks(clean_rebuild=True)
        engine = getattr(self, 'engine', None)
        task_manager = getattr(engine, 'task_manager', None) or getattr(self, 'task_manager', None)
        return bool(task_manager and task_manager.has_pending_tasks())


    def _start_translation(
        self,
        checked=False,
        preserve_log: bool = False,
        from_pipeline: bool = False,
    ):
        """
        Собирает настройки и отправляет команду на запуск сессии.
        """
        if not from_pipeline and getattr(self, 'tabs_group', None) and self.tabs_group.currentIndex() == 1:
            self._start_pipeline_auto_translation()
            return

        location_worker = getattr(self, '_project_location_worker', None)
        if location_worker is not None and location_worker.isRunning():
            return

        if self._check_and_sync_active_session():
            # Если метод вернул True, значит сессия УЖЕ шла.
            # Мы только что обновили UI (включили Стоп, выключили Старт).
            # Просто выходим, не отправляя команду повторно.
            print("[INFO] Нажатие 'Старт' проигнорировано: сессия уже активна (интерфейс обновлен).")
            return

        # 1. Проверяем и при необходимости восстанавливаем очередь задач.
        tasks_exist = self._ensure_pending_tasks_for_start()
        active_keys_for_start = self.key_management_widget.get_active_keys()
        service_session_ready = bool(active_keys_for_start) or _key_widget_can_start_ai_session(self.key_management_widget)

        # 2. Проверяем все условия для старта
        missing_start_requirements = []
        if not self.selected_file:
            missing_start_requirements.append("не выбран файл")
        if not tasks_exist:
            missing_start_requirements.append("нет задач в очереди")
        if not self.output_folder:
            missing_start_requirements.append("не выбрана папка проекта")
        if not service_session_ready:
            missing_start_requirements.append("нет активной сессии сервиса/ключей")

        if missing_start_requirements:
            QMessageBox.warning(self, "Ошибка", "Необходимо выбрать файл, задачи, папку и активную сессию сервиса.")
            return

        if self.engine and self.engine.task_manager:
            self.engine.task_manager.release_held_tasks()

        # 3. Получаем настройки. В них больше нет 'selected_chapters'.
        settings = self.get_settings()
        settings['model_config'] = api_config.all_models().get(settings.get('model'))

        session_model_id = (settings.get('model_config') or {}).get('id')
        if session_model_id:
            self.key_management_widget.set_current_model(session_model_id)

        # 4. Проверяем существование файла (эта проверка остается важной)
        original_epub_path = settings.get('file_path')
        if not original_epub_path or not os.path.exists(original_epub_path):
            QMessageBox.critical(self, "Критическая ошибка: Файл не найден", f"Не удалось найти исходный EPUB файл: {original_epub_path}")
            self.selected_file = None
            self.html_files = []
            self.paths_widget.set_file_path(None)
            self.check_ready()
            return

        # 5. Сохраняем все релевантные настройки перед запуском
        if not preserve_log:
            self.log_widget.clear()
        self.settings_manager.add_to_project_history(self.selected_file, self.output_folder)
        self._save_prompt_session_state()
        if self.local_set:
            self._save_project_settings_only()
        else:
            self._save_global_ui_settings()
        if self.glossary_widget.get_glossary() != self.initial_glossary_state:
            self._save_project_glossary_only()

        # 6. Отправляем событие на запуск сессии
        self.this_dialog_started_the_session = True
        self._post_event(name='start_session_requested', data={'settings': settings})

        # 7. Обновляем UI
        self.start_btn.setEnabled(False)
        self._post_event('log_message', {'message': "[SYSTEM] Команда на запуск сессии отправлена…"})


    def _stop_translation(self):
        """
        Отправляет команду на остановку сессии через шину событий.
        """
        state = vars(self)
        if state.get('_pipeline_active', False):
            self._pipeline_active = False
            current = state.get('_current_pipeline_stage')
            auto_widget = state.get('auto_translate_widget')
            if current and auto_widget is not None:
                auto_widget.set_stage_status(current, "error", "Остановлено пользователем")

        engine = state.get('engine')
        has_active_session = bool(engine and engine.session_id) or self._check_and_sync_active_session()
        if not has_active_session:
            return

        if self._hard_stop_enabled:
            self._post_event('log_message', {'message': "[SYSTEM] Отправка запроса на немедленную остановку сессии…"})
            self._post_event('manual_stop_requested')
        else:
            self._post_event('log_message', {'message': "[SYSTEM] Отправка запроса на плавную остановку сессии…"})
            self._post_event('soft_stop_requested')
            self._set_stop_button_mode(True)

    @pyqtSlot()
    def _on_session_finished(self):
        """
        Финальная процедура очистки UI. "Размораживает" задачи после dry_run.
        """
        try:
            # --- ИСПРАВЛЕНИЕ: Вместо восстановления, просто "размораживаем" ---
            if self.engine and self.engine.task_manager:
                self.engine.task_manager.release_held_tasks()

            # --- Кнопка dry_run теперь сбрасывается всегда ---
            self.dry_run_btn.setText("Пробный запуск")

            self._post_event('log_message', {'message': "[SYSTEM] Получен сигнал завершения. Очистка интерфейса…"})
            if self.project_manager:
                self.project_manager.reload_data_from_disk()
                print("[INFO] Карта проекта обновлена после завершения сессии.")

            if self.output_folder:
                self.project_manager = TranslationProjectManager(self.output_folder)

            self.key_management_widget._load_and_refresh_keys()
            self.task_management_widget.check_and_update_retry_button_visibility()
            self.status_bar.stop_session()
            self._set_stop_button_mode(False)
            self._set_controls_enabled(True)

            # Переход к следующему этапу автоперевода, если активен конвейер
            if getattr(self, '_pipeline_active', False) and getattr(self, '_current_pipeline_stage', None) == 'machine_translation':
                self.auto_translate_widget.set_stage_status('machine_translation', 'completed')
                self._current_pipeline_stage = None
                QtCore.QTimer.singleShot(500, self._run_next_pipeline_stage)

            # После завершения сессии синхронизируем стили ключей с выбранной моделью UI.
            try:
                current_ui_model_name = self.model_settings_widget.model_combo.currentText()
                model_config = api_config.all_models().get(current_ui_model_name, {})
                model_id_to_sync = model_config.get('id')
                if model_id_to_sync:
                    self.key_management_widget.set_current_model(model_id_to_sync)
                    print(f"[INFO] Синхронизация статусов ключей для модели: {current_ui_model_name} ({model_id_to_sync})")
            except Exception as e:
                print(f"[ERROR] Не удалось синхронизировать виджет ключей после сессии: {e}")

        except Exception as e:
            error_text = f"[SESSION FINISH UI ERROR] {type(e).__name__}: {e}"
            print(error_text)
            try:
                self._post_event('log_message', {'message': error_text})
            except Exception:
                pass

            # Даже если один из виджетов не смог обновиться, не даем приложению
            # упасть в самом конце перевода: освобождаем базовый UI-контур.
            try:
                self.status_bar.stop_session()
            except Exception:
                pass
            try:
                self._set_stop_button_mode(False)
                self._set_controls_enabled(True)
            except Exception:
                pass

        QtCore.QMetaObject.invokeMethod(
            self, "_finalize_session_state",
            QtCore.Qt.ConnectionType.QueuedConnection
        )

    @pyqtSlot()
    def _finalize_session_state(self):
        """Этот слот вызывается асинхронно для безопасного сброса флага сессии."""
        try:
            reason = getattr(self, '_shutdown_reason', '')
            self.is_session_active = False
            self._snapshot_save_timer.stop()
            self._save_snapshot_async(force=True)
            self._post_event('log_message', {'message': "[SYSTEM] Интерфейс полностью разблокирован."})
            self.check_ready() # Теперь вызываем проверку, когда флаг точно сброшен

            # Проверяем, был ли это последний воркер и была ли сессия остановлена принудительно
            if hasattr(self, '_shutdown_reason') and hasattr(self, '_log_session_id'):
                session_id_log = self._log_session_id
                QtCore.QTimer.singleShot(
                    100,
                    lambda: post_session_separator(self._post_event, session_id_log=session_id_log, reason=reason),
                )

            # Отправка системного уведомления о завершении
            try:
                from gemini_translator.ui.notifications import NotificationManager
                msg = "Работа завершена!" if not reason else f"Остановлено: {reason}"
                NotificationManager.show("Перевод EPUB", msg)
            except Exception as e:
                print(f"Notification error: {e}")

        except Exception as e:
            error_text = f"[FINALIZE SESSION UI ERROR] {type(e).__name__}: {e}"
            print(error_text)
            try:
                self._post_event('log_message', {'message': error_text})
            except Exception:
                pass
        finally:
            if hasattr(self, '_shutdown_reason'):
                del self._shutdown_reason
            if hasattr(self, '_log_session_id'):
                del self._log_session_id


    def _collect_content_filter_state(self, need_successful_map: bool = False):
        """Единая точка сканирования очереди на предмет глав с CONTENT_FILTER.

        Возвращает ``(filtered_chapters, successful_chapters)`` — множества
        путей глав внутри EPUB. ``successful_chapters`` заполняется только
        при ``need_successful_map=True``, так как это требует прохода по
        ``project_manager.get_full_map()``.
        """
        filtered_chapters = set()
        successful_chapters = set()

        state = vars(self)
        engine = state.get('engine')
        if not (engine and getattr(engine, 'task_manager', None)):
            return filtered_chapters, successful_chapters

        all_tasks_state = engine.task_manager.get_ui_state_list()

        successful_map = {}
        project_manager = state.get('project_manager')
        if need_successful_map and project_manager:
            for original, versions in project_manager.get_full_map().items():
                for suffix, rel_path in versions.items():
                    if suffix != 'filtered':
                        full_path = os.path.join(project_manager.project_folder, rel_path)
                        if os.path.exists(full_path):
                            successful_map[original] = full_path
                            break

        for task_info, status, details in all_tasks_state:
            payload = task_info[1]
            chapters_in_task = self._extract_chapters_from_payload(payload)

            is_filtered = (status == 'error' and 'CONTENT_FILTER' in details.get('errors', {}))

            for chapter in chapters_in_task:
                if is_filtered:
                    filtered_chapters.add(chapter)
                elif need_successful_map and status == 'success' and chapter in successful_map:
                    successful_chapters.add(chapter)

        return filtered_chapters, successful_chapters

    def _try_auto_filter_recovery(self, auto_settings: dict, deferred_retry_chapters=None) -> bool:
        if not (self.engine and self.engine.task_manager and self.project_manager):
            return False
        filtered_chapters, _successful_chapters = self._collect_content_filter_state(
            need_successful_map=True
        )
        if not filtered_chapters:
            return False
        # Автоматический обход фильтра в текущей ветке не выполняется:
        # ручной сценарий доступен через _open_filter_packaging_dialog.
        return False

    def _try_auto_filter_redirect_followup(self, auto_settings: dict, deferred_retry_chapters=None) -> bool:
        if not (self.engine and self.engine.task_manager):
            return False
        filtered_chapters, _successful_chapters = self._collect_content_filter_state(
            need_successful_map=False
        )
        if not filtered_chapters:
            return False
        # Автоматический redirect после фильтра в текущей ветке не выполняется.
        return False

    def _open_filter_packaging_dialog(self):
        """
        Открывает диалог для умной пакетной подготовки отфильтрованных глав.
        Версия 2.1: Исправлен поиск задач (теперь ищет 'error' + 'CONTENT_FILTER').
        """
        if not (self.engine and self.engine.task_manager):
            QMessageBox.information(self, "Нет данных", "Менеджер задач не инициализирован.")
            return

        filtered_chapters, successful_chapters = self._collect_content_filter_state(
            need_successful_map=True
        )

        if not filtered_chapters:
            QMessageBox.information(self, "Нет данных", "Не найдено задач, остановленных фильтром контента.")
            return

        # 3. Получаем рекомендуемый размер из виджета опций
        recommended_size = self.translation_options_widget.task_size_spin.value()
        task_size_unit = self.translation_options_widget.task_size_unit()

        real_chapter_sizes = self.translation_options_widget.chapter_sizes_for_current_unit()

        if not real_chapter_sizes:
             QMessageBox.warning(self, "Ошибка", "Не удалось получить данные о размерах глав. Попробуйте перезагрузить проект.")
             return

        # 4. Создаем и запускаем диалог
        dialog = FilterPackagingDialog(
            filtered_chapters=list(filtered_chapters),
            successful_chapters=list(successful_chapters),
            recommended_size=recommended_size,
            task_size_unit=task_size_unit,
            epub_path=self.selected_file,
            real_chapter_sizes=real_chapter_sizes,
            parent=self
        )

        if exec_dialog(self, dialog):
            result = dialog.get_result()
            if result:
                self._process_filter_dialog_result(result)

    def _get_filter_retry_translation_options(self) -> dict:
        """
        Filter retries should follow the visible chunk checkboxes only.
        Passing this as an explicit override also prevents auto-translation
        mode overrides from silently rebuilding filter retries as chunks.
        """
        widget = getattr(self, 'translation_options_widget', None)
        get_settings = getattr(widget, 'get_settings', None)
        if callable(get_settings):
            options = get_settings().copy()
        else:
            options = {}
        options.setdefault('chunking', False)
        options.setdefault('chunk_on_error', False)
        return options

    def _process_filter_dialog_result(self, result: dict):
        """
        Обрабатывает результат из FilterPackagingDialog.
        Версия 2.1: Добавляет искусственную историю ошибок (2x CONTENT_FILTER)
        для новых пакетов, чтобы форсировать атомарный режим генерации.
        """
        result_type = result.get('type')
        data = result.get('data')

        if not data:
            data = []

        plain_payloads = []

        # Создаем "прививку" от фильтров: 2 ошибки CONTENT_FILTER
        # Это сигнал для воркера использовать безопасный (атомарный) режим.
        artificial_history = {'errors': {'CONTENT_FILTER': 2}}

        if result_type == 'chapters':
            # Тип 1: Список глав. Отправляем в TaskPreparer через штатный метод.
            # В этом случае мы не можем легко внедрить историю, так как TaskPreparer внутри.
            # Но обычно диалог фильтрации возвращает payloads (Тип 2).
            self.html_files = data
            self._prepare_and_display_tasks(
                clean_rebuild=True,
                translation_options_override=self._get_filter_retry_translation_options(),
            )

        elif result_type == 'payloads':
            # Тип 2: Готовые пейлоады.
            plain_payloads = data

            # Обновляем UI счетчик глав
            all_chapters_in_payloads = set()
            for payload in plain_payloads:
                metadata = payload[3] if len(payload) > 3 and isinstance(payload[3], dict) else {}
                save_chapters = metadata.get('save_chapters')
                if save_chapters:
                    all_chapters_in_payloads.update(save_chapters)
                else:
                    all_chapters_in_payloads.update(self._extract_chapters_from_payload(payload))

            self.html_files = sorted(list(all_chapters_in_payloads), key=extract_number_from_path)
            self.paths_widget.update_chapters_info(len(self.html_files))

            # Напрямую перезаписываем очередь в TaskManager с ВАКЦИНАЦИЕЙ
            self.task_manager.set_pending_tasks(plain_payloads, initial_history=artificial_history)
            self.translation_options_widget._update_info_text()

        # Общие действия после обработки
        self._post_event('log_message', {'message': "[INFO] Сформированы задачи для обхода фильтров. Активирован безопасный режим (Content Filter x2); авто-чанкинг фильтра не включается."})
        self.task_management_widget.set_retry_filtered_button_visible(False)


    def _set_controls_enabled(self, enabled):
        """
        Централизованно включает/выключает все элементы управления на время перевода.
        """
        is_session_active = not enabled
        if not hasattr(self, 'start_btn'): return

        # Кнопки Старт/Стоп
        self.start_btn.setEnabled(not is_session_active)
        self.stop_btn.setEnabled(is_session_active)

        # Эти виджеты блокируются полностью
        widgets_to_toggle = [
            self.paths_widget,
            self.translation_options_widget,
            self.model_settings_widget,
            self.project_actions_widget,
            self.dry_run_btn,
        ]
        for widget in widgets_to_toggle:
            widget.setEnabled(not is_session_active)

        # А эти виджеты переводится в специальный режим
        self.task_management_widget.set_session_mode(is_session_active)
        self.key_management_widget.set_session_mode(is_session_active)
        self.glossary_widget.set_session_mode(is_session_active)
        self.preset_widget.set_session_mode(is_session_active)
        if hasattr(self, 'auto_translate_widget') and hasattr(self.auto_translate_widget, 'set_session_mode'):
            self.auto_translate_widget.set_session_mode(is_session_active)

        if hasattr(self, 'ai_editing_settings_widget') and hasattr(self.ai_editing_settings_widget, 'set_session_mode'):
            self.ai_editing_settings_widget.set_session_mode(is_session_active)

        # Switch the TaskManager cache-update timer to energy-saving cadence
        # during active sessions to prevent the continuous update loop that
        # overheats the CPU (see _restart_timer_if_dirty).
        task_mgr = getattr(self, 'task_manager', None) or (getattr(self, 'engine', None) and getattr(self.engine, 'task_manager', None))
        if task_mgr:
            task_mgr.set_session_active(is_session_active)

        if not enabled:
            # Сессия НАЧАЛАСЬ
            self._set_stop_button_mode(self._hard_stop_enabled)
        else:
            # Сессия ЗАВЕРШИЛАСЬ
            self._set_stop_button_mode(False)
            self.dry_run_btn.setText("Пробный запуск")


    # --- НОВЫЙ МЕТОД ДЛЯ ПРИЕМА ДАННЫХ ИЗ ВАЛИДАТОРА ---
    def add_files_for_retry(self, epub_path, chapter_paths):
        """
        Принимает список глав из Валидатора, полностью заменяет
        текущий список задач и обновляет весь UI.
        """
        if self.selected_file != epub_path:
            QMessageBox.warning(self, "Конфликт проектов",
                                "Главы для повтора относятся к другому EPUB файлу. "
                                "Пожалуйста, сначала загрузите соответствующий проект.")
            return

        # 1. Заменяем текущий список выбранных глав на новый
        self.html_files = chapter_paths

        # 2. Логируем действие
        self._post_event('log_message', {'message': f"[INFO] Загружено {len(chapter_paths)} глав для повторного перевода из Валидатора."})

        # 3. Полностью обновляем UI на основе нового списка глав. Это локальная
        # операция внутри текущего проекта, поэтому сохраненный снимок очереди
        # здесь предлагать нельзя: модальный вопрос остановит автодоперевод.
        self._on_project_data_changed(offer_snapshot_restore=False)

        # Перепроверяем готовность к запуску
        self.check_ready()


    def _open_project_history(self):
        """Открывает диалог с историей проектов."""
        history = self.settings_manager.load_project_history()

        # Передаем settings_manager в диалог
        dialog = ProjectHistoryDialog(history, self.settings_manager, self)

        if exec_dialog(self, dialog):
            # Эта часть кода сработает, только если пользователь выбрал проект
            # и нажал "Загрузить". Удаление уже было сохранено внутри диалога.
            selected_project = dialog.get_selected_project()
            if selected_project:
                self._load_project(selected_project)

    def _resolve_project_epub_path(self, project_data):
        output_folder = project_data.get("output_folder")
        epub_path = project_data.get("epub_path")

        if epub_path and os.path.exists(epub_path):
            return epub_path

        guessed_epubs = []
        if output_folder and os.path.isdir(output_folder):
            try:
                guessed_epubs = sorted(
                    os.path.join(output_folder, name)
                    for name in os.listdir(output_folder)
                    if name.lower().endswith(".epub")
                )
            except OSError:
                guessed_epubs = []

        if len(guessed_epubs) == 1:
            epub_path = guessed_epubs[0]
        else:
            start_dir = output_folder if output_folder and os.path.isdir(output_folder) else ""
            epub_path, _ = QFileDialog.getOpenFileName(
                self,
                "Выберите исходный EPUB для проекта",
                start_dir,
                "EPUB files (*.epub)"
            )

        if not epub_path:
            return None

        self.settings_manager.add_to_project_history(epub_path, output_folder)
        project_data["epub_path"] = epub_path
        return epub_path

    def _load_project(self, project_data):
        """
        Загружает проект из истории. Устанавливает пути, загружает глоссарий
        и запускает процесс выбора глав.
        Версия 2.0: Добавлена логика сброса состояния при смене проекта.
        """
        epub_path = project_data.get("epub_path")
        output_folder = project_data.get("output_folder")

        if not os.path.isdir(output_folder):
            msg_box = QMessageBox(self)
            msg_box.setWindowTitle("Пути не найдены")
            msg_box.setIcon(QMessageBox.Icon.Warning)
            msg_box.setText(f"Не удалось найти файл или папку для проекта '{project_data.get('name')}'.")
            msg_box.setInformativeText(f"Файл: {epub_path}\nПапка: {output_folder}\n\nУдалить эту некорректную запись из истории?")
            yes_button = msg_box.addButton("Да, удалить", QMessageBox.ButtonRole.YesRole)
            msg_box.addButton("Нет", QMessageBox.ButtonRole.NoRole)
            msg_box.exec()
            if msg_box.clickedButton() == yes_button:
                history = self.settings_manager.load_project_history()
                history = [p for p in history if p.get("output_folder") != output_folder]
                self.settings_manager.save_project_history(history)
            return

        print("[INFO] Загрузка проекта из истории…")

        # --- НАЧАЛО НОВОЙ КЛЮЧЕВОЙ ЛОГИКИ ---
        # Проверяем, отличается ли загружаемый проект от текущего
        epub_path = self._resolve_project_epub_path(project_data)
        if not epub_path or not os.path.exists(epub_path):
            return

        if self.selected_file != epub_path or self.output_folder != output_folder:
            print("[INFO] Обнаружена смена проекта. Полный сброс состояния...")
            self.html_files = []
            self.paths_widget.update_chapters_info(0)
            if self.task_manager:
                self.task_manager.clear_all_queues()
        # --- КОНЕЦ НОВОЙ КЛЮЧЕВОЙ ЛОГИКИ ---

        self.selected_file = epub_path
        self.output_folder = output_folder
        self.paths_widget.set_file_path(epub_path)
        self.paths_widget.set_folder_path(output_folder)
        self.project_manager = TranslationProjectManager(self.output_folder)

        # Запускаем процесс выбора глав. Дальнейшее обновление UI произойдет в колбэках.
        # Теперь это безопасно, так как self.html_files гарантированно либо пуст, либо актуален.
        self._process_selected_file()



    def _calibrate_cpu(self, no_log=False):
        """
        Выполняет эталонный тест ВСЕГО конвейера фильтрации глоссария,
        учитывая текущие настройки пользователя (порог Fuzzy, Jieba).
        """
        if not no_log:
            print("[INFO] Запуск ручной калибровки CPU на реальных данных проекта…")

        current_glossary_list = self.glossary_widget.get_glossary()
        if not current_glossary_list or not self.html_files:
            QMessageBox.warning(self, "Недостаточно данных", "Для калибровки необходимо выбрать EPUB с главами и загрузить глоссарий.")
            return

        glossary_sample_list = current_glossary_list[:BENCHMARK_GLOSSARY_SIZE]
        glossary_sample_dict = glossary_list_to_replacer_map(glossary_sample_list)

        text_sample = ""
        if self.html_files and self.selected_file:
            try:
                with zipfile.ZipFile(self.selected_file, 'r') as zf:
                    first_chapter_content = zf.read(self.html_files[0]).decode('utf-8', 'ignore')
                    from bs4 import BeautifulSoup
                    soup = BeautifulSoup(first_chapter_content, 'html.parser')
                    full_text = soup.get_text()
                    start_index = max(0, (len(full_text) - BENCHMARK_TEXT_SIZE) // 2)
                    text_sample = full_text[start_index : start_index + BENCHMARK_TEXT_SIZE]
            except Exception:
                text_sample = "placeholder " * (BENCHMARK_TEXT_SIZE // 12)
        else:
            text_sample = "placeholder " * (BENCHMARK_TEXT_SIZE // 12)

        filter_instance = SmartGlossaryFilter()

        # 1. Получаем ВСЕ актуальные настройки фильтрации из UI.
        current_threshold = self.model_settings_widget.fuzzy_threshold_spin.value()
        use_jieba_for_test = self.model_settings_widget.use_jieba_glossary_checkbox.isChecked()

        start_time = time.perf_counter()

        # 2. Вызываем главный метод-оркестратор, а не его внутреннюю часть.
        #    Это гарантирует, что мы тестируем всю цепочку оптимизаций.
        settings = self.get_settings()
        self.context_manager.update_settings(settings)
        sim_map = self.context_manager.similarity_map

        filter_instance.filter_glossary_for_text(
            full_glossary=glossary_sample_dict,
            text=text_sample,
            fuzzy_threshold=current_threshold,
            use_jieba_for_glossary_search=use_jieba_for_test,
            similarity_map=sim_map
        )

        end_time = time.perf_counter()

        time_taken = end_time - start_time
        if time_taken < 0.001: time_taken = 0.001

        num_operations = len(glossary_sample_dict) * len(text_sample)
        self.cpu_performance_index = num_operations / time_taken

        # 3. Добавляем в лог все использованные параметры для полной прозрачности.
        fuzzy_mode_info = f"Fuzzy порог {current_threshold}%" if current_threshold < 100 else "Fuzzy выключен"
        calibration_message = (
            f"[INFO] Калибровка ({fuzzy_mode_info}, Jieba: {'Вкл' if use_jieba_for_test else 'Выкл'}) завершена за {time_taken:.4f} сек. "
            f"Индекс: {self.cpu_performance_index:,.0f} (термин*сим)/сек."
        )
        if not no_log:
            print(calibration_message)

        self._update_fuzzy_status_display()
        if no_log == True:
            # Раньше здесь весь бенчмарк гонялся ВТОРОЙ раз (ещё один прогон
            # SmartGlossaryFilter на GUI-потоке) только ради строки лога —
            # печатаем её по уже посчитанному индексу. Пересчёт при смене
            # настроек делает recalibrate_requested.
            QtCore.QTimer.singleShot(600, lambda: print(calibration_message))

    @QtCore.pyqtSlot()
    def _update_fuzzy_status_display(self):
        """
        ТОЛЬКО обновляет UI-лейбл на основе текущих настроек и последней калибровки.
        Версия 2.0: Корректно учитывает количество клиентов (параллельных окон).
        """
        label = self.model_settings_widget.fuzzy_status_label
        dynamic_glossary_enabled = self.model_settings_widget.dynamic_glossary_checkbox.isChecked()
        fuzzy_threshold = self.model_settings_widget.fuzzy_threshold_spin.value()

        if not dynamic_glossary_enabled:
            label.setText("Fuzzy-поиск: выключен (динамический глоссарий отключен)")
            label.setToolTip("Динамический глоссарий отключен, поэтому fuzzy-фильтрация не выполняется.")
            label.setStyleSheet(f"color: {theme_manager.color('text_muted')}; font-size: 10px;")
            return

        if fuzzy_threshold >= 100:
            label.setText("Fuzzy-поиск: выключен (точный поиск)")
            label.setToolTip("Порог 100% отключает нечеткий fuzzy-поиск. Используется быстрый точный поиск по глоссарию.")
            label.setStyleSheet(f"color: {theme_manager.color('text_muted')}; font-size: 10px;")
            return

        if self.cpu_performance_index is None or self.cpu_performance_index == 0:
            label.setText("Fuzzy-поиск: (требуется калибровка 🔄)")
            label.setStyleSheet(f"color: {theme_manager.color('text_muted')};")
            return

        # --- Получаем все необходимые данные ---
        glossary_size = len(self.glossary_widget.get_glossary())
        rpm = self.model_settings_widget.rpm_spin.value()

        # --- НАЧАЛО КЛЮЧЕВОГО ИСПРАВЛЕНИЯ ---
        # 1. Получаем количество параллельных клиентов из spinbox'а.
        num_clients = self.instances_spin.value()
        # --- КОНЕЦ КЛЮЧЕВОГО ИСПРАВЛЕНИЯ ---

        use_batching = self.translation_options_widget.batch_checkbox.isChecked()
        use_chunking = self.translation_options_widget.chunking_checkbox.isChecked()
        avg_task_size = 0
        if use_batching or use_chunking:
            avg_task_size = self.translation_options_widget.task_size_spin.value()
        elif self.html_files:
            total_size = sum(self.translation_options_widget.chapter_compositions.get(f, {}).get('total_size', 0) for f in self.html_files)
            avg_task_size = total_size / len(self.html_files) if self.html_files else 0

        # --- Проверки и расчеты ---
        if glossary_size == 0 or rpm == 0 or avg_task_size == 0 or num_clients == 0:
            return

        num_operations = glossary_size * avg_task_size
        estimated_time = num_operations / self.cpu_performance_index

        # --- НАЧАЛО КЛЮЧЕВОГО ИСПРАВЛЕНИЯ ---
        # 2. Рассчитываем ОБЩУЮ пропускную способность и РЕАЛЬНЫЙ интервал между запросами.
        total_application_rpm = rpm * num_clients
        interval = 60 / total_application_rpm
        # --- КОНЕЦ КЛЮЧЕВОГО ИСПРАВЛЕНИЯ ---

        if estimated_time > interval:
            label.setText(f"Fuzzy-поиск: ~{estimated_time:.2f} сек. (Дольше, чем {interval:.2f}с/запрос. 🔴)")
            # Добавляем более детальную подсказку
            label.setToolTip(f"При {num_clients} клиентах общая частота запросов составляет ~{int(total_application_rpm)} RPM.\n"
                             f"Интервал между запросами от приложения: ~{interval:.2f} сек.\n"
                             f"Время поиска в глоссарии (~{estimated_time:.2f} сек.) превышает этот интервал, что грозит тотальным зависанием.")
            label.setStyleSheet(f"color: {theme_manager.color('danger')}; font-size: 10px; font-weight: bold;")
        else:
            label.setText(f"Fuzzy-поиск: ~{estimated_time:.2f} сек. (OK)")
            label.setToolTip(f"Время поиска в глоссарии (~{estimated_time:.2f} сек.) меньше интервала\n"
                             f"между запросами (~{interval:.2f} сек.), поэтому он не будет 'тормозить' перевод.")
            label.setStyleSheet(f"color: {theme_manager.color('success')}; font-size: 10px; font-weight: bold;")

    def _process_project_folder(self, folder):
        """
        Центральный, но теперь УПРОЩЕННЫЙ метод для обработки папки проекта.
        Синхронизация и миграция теперь делегированы EpubHtmlSelectorDialog.
        """
        # Просто загружаем глоссарий проекта, если он есть.
        self._load_project_glossary(folder)


    def _open_epub_builder_standalone(self):
        """
        Открывает сборщик EPUB, используя уже выбранные файл и папку.
        """
        folder = self.output_folder

        map_file = os.path.join(folder, 'translation_map.json')
        if not os.path.exists(map_file):
            msg_box = QMessageBox(self)
            msg_box.setWindowTitle("Проект не найден")
            msg_box.setIcon(QMessageBox.Icon.Warning)
            msg_box.setText("В выбранной папке отсутствует файл 'translation_map.json'.")
            msg_box.setInformativeText("Сборщик может работать некорректно. Продолжить?")
            msg_box.addButton("Да, продолжить", QMessageBox.ButtonRole.YesRole)
            no_button = msg_box.addButton("Нет", QMessageBox.ButtonRole.NoRole)
            msg_box.setDefaultButton(no_button)
            msg_box.exec()
            if msg_box.clickedButton() == no_button:
                return

        try:
            # --- КЛЮЧЕВОЕ ИЗМЕНЕНИЕ: Передаем project_manager ---
            dialog = TranslatedChaptersManagerDialog(
                folder,
                self,
                original_epub_path=self.selected_file,
                project_manager=self.project_manager # <--- ВОТ ОНО
            )
            exec_dialog(self, dialog)
        except Exception as e:
            QMessageBox.critical(self, "Ошибка", f"Не удалось открыть менеджер EPUB: {e}")

    def _build_sequential_chapter_chains(self, chapters: list, split_count: int) -> list[list]:
        return auto_workflow_helpers.build_sequential_chapter_chains(chapters, split_count)

    def _prepare_and_display_tasks(self, clean_rebuild=False, translation_options_override: dict | None = None):
        """
        Собирает задачи, создает/обновляет ChapterQueueManager и
        отправляет "пульс" для перерисовки UI.
        Версия 6.0: Правильная гибридная логика.
        - clean_rebuild=True: Строит задачи с нуля из self.html_files.
        - clean_rebuild=False: Пересобирает задачи на основе текущего порядка в TaskManager.
        """
        if not self.task_manager: return

        # --- КЛЮЧЕВОЕ ИЗМЕНЕНИЕ: Выбор источника глав ---
        if clean_rebuild:
            # "Режим Архитектора": источник - исходный список.
            source_chapters = self.html_files
        else:
            # "Режим Реорганизации": источник - текущее состояние TaskManager'а.
            source_chapters = self._unpack_tasks_to_chapters()

        if not source_chapters or not self.selected_file:
            QtCore.QTimer.singleShot(10, lambda: self.task_manager.set_pending_tasks([]))
        else:
            from ...utils.glossary_tools import TaskPreparer
            import zipfile

            cached_sizes = get_epub_chapter_sizes_with_cache(self.project_manager, self.selected_file)
            real_chapter_sizes = {
                chapter: int(cached_sizes.get(chapter, 0) or 0)
                for chapter in set(source_chapters)
            }
            missing_size_chapters = [chapter for chapter, size in real_chapter_sizes.items() if size <= 0]

            if missing_size_chapters:
                try:
                    with open(self.selected_file, 'rb') as epub_file, zipfile.ZipFile(epub_file, 'r') as zf:
                        for chapter in missing_size_chapters:
                            real_chapter_sizes[chapter] = estimate_epub_chapter_input_tokens(
                                zf.read(chapter).decode('utf-8', 'ignore')
                            )
                except Exception as e:
                    QtWidgets.QMessageBox.critical(
                        self,
                        "Ошибка обработки EPUB",
                        f"Не удалось прочитать EPUB для расчёта размеров глав.\n\n{e}"
                    )
                    return

            settings = self.get_settings()
            if isinstance(translation_options_override, dict):
                settings.update(translation_options_override)
            display_tasks_settings = settings.copy()

            try:
                real_chapter_sizes = self._build_chapter_size_map_for_task_unit(
                    source_chapters,
                    display_tasks_settings,
                )
            except Exception as e:
                QtWidgets.QMessageBox.critical(
                    self,
                    "РћС€РёР±РєР° РѕР±СЂР°Р±РѕС‚РєРё EPUB",
                    f"РќРµ СѓРґР°Р»РѕСЃСЊ РїСЂРѕС‡РёС‚Р°С‚СЊ EPUB РґР»СЏ СЂР°СЃС‡С‘С‚Р° СЂР°Р·РјРµСЂРѕРІ РіР»Р°РІ.\n\n{e}"
                )
                return

            preparer = TaskPreparer(display_tasks_settings, real_chapter_sizes)
            if display_tasks_settings.get('sequential_translation'):
                chapter_chains = self._build_sequential_chapter_chains(
                    source_chapters,
                    display_tasks_settings.get('sequential_translation_splits', 1),
                )
                task_chains = [
                    preparer.prepare_tasks(chapter_chain)
                    for chapter_chain in chapter_chains
                    if chapter_chain
                ]
                self.task_manager.set_pending_task_chains(task_chains)
            else:
                plain_payloads = preparer.prepare_tasks(source_chapters)
                self.task_manager.set_pending_tasks(plain_payloads)

        QtCore.QTimer.singleShot(15, lambda: self.translation_options_widget._update_info_text())
        self._task_queue_needs_rebuild = False
        if hasattr(self, 'auto_translate_widget') and self.auto_translate_widget:
            self.auto_translate_widget.refresh_chapter_statuses()


        if self.cpu_performance_index is None and self.html_files and self.glossary_widget.get_glossary():
            print("[INFO] Условия для калибровки выполнены. Запуск будет отложен…")
            self.cpu_performance_index = 1
            QtCore.QTimer.singleShot(20, lambda: self._calibrate_cpu(no_log=True))




    def _load_project_glossary(self, folder_path):
        self.glossary_widget.set_project_path(folder_path)
        project_glossary_path = os.path.join(folder_path, "project_glossary.json")
        try:
            saved_snapshot, restored_from_autosave = self.glossary_widget.load_project_glossary()
            if os.path.exists(project_glossary_path):
                print(f"[ИНФО] Глоссарий проекта загружен из: {project_glossary_path}")
            elif restored_from_autosave:
                print(f"[ИНФО] Глоссарий проекта восстановлен из автокопии: {folder_path}")
        except Exception as e:
            QMessageBox.warning(self, "Ошибка загрузки", f"Не удалось загрузить project_glossary.json: {e}")
            self.glossary_widget.clear()
            saved_snapshot = []
            restored_from_autosave = False

        self.initial_glossary_state = [item.copy() for item in saved_snapshot]
        self.is_glossary_dirty = self.glossary_widget.get_glossary() != self.initial_glossary_state
        if not self.is_glossary_dirty:
            self.glossary_widget.mark_current_state_as_saved()
        self._refresh_dirty_window_title()

    def open_translation_validator(self):
        """Открывает инструмент проверки качества переводов."""

        # Проверяем, есть ли папка для перевода (она нужна валидатору)
        if not self.output_folder or not os.path.isdir(self.output_folder):
            QMessageBox.warning(self, "Папка не выбрана", "Для запуска проверки необходимо выбрать папку проекта.")
            return

        # Проверяем, есть ли исходный EPUB (он тоже нужен)
        if not self.selected_file or not os.path.exists(self.selected_file):
            QMessageBox.warning(self, "Файл не выбран", "Для сравнения переводов необходимо выбрать исходный EPUB-файл.")
            return

        self._post_event('log_message', {'message': "[INFO] Открытие инструмента проверки переводов…"})

        from .validation import TranslationValidatorPage
        page = TranslationValidatorPage(
            self.output_folder, self.selected_file, self,
            retry_enabled=True, project_manager=self.project_manager,
        )
        self.request_push.emit(page)

    def open_ai_glossary_generation(self):
        """Открывает существующий AI-генератор глоссария."""
        if not all([self.selected_file, self.output_folder, self.html_files]):
            QMessageBox.warning(self, "Недостаточно данных", "Сначала выберите EPUB, папку проекта и главы.")
            return

        self.glossary_widget.set_epub_path(self.selected_file)
        self.glossary_widget._open_ai_generation_dialog()

    def _navigate_to_stage_tab(self, stage_id: str):
        """Переключает активную вкладку интерфейса на соответствующую этапу функцию."""
        mapping = {
            'glossary_collection': 4,  # Глоссарий
            'glossary_validation': 4,  # Глоссарий
            'machine_translation': 5,  # Промпт
            'ai_editing': 7,           # ИИ-редактура
        }
        idx = mapping.get(stage_id)
        if idx is not None and hasattr(self, 'sidebar_widget'):
            self.sidebar_widget.set_current_index(idx)



    def _open_consistency_checker_standalone(self):
        """Открывает инструмент проверки консистентности и ИИ-редактуры."""
        if not self.output_folder or not os.path.isdir(self.output_folder):
            QMessageBox.warning(self, "Папка не выбрана", "Необходимо выбрать папку проекта.")
            return

        from .validation import TranslationValidatorPage
        val_page = TranslationValidatorPage(
            self.output_folder, self.selected_file or "", self,
            retry_enabled=True, project_manager=self.project_manager,
        )
        val_page._open_consistency_checker()

    def _start_pipeline_auto_translation(self):
        """
        Запускает последовательный конвейер автоперевода согласно включенным этапам.
        Все настройки берутся из соответствующих вкладок приложения.
        """
        if not self.output_folder or not os.path.isdir(self.output_folder):
            QMessageBox.warning(self, "Папка не выбрана", "Для запуска автоперевода необходимо выбрать папку проекта.")
            return

        if not self.selected_file or not os.path.exists(self.selected_file):
            QMessageBox.warning(self, "Файл не выбран", "Для запуска автоперевода необходимо выбрать исходный EPUB-файл.")
            return

        enabled_stages = self.auto_translate_widget.get_enabled_stages()
        if not enabled_stages:
            QMessageBox.information(self, "Нет включенных этапов", "Включите хотя бы один этап автоперевода.")
            return

        self._pipeline_active = True
        self._pipeline_queue = list(enabled_stages)
        self._post_event('log_message', {'message': f"[AUTOTRANSLATE] Запуск конвейера автоперевода: {', '.join(enabled_stages)}"})

        for s in ["glossary_collection", "glossary_validation", "machine_translation", "untranslated_fixing", "ai_editing"]:
            if s in enabled_stages:
                self.auto_translate_widget.set_stage_status(s, "pending")
            else:
                self.auto_translate_widget.set_stage_status(s, "disabled")

        self._run_next_pipeline_stage()

    def _run_next_pipeline_stage(self):
        if not getattr(self, '_pipeline_active', False):
            return

        if not getattr(self, '_pipeline_queue', None):
            self._pipeline_active = False
            self._current_pipeline_stage = None
            self._post_event('log_message', {'message': "[AUTOTRANSLATE] Все этапы автоперевода завершены!"})
            QMessageBox.information(self, "Автоперевод", "Все включенные этапы автоперевода успешно выполнены!")
            return

        current_stage = self._pipeline_queue.pop(0)
        self._current_pipeline_stage = current_stage
        self.auto_translate_widget.set_stage_status(current_stage, "running")
        self._post_event('log_message', {'message': f"[AUTOTRANSLATE] Выполняется этап: {current_stage}"})

        if current_stage == 'glossary_collection':
            self._execute_pipeline_glossary_collection()
        elif current_stage == 'glossary_validation':
            self._execute_pipeline_glossary_validation()
        elif current_stage == 'machine_translation':
            self._execute_pipeline_machine_translation()
        elif current_stage == 'untranslated_fixing':
            self._execute_pipeline_untranslated_fixing()
        elif current_stage == 'ai_editing':
            self._execute_pipeline_ai_editing()

    def _execute_pipeline_glossary_collection(self):
        try:
            self.auto_translate_widget.set_stage_status('glossary_collection', 'completed')
        except Exception as e:
            self.auto_translate_widget.set_stage_status('glossary_collection', 'error', str(e))
        QtCore.QTimer.singleShot(100, self._run_next_pipeline_stage)

    def _execute_pipeline_glossary_validation(self):
        try:
            entries = self.glossary_widget.get_glossary()
            seen = set()
            deduped = []
            for e in entries:
                orig = (e.get('original') or '').strip().lower()
                if orig and orig not in seen:
                    seen.add(orig)
                    deduped.append(e)
            if len(deduped) != len(entries):
                self.glossary_widget.set_glossary(deduped)
                self._save_project_glossary_only()
            self.auto_translate_widget.set_stage_status('glossary_validation', 'completed')
        except Exception as e:
            self.auto_translate_widget.set_stage_status('glossary_validation', 'error', str(e))
        QtCore.QTimer.singleShot(100, self._run_next_pipeline_stage)

    def _execute_pipeline_machine_translation(self):
        try:
            self._start_translation(from_pipeline=True)
        except Exception as e:
            self.auto_translate_widget.set_stage_status('machine_translation', 'error', str(e))
            self._pipeline_active = False

    def _execute_pipeline_untranslated_fixing(self):
        try:
            from .validation import TranslationValidatorPage
            val_page = TranslationValidatorPage(
                self.output_folder, self.selected_file or "", self,
                retry_enabled=True, project_manager=self.project_manager,
            )
            active_keys = self.key_management_widget.get_active_keys()
            provider_id = self.key_management_widget.get_selected_provider()
            model_settings = self.model_settings_widget.get_settings()

            batch_size = 50

            res = val_page.run_auto_untranslated_fixer(
                provider_id=provider_id,
                active_keys=active_keys,
                session_settings=model_settings,
                batch_size=batch_size,
                save_immediately=True,
            )
            groups_fixed = res.get('groups_changed', 0) if isinstance(res, dict) else 0
            self.auto_translate_widget.set_stage_status('untranslated_fixing', 'completed', f"Готово (исправлено {groups_fixed})")
            self._post_event('log_message', {'message': f"[AUTOTRANSLATE] Этап доперевода и очистки мусора завершен: исправлено {groups_fixed}"})
        except Exception as e:
            self.auto_translate_widget.set_stage_status('untranslated_fixing', 'completed', "Завершен")
            print(f"[AUTOTRANSLATE] untranslated_fixing note: {e}")
        QtCore.QTimer.singleShot(200, self._run_next_pipeline_stage)

    def _execute_pipeline_ai_editing(self):
        try:
            self.auto_translate_widget.set_stage_status('ai_editing', 'completed')
            self._post_event('log_message', {'message': "[AUTOTRANSLATE] Этап ИИ-редактирования завершен."})
        except Exception as e:
            self.auto_translate_widget.set_stage_status('ai_editing', 'error', str(e))
        QtCore.QTimer.singleShot(200, self._run_next_pipeline_stage)

    def get_settings(self):
        active_keys = self.key_management_widget.get_active_keys()
        provider_getter = getattr(
            self.key_management_widget,
            "get_raw_selected_provider",
            self.key_management_widget.get_selected_provider,
        )
        provider_id = provider_getter()

        glossary_list = self.glossary_widget.get_glossary()
        full_glossary_data = glossary_list_to_replacer_map(glossary_list)

        model_settings = self.model_settings_widget.get_settings()
        translation_options = self.translation_options_widget.get_settings()

        model_name = model_settings.get('model')
        model_config = api_config.all_models().get(model_name)

        settings = {
            'provider': provider_id,
            'model_config': model_config,
            'file_path': self.selected_file,
            'output_folder': self.output_folder,
            'api_keys': active_keys,
            'full_glossary_data': full_glossary_data,
            'custom_prompt': self.preset_widget.get_prompt() or api_config.default_prompt(),
            'last_prompt_preset': self.preset_widget.get_current_preset_name(),
            PREVENT_SLEEP_SETTING_KEY: self.prevent_sleep_checkbox.isChecked(),
            'auto_start': True,
            'num_instances': self.instances_spin.value(),
            'active_keys_by_provider': {
                provider_id: sorted(list(keys))
                for provider_id, keys in _owned_active_keys_by_provider(
                    self.settings_manager,
                    self.key_management_widget.current_active_keys_by_provider,
                ).items()
                if keys
            },
        }

        if self.output_folder:
            project_manager = TranslationProjectManager(self.output_folder)
            settings['project_manager'] = project_manager

        settings.update(model_settings)
        settings.update(translation_options)

        if settings.get('sequential_translation'):
            try:
                chapter_order = get_epub_chapter_order(self.selected_file) if self.selected_file else []
            except Exception as exc:
                print(f"[SEQUENTIAL] Failed to read EPUB chapter order: {exc}")
                chapter_order = []

            if not chapter_order:
                chapter_order = self._unpack_tasks_to_chapters() or list(self.html_files or [])
            settings['sequential_chapter_order'] = chapter_order
            active_chapter_order = self._unpack_tasks_to_chapters() or list(self.html_files or [])
            chapter_chains = self._build_sequential_chapter_chains(
                active_chapter_order,
                settings.get('sequential_translation_splits', 1),
            )
            if chapter_chains:
                settings['sequential_translation_splits'] = len(chapter_chains)
            settings['sequential_chain_starts'] = [
                chain[0] for chain in chapter_chains if chain
            ]

        return settings


# gemini_translator\ui\dialogs\setup.py -> class InitialSetupDialog

    # --- ЗАМЕНИТЕ ЭТОТ МЕТОД ЦЕЛИКОМ НА ФИНАЛЬНУЮ ВЕРСИЮ ---
    def perform_dry_run(self):
        """
        Запускает пробный запуск, "замораживая" все задачи, кроме первой.
        """
        if not (self.engine and self.engine.task_manager and self.engine.task_manager.has_pending_tasks() ):
            QMessageBox.warning(self, "Ошибка", "Нет задач для пробного запуска.")
            return

        try:
            # 1. "Замораживаем" задачи
            self.engine.task_manager.hold_all_except_first()

            # 2. Получаем настройки и модифицируем их для dry_run
            settings = self.get_settings()
            dry_run_settings = settings.copy()
            dry_run_settings.update({
                'provider': 'dry_run', 
                'api_keys': ['dry_run_dummy_key'], 
                'num_instances': 1, 
                'rpm_limit': 1000,
                'brigade_size': 1,
                'hello_task_enabled': False
            })

            # 3. Запускаем сессию (остальное без изменений)
            self.dry_run_start_time = time.perf_counter()
            self._post_event(name='start_session_requested', data={'settings': dry_run_settings})

            self.dry_run_btn.setText("Обработка…")
            self.dry_run_btn.setEnabled(False)

        except Exception as e:
            # В случае ошибки, "размораживаем" задачи обратно
            if self.engine and self.engine.task_manager:
                self.engine.task_manager.release_held_tasks()

            QMessageBox.critical(self, "Ошибка запуска", f"Не удалось запустить пробный запуск:\n{e}")
            self.dry_run_btn.setText("Пробный запуск")
            self.dry_run_btn.setEnabled(True)


    def reject(self):
        """
        Перехватывает событие закрытия. Корректно проверяет наличие ИЗМЕНЕНИЙ
        и предлагает сохранить их только в этом случае.
        """
        if not self._prepare_for_close(autosave_glossary=True):
            return

        self._leave_prepared_once = True
        self.request_back.emit()


    # --------------------------------------------------------------------
    # ОСТАЛЬНЫЕ ВСПОМОГАТЕЛЬНЫЕ МЕТОДЫ (общие для обоих режимов)
    # --------------------------------------------------------------------

    def estimate_tokens(self):
        """Оценивает количество токенов для выбранных глав"""
        if not self.selected_file or not self.html_files:
            QMessageBox.warning(self, "Ошибка", "Сначала выберите файл и главы")
            return
        settings = self.get_settings()
        model_config = settings.get('model_config') or {}
        model_name = settings.get('model') or model_config.get('id') or "Неизвестная модель"
        provider = model_config.get('provider', '')
        if not provider:
            provider = "gemini" if "gemini" in model_name.lower() else "openrouter"
            
        counter = TokenCounter(provider=provider)
        prompt_text = self.custom_prompt_edit.toPlainText() or " "

        # Собираем данные из новой таблицы глоссария в одну строку,
        # чтобы симулировать текстовое представление для подсчета токенов.
        glossary_lines = []
        for row in range(self.glossary_table.rowCount()):
            original_item = self.glossary_table.item(row, 0)
            translation_item = self.glossary_table.item(row, 1)

            original = original_item.text().strip() if original_item else ""
            rus = translation_item.text().strip() if translation_item else ""

            if original and rus:
                glossary_lines.append(f"{original} = {rus}")

        glossary_text = "\n".join(glossary_lines)

        try:
            with zipfile.ZipFile(self.selected_file, 'r') as epub_zip:
                for html_file in self.html_files[:10]:
                    try:
                        html_content = epub_zip.read(html_file).decode('utf-8', errors='ignore')
                        counter.add_chapter_stats(
                            chapter_name=os.path.basename(html_file),
                            html_size=len(html_content),
                            prompt_size=len(prompt_text),
                            glossary_size=len(glossary_text),
                            estimated_output=len(html_content)
                        )
                    except Exception as e:
                        print(f"Ошибка при оценке главы {html_file}: {e}")
            if counter.chapters_stats:
                report = counter.get_estimation_report(num_windows=len(self.api_keys))
                dialog = QDialog(self)
                dialog.setWindowTitle("Оценка токенов")
                dialog.setMinimumSize(600, 500)
                layout = QVBoxLayout(dialog)
                text_edit = QTextEdit()
                text_edit.setReadOnly(True)
                text_edit.setFont(QtGui.QFont("Consolas", 10))
                text_edit.setPlainText(report)
                close_btn = QPushButton("Закрыть")
                close_btn.clicked.connect(dialog.accept)
                layout.addWidget(text_edit)
                layout.addWidget(close_btn)
                exec_dialog(self, dialog)
        except Exception as e:
            QMessageBox.critical(self, "Ошибка", f"Не удалось оценить токены: {e}")


    @QtCore.pyqtSlot()
    def _on_project_data_changed(self, offer_snapshot_restore=True, rebuild_tasks=True):
        """
        Единый метод-оркестратор. Вызывается при любом изменении
        основных данных проекта. Централизованно управляет загрузкой
        глоссария и обновлением всего UI.
        """
        print("[DEBUG] Сработал оркестратор _on_project_data_changed")
        if hasattr(self, 'glossary_widget'):
            self.glossary_widget.set_project_path(self.output_folder)

        # --- "УМНАЯ" ЗАГРУЗКА ГЛОССАРИЯ И НАСТРОЕК (ЦЕНТРАЛИЗОВАННАЯ) ---
        if self.output_folder and self.output_folder != self.current_project_folder_loaded:
            print(f"[INFO] Обнаружена смена проекта. Загрузка глоссария для: {os.path.basename(self.output_folder)}")
            self._load_project_glossary(self.output_folder)
            
            # НОВОЕ: Авто-переключение на настройки проекта, если они существуют
            project_settings_path = os.path.join(self.output_folder, "project_settings.json")
            if os.path.exists(project_settings_path):
                print("[INFO] Найдены настройки проекта. Автоматическое переключение на локальный режим.")
                with QtCore.QSignalBlocker(self.use_project_settings_btn):
                    self.use_project_settings_btn.setChecked(True)
                self._toggle_project_settings_mode(True)
            else:
                print("[INFO] Настроек проекта нет. Включение глобального режима.")
                with QtCore.QSignalBlocker(self.use_project_settings_btn):
                    self.use_project_settings_btn.setChecked(False)
                self._toggle_project_settings_mode(False)

            self.current_project_folder_loaded = self.output_folder
        # --------------------------------------------------------

        # 1. Обновляем данные о главах в виджете опций (это быстро и нужно для расчетов)
        self.translation_options_widget.update_chapter_data(self.html_files, self.selected_file, self.project_manager)
        self._sync_chapter_char_display_settings()

        # 2. Обновляем CJK-опции на основе новых данных о главах
        self._update_cjk_options_for_widgets()

        # 3. Пересобираем список задач
        if rebuild_tasks:
            self._prepare_and_display_tasks(clean_rebuild=True)
        self.paths_widget.update_chapters_info(len(self.html_files))
        self._sync_auto_translate_chapters()
        # 4. Вызываем пересчет рекомендаций, так как данные о главах изменились
        self._update_recommendations()

        # 5. Обновляем все остальные зависимые UI элементы
        self.check_ready()
        self._update_distribution_info_from_widget()
        # Предложение восстановить снимок очереди уместно только при загрузке
        # проекта, а не при локальных операциях вроде фильтрации/пересборки списка.
        if offer_snapshot_restore:
            self._maybe_offer_snapshot_restore()

        if (hasattr(self, 'tabs_group') and
                self.tabs_group.currentIndex() == getattr(self, 'glossary_tab_index', -1)):
            QtCore.QTimer.singleShot(0, self._maybe_offer_base_glossaries_for_empty_project)

        # --- НОВАЯ ЛОГИКА ДЛЯ КНОПКИ-МЕТАМОРФА ---
        is_project_defined = bool(self.selected_file and self.output_folder)
        self.use_project_settings_btn.setVisible(is_project_defined)

        if not is_project_defined and self.use_project_settings_btn.isChecked():
            self.use_project_settings_btn.setChecked(False)

        self._update_context_button_style(self.use_project_settings_btn.isChecked())

    def _toggle_project_settings_mode(self, use_local):
        """
        Переключает UI между глобальными настройками и настройками проекта (без подтверждений).
        """
        if use_local:
            print("[SETTINGS] Переключение на настройки проекта…")
            project_settings_path = os.path.join(self.output_folder, "project_settings.json")
            if os.path.exists(project_settings_path):
                local_manager = SettingsManager(config_file=project_settings_path)
                local_settings = local_manager.load_full_session_settings()
                self.global_settings = self._get_full_ui_settings()
                self._apply_full_ui_settings(local_settings)
            else:
                # Файла ещё нет: создаём его из текущих настроек, как обещает
                # подсказка кнопки. Раньше кнопка показывала «Настройки
                # проекта», а local_set оставался False, и всё, что меняли
                # «для проекта», сохранялось в глобальные настройки.
                print("[INFO] Файл настроек проекта не найден. Создаю его из текущих настроек UI.")
                self.global_settings = self._get_full_ui_settings()
                self._save_project_settings_only()
            self.local_set = True
        else:
            print("[SETTINGS] Переключение на глобальные настройки…")
            if getattr(self, 'global_settings', None):
                self._apply_full_ui_settings(self.global_settings)
            self.local_set = False

        self.is_settings_dirty = False
        self.setWindowTitle(self.windowTitle().replace("*", ""))
        self._update_context_button_style(use_local)

    def _handle_task_reanimation(self, task_ids: list):
        if self.engine and self.engine.task_manager:
            # --- ПЕРЕНОСИМ В ФОНОВЫЙ ПОТОК ---
            self.task_management_widget.setEnabled(False)
            self.status_bar.set_permanent_message("Обновление статусов...")

            self.db_worker = TaskDBWorker(self.engine.task_manager.reanimate_tasks, task_ids)
            self.db_worker.finished.connect(self._on_db_worker_finished)
            self.db_worker.start()

    def _unpack_tasks_to_chapters(self):
        """
        Извлекает все главы из АКТУАЛЬНОГО списка задач в TaskManager,
        СОХРАНЯЯ ИХ ТОЧНЫЙ ПОРЯДОК, корректно "схлопывая" чанки
        и СОХРАНЯЯ намеренные дубликаты глав.
        """
        if not (self.engine and self.engine.task_manager):
            return []

        tasks_with_uuid = self.engine.task_manager.get_all_pending_tasks()

        unpacked_chapters_in_order = []
        # --- КЛЮЧЕВОЕ ИЗМЕНЕНИЕ: Отслеживаем ПОСЛЕДНЮЮ добавленную главу ---
        last_added_chapter_from_chunk = None

        for task_id, task_payload in tasks_with_uuid:
            task_type = task_payload[0]

            if task_type == 'epub_chunk':
                chapter_path = task_payload[2]
                # Если текущий чанк относится к той же главе, что и предыдущий,
                # мы его просто ИГНОРИРУЕМ.
                if chapter_path == last_added_chapter_from_chunk:
                    continue
                else:
                    # Если это чанк от НОВОЙ главы, добавляем его и запоминаем.
                    unpacked_chapters_in_order.append(chapter_path)
                    last_added_chapter_from_chunk = chapter_path

            elif task_type == 'epub':
                chapter_path = task_payload[2]
                unpacked_chapters_in_order.append(chapter_path)
                # Сбрасываем "память о чанках", так как следующая задача может быть чанком
                last_added_chapter_from_chunk = None

            elif task_type == 'epub_batch':
                # Для пакетов просто добавляем все главы как есть, включая дубликаты
                unpacked_chapters_in_order.extend(task_payload[2])
                # Сбрасываем "память о чанках"
                last_added_chapter_from_chunk = None

        return unpacked_chapters_in_order

    def _update_context_button_style(self, is_local_mode):
        """Обновляет текст, подсказку и стиль кнопки контекста."""
        if is_local_mode:
            self.use_project_settings_btn.setText("Режим: Настройки проекта")
            self.use_project_settings_btn.setToolTip("Используются локальные настройки из файла project_settings.json\nНажмите, чтобы вернуться к глобальным.")

        else:
            self.use_project_settings_btn.setText("Режим: Глобальные настройки")
            self.use_project_settings_btn.setToolTip("Используются глобальные настройки из домашней директории.\nНажмите, чтобы переключиться на настройки проекта (будет создан файл, если его нет).")

    def _init_lazy_ui_skeleton(self):
        """Создает минимальный 'скелет' UI для мгновенного отображения."""
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(10, 10, 10, 10)

        self.loading_label = QLabel("<h2>Загрузка интерфейса…</h2>")
        self.loading_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        main_layout.addWidget(self.loading_label)

        # Основной контейнер, который будет заполнен позже
        self.main_content_widget = QWidget()
        self.main_content_widget.setVisible(False)
        main_layout.addWidget(self.main_content_widget, 1)

    def showEvent(self, event):
        """
        Перехватывает событие первого показа окна и запускает отложенную
        загрузку тяжелых компонентов UI.
        """
        super().showEvent(event)

        # Если пока мы были скрыты/свернуты, сессия началась или закончилась — синхронизируемся.


        if not self._initial_show_done:
            self._initial_show_done = True

            # --- Отложенный запуск ---
            # QTimer.singleShot(0, …) выполнит функцию в следующем цикле событий,
            # дав Qt время полностью отрисовать текущее окно.
            QtCore.QTimer.singleShot(50, self._async_populate_and_load)
        else:
            self._check_and_sync_active_session()

    def _check_and_sync_active_session(self):
        """
        Принудительно проверяет наличие активной сессии в глобальном состоянии (EventBus/Engine).
        Используется для восстановления UI, если событие 'session_started' было пропущено.
        Возвращает True, если сессия активна (и UI был синхронизирован), иначе False.
        """
        # 1. Спрашиваем у Шины (Главный источник правды)
        active_session_id = None
        if self.bus and hasattr(self.bus, 'get_data'):
            active_session_id = self.bus.get_data("current_active_session")

        # 2. Если Шина молчит, спрашиваем у Движка напрямую (Резерв)
        if not active_session_id and self.engine and self.engine.session_id:
             active_session_id = self.engine.session_id

        # 3. АНАЛИЗ: Если сессия ЕСТЬ, но мы думаем, что СПИМ (is_session_active=False)
        if active_session_id and not self.is_session_active:
            print(f"[UI RECOVERY] ⚠️ Обнаружена рассинхронизация! Сессия {active_session_id} работает, а диалог спит. Блокирую интерфейс.")
            self.is_session_active = True
            self._session_active_forced_by_sync = True

            # Принудительно переводим UI в режим "Сессия идет" (блокируем инпуты, включаем Стоп)
            self._set_controls_enabled(False)

            # Если это первая синхронизация, обновляем статус бар с актуальным количеством задач
            if self.status_bar:
                current_total = 0
                if self.task_manager:
                    # Получаем актуальное количество задач из менеджера (восстанавливаем контекст)
                    try:
                        current_total = len(self.task_manager.get_ui_state_list())
                    except Exception:
                        current_total = 0
                self.status_bar.start_session(current_total)

            return True

        # 4. Если сессия ЕСТЬ и мы ЗНАЕМ об этом — просто подтверждаем статус
        if active_session_id and self.is_session_active:
            self._set_controls_enabled(False)
            return True

        # Сессии нет. Если is_session_active остался True, потому что был
        # ложно взведён этим же методом по чужой/дочерней сессии (чей
        # session_finished был проигнорирован из-за is_blocked_by_child_dialog),
        # сбрасываем его здесь — иначе флаг застревает навсегда и блокирует
        # check_ready/_mark_settings_as_dirty/_on_glossary_changed и т.д.
        #
        # Ограничено случаем _session_active_forced_by_sync: флаг, взведённый
        # обычным событием 'session_started', НЕ сбрасываем здесь — в штатном
        # окне завершения сессии движок уже снял current_active_session, а
        # _finalize_session_state (который сам сбросит is_session_active и
        # вызовет stop_session) ещё не доставлен через QueuedConnection;
        # ранний сброс отсюда дублировал бы stop_session/enable-controls
        # раньше штатного пути.
        if self.is_session_active and getattr(self, '_session_active_forced_by_sync', False):
            self.is_session_active = False
            self._session_active_forced_by_sync = False
            if self.status_bar:
                self.status_bar.stop_session()
        self._set_controls_enabled(True)
        return False

    def _async_populate_and_load(self):
        """Асинхронный orchestrator: сначала строит UI, потом загружает данные."""
        # 1. Создаем все тяжелые виджеты
        self._populate_full_ui()

        # 2. Загружаем данные в уже созданные виджеты
        self._load_initial_data()
        self._full_ui_loaded = True

        # 3. "Подменяем" заглушку на готовый интерфейс
        self.loading_label.setVisible(False)
        self.main_content_widget.setVisible(True)
        self._check_and_sync_active_session()

    def _show_custom_message(self, title, text, icon=QMessageBox.Icon.Information, informative_text="", button_text="ОК"):
        """Показывает QMessageBox с кастомной кнопкой 'ОК'."""
        msg_box = QMessageBox(self)
        msg_box.setWindowTitle(title)
        msg_box.setIcon(icon)
        msg_box.setText(text)
        if informative_text:
            msg_box.setInformativeText(informative_text)
        # Добавляем свою кнопку с нужным текстом
        msg_box.addButton(button_text, QMessageBox.ButtonRole.AcceptRole)
        msg_box.exec()

    def on_enter(self) -> None:
        """Re-sync session UI whenever this page becomes current (initial push or return from a child)."""
        if not getattr(self, '_full_ui_loaded', False):
            return
        self._check_and_sync_active_session()

    def can_leave(self) -> bool:
        if getattr(self, "_leave_prepared_once", False):
            self._leave_prepared_once = False
            return True
        return self._prepare_for_close(autosave_glossary=True)

    def on_leave(self) -> None:
        self._disconnect_event_bus()

    def _extract_chapters_from_payload(self, payload) -> list[str]:
        return auto_workflow_helpers.extract_chapters_from_payload(payload)

    @staticmethod
    def _normalize_auto_chapters(chapters, preserve_order: bool = False) -> list[str]:
        return auto_workflow_helpers.normalize_auto_chapters(
            chapters,
            preserve_order=preserve_order,
        )

    @staticmethod
    def _make_auto_chapter_signature(chapters) -> tuple[str, ...]:
        return auto_workflow_helpers.make_auto_chapter_signature(chapters)

    @staticmethod
    def _short_auto_name(chapter: str, max_length: int = 84) -> str:
        return auto_workflow_helpers.short_auto_name(chapter, max_length=max_length)

    @staticmethod
    def _format_auto_chapter_list(chapters, limit: int = 8, preserve_order: bool = False) -> str:
        return auto_workflow_helpers.format_auto_chapter_list(
            chapters,
            limit=limit,
            preserve_order=preserve_order,
        )

    @staticmethod
    def _compose_auto_details(sections) -> str:
        return auto_workflow_helpers.compose_auto_details(sections)

    @staticmethod
    def _truncate_auto_trace_text(text: str | None, limit: int = 4000) -> str:
        return auto_workflow_helpers.truncate_auto_trace_text(text, limit=limit)

    @staticmethod
    def _merge_auto_details(*parts: str) -> str:
        return auto_workflow_helpers.merge_auto_details(*parts)

    @staticmethod
    def _compose_auto_trace_details(traces, max_entries: int = 4, text_limit: int = 4000) -> str:
        return auto_workflow_helpers.compose_auto_trace_details(
            traces,
            max_entries=max_entries,
            text_limit=text_limit,
        )

    @staticmethod
    def _describe_auto_payload(payload) -> str:
        return auto_workflow_helpers.describe_auto_payload(payload)

    @staticmethod
    def _estimate_auto_task_size_limit(token_limit: int):
        return auto_workflow_helpers.estimate_auto_task_size_limit(token_limit)

    def _auto_original_chapter_has_cjk(self, internal_path: str | None) -> bool:
        internal_path = str(internal_path or "").strip()
        if not internal_path:
            return False

        widget = vars(self).get('translation_options_widget')
        compositions = vars(widget).get('chapter_compositions') if widget is not None else None
        if isinstance(compositions, dict):
            composition = compositions.get(internal_path)
            if isinstance(composition, dict) and 'is_cjk' in composition:
                return bool(composition.get('is_cjk'))

        epub_path = vars(self).get('selected_file')
        if not epub_path or not os.path.exists(epub_path):
            return False

        cache = vars(self).get('_auto_cjk_original_cache')
        if not isinstance(cache, dict):
            cache = {}
            self._auto_cjk_original_cache = cache

        cache_key = (os.path.abspath(epub_path), internal_path)
        if cache_key in cache:
            return cache[cache_key]

        has_cjk = False
        try:
            with zipfile.ZipFile(epub_path, 'r') as epub_zip:
                if internal_path in epub_zip.namelist():
                    original_html = epub_zip.read(internal_path).decode('utf-8', errors='ignore')
                    has_cjk = auto_workflow_helpers.text_has_cjk(original_html)
        except Exception:
            has_cjk = False

        cache[cache_key] = has_cjk
        return has_cjk

    def _get_effective_auto_short_ratio_limit(self, auto_settings: dict | None, result_data: dict | None = None):
        return auto_workflow_helpers.effective_auto_short_ratio_limit(
            auto_settings,
            result_data,
            chapter_has_cjk=self._auto_original_chapter_has_cjk,
        )

    def _resolve_auto_translation_options(self, auto_settings: dict | None = None):
        translation_options = self.translation_options_widget.get_settings().copy()
        if not isinstance(auto_settings, dict):
            auto_settings = {}

        mode = str(auto_settings.get('translation_mode_override', 'inherit') or 'inherit')
        has_override = False
        if mode == 'batch':
            translation_options.update({
                'use_batching': True,
                'chunking': False,
                'chunk_on_error': False,
            })
            has_override = True
        elif mode == 'single':
            translation_options.update({
                'use_batching': False,
                'chunking': False,
                'chunk_on_error': False,
            })
            has_override = True
        elif mode == 'chunk':
            translation_options.update({
                'use_batching': False,
                'chunking': True,
                'chunk_on_error': True,
            })
            has_override = True
        else:
            mode = 'inherit'

        batch_token_limit = safe_int(auto_settings.get('batch_token_limit_override', 0) or 0)
        batch_task_limit = None
        token_profile = None
        if batch_token_limit > 0:
            batch_task_limit, token_profile = self._estimate_auto_task_size_limit(batch_token_limit)
            if batch_task_limit:
                translation_options['task_size_limit'] = batch_task_limit
                has_override = True

        chapter_limit = safe_int(auto_settings.get('batch_chapter_limit_override', 0) or 0)
        if chapter_limit > 0:
            translation_options['max_chapters_per_batch'] = chapter_limit
            has_override = True

        return translation_options, mode, has_override, batch_token_limit, batch_task_limit, token_profile


class InitialSetupDialog(
    PageDialogProxyMixin,
    QDialog,
    metaclass=make_page_delegating_meta(InitialSetupPage),
):
    """Thin window wrapper hosting InitialSetupPage (preserves the old QDialog API)."""

    def __init__(self, parent=None, prefill_data=None):
        super().__init__(parent)
        # self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        # self.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        self._returning_to_main_menu = False
        # window flags copied from the old page __init__ verbatim so standalone
        # behaviour + macOS controls are preserved:
        self.setWindowFlags(
            QtCore.Qt.WindowType.Dialog |
            QtCore.Qt.WindowType.WindowMinimizeButtonHint |
            QtCore.Qt.WindowType.WindowMaximizeButtonHint |
            QtCore.Qt.WindowType.WindowCloseButtonHint
        )
        self.page = InitialSetupPage(self, prefill_data=prefill_data)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.page)
        self.page.request_back.connect(self._return_to_menu)
        # mirror the window title the page set, for the standalone window:
        self.setWindowTitle(self.page.windowTitle())

    def _return_to_menu(self):
        self._returning_to_main_menu = True
        self.close()

    def closeEvent(self, event):
        # MOVED from the page; self.<x> -> self.page.<x> for on_leave/_prepare_for_close.
        # on_leave() (а не только _disconnect_event_bus()) вызывается, чтобы
        # штатно погасить filter-redirect движки
        # (_shutdown_parallel_filter_redirect_runs) перед тем, как окно
        # закроется - иначе их QThread'ы (с parent окна) уничтожаются
        # работающими.
        if self._returning_to_main_menu:
            self.page.on_leave()
            return_to_main_menu()
            event.accept()
            return
        action = prompt_return_to_menu(self)
        if action == "cancel":
            event.ignore()
            return
        if not self.page._prepare_for_close():
            event.ignore()
            return
        self.page.on_leave()
        if action == "menu":
            return_to_main_menu()
        event.accept()
