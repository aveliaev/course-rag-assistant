# Независимая оценка справочного B0

[Пакет для двух проверяющих](human-review-packet.zip) подготовлен из первого повтора опубликованного [архива B0](evidence.tar.gz). В нём общие 10 кейсов, остальные 40, рубрика, два пустых файла первичной оценки, таблица разногласий и шаблон итоговой разметки. [ИИ-аудит](semantic-review-ai.md) можно использовать при обсуждении после фиксации обеих первичных оценок.

1. Передайте обоим участникам `rubric.md`, `common-10.md` и их собственный файл `reviewer-a.jsonl` или `reviewer-b.jsonl`. Каждый проверяет все 10 ответов самостоятельно и обосновывает оценки.
2. Сохраните оба первичных файла перед обсуждением и посчитайте согласие. Отчёт показывает совпадение итоговых вердиктов, κ Коэна и ID, по которым расходится хотя бы один критерий. При совпадении категорий у всех ответов и ожидаемом согласии 100% коэффициент не определён.
3. Разберите расхождения и внесите основания в `disagreements.md`. Оцените остальные 40 ответов. Заполните `final.jsonl` по всем 50 ID и сохраните итоговое число зачётов и непроверяемых кейсов.

Из корня репозитория с установленным окружением КТ3:

```sh
review_dir=$(mktemp -d)
unzip -q design-doc/kt3/evidence/b0-reference-kt3/human-review-packet.zip -d "$review_dir"
tar -xzf design-doc/kt3/evidence/b0-reference-kt3/evidence.tar.gz -C "$review_dir"

# Используйте заполненные reviewer-a.jsonl и reviewer-b.jsonl.
PYTHONPATH=design-doc/kt3/src design-doc/kt3/.venv/bin/python -m fkn_assistant.evaluation.report "$review_dir" --agreement \
  "$review_dir/reviewer-a.jsonl" "$review_dir/reviewer-b.jsonl" \
  > "$review_dir/agreement.json"

# Используйте заполненный итоговый файл по всем 50 ID.
PYTHONPATH=design-doc/kt3/src design-doc/kt3/.venv/bin/python -m fkn_assistant.evaluation.report "$review_dir" --grades "$review_dir/final.jsonl" \
  > "$review_dir/results-with-human-review.md"
```

Для сдачи приложите обе первичные оценки, согласие до обсуждения, решения по расхождениям и итоговые метки. Выборка включает все 17 запросов на оформление и 33 остальных кейса из dev. Результат относится к этой выборке и первому повтору.
