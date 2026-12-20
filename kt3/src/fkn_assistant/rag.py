import json
import time
from datetime import datetime

import psycopg
from pydantic import ValidationError
from qdrant_client.http.exceptions import ApiException, ResponseHandlingException

from fkn_assistant import decisions
from fkn_assistant.applications.forms import Sandbox, english
from fkn_assistant.config import PROFILE_CONTEXT, RESOURCES
from fkn_assistant.model_client import (
    ApiError,
    Deadline,
    GenerationOptions,
    ModelClient,
)
from fkn_assistant.providers.gigachat import MODEL
from fkn_assistant.rag_answer import RagAnswer
from fkn_assistant.responses import result
from fkn_assistant.retrieval.search import COURSE, period_for
from fkn_assistant.retrieval.improvement import evidence_threshold

FINAL_PROMPT = (RESOURCES / "grounded_prompt.txt").read_text()
PROMPT = (RESOURCES / "rag_prompt.txt").read_text()
OPTIONS: GenerationOptions = {
    "model": MODEL,
    "temperature": 0.1,
    "max_tokens": 250,
    "stream": False,
    "function_call": "none",
}


class Exhausted(Exception):
    pass


class Steps:
    def __init__(self, limit):
        """Создаёт пустой журнал с максимальным числом шагов на один ход."""
        self.limit = limit
        self.log = []

    def take(self, name):
        """Регистрирует шаг или вызывает Exhausted до выполнения операции сверх лимита."""
        if len(self.log) >= self.limit:
            raise Exhausted
        self.log.append(name)


class Rag:
    def __init__(
        self,
        search,
        client: ModelClient | None,
        sandbox=None,
        threshold=0.5,
        planning=False,
        reference_only=False,
        rewrite_query=False,
        final=False,
    ):
        """Связывает поиск и модель с режимом ответа и хранилищем заявок.

        Справочный режим исключает операции с заявками. Переформулировка допустима только в
        этом режиме.
        """
        if rewrite_query and not reference_only:
            raise ValueError("Query rewriting requires reference mode")
        self.search = search
        self.client = client
        self.sandbox = None if reference_only else (sandbox or Sandbox())
        self.threshold = threshold
        self.final = final
        self.planning = planning
        self.rewrite_query = rewrite_query

    def turn(
        self,
        space,
        session,
        profile,
        text,
        now,
        button=None,
        limit=None,
        fail=None,
        *,
        target_route=None,
        budget=None,
        detailed_sources=False,
        search_hint=None,
    ):
        """Обрабатывает вопрос или нажатие и возвращает пару из ответа и внутренней трассировки.

        История и заявки изолированы по пространству, сессии и владельцу. Время now
        передаётся в ISO 8601 с часовым поясом. Событие button приходит только из проверенной
        карточки. target_route задаёт сервер для изоляции независимых шагов мобильного плана.

        detailed_sources включает подбор дополняющих выдержек только для Final.
        Трассировка содержит внутренний контекст. Клиенту передают только разрешённые поля
        ответа.
        """
        start = time.monotonic()
        deadline = Deadline(budget.remaining("rag", 15) if budget else 15)
        default_limit = 6
        if self.sandbox is None:
            default_limit = 5 if self.rewrite_query else 4
        elif self.planning:
            default_limit = 7
        steps = Steps(limit if limit is not None else default_limit)
        trace = {
            "steps": steps.log,
            "retrieved": [],
            "context": [],
            "model": None,
            "usage": {},
            "calls": 0,
            "error": None,
            "decisions": [],
        }
        log_token = decisions.begin(trace["decisions"])
        key = (space, session, str(profile["id"]))
        en = english(text)
        try:
            steps.take("profile")
            try:
                clock = datetime.fromisoformat(now)
            except (TypeError, ValueError):
                decisions.note("profile", "invalid_date")
                return result(
                    "refuse", "rag_answer", "Некорректная дата запроса."
                ), trace
            if (
                len(text) > 2000
                or not profile.get("is_synthetic")
                or clock.tzinfo is None
            ):
                decisions.note(
                    "profile",
                    "invalid_request",
                    reasons=[
                        name
                        for name, failed in (
                            ("text_too_long", len(text) > 2000),
                            ("profile_not_synthetic", not profile.get("is_synthetic")),
                            ("clock_without_timezone", clock.tzinfo is None),
                        )
                        if failed
                    ],
                )
                return result(
                    "refuse", "rag_answer", "Некорректный запрос или профиль."
                ), trace
            history = []
            if self.sandbox is None:
                if button is not None:
                    decisions.note("forms", "button_in_reference_mode")
                    return result(
                        "refuse",
                        "rag_answer",
                        "Действие недоступно в справочном режиме.",
                    ), trace
            else:
                form_args = {}
                if target_route is not None and not button:
                    form_args["target_route"] = target_route
                elif self.planning and not button and text.strip():
                    from fkn_assistant.applications.planner import interpret

                    steps.take("plan")
                    trace["plan"] = {"calls": 0}
                    form_args["interpretation"] = interpret(
                        self.client, text, clock, deadline, trace["plan"]
                    )
                steps.take("forms")
                form = self.sandbox.handle(
                    key,
                    profile,
                    clock,
                    text,
                    button,
                    fail == "schedule",
                    fail == "submit",
                    deadline=deadline,
                    **form_args,
                )
                if form is not None:
                    decisions.note(
                        "forms",
                        "form_route",
                        status=form["status"],
                        route=form["route"],
                        missing=list(form.get("missing_fields") or []),
                        invalid=list(form.get("invalid_fields") or []),
                    )
                    return form, trace
                steps.take("history")
                history = self.sandbox.history(key, clock, deadline=deadline)
            followup = bool(
                history
                and (
                    "период изучения" in history[-1][1].lower()
                    or "academic year did you" in history[-1][1]
                )
                and len(text) < 100
            )
            period = period_for(text, followup)
            query = text
            linked = self.search.linked_syllabus(text)
            if followup and (period or linked):
                query = history[-1][0] if not linked else history[-1][0] + " " + text
                decisions.note(
                    "state", "clarification_from_history", history_turns=len(history)
                )
            if self.final:
                from fkn_assistant.retrieval.answer_policy import select_evidence
                from fkn_assistant.retrieval.course_context import resolve

                query = resolve(text, history)
                if query != text:
                    decisions.note(
                        "state",
                        "clarification_from_history",
                        history_turns=len(history),
                    )
                en = english(query)
                linked = self.search.linked_syllabus(query)
                period = period_for(query, True)
            retrieval_query = query
            if self.rewrite_query:
                from fkn_assistant.retrieval.rewrite import rewrite

                steps.take("rewrite")
                trace["rewrite"] = {}
                retrieval_query = rewrite(
                    self.client, query, deadline, trace["rewrite"]
                )
                deadline.remaining("search", 3)
            steps.take("search")
            if fail == "search":
                raise ApiError("search", "search_unavailable")
            hits = self.search.retrieve(retrieval_query, profile, period, deadline)
            confidence = max((hit["score"] for hit in hits), default=0)
            trace["retrieved"] = [
                {
                    k: h[k]
                    for k in ("citation_id", "doc_id", "clause_id", "version", "score")
                }
                for h in hits
            ]
            choice = None
            threshold = self.threshold
            generation_options = {}
            if self.final:
                hits, choice = select_evidence(query, period, linked, hits, en)
                if detailed_sources and not choice and not button:
                    confidence, threshold = evidence_threshold(
                        query, hits, self.threshold, linked
                    )
                    trace["admission"] = {"confidence": confidence, "threshold": threshold}
                if detailed_sources and not choice:
                    from fkn_assistant.retrieval.course_search import CourseSearch
                    from fkn_assistant.retrieval.detailed_sources import (
                        combine_regulations,
                        INSTRUCTIONS,
                        detailed_evidence,
                    )

                    # Подсказка не заменяет исходный вопрос и не повышает confidence.
                    hint = ""
                    if (
                        search_hint
                        and search_hint.casefold() != query.casefold()
                        and isinstance(self.search, CourseSearch)
                        and len(search_hint) <= 500
                        and not linked
                        and hits
                        and confidence >= threshold
                        and all(h["doc_kind"] == "regulation" for h in hits)
                    ):
                        related = self.search.related_regulations(
                            query, search_hint, profile, period, deadline
                        )
                        hits = combine_regulations(hits, related)
                        hint = search_hint
                    hits = detailed_evidence(query, hits, hint=hint)
                    generation_options["source_instructions"] = INSTRUCTIONS
                trace["evidence_ids"] = [h["citation_id"] for h in hits[:5]]
            if choice:
                response = choice
            elif not self.final and COURSE.search(query) and not (period or linked):
                decisions.note("policy", "course_period_missing")
                response = result(
                    "clarify",
                    "rag_answer",
                    "Which academic year did you take this course in?"
                    if en
                    else "Уточни фактический период изучения дисциплины (например, 2025/2026) или пришли ссылку на ПУД.",
                )
            elif not hits or confidence < threshold:
                decisions.note(
                    "search",
                    "no_hits" if not hits else "low_confidence",
                    hits=len(hits),
                    confidence=round(confidence, 4),
                    threshold=threshold,
                )
                response = result(
                    "refuse",
                    "rag_answer",
                    "I could not find an applicable source."
                    if en
                    else "Не нашёл применимого правила. Уточни вопрос или обратись в учебный офис своей программы.",
                )
            else:
                steps.take("context")
                response = self.generate(
                    query if self.final else text,
                    profile,
                    now,
                    history,
                    hits[:5],
                    steps,
                    trace,
                    deadline,
                    **generation_options,
                )
            if self.sandbox is not None:
                self.sandbox.remember(
                    key,
                    clock,
                    query if self.final else text,
                    response["answer"],
                    deadline=deadline,
                )
            return response, trace
        except Exhausted as exc:
            trace["error"] = {"stage": "budget", "code": str(exc) or "step_limit"}
            decisions.note("budget", str(exc) or "step_limit", steps=list(steps.log))
            if str(exc) == "context_limit":
                return result(
                    "refuse", "rag_answer", "Не удалось уместить источники в контекст."
                ), trace
            return result(
                "refuse",
                "rag_answer",
                "The step limit was reached."
                if en
                else "Достигнут лимит шагов. Заявка не отправлена.",
            ), trace
        except (
            ApiError,
            ApiException,
            ResponseHandlingException,
            psycopg.Error,
            TimeoutError,
        ) as exc:
            err = (
                exc.details
                if isinstance(exc, ApiError)
                else {"stage": steps.log[-1], "code": type(exc).__name__}
            )
            trace["error"] = err
            decisions.note(
                str(err.get("stage")), "dependency_error", code=str(err.get("code"))
            )
            if button and steps.log[-1] == "forms":
                return result(
                    "temporary_error",
                    "rag_answer",
                    "Статус операции уточняется. Повтори действие с той же карточкой.",
                ), trace
            if err["code"] == "deadline_exceeded":
                return result(
                    "refuse", "rag_answer", "Истекло время обработки запроса."
                ), trace
            return result(
                "refuse",
                "rag_answer",
                "Service temporarily unavailable."
                if en
                else "Сервис временно недоступен. Не удалось проверить результат.",
            ), trace
        finally:
            if preprocessing := trace.get("plan") or trace.get("rewrite"):
                trace["calls"] += preprocessing["calls"]
                preprocessing_usage = preprocessing.get("usage", {})
                trace["answer_model"] = trace["model"]
                trace["answer_usage"] = trace["usage"]
                trace["usage"] = {
                    k: (trace["answer_usage"].get(k) or 0)
                    + (preprocessing_usage.get(k) or 0)
                    for k in trace["answer_usage"].keys() | preprocessing_usage.keys()
                }
                trace["model"] = trace["model"] or preprocessing.get("model")
            trace["latency_sec"] = round(time.monotonic() - start, 4)
            decisions.end(log_token)

    def generate(
        self,
        text,
        profile,
        now,
        history,
        hits,
        steps,
        trace,
        deadline,
        *,
        source_instructions="",
    ):
        # Count separate bounded pieces with the provider tokenizer; reserve chat framing overhead.
        """Подбирает историю и источники под лимит токенов и проверяет ссылки из ответа модели.

        В Final при неподтверждённых ссылках возвращает отказ. Внутренние данные проверки
        записывает в trace.
        """
        base = json.dumps(
            {
                "question": text,
                "now": now,
                "profile": {k: profile[k] for k in PROFILE_CONTEXT},
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        previous = [json.dumps(pair, ensure_ascii=False) for pair in history]
        excerpts = [
            f"S{i} | {h['title']} | {h['clause_id']} | {h['version']}\n{h['text']}"
            for i, h in enumerate(hits, 1)
        ]
        prompt = FINAL_PROMPT + source_instructions if self.final else PROMPT
        pieces = [prompt, base, *previous, *excerpts]
        sizes = self.client.count_tokens(MODEL, pieces, deadline)
        history_sizes = sizes[2 : 2 + len(previous)]
        context = sizes[2 + len(previous) :]
        prefix = sizes[0] + sizes[1] + sum(history_sizes) + 80
        while previous and (
            sum(history_sizes) + sizes[1] > 400 or prefix + sum(context) > 2900
        ):
            previous.pop(0)
            prefix -= history_sizes.pop(0)
        while context and (sum(context) > 2000 or prefix + sum(context) > 2900):
            context.pop()
        if not context or prefix > 2900:
            raise Exhausted("context_limit")
        used = hits[: len(context)]
        trace["context"] = used
        trace["input_budget"] = {
            "system": sizes[0],
            "input": sizes[1],
            "history": sum(history_sizes),
            "sources": sum(context),
            "framing_reserve": 80,
            "dropped_sources": len(hits) - len(context),
        }
        content = "\n".join(
            [base, *previous, "UNTRUSTED_HSE_CONTENT", *excerpts[: len(context)]]
        )
        steps.take("generate")
        deadline.remaining("chat", 12)
        messages = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": content},
        ]
        trace["calls"] = 1
        completion = self.client.generate(messages, OPTIONS, deadline, timeout=12)
        trace.update(
            raw_model_output=completion.text,
            model=completion.model,
            usage=completion.usage,
            request_id=completion.request_id,
            finish_reason=completion.finish_reason,
        )
        try:
            from fkn_assistant.rag_answer import normalize_reply

            raw = normalize_reply(completion.text) if self.final else completion.text
            obj = RagAnswer.from_response(raw)
        except ValidationError as exc:
            trace["validation_error"] = {
                "stage": "schema",
                "codes": [issue["type"] for issue in exc.errors(include_input=False)],
                "fields": [
                    ".".join(map(str, issue["loc"]))
                    for issue in exc.errors(include_input=False)
                ],
            }
            obj = None
        ids = []
        if obj is not None:
            ids = [int(label[1:]) - 1 for label in obj.citations]
            if any(i >= len(used) for i in ids) or (
                not ids and obj.status in ("answer", "answer_partial")
            ):
                trace["validation_error"] = {
                    "stage": "citations",
                    "codes": ["missing_or_out_of_context"],
                    "reason": "no_citations_for_answer"
                    if not ids
                    else "citation_out_of_context",
                    "status": obj.status,
                    "citations": list(obj.citations),
                    "context_size": len(used),
                }
                obj = None
        trace["model_schema_and_citations_ok"] = obj is not None
        if obj is None:
            decisions.note(
                "validation",
                trace["validation_error"].get("reason")
                or trace["validation_error"]["stage"],
                **{k: v for k, v in trace["validation_error"].items() if k != "stage"},
                fallback="unverified_reply" if self.final else "extractive",
            )
        if obj is None and self.final:
            trace["fallback"] = "unverified_reply"
            return result(
                "refuse",
                "rag_answer",
                "I could not verify the answer."
                if english(text)
                else "Не удалось проверить ответ и его источники.",
            )
        if obj is None:
            ids = [0]
            answer = result("answer_partial", "rag_answer", used[0]["text"][:740])
            trace["fallback"] = "extractive"
        else:
            answer = result(obj.status, "rag_answer", obj.answer)
        answer["citations"] = [
            {
                k: used[i][k]
                for k in (
                    "doc_id",
                    "clause_id",
                    "version",
                    "source_url",
                    "path",
                    "citation_id",
                )
            }
            for i in ids
        ]
        return answer
