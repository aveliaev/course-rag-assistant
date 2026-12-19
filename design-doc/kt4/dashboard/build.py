"""Build the KT4 observability dashboard from the exported OTel spans.

Only the Python standard library is needed. Every number is recomputed from
spans.jsonl.gz; metrics.jsonl.gz is joined by trace_id only for fields the
spans do not carry (case type and protective fallback). summary.json and the
reference values in config.json are used as a cross-check, never as input.

    python3 design-doc/kt4/dashboard/build.py            # build index.html, report.md, check
    python3 design-doc/kt4/dashboard/build.py --check    # only recompute and check
"""

import argparse
import gzip
import json
import math
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
ESCALATION_OUTCOMES = {"handoff", "escalate", "escalation"}
REFUSAL_OUTCOMES = {"refuse"}
CLARIFY_OUTCOMES = {"clarify"}


def read_jsonl(path):
    """Загружает сжатую выгрузку в список записей для построения панели."""
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def ms(span):
    """Вычисляет длительность спана в миллисекундах из двух временных отметок."""
    start = datetime.fromisoformat(span["start_time"])
    end = datetime.fromisoformat(span["end_time"])
    return round((end - start).total_seconds() * 1000, 3)


def p95(values):
    """Nearest rank, rounded up: the same rule as design-doc/kt4/verify.py."""
    values = sorted(values)
    return values[math.ceil(0.95 * len(values)) - 1] if values else None


def median(values):
    """Возвращает медиану либо None при отсутствии измерений."""
    return statistics.median(values) if values else None


def mean(values):
    """Возвращает среднее либо None при отсутствии измерений."""
    return sum(values) / len(values) if values else None


# Limits from design-doc/kt3/src/fkn_assistant/rag.py Rag.generate: the sources and the whole input
# are trimmed after count_tokens, before the model call.
SOURCE_LIMIT, INPUT_LIMIT, FRAMING_RESERVE, HISTORY_LIMIT = 2000, 2900, 80, 400


def input_budget(sizes, history_pairs, used_chunks):
    """Rebuild input_budget of Rag.generate from count_tokens sizes.

    sizes = [system prompt, question block, *history pairs, *excerpts]. The trimming is
    deterministic, so the number of kept excerpts must equal len(turn.context).
    """
    history = list(sizes[2 : 2 + history_pairs])
    context = list(sizes[2 + history_pairs :])
    total = len(context)
    prefix = sizes[0] + sizes[1] + sum(history) + FRAMING_RESERVE
    while history and (sum(history) + sizes[1] > HISTORY_LIMIT or prefix + sum(context) > INPUT_LIMIT):
        prefix -= history.pop(0)
    while context and (sum(context) > SOURCE_LIMIT or prefix + sum(context) > INPUT_LIMIT):
        context.pop()
    assert len(context) == used_chunks, (len(context), used_chunks)
    return {"sources": sum(context), "history": sum(history), "kept": len(context), "dropped": total - len(context)}


def load(evidence):
    """Объединяет данные замеров и трассировок для отображения в панели."""
    spans = read_jsonl(evidence / "spans.jsonl.gz")
    metrics = {r["trace_id"]: r for r in read_jsonl(evidence / "metrics.jsonl.gz")}
    by_trace = defaultdict(list)
    for s in spans:
        by_trace[s["context"]["trace_id"].removeprefix("0x")].append(s)
    rows = []
    for trace_id, group in by_trace.items():
        (root,) = [s for s in group if not s["parent_id"]]
        assert root["name"] == "turn", trace_id
        a = root["attributes"]
        m = metrics[trace_id]
        children = [s for s in group if s is not root]
        named = defaultdict(list)
        for s in children:
            named[s["name"]].append(s)
        gen = [s["attributes"] for s in named["generate"]]
        handle = named["handle"]
        history = named["history"]
        remember = named["remember"]
        budget = None
        if "input_budget.sources" in a:  # runs after the KT4 fixes write it on the turn span
            budget = {"sources": a["input_budget.sources"], "history": a.get("input_budget.history", 0),
                      "kept": len(a["context"]), "dropped": a.get("input_budget.dropped_sources", 0)}
        elif named["count_tokens"] and gen:
            budget = input_budget(named["count_tokens"][0]["attributes"]["sizes"],
                                  history[0]["attributes"]["read"] if history else 0, len(a["context"]))
        rows.append(
            {
                "trace": trace_id,
                "run": a["run_id"],
                "variant": a["variant"],
                "split": a["split"],
                "repeat": a["repeat"],
                "task": a["task_id"],
                "type": "form" if m["form"] else "info",
                "route": handle[0]["attributes"]["route"] if handle else None,
                "outcome": a["outcome"],
                "fallback": m["fallback"],
                "error": a["error_code"] or None,
                "e2e": ms(root),
                "ttft": next((g["ttft_ms"] for g in gen if g.get("ttft_ms") is not None), None),
                "gen_ms": round(sum(ms(s) for s in named["generate"]), 3) if gen else None,
                "pin": sum(g.get("prompt_tokens", 0) for g in gen),
                "pout": sum(g.get("completion_tokens", 0) for g in gen),
                "tokens": sum(g.get("total_tokens", 0) for g in gen),
                "calls": len(gen),
                "steps": len(a["steps"]),
                "ctx_chunks": len(a["context"]),
                "src_tokens": budget["sources"] if budget else None,
                "src_dropped": budget["dropped"] if budget else None,
                "hist_read": history[0]["attributes"]["read"] if history else None,
                "remembered": remember[0]["attributes"]["written"] if remember else None,
                "ops": dict(Counter(s["name"] for s in children)),
                "op_errors": dict(Counter(s["name"] for s in children if s["attributes"].get("error"))),
            }
        )
    rows.sort(key=lambda r: (r["variant"], r["split"], r["repeat"], r["task"]))
    return rows, len(spans)


def frac(num, den):
    """Сохраняет числитель и знаменатель отдельно от вычисленной доли."""
    return {"num": num, "den": den, "share": num / den if den else None}


def aggregate(rows, config):
    """The same aggregates the HTML computes in the browser for a filter."""
    e2e = [r["e2e"] for r in rows]
    ttft = [r["ttft"] for r in rows if r["ttft"] is not None]
    gen_ms = [r["gen_ms"] for r in rows if r["gen_ms"] is not None]
    tasks = defaultdict(list)
    for r in rows:
        tasks[(r["run"], r["variant"], r["repeat"], r["task"])].append(r)
    task_steps = [sum(r["steps"] for r in t) for t in tasks.values()]
    n = len(rows)
    out = {
        "turns": n,
        "tasks": len(tasks),
        "e2e": {"n": n, "p50": median(e2e), "p95": p95(e2e), "mean": mean(e2e)},
        "ttft": {"n": len(ttft), "p50": median(ttft), "p95": p95(ttft), "mean": mean(ttft),
                 "missing": n - len(ttft)},
        "gen_ms": {"n": len(gen_ms), "p50": median(gen_ms), "p95": p95(gen_ms)},
        "calls": sum(r["calls"] for r in rows),
        "tokens": {"input": sum(r["pin"] for r in rows), "output": sum(r["pout"] for r in rows),
                   "total": sum(r["tokens"] for r in rows)},
        "outcomes": dict(Counter(r["outcome"] for r in rows)),
        "refuse": frac(sum(r["outcome"] in REFUSAL_OUTCOMES for r in rows), n),
        "clarify": frac(sum(r["outcome"] in CLARIFY_OUTCOMES for r in rows), n),
        "escalate": frac(sum(r["outcome"] in ESCALATION_OUTCOMES for r in rows), n),
        "escalation_route_present": any(r["route"] in ESCALATION_OUTCOMES for r in rows),
        "turn_errors": frac(sum(r["error"] is not None for r in rows), n),
        "fallbacks": dict(Counter(r["fallback"] for r in rows if r["fallback"])),
        "steps_turn": {"n": n, "mean": mean([r["steps"] for r in rows]),
                       "p95": p95([r["steps"] for r in rows]),
                       "hist": dict(sorted(Counter(r["steps"] for r in rows).items()))},
        "steps_task": {"n": len(task_steps), "mean": mean(task_steps), "p95": p95(task_steps),
                       "hist": dict(sorted(Counter(task_steps).items()))},
        "ops": {},
        "state": {
            "history_reads": frac(sum(r["hist_read"] is not None for r in rows), n),
            "history_nonempty": frac(sum(bool(r["hist_read"]) for r in rows),
                                     sum(r["hist_read"] is not None for r in rows)),
            "remember_written": frac(sum(r["remembered"] is True for r in rows),
                                     sum(r["remembered"] is not None for r in rows)),
            "ctx_chunks_mean": mean([r["ctx_chunks"] for r in rows]),
            "src_tokens": {"n": len([r for r in rows if r["src_tokens"] is not None]),
                           "p50": median([r["src_tokens"] for r in rows if r["src_tokens"] is not None]),
                           "p95": p95([r["src_tokens"] for r in rows if r["src_tokens"] is not None])},
            "trimmed": frac(sum(bool(r["src_dropped"]) for r in rows),
                            sum(r["src_dropped"] is not None for r in rows)),
            "prompt_tokens": {"n": len([r for r in rows if r["calls"]]),
                              "p50": median([r["pin"] for r in rows if r["calls"]]),
                              "p95": p95([r["pin"] for r in rows if r["calls"]])},
            "turns_per_task_max": max((len(t) for t in tasks.values()), default=0),
        },
        "cost": {},
    }
    for op in config["operations"]:
        calls = sum(r["ops"].get(op, 0) for r in rows)
        errors = sum(r["op_errors"].get(op, 0) for r in rows)
        out["ops"][op] = frac(errors, calls)
    for t in config["tariffs"]:
        total = sum(r["pin"] * t["rub_per_1k_input"] + r["pout"] * t["rub_per_1k_output"]
                    for r in rows) / 1000
        out["cost"][t["id"]] = {"total": total, "per_turn": total / n if n else None,
                                "per_task": total / len(tasks) if tasks else None}
    return out


def check(rows, span_count, evidence, config):
    """Fail loudly if the recomputation disagrees with the frozen results."""
    exp = config["expected"]
    summary = json.loads((evidence / "summary.json").read_text())
    problems = []

    def same(label, got, want):
        """Отмечает расхождение пересчитанного показателя с опубликованным значением."""
        ok = got == want or (isinstance(want, float) and math.isclose(got, want))
        if not ok:
            problems.append(f"{label}: {got!r} != {want!r}")
        return ok

    same("turns", len(rows), exp["turns"])
    same("spans", span_count, exp["spans"])
    for variant in ("reference", "final"):
        part = [r for r in rows if r["variant"] == variant]
        agg = aggregate(part, config)
        e = exp[variant]
        same(f"{variant}.turns", agg["turns"], e["turns"])
        same(f"{variant}.calls", agg["calls"], e["calls"])
        same(f"{variant}.tokens", agg["tokens"]["total"], e["tokens"])
        same(f"{variant}.p95_e2e_s", round(agg["e2e"]["p95"] / 1000, 3), e["p95_e2e_ms"] / 1000)
        same(f"{variant}.p95_ttft_s", round(agg["ttft"]["p95"] / 1000, 3), e["p95_ttft_ms"] / 1000)
        for split in ("dev", "test", "all"):
            sub = [r for r in part if split == "all" or r["split"] == split]
            a, s = aggregate(sub, config), summary[split][variant]
            same(f"{split}.{variant}.n", a["turns"], s["n"])
            same(f"{split}.{variant}.tokens", a["tokens"]["total"], s["tokens"])
            same(f"{split}.{variant}.calls", a["calls"], s["calls"])
            same(f"{split}.{variant}.outcomes", a["outcomes"], s["outcomes"])
            same(f"{split}.{variant}.tool_errors", sum(o["num"] for o in a["ops"].values()), s["tool_errors"])
            for k in ("e2e", "ttft"):
                same(f"{split}.{variant}.{k}.n", a[k]["n"], s[k]["n"])
                same(f"{split}.{variant}.{k}.median", a[k]["p50"], s[k]["median"])
                same(f"{split}.{variant}.{k}.p95", a[k]["p95"], s[k]["p95"])
            same(f"{split}.{variant}.steps.p95", a["steps_turn"]["p95"], s["steps"]["p95"])
            same(f"{split}.{variant}.steps.mean", a["steps_turn"]["mean"], s["steps"]["mean"])
    for variant in ("reference", "final"):
        agg = aggregate([r for r in rows if r["variant"] == variant], config)
        same(f"{variant}.trimmed_generations", agg["state"]["trimmed"]["num"], exp[variant]["trimmed_generations"])
    final = aggregate([r for r in rows if r["variant"] == "final"], config)
    same("final.unverified_reply", final["fallbacks"].get("unverified_reply", 0),
         exp["final_protective_refusals"])
    return problems


def fmt(x, digits=0):
    """Форматирует число с заданной точностью и русскими разделителями."""
    if x is None:
        return "—"
    return f"{x:,.{digits}f}".replace(",", " ").replace(".", ",")


def pct(f):
    """Показывает числитель, знаменатель и процент либо пометку о неприменимости."""
    if f["den"] == 0:
        return "н/п (0/0)"
    return f"{f['num']}/{f['den']} ({fmt(100 * f['share'], 1)}%)"


def report(rows, config, problems):
    """Готовит сводную таблицу Markdown по вариантам и выборкам и перечисляет расхождения."""
    views = [(v, s) for v in ("reference", "final") for s in ("all", "dev", "test")]
    aggs = {(v, s): aggregate([r for r in rows if r["variant"] == v and (s == "all" or r["split"] == s)],
                              config) for v, s in views}
    head = "| Показатель | " + " | ".join(f"{v} · {s}" for v, s in views) + " |\n"
    head += "|---|" + "---:|" * len(views) + "\n"

    def line(label, f):
        """Выводит строку показателя в том же порядке срезов, что и заголовки таблицы."""
        return f"| {label} | " + " | ".join(f(aggs[k]) for k in views) + " |\n"

    run_ids = sorted({r["run"] for r in rows})
    md = [f"# {config['title']}\n\n"]
    md.append("Статическая копия дашборда для просмотра на GitHub. Интерактивная версия с фильтрами — "
              "[index.html](index.html), инструкция — [README.md](README.md).\n\n")
    md.append(f"Источник: `design-doc/kt4/evidence/spans.jsonl.gz`, run_id {', '.join(f'`{r}`' for r in run_ids)}. "
              f"Ходов {len(rows)}. P95 — ближайший ранг вверх, P50 — медиана.\n\n")
    md.append("![Скриншот дашборда](screenshot.png)\n\n")
    md.append("## Задержка и вызовы\n\n" + head)
    md.append(line("Ходов (n)", lambda a: fmt(a["turns"])))
    md.append(line("P50 / P95 e2e, мс", lambda a: f"{fmt(a['e2e']['p50'])} / {fmt(a['e2e']['p95'])}"))
    md.append(line("TTFT измерен (n)", lambda a: fmt(a["ttft"]["n"])))
    md.append(line("P50 / P95 TTFT, мс", lambda a: f"{fmt(a['ttft']['p50'])} / {fmt(a['ttft']['p95'])}"))
    md.append(line("P50 / P95 генерации целиком, мс", lambda a: f"{fmt(a['gen_ms']['p50'])} / {fmt(a['gen_ms']['p95'])}"))
    md.append(line("Вызовы генерации", lambda a: fmt(a["calls"])))
    md.append("\nTTFT — время до первого фрагмента потока JSON от GigaChat, только у ходов с генерацией. "
              "e2e — от начала корневого `turn` до готового проверенного ответа: пользователь видит ответ "
              "только после проверки JSON и цитат, поэтому TTFT не равен времени отображения.\n\n")
    md.append("## Токены и стоимость\n\n" + head)
    md.append(line("Вход, токенов", lambda a: fmt(a["tokens"]["input"])))
    md.append(line("Выход, токенов", lambda a: fmt(a["tokens"]["output"])))
    md.append(line("Всего, токенов", lambda a: fmt(a["tokens"]["total"])))
    md.append(line("Фактически, ₽ (архив)", lambda a: "0"))
    for t in config["tariffs"]:
        md.append(line(f"{t['label']}, ₽ за ход", lambda a, t=t: fmt(a["cost"][t["id"]]["per_turn"], 3)))
        md.append(line(f"{t['label']}, ₽ за обращение", lambda a, t=t: fmt(a["cost"][t["id"]]["per_task"], 3)))
    md.append(f"\n{config['free_quota_note']} Расчётные строки применяют к измеренному расходу токенов "
              "ставки из §3.3 дизайн-дока: это сценарий бюджета, а не счёт за прогон. "
              + "; ".join(f"{t['label']}: {t['source']}" for t in config["tariffs"]) + ".\n\n")
    md.append("## Исходы\n\n" + head)
    md.append(line("Отказы", lambda a: pct(a["refuse"])))
    md.append(line("Уточнения", lambda a: pct(a["clarify"])))
    md.append(line("Эскалации", lambda a: "маршрут не подключён" if not a["escalation_route_present"] else pct(a["escalate"])))
    md.append(line("Ошибки хода (error_code)", lambda a: pct(a["turn_errors"])))
    md.append(line("Защитный отказ: unverified_reply", lambda a: pct({"num": a["fallbacks"].get("unverified_reply", 0), "den": a["turns"], "share": a["fallbacks"].get("unverified_reply", 0) / a["turns"]})))
    md.append(line("Защитный ответ выдержкой: extractive", lambda a: pct({"num": a["fallbacks"].get("extractive", 0), "den": a["turns"], "share": a["fallbacks"].get("extractive", 0) / a["turns"]})))
    md.append("\nВ этом прогоне нет маршрута эскалации: `handle.route` принимает только `rag_answer`, "
              "`temp_pass` и `enrollment_certificate`, а исходов передачи сотруднику нет. Защитные отказы — "
              "управляемая реакция на неверный JSON или цитату, они не входят в технические ошибки.\n\n")
    md.append("## Ошибки инструментов по операциям\n\nЧислитель — спаны операции с атрибутом `error`, "
              "знаменатель — все спаны операции.\n\n" + head)
    for op in config["operations"]:
        md.append(line(f"`{op}`", lambda a, op=op: pct(a["ops"][op])))
    md.append("\n## Логические шаги\n\n" + head)
    md.append(line("Среднее / P95 на ход", lambda a: f"{fmt(a['steps_turn']['mean'], 2)} / {fmt(a['steps_turn']['p95'])}"))
    md.append(line("Среднее / P95 на задачу", lambda a: f"{fmt(a['steps_task']['mean'], 2)} / {fmt(a['steps_task']['p95'])}"))
    md.append(line("Гистограмма на задачу", lambda a: ", ".join(f"{k}: {v}" for k, v in a["steps_task"]["hist"].items())))
    md.append("\nШаг — элемент `turn.attributes.steps`. Задача объединяет ходы с одним `task_id` внутри "
              "варианта и повтора; в этом прогоне каждая задача состоит из одного хода.\n\n")
    md.append("## Состояние и память\n\n" + head)
    md.append(line("Ходов с чтением истории", lambda a: pct(a["state"]["history_reads"])))
    md.append(line("Из них история непуста", lambda a: pct(a["state"]["history_nonempty"])))
    md.append(line("Запись в историю успешна", lambda a: pct(a["state"]["remember_written"])))
    md.append(line("Фрагментов в контексте, среднее", lambda a: fmt(a["state"]["ctx_chunks_mean"], 2)))
    md.append(line("Токенов источников после обрезки P50 / P95", lambda a: f"{fmt(a['state']['src_tokens']['p50'])} / {fmt(a['state']['src_tokens']['p95'])}"))
    md.append(line("Генераций с обрезкой источников", lambda a: pct(a["state"]["trimmed"])))
    md.append(line("Полный вход модели (prompt_tokens) P50 / P95", lambda a: f"{fmt(a['state']['prompt_tokens']['p50'])} / {fmt(a['state']['prompt_tokens']['p95'])}"))
    md.append(line("Максимум ходов в задаче", lambda a: fmt(a["state"]["turns_per_task_max"])))
    md.append("\nВсе задачи прогона одноходовые, поэтому история всегда пуста при чтении. Вытеснения из "
              "памяти, долю нерелевантных фрагментов истории и попадание сохранённого состояния в ответ "
              "этот прогон не измерял: показатели не выводятся. Они станут применимы на многоходовых "
              "синтетических диалогах с записью зависимостей (раздел 3 задания).\n\n")
    md.append("## Сверка\n\n")
    if problems:
        md.append("Расхождения:\n\n" + "".join(f"- {p}\n" for p in problems))
    else:
        md.append("Пересчёт по спанам совпал с `summary.json` по dev, test и all для обоих вариантов "
                  "(n, медиана и P95 e2e и TTFT, токены, вызовы, исходы, шаги, ошибки инструментов) и с "
                  "контрольными значениями задания: reference 900 ходов, 870 генераций, P95 e2e 2,257 с, "
                  "P95 TTFT 1,887 с, 1 433 515 токенов; final 900 ходов, 771 генерация, P95 e2e 2,262 с, "
                  "P95 TTFT 1,858 с, 1 028 774 токена; 86 защитных отказов final.\n")
    return "".join(md)


def html(rows, config):
    """Подставляет данные и конфигурацию в автономный HTML-шаблон панели."""
    template = (HERE / "template.html").read_text(encoding="utf-8")
    payload = json.dumps({"config": config, "rows": rows}, ensure_ascii=False, separators=(",", ":"))
    return template.replace("/*__DATA__*/null", payload.replace("</", "<\\/"))


def main():
    """Собирает панель и отчёт и запускает проверку согласованности с результатами КТ4."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="only recompute and compare")
    parser.add_argument("--evidence", type=Path, help="folder with spans/metrics/summary")
    parser.add_argument("--out", type=Path, default=HERE, help="output folder")
    args = parser.parse_args()
    config = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
    evidence = args.evidence or (HERE / config["evidence"]).resolve()
    rows, span_count = load(evidence)
    problems = check(rows, span_count, evidence, config)
    if not args.check:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "index.html").write_text(html(rows, config), encoding="utf-8")
        (args.out / "report.md").write_text(report(rows, config, problems), encoding="utf-8")
    if problems:
        print("MISMATCH", *problems, sep="\n  ")
        sys.exit(1)
    print("OK", len(rows), "turns", span_count, "spans", "dashboard matches summary.json")


if __name__ == "__main__":
    main()
