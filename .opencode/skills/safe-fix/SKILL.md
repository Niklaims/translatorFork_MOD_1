---
name: Safe Fix
description: Безопасное исправление дефектов translatorFork_MOD — минимальные правки, восстановление потерянных фиксов из git, защита WIP, обязательная проверка тестами и ruff.
---

# Безопасное исправление translatorFork_MOD

Используй этот навык, когда нужно «исправить» найденные аудитом проблемы в этом проекте.

## 1. Правила безопасности

- Сначала `git diff -- <file>` и `git status --short`: не затирай незакоммиченные
  WIP-правки пользователя. Если правка в том же месте — адаптируйся, а не переписывай файл.
- Не делай `git commit` / `git reset` / `git checkout -- .` без отдельной просьбы.
- Правки минимальные, в стиле окружающего кода; не рефакторить попутно.
- Восстановление потерянного фикса: источник истины — коммит из истории, например
  `git show ece8dee -- gemini_translator/ui/dialogs/setup.py`. Восстанавливай ровно
  необходимое, проверяя контекст текущего кода.
- Не удаляй тесты молча: устаревший тест либо переписывай под актуальный API,
  либо удаляй с комментарием, объясняющим причину и какой тест покрывает сценарий.

## 2. Окружение и команды

- Интерпретатор: **`py`** (не `python` — это заглушка WindowsApps).
- PowerShell:
  ```powershell
  $env:PYTHONIOENCODING='utf-8'; $env:QT_QPA_PLATFORM='offscreen'; $env:GT_DISABLE_LOCAL_MODEL_DISCOVERY='1'
  ```
- Проверка после каждой правки:
  ```powershell
  py -m pytest <затронутые тесты> -q
  py -m ruff check <изменённые файлы> --output-format concise
  ```
- В конце — широкий прогон затронутой подсистемы (для EPUB: `test_*epub*`,
  `test_*chunk*`, `test_*setup*`, `test_*translation_engine*`, `test_*worker*`).

## 3. Проектные грабли (проверены на практике)

- Qt-объекты в тестовых харнессах создаются через `__new__` без `__init__`:
  `getattr`/`hasattr` на них бросают `RuntimeError`. Для чтения атрибутов используй
  `vars(obj).get(name, default)` или существующий `_instance_attr(obj, name, default=...)`
  в `setup.py`. Доступ к `self.__dict__` тоже безопаснее.
- `TranslationEngine._is_mcp_session()` читает `self.session_settings`, который
  выставляется в `apply_and_start_session` до проверки `context_length`; гейт
  `context_length`/`max_output_tokens` не применяется к MCP-сессиям и к
  `session_kind == 'glossary_generation'` (чанкинг там не используется).
- `epub_json.json_model_to_epub`: писать атомарно (temp-файл в том же каталоге +
  `os.replace`), при fallback кодировки главы на UTF-8 переписывать `encoding=...`
  в XML-декларации `prefix_html`, клэмпить `date_time` для `ZipInfo` (год >= 1980).
- `chunk_assembler.run_final_assembly_check`: ключ набора чанков обязан включать
  `epub_path` (payload[1]), иначе комплекты разных книг смешиваются.
- `AutoTranslateWidget` после редизайна `112d112` — алиас
  `AutoTranslatePipelineWidget`; сводка этапа — `StageCardWidget.update_stage_summary`,
  старых полей `batch_tokens_spin`/`translation_summary_label` нет.
- Авто-глоссарий-диалог в `setup.py` удалён; не возвращай удалённые методы ради
  старых тестов — обновляй тесты под текущую архитектуру.
- Не трогай `tests/test_chunk_content_compression.py::test_storage_is_zstd_compressed`
  как «дефект кода» при отсутствии пакета `zstandard` в окружении.

## 4. Завершение

- Прогони итоговый набор тестов и ruff, зафиксируй числа passed/failed.
- В ответе перечисли: что исправлено (файл + суть), какие тесты/проверки запускались
  и результат, что осталось и почему.
