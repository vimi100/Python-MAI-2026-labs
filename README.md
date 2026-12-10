# Лабораторная работа 1: приём работ и расширяемые анализаторы

**Траектория: Python Core.** Выполнены этапы А и Б, основной вариант и углубление Core: внешний анализатор через entry points, типизированный декоратор времени. Python 3.12+, стандартная библиотека во время работы и тестирования. 

## Быстрый запуск

Распакуйте архив, откройте терминал в папке `lab1`.

Linux / macOS:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
python -m pip install ./examples/declaration_plugin
python -m unittest discover -s tests -v
lab-school import data/submissions.jsonl
```

Windows PowerShell (активация окружения не требуется):

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\python.exe -m pip install ./examples/declaration_plugin
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m lab_school import data/submissions.jsonl
```

В поставке есть готовые универсальные wheels. Для установки без сети замените две команды установки на:

```bash
python -m pip install --no-index --find-links dist mai-lab-school mai-declaration-plugin
```

Ожидается **27 успешных тестов**, включая 2 интеграционных теста установленного плагина. Без установки плагина эти 2 теста явно пропускаются; остальные 25 выполняются. Для основной библиотеки внешних runtime-зависимостей нет. Для сборки из исходников нужны setuptools ≥ 68 и wheel; обычный pip получает их в build isolation, готовые wheels этого не требуют.

## CLI и защита

Успешный импорт:

```bash
python -m lab_school import data/submissions.jsonl
```

Результат: 12 `accepted`, пустые `duplicate` и `errors`, код выхода 0.

Повтор, конфликт и ошибки формата в рамках одного процесса:

```bash
python -m lab_school import data/submissions.jsonl data/invalid_submissions.jsonl
```

Результат: 12 принятых сдач, `duplicate = ["sub-001"]`, 18 ошибок. Первая ошибка — `conflict` в строке 2 второго файла. Код выхода 1 ожидаем: хорошие строки обработаны. Пустая строка считается повреждённой JSON-записью и сохраняет свой физический номер в отчёте.

```bash
python -m lab_school analyze data/submissions.jsonl --assignments data/assignments.json
python -m lab_school analyze data/submissions.jsonl --assignments data/assignments.json --analyzer template
python -m lab_school analyze data/submissions.jsonl --assignments data/assignments.json --plugins
python scripts/defense.py
python scripts/benchmark.py
```

Обычный анализ выдаёт 24 отчёта; с установленным плагином и `--plugins` — 36. `--analyzer` можно повторять. `scripts/defense.py` в одном процессе показывает успешный приём, дубликат, конфликт, сохранение единственной исходной записи и подключение третьего анализатора. Для этой демонстрации заранее установите плагин.

CLI пишет один JSON в stdout. Фатальные ошибки конфигурации/файла идут в stderr. Коды выхода: 0 — успех; 1 — ошибки отдельных записей/анализа; 2 — фатальная ошибка (включая аргументы CLI). Репозиторий живёт в одном процессе: два отдельных запуска CLI не разделяют состояние.

## Устройство проекта

| Модуль | Ответственность |
|---|---|
| `models.py` | frozen dataclass, строки и вложенные immutable-модели, tuple вместо list |
| `parsing.py` | строгий JSON, схема сдачи и заданий, timestamp и AI-декларация |
| `repository.py`, `intake.py` | Protocol хранилища, in-memory реализация, duplicate/conflict |
| `sources.py`, `importing.py` | общий контракт источника, JSONL, память, построчный отчёт |
| `contracts.py` | Analyzer, контекст, создание и проверка AnalysisReport |
| `registry.py`, `analysis.py` | фабрики, entry points, независимый сервис анализа |
| `analyzers.py` | LengthAnalyzer и TemplateAnalyzer |
| `app.py` | явная сборка зависимостей, отдельный реестр на приложение |
| `timing.py` | ParamSpec, TypeVar, wraps, измерение в finally |
| `examples/declaration_plugin/` | внешний пакет DeclarationAnalyzer |
| `tests/` | unit, контрактные и интеграционные проверки на unittest |
| `scripts/`, `reports/` | защита, замеры, отчёт и реальные результаты проверок |

Контекст содержит неизменяемое `Assignment` и при необходимости интерфейс чтения `SubmissionLookup`. Текущим двум анализаторам достаточно задания; доступ ко всему изменяемому словарю хранилища им не передаётся.

## Контракт данных

Обязательны все поля схемы 1: `schema_version`, `submission_id`, `student_id`, `assignment_id`, `submitted_at`, `text`, `code`, `template_id`, `ai_declaration`. Неизвестные поля запрещены. Идентификаторы — непустые строки, timestamp — ISO 8601 с зоной. `text` и `code` — строки, хотя бы одна непустая. `template_id` — непустая строка либо null.

Декларация содержит строго `used: bool`, `tool: str | null`, `purpose: str | null`, `verified_by_student: bool`. При `used=true` инструмент и цель должны быть непустыми. `verified_by_student=false` допускается и не заменяется автоматически. Декларация — заявление, а не установленный факт происхождения кода.

Публичный вход для Python: `IntakeService.accept(raw_dict)` или `accept_json(raw_string)`. Оба пути используют один parser. Сами dataclass-конструкторы предназначены для уже проверенных внутренних данных: аннотации и frozen не выполняют runtime-валидацию схемы.

Хеш — SHA-256 UTF-8 канонического JSON всех полей сдачи, включая вложенную декларацию (`sort_keys`, компактные разделители, без NaN). Порядок ключей исходного JSON незначим; пробелы внутри текста/кода и исходная строка timestamp значимы. Разные строковые представления одного момента дают разные хеши — это явно выбранная политика версии 1.

| Ошибка | Пользовательский смысл |
|---|---|
| `invalid_json` | Повреждённая/пустая JSON-строка, повтор ключа, NaN/Infinity |
| `schema_error` | Тип, обязательное/неизвестное поле, timestamp, пустой контент, декларация |
| `unsupported_version` | Версия схемы отличается от 1 |
| `conflict` | Старый ID с другим содержимым, исходник не перезаписывается |
| `analysis_failure` | Исключение анализатора или невалидный отчёт |
| `application_error` | Фатальная проблема файла или конфигурации |

У `SubmissionError` есть `issue` с `code`, `field`, `message`. В импорте дополнительно сохраняются `source` и `line`. Анализатор не может выдать отчёт с чужим хешем, пустой версией, другой конфигурацией или evidence за границами исходного текста.

## Анализаторы и расширение

LengthAnalyzer считает непустые строки отдельно в `text` и `code`, включая комментарии. TemplateAnalyzer сопоставляет отдельные точные непустые строки кода с разрешённым шаблоном из задания. Отступы и пробелы значимы; пустые строки не доказывают совпадения. `template_id` не предоставляет разрешение: источник разрешения — `Assignment`. Пояснение явно говорит о допустимости совпадения. Все оценки `score=null`; это наблюдения, а не проверка алгоритма или решение о нарушении.

Для подключения своего класса достаточно методов/атрибутов контракта и фабрики:

```python
app.registry.register("custom", CustomAnalyzer)
```

Класс имеет `analyzer_id="custom"`, непустой `analyzer_version` и метод `analyze(submission, context) -> AnalysisReport`. Центральный сервис менять не требуется. Protocol описывает структуру для статической проверки; наследование задаёт номинальную связь и может переиспользовать реализацию. Совпадение имён методов само по себе не доказывает семантику: нужны контрактные тесты и проверка результата во время выполнения.

Поставляемый внешний пакет регистрирует `declaration` в группе `lab_school.analyzers`. Его проверка дополнительно подтверждает полноту AI-декларации при `used=true`. Parser уже гарантирует это для принятых сдач. Плагин демонстрирует расширение системы и может быть установлен независимо. Plugin API v1 соответствует контрактам текущего пакета 1.x; зависимость плагина ограничена `<2`. Загрузчик проверяет имя, фабрику и версию анализатора; несовместимый будущий API потребует новой версии пакета. `--plugins` включается явно: Python импортирует доверенный установленный код расширения с правами приложения. Студенческие сдачи не импортируются.

## Ресурсы

```python
with JSONLSource(path) as source:
    result = import_source(source, app.intake)
```

Файл открывает и закрывает JSONLSource. `with` обязателен: выход из контекста закрывает файл после полного обхода, `break` или исключения. Сам `break` внутри ещё действующего `with` не закрывает файл — закрытие происходит при выходе из блока. Исключение чтения файла фатально, ошибка конкретной JSON-строки — нет. InMemorySource делает глубокие снимки при создании и выдаче, чтобы изменения словарей снаружи не меняли источник.

## Результаты, история и источники

Полный отчёт: `reports/lab1.md`. Вывод тестов: `reports/tests.txt`. Замеры: `reports/benchmark.json`. Примеры: `reports/import_valid.json`, `reports/import_conflict.json`, `reports/defense.json`. Проверка чистой установки: `reports/installation.txt`. Использование ИИ: `AI_USAGE.md`.

В архив включён `history.bundle` с настоящими коммитами и тегами `lab-1-stage-a`, `lab-1`. Восстановить историю из распакованной папки:

```bash
git clone history.bundle ../lab1-history
cd ../lab1-history
git tag
git log --oneline --decorate
```

Архив также содержит исходники и готовые wheels независимо от восстановления Git. Тег `lab-1` отмечает итоговую версию исходников; wheels и bundle добавлены к поставке как производные артефакты.

Теоретическая основа — приложенная `Лекция.ipynb`; формат корпуса и учебные файлы `data/*` взяты из предоставленного примера `MAI_Magistracy_PythonLr-main.zip` и соответствуют данным лекции. Исходники реализации и тесты подготовлены для этого проекта; персональные данные автора примера не переносились. Содержимое учебного корпуса не является реальными работами студентов. Сдача проекта в удалённый репозиторий в эту поставку не входит.

---

# Лабораторная работа 2: сходство и оценка качества

**Python Core, основной и углублённый уровни.** Установите обновлённый пакет из корня репозитория в Python 3.12+ командой `python -m pip install .`. Для запуска интеграционных тестов плагина ЛР 1 установите также `python -m pip install ./examples/declaration_plugin`. Дополнительных runtime-зависимостей у ЛР 2 нет.

```bash
python -m unittest discover -s tests -v
python -m lab_school compare data/lab2/submissions.jsonl --assignments data/lab2/assignments.json --method ast --query eval-a-base --top-k 5 --output top_ast.jsonl
python -m lab_school compare data/lab2/submissions.jsonl --assignments data/lab2/assignments.json --method token --threshold 0.16923076923076924 --output token_pairs.jsonl
python scripts/evaluate_lab2.py
python scripts/benchmark_lab2.py --phase after
```

Команда `compare` сохраняет отчёты пар в JSONL и выводит сводку в stdout. С `--query` она возвращает top-k по выбранной сдаче; без него перебирает все допустимые пары. Другая версия того же студента хранится как отдельная сдача, но не попадает в его межстуденческую выдачу. Неопределённые оценки не участвуют в top-k. Без `--threshold` сигнал ручного разбора не выставляется. Число в примере подобрано для token-метода на учебном tune-наборе; для AST подбор дал `1.0`. Для новых заданий эти пороги требуют отдельной проверки.

Token-метод сравнивает по Jaccard множества 3-грамм значимых токенов. AST-метод сравнивает множества нормализованных поддеревьев инструкций; отказы из-за синтаксиса и неподдерживаемых конструкций видны в отчёте. Оба сохраняют диапазоны строк двух оригиналов и отдельно показывают исключённый разрешённый шаблон. Сходство — основание посмотреть пару вручную, а не вывод о нарушении.

В `data/lab2/` — 50 сдач, происхождение всех записей и 350 пар с независимыми разметками `derivation_relation` и `template_only`. Семейства синтетических примеров разведены по `tune` и `eval`; 12 публичных примеров ЛР 1 доступны для демонстрации. Чтобы пересоздать корпус, запустите `python scripts/generate_lab2_corpus.py`.

Для защиты откройте `reports/lab2/diagnostics.json`, случай `allowed_template`: один и тот же анализ с двумя конфигурациями задания. После регистрации шаблона меняются `template_hash` и `config_hash`; версия формата отчёта остаётся `similarity-report-1`. Для короткой пары token-score с 0,714 становится неопределённым: общие признаки целиком происходили из разрешённой прелюдии. `scripts/evaluate_lab2.py` воспроизводит оба отчёта и фиксированные метрики.

Отчёт, ограничения, пример защиты и команды замеров до/после — [reports/lab2.md](reports/lab2.md). Результаты экспериментов, профили и тесты — в [reports/lab2/](reports/lab2/). Этап А отмечен тегом `lab-2-stage-a`, итог — `lab-2`.

---

# Лабораторная работа 3: конкурентная обработка и состояние

**Python Core, основной и углублённый уровни.** Установите пакет командой `python -m pip install .`. Для тестов внешнего плагина ЛР 1 также установите `python -m pip install ./examples/declaration_plugin`. Дополнительных runtime-зависимостей нет.

```bash
python -m lab_school submit data/submissions.jsonl --db lab3.sqlite
python -m lab_school analyze --db lab3.sqlite --assignments data/assignments.json --submission-id sub-001 --analyzer length --idempotency-key length-1
python -m lab_school status --db lab3.sqlite
python -m lab_school report JOB_ID --db lab3.sqlite
python -m lab_school cancel JOB_ID --db lab3.sqlite
python -m lab_school resume --db lab3.sqlite
```

Подставьте идентификатор из `jobs[].job_id` вместо `JOB_ID`. `status JOB_ID` показывает одно задание, без ID — историю. SQLite сохраняет исходные сдачи, задания и отчёты: к ним можно обратиться из нового процесса. При повторе `length-1` с той же нагрузкой возвращается прежний job; попытка использовать ключ для другой нагрузки выдаёт `conflict`. После ошибки укажите **новый ключ**, чтобы запустить новую попытку. Без явного ключа CLI выводит детерминированный ключ из нагрузки. `--idempotency-key` применяется к одному заданию.

Для исполнения пакета можно повторить `--submission-id` и `--analyzer` или передать JSONL прямо в `analyze --db …`. По умолчанию до 3 анализаторов работают одновременно; в очереди до 8 ожидающих заданий на исполнитель. Настройки: `--workers`, `--queue-limit`, `--timeout` (секунды с начала выполнения, по умолчанию 10). Пакетный CLI ждёт появления места, а API `JobExecutor.submit` возвращает `QueueFull` при переполнении. Ошибка одного job не останавливает остальные.

Сохранить результат сходства ЛР 2 можно анализатором `similarity-token` или `similarity-ast`:

```bash
python -m lab_school analyze --db lab3.sqlite --assignments data/assignments.json --submission-id sub-001 --analyzer similarity-token --against sub-002
python scripts/defense_lab3.py
python scripts/benchmark_lab3.py
python -m unittest discover -s tests -v
```

Для полного двустороннего evidence используйте прежнюю команду `compare`. `analyze` без `--db` сохраняет поведение ЛР 1, `run-batch` запускает ограниченный исполнитель без SQLite. `cancel` из другого терминала снимает pending или запрашивает отмену running; окончательный статус виден через `status`. `resume` запускает pending и создаёт новые попытки для прерванных заданий после истечения аренды (по умолчанию 5 с с последнего её продления). Активную попытку с действующей арендой он не трогает.

Отчёт, ограничения и сценарий защиты: [reports/lab3.md](reports/lab3.md). Замеры и вывод проверок: [reports/lab3/](reports/lab3/). Теги: `lab-3-stage-a` и `lab-3`.

---

# Лабораторная работа 4: надёжность и релиз

**Python Core, основной и углублённый уровни. Релиз системы `release-1.0`, версия Python-пакета `1.3.0`.** Из ZIP распакуйте весь проект. В Python 3.12+ установите поставляемые wheels в новое окружение:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install --no-index --find-links dist mai-lab-school mai-declaration-plugin mai-reliability-plugin
python -m unittest discover -s tests -v
python scripts/defense_lab4.py
```

В PowerShell вместо `source` используйте `.\.venv\Scripts\Activate.ps1` или запускайте `.\.venv\Scripts\python.exe` напрямую. При работе из Git без готовых wheels установите `python -m pip install .`, затем `python -m pip install ./examples/declaration_plugin ./examples/reliability_plugin`. Runtime-зависимости из сети не нужны.

## Надёжная обработка и диагностика

```bash
python -m lab_school submit data/submissions.jsonl --db lab4.sqlite
python -m lab_school reliable-run --db lab4.sqlite --run-key declaration --assignments data/assignments.json --submission-id sub-003 --analyzer declaration --plugins --config configs/lab4-retries.toml
python -m lab_school reliable-resume --db lab4.sqlite --run-key declaration
python -m lab_school diagnostics --db lab4.sqlite --run-key declaration
```

Один `--run-key` соответствует неизменному плану и политике повтора. `--submission-id` можно повторять. После сбоя используйте `reliable-resume`: сохранённые результаты переиспользуются, просроченные попытки уходят в историю, временные отказы повторяются в рамках `max_attempts`. Неизвестные ошибки и неверный код не повторяются, тайм-аут по умолчанию тоже. Диагностика возвращает статусы и машиночитаемые события без текста сдачи и сообщений исключений. Команды ЛР 1–3 остались доступны.

## Ручное решение и резервная копия

Подставьте `REPORT_ID` из `jobs[].report_id`. Решение вводит преподаватель; анализатор оставляет историю решений пустой.

```bash
python -m lab_school decide --db lab4.sqlite --report-id REPORT_ID --teacher-id demo-teacher --outcome needs_clarification --rationale "Внутренняя заметка" --feedback "Поясните использование подсказок."
python -m lab_school decisions --db lab4.sqlite --report-id REPORT_ID
python -m lab_school feedback --db lab4.sqlite --report-id REPORT_ID --student-id student-003
python -m lab_school backup --db lab4.sqlite --output lab4-backup.sqlite
python -m lab_school restore --backup lab4-backup.sqlite --db lab4-restored.sqlite
```

Допустимые решения: `no_issue`, `needs_clarification`, `policy_violation`. Для последнего требуется непустое обоснование. `feedback` выдаёт отчёт владельцу сдачи и только явно добавленные сообщения; внутренний rationale и ID преподавателя туда не попадают. Локальный CLI работает в доверенном учебном окружении и не аутентифицирует переданный `--student-id`. Backup и restore создают новый файл и отказываются перезаписывать существующий.

[Plugin API](docs/plugin_api.md) · [Отчёт, схема данных и сценарий защиты](reports/lab4.md) · [Проверка релиза одногруппником](reports/lab4/peer_check.md). Теги: `lab-4-stage-a`, `lab-4`, `release-1.0`.
