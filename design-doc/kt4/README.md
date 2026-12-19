# КТ4 · итоговая проверка Ворона

[Итоговый дизайн-документ КТ4](../design_doc_kt4.md) · [Сравнение v1 и v2](comparison.md) · [Манифест](evidence/manifest.json) · [Результаты](evidence/summary.json) · [Проверки диалогов](evidence/dialogues.json)

## Что можно проверить без модели

В каталоге evidence находятся выгрузки в формате JSON Lines с gzip. В metrics одна строка на ход, в spans — одна строка на спан OpenTelemetry. Поле trace_id из метрик соответствует context.trace_id спана с префиксом 0x. Пересчёт и проверка целостности без API из корня репозитория:

~~~sh
python3 design-doc/kt4/verify.py
python3 design-doc/kt4/dashboard/build.py
~~~

Повтор хода по `trace_id` на записанных ответах поиска, модели и хранилища состояния, без сети и без записи в базу. Из каталога `design-doc/kt3` после записи сценария ([инструкция и сценарии](replay/README.md)):

~~~sh
PYTHONPATH=src .venv/bin/python -m fkn_assistant.evaluation.replay check ../kt4/replay/records --trace-id TRACE_ID
~~~

В корневой записи `turn` указаны run_id, task_id, хеш case_id, split, variant, repeat, outcome, steps, error_code, context и cost_rub. Продолжительность — разница end_time и start_time. В архиве Final v2 корень turn охватывал весь `attempt()`, включая сверку с эталоном и чтение журнала песочницы. В новых прогонах корень открывается вокруг `Rag.turn` и закрывается сразу после проверенного ответа, а также содержит `decisions`, `decision.rule`, `validation.*`, `fallback` и `input_budget.*`. TTFT в миллисекундах хранится только у generate с непустой выдачей. Обращения к модели идут по одному. В историю технических отказов не включены предварительные пробы API. При ограничении 429 запуск откладывает запрос и учитывает только итоговую попытку. Полные исходные записи в design-doc/kt3/runs/kt4-full остаются приватными. Экспорт для дашборда не содержит всех входов зависимостей для реплея.

## Локальный запуск

Нужны окружение КТ3, Python 3.12, Git с коммитом 6c56bcb, индекс Qdrant и PostgreSQL по [инструкции](../kt3/README.md). Параметры серверов по умолчанию задаёт compose КТ3. Для других адресов экспортировать KT3_QDRANT_URL и KT3_PG_DSN. Проверить калибровку после подготовки индекса. Тестовые диалоги используют синтетические записи.

~~~sh
cd design-doc/kt3
uv pip install --python .venv/bin/python -r ../kt4/requirements.txt
export PYTHONPATH=src
.venv/bin/python -m unittest discover -s tests
.venv/bin/python ../kt4/dialogues.py
~~~

Для интерактивного вопроса с контекстом использовать один session и синтетический профиль. Новую тему можно начать с другим session.

~~~sh
.venv/bin/python -m fkn_assistant.ask --session demo-kt4 --question 'Как считается оценка по Машинному обучению 2?'
.venv/bin/python -m fkn_assistant.ask --session demo-kt4 --question '2026/2027'
~~~

## Эксперимент

Следующие команды расходуют квоту GigaChat. Указать GIGACHAT_CREDENTIALS в локальном окружении. Для каждого нового варианта использовать новый каталог. Продолжение прежней команды проверяет манифест и пропускает сохранённые ходы. Не запускать одновременно два процесса с одним каталогом.

~~~sh
.venv/bin/python -m fkn_assistant.evaluation.kt4 runs/pilot-new --pilot
.venv/bin/python -m fkn_assistant.evaluation.kt4 runs/historical-new --historical
.venv/bin/python ../kt4/report.py runs/historical-new runs/historical-report
~~~

Пилот запускает по одному повтору на десяти dev-запросах для обеих систем. Без указания тестовой выборки будет выполнен только dev. Для независимого теста вместо --historical использовать --holdout /путь/к/файлу.jsonl при запуске и расчёте отчёта. Нужна схема KT-2 со split=test, непересекающимися ID и ссылками на синтетические профили из students.json. Сохранить хеш до старта, не использовать закрытый набор для настройки.

## Где лежат версии

Основная папка evidence содержит второй эксперимент с новой версией поиска и генерации. Первая серия сохранена в [archive/v1/evidence](archive/v1/evidence). В каждой серии заново выполнен B0. Файлы summary.json, metrics.jsonl.gz, spans.jsonl.gz и manifest.json сравниваются по одной схеме. Сценарии не удалялись.

Чтобы получить код первой серии, в отдельной чистой копии коммита `37e2932` (до переноса папок) из корня выполнить `gzip -dc kt4/archive/v1/evidence/restore.patch.gz | git apply`. Проверить хеши файлов по манифесту архива. Старый frozen.patch относится только к первой версии до исправления языка продолжения. Дополнительно к restore.patch.gz его применять не нужно.

## Структура кода

Пути модулей указаны относительно [design-doc/kt3/src/fkn_assistant](../kt3/src/fkn_assistant). Для исторического восстановления v1 используй исходный коммит v2 до реорганизации каталогов.

| Компонент | Ответственность |
|---|---|
| retrieval/course_search.py | Поиск кандидатов ПУД и извлечение раздела аттестации |
| retrieval/ranking.py | Синонимы и лексическое ранжирование без вызова модели |
| retrieval/answer_policy.py, retrieval/course_context.py | Допуск свидетельств, восстановление вопроса и условия уточнения |
| applications/eligibility.py, applications/forms.py | Право оформления, проверка полей, подтверждение в песочнице |
| providers/streaming.py | Потоковый клиент, передача времени первого фрагмента через callback |
| evaluation/observation.py | Сбор безопасных атрибутов спанов |
| evaluation/kt4.py | Отдельный запуск парного эксперимента B0 и кандидата |
| design-doc/kt4/report.py, compare_versions.py, comparison_report.py | Метрики, парная статистика и Markdown-отчёт |
| design-doc/kt4/verify.py | Независимая сверка выгрузки без модели |

Для пересчёта сравнения из двух уже готовых выгрузок, из корня:

~~~sh
python3 design-doc/kt4/compare_versions.py
python3 design-doc/kt4/comparison_report.py
python3 design-doc/kt4/verify.py
~~~

[Итоговый дизайн-документ КТ4](../design_doc_kt4.md) редактируется вручную. Скрипт [design.py](design.py) собирает отдельный локальный черновик `design-doc/design_doc_kt4.generated.md` из редакции КТ3 на коммите `8e3b066` и результатов запуска `design-doc/kt3/runs/kt4-v2`. Он также обновляет JSON трёх разборов ошибок в `evidence/`. Для сборки нужна полная локальная запись эксперимента. Для проверки опубликованных метрик достаточно `make check`.

## Границы интерпретации

Замер использует прежний test с известными ошибками. Человеческая валидация отложена. Применимость источника проверяется по doc_id, точность формулы требует проверки версии и текста. Время в таблице измерено для локального последовательного запуска. Ошибка валидации JSON или цитаты вызывает управляемый отказ, её следует учитывать отдельно от сбоев API.
