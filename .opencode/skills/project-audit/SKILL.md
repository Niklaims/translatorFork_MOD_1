---
name: Project Audit
description: Аудит проекта translatorFork_MOD — статический анализ, поиск регрессий, мёртвого кода и устаревших тестов, с защитой незакоммиченных WIP-правок.
---

# Аудит проекта translatorFork_MOD

Используй этот навык, когда просят «проверь», «аудит», «найди баги/регрессии/мёртвый код»
в `translatorFork_MOD`. Аудит по умолчанию read-only: ничего не меняй без явной просьбы.

## 1. Зафиксируй состояние рабочего дерева (WIP)

Windows PowerShell:

```powershell
$env:PYTHONIOENCODING='utf-8'
git status --short
git log --oneline -10
```

- Отдели **свои** изменения от пользовательских. Незакоммиченные файлы пользователя
  (`gemini_translator/ui/dialogs/epub.py`, `setup.py`, `widgets/common_widgets.py`,
  `project_actions_widget.py`, `utils/epub_tools.py`, соответствующие тесты и новые ассеты)
  не трогай и не перезаписывай.
- Перед выводами о регрессиях смотри историю: `git log -p -- <file>` и
  `git show <commit> -- <file>`. Потерянные фиксы из прошлых коммитов — частая находка.

## 2. Среда

- В PowerShell `python` — заглушка WindowsApps. Рабочий интерпретатор: **`py`** (Python 3.14).
- Для читаемого вывода: `$env:PYTHONIOENCODING='utf-8'`.
- Для Qt-тестов: `$env:QT_QPA_PLATFORM='offscreen'`,
  `$env:GT_DISABLE_LOCAL_MODEL_DISCOVERY='1'`.

## 3. Статические проверки

```powershell
# Версия/правила из pyproject.toml (select E4,E7,E9,F; ignore E501)
py -m ruff check gemini_translator tests --output-format concise

# Только runtime-safety правила, как в tools/run_checks.py
py -m ruff check . --select F821,F822,F823,F601,F602,F631,F632,E9

# Мёртвый код (vulture установлен)
py -m vulture gemini_translator --min-confidence 80

# Проверки проекта (release metadata + ruff runtime safety + pytest)
py tools/run_checks.py --skip-tests
```

Приоритеты в отчёте:
1. Реальные дефекты поведения: смешивание данных, неатомарная запись, неверные
   кодировки/таймстампы, потерянные фиксы, гонки, падения на краевых данных.
2. Регрессии относительно недавних коммитов/редизайнов.
3. Устаревшие тесты, ссылающиеся на удалённые API.
4. Мёртвый код и ошибки ruff (F401/F811/F541/E722/F841), стилевые E701/E702 — отдельно,
   не смешивать с дефектами.
5. Отличия среды от дефекта кода (например, отсутствие опционального пакета `zstandard` —
   это не баг кода).

## 4. Запуск тестов

Фокусный прогон всегда с env-переменными и `py -m pytest`:

```powershell
$env:PYTHONIOENCODING='utf-8'; $env:QT_QPA_PLATFORM='offscreen'; $env:GT_DISABLE_LOCAL_MODEL_DISCOVERY='1'
py -m pytest tests/test_epub_json_pipeline.py tests/test_epub_previous_batch_prepend_selection.py -q
```

- Ищи тесты по имени модуля: `Get-ChildItem tests -Filter "*<слово>*"`.
- Сравнивай результат до/после; падение без прогона не диагностируй.
- Широкий EPUB-набор: файлы `tests/test_*epub*`, `test_*chunk*`, `test_*setup*`,
  `test_*translation_engine*`, `test_*worker*`.

## 5. Формат отчёта

Сгруппируй находки по серьёзности (Critical / High / Medium / Low / Стиль).
Для каждой: `путь:строка`, суть, доказательство (код/лог/тест), предлагаемое исправление.
В конце — список проверенных команд и их результатов. Не утверждай «проходит»,
если тест/проверка не запускались.
