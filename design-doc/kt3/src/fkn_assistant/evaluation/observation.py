"""Safe span attributes for experiment dependencies.

Spans carry hashes, codes, counts, scores, versions and document IDs. They never
carry the question, the answer, profile fields, form values, keys or
confirmation tokens: form spans list field names only.
"""

import json

from opentelemetry import trace

from fkn_assistant.evaluation.dataset import digest


def first_token(ms):
    """Записывает задержку до первого фрагмента ответа в текущий спан в миллисекундах."""
    trace.get_current_span().set_attribute("ttft_ms", ms)


def _names(values):
    """Возвращает имена полей в устойчивом порядке без значений из профиля."""
    return sorted(str(k) for k in (values or {}))


class Observed:
    def __init__(self, obj, tracer):
        """Связывает наблюдаемую зависимость с трассировщиком эксперимента."""
        self.tracer = tracer
        self.obj = obj

    def __getattr__(self, key):
        """Передаёт доступ к зависимости и оборачивает вызовы её методов в спаны."""
        fn = getattr(self.obj, key)
        if key not in (
            "handle",
            "remember",
            "history",
            "retrieve",
            "_rank",
            "count_tokens",
            "generate",
        ):
            return fn

        def call(*args, **kwargs):
            """Измеряет вызов зависимости и записывает разрешённые атрибуты без текста диалога."""
            name = "search" if key in ("retrieve", "_rank") else key
            with self.tracer.start_as_current_span(
                name, record_exception=False
            ) as span:
                try:
                    value = fn(*args, **kwargs)
                except Exception as exc:
                    span.set_attribute("error", type(exc).__name__)
                    stage = getattr(exc, "details", {}).get("stage")
                    if stage:
                        span.set_attribute("error_stage", str(stage))
                    raise
                if name == "search":
                    span.set_attribute("query_sha", digest(args[0].encode()))
                    span.set_attribute("chunks", [h["citation_id"] for h in value])
                    span.set_attribute("scores", [round(float(h["score"]), 4) for h in value])
                    span.set_attribute("versions", [str(h.get("version") or "") for h in value])
                    if key == "_rank":
                        span.set_attribute(
                            "filters", args[1].model_dump_json(exclude_none=True)
                        )
                    else:
                        span.set_attribute("period", args[2] or "")
                elif name == "generate":
                    span.set_attributes(
                        {
                            "model": value.model,
                            "prompt_sha": digest(args[0][0]["content"].encode()),
                            "output_sha": digest(value.text.encode()),
                            "finish_reason": value.finish_reason or "",
                            "temperature": float(args[1].get("temperature", 0)),
                            "max_tokens": int(args[1].get("max_tokens", 0)),
                            **value.usage,
                        }
                    )
                elif name == "handle":
                    span.set_attribute(
                        "route", value["route"] if value else "rag_answer"
                    )
                    span.set_attribute("button", bool(args[4]) if len(args) > 4 else False)
                    if value:
                        span.set_attributes(
                            {
                                "status": value["status"],
                                "fields_set": _names(value.get("fields")),
                                "missing_fields": [str(x) for x in value.get("missing_fields") or []],
                                "invalid_fields": [str(x) for x in value.get("invalid_fields") or []],
                            }
                        )
                elif name == "history":
                    span.set_attribute("read", len(value))
                    span.set_attribute("fields_read", ["question", "answer"] if value else [])
                elif name == "remember":
                    span.set_attribute("written", True)
                    span.set_attribute("fields_written", ["question", "answer"])
                    span.set_attribute("question_sha", digest(str(args[2]).encode()))
                elif name == "count_tokens":
                    span.set_attribute("sizes", value)
                return value

        return call


def turn_attributes(answer, trace_row):
    """Outcome and reasons of one turn, known as soon as the app has answered."""
    error = trace_row.get("error") or {}
    decided = trace_row.get("decisions") or []
    budget = trace_row.get("input_budget") or {}
    validation = trace_row.get("validation_error") or {}
    attrs = dict(
        outcome=answer["status"],
        steps=list(trace_row["steps"]),
        error_code=str(error.get("code", "")),
        error_stage=str(error.get("stage", "")),
        context=[h["citation_id"] for h in trace_row["context"]],
        cost_rub=0.0,
        fallback=trace_row.get("fallback") or "",
        decisions=json.dumps(decided, ensure_ascii=False, sort_keys=True),
    )
    if decided:
        attrs["decision.stage"] = decided[-1]["stage"]
        attrs["decision.rule"] = decided[-1]["rule"]
    if validation:
        attrs["validation.stage"] = validation["stage"]
        attrs["validation.codes"] = list(validation.get("codes", []))
        attrs["validation.reason"] = validation.get("reason", "")
    for k in ("system", "input", "history", "sources", "dropped_sources"):
        if k in budget:
            attrs[f"input_budget.{k}"] = budget[k]
    return attrs


def traced_turn(app, tracer, attributes):
    """Make app.turn the root span of each incoming turn.

    The span ends as soon as the app returns a validated answer, so the
    evaluator's gold comparison and journal reads stay outside the user
    latency. ``attributes()`` returns the run-level attributes for the turn.
    Returns the wrapped app; ``app.last_span`` holds the latest root span.
    """
    original = app.turn

    def turn(*args, **kwargs):
        """Открывает корневой спан на время работы приложения и дополняет его данными ответа."""
        with tracer.start_as_current_span("turn", attributes=attributes()) as span:
            answer, trace_row = original(*args, **kwargs)
            span.set_attributes(turn_attributes(answer, trace_row))
        app.last_span = span
        return answer, trace_row

    app.turn = turn
    app.last_span = None
    return app
