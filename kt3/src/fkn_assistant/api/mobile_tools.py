"""Выполнение вызовов GigaChat и отдельный локальный режим мобильного приложения."""

import logging
import re
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import psycopg

from fkn_assistant.applications.deadlines import (
    is_deadline_write,
    named_lesson,
    parse_deadline,
)
from fkn_assistant.applications.schedule import (
    ScheduleUnavailable,
    generic_lesson_reference,
    matches_calendar_request,
    summarize_lessons,
    query_schedule,
    standalone_event,
)
from fkn_assistant.applications.tool_agent import InvalidCall, ToolAgent
from fkn_assistant.model_client import ApiError
from fkn_assistant.applications.tool_plan import (
    DOCUMENTS,
    FORM_TOOLS,
    MAX_STEPS,
    clarify_deadline,
    build_plan,
    message_fragments,
)

WINDOW = timedelta(minutes=30)
MAX_SESSIONS = 128
MAX_REPLIES = 32
HELP = (
    "Могу найти ответ в документах ВШЭ, проверить занятия и перерывы, "
    "добавить дедлайн, подготовить справку или временный пропуск. "
    "Попробуй «Когда первый экзамен и напомни подготовиться за три дня до него»."
)
CONDITIONAL_ACTION = re.compile(
    r"\b(?:если|при условии|в случае)\b[^?!;]*?\b(?:запиши|добавь|напомни|поставь|создай|внеси|запланируй)(?:те)?\b",
    re.I,
)
CONFIRM_TASK = "Пока ничего не записал. Подтверди действие отдельным сообщением с названием и сроком."


@dataclass
class Conversation:
    """Контекст одной сессии. Владелец фиксирован при запуске шлюза."""

    updated: datetime
    forms: dict = field(default_factory=dict)
    form_status: dict = field(default_factory=dict)
    selection: list = field(default_factory=list)
    previous_tasks: list = field(default_factory=list)
    lesson: dict | None = None
    pending: str | None = None
    replies: OrderedDict = field(default_factory=OrderedDict)
    recent: deque = field(default_factory=lambda: deque(maxlen=4))


def _reply(text, status="answer", **extras):
    """Формирует публичную часть результата без внутренних данных профиля."""
    return dict(text=text, status=status, sources=[], **extras)


def _merge(parts, tools):
    """Сохраняет результаты независимых шагов и только последнюю версию каждой карточки."""
    if len(parts) == 1:
        return {**parts[0], "tools": tools}
    statuses = {p["status"] for p in parts}
    if len(statuses) == 1:
        status = parts[0]["status"]
    elif statuses <= {"answer", "draft_ready"}:
        status = "draft_ready"
    else:
        status = "partial"
    result = _reply(
        "\n\n".join(dict.fromkeys(p["text"] for p in parts)), status, tools=tools
    )
    cards = {}
    for part in parts:
        for key in ("sources", "lessons", "deadlines"):
            for item in part.get(key, []):
                if item not in result.setdefault(key, []):
                    result[key].append(item)
        if "demo" in part:
            result["demo"] = part["demo"]
        if card := part.get("draft"):
            cards[card["route"]] = card
            result["draft"] = card
    if len(cards) > 1:
        result["drafts"] = list(cards.values())
    return result


def _refresh_lessons(prior, current):
    """Проверяет каждое событие в свежем календаре и не копирует старые ссылки."""

    def identity(item):
        """Определяет стабильные поля занятия независимо от аудитории и ссылки."""
        return (item["kind"], item["title"], item["start"])

    wanted = {identity(item) for item in prior}
    fresh = [item for item in current if identity(item) in wanted]
    return fresh if {identity(item) for item in fresh} == wanted else []


def _summarize_calendar(parts, question):
    """Сводит несколько ответов за отдельные дни без повторного подсчёта пар."""
    pieces = [p for p in parts if "lessons" in p and p["status"] == "answer"]
    if len(pieces) < 2 or not summarize_lessons(question, []):
        return
    selected = []
    details = []
    for piece in pieces:
        summary = summarize_lessons(question, piece["lessons"])
        if not piece["text"].startswith(summary):
            return  # Нельзя пересчитать по карточкам, если часть списка за пределами экрана.
        for item in piece["lessons"]:
            if item not in selected:
                selected.append(item)
        details.extend(piece["text"][len(summary) :].strip().split("\n\n"))
    pieces[0].update(
        text="\n\n".join(
            [
                summarize_lessons(question, selected),
                *dict.fromkeys(filter(None, details)),
            ]
        ),
        lessons=selected,
    )
    parts[:] = [p for p in parts if p is pieces[0] or p not in pieces[1:]]


def _task_text(task):
    """Показывает срок в том же часовом поясе, что и расписание."""
    due = datetime.fromisoformat(task["due"])
    return f"{task['title']} · {due:%d.%m в %H:%M} МСК"


class MobileTools:
    """Запускает только разрешённые действия из запроса, без исполнения текста ответа модели."""

    def __init__(self, agenda, answer, *, chooser):
        """Получает общее хранилище вкладок и проверенный вход в RAG и заявки."""
        self.agenda = agenda
        self.answer = answer
        self.chooser = chooser
        self.sessions = OrderedDict()

    def _context(self, session, now):
        """Ограничивает размер истории и забывает контекст после получаса тишины."""
        while (
            self.sessions and now - next(iter(self.sessions.values())).updated >= WINDOW
        ):
            self.sessions.popitem(last=False)
        state = self.sessions.pop(session, None) or Conversation(now)
        state.updated = now
        self.sessions[session] = state
        if len(self.sessions) > MAX_SESSIONS:
            self.sessions.popitem(last=False)
        return state

    def run(self, turn, now):
        """Обрабатывает один ход. Нажатия и повторы обходят планировщик."""
        state = self._context(turn.session_id, now)
        if turn.button:
            button = turn.button.model_dump(mode="json")
            reply = self.answer(turn.session_id, "", now, button=button)
            if reply["status"] in ("submitted", "cancelled"):
                route = reply["route"]
                if state.forms.get(route) == button["draft_id"]:
                    state.forms.pop(route)
                    state.form_status.pop(FORM_TOOLS[route], None)
            return 200, reply
        if turn.request_id in state.replies:
            original, reply = state.replies[turn.request_id]
            if original != turn.question:
                return 422, {"code": "request_id_conflict"}
            return 200, reply
        if self.chooser is None:
            reply = self._local(turn, now, state)
        else:
            reply = self._model(turn, now, state)
        if not turn.request_id and reply.get("tools") == ["search_documents"]:
            reply.pop("tools")  # Совместимость с предыдущей версией приложения.
        if turn.request_id and reply["status"] != "temporary_error":
            state.replies[turn.request_id] = (turn.question, reply)
            if len(state.replies) > MAX_REPLIES:
                state.replies.popitem(last=False)
        return 200, reply

    def _local(self, turn, now, state):
        """Обслуживает явный режим --tools-only, в котором нет внешнего клиента."""
        steps = build_plan(turn.question, state.forms)
        if state.pending and len(steps) == 1:
            steps = clarify_deadline(state.pending, steps[0], now)
        state.pending = None
        # У Final до 15 секунд на вопрос. Оставляем запас до тайм-аута iOS.
        if len(steps) > MAX_STEPS or sum(s.name == DOCUMENTS for s in steps) > 2:
            return _reply(
                "Раздели запрос на несколько сообщений. Действия ещё не выполнены.",
                "clarify",
                tools=[],
            )
        parts, tools = [], []
        for step in steps:
            try:
                part = self._execute(step, turn.session_id, now, state, tools)
            except (psycopg.Error, TimeoutError):
                part = _reply(
                    "Не удалось проверить результат этого шага. Проверь данные во вкладке.",
                    "temporary_error",
                )
            parts.append(part)
        return _merge(parts, tools)

    def _model(self, turn, now, state):
        """Запрашивает новое решение после каждого результата, сохраняя уже сделанное."""
        agent = ToolAgent(self.chooser, turn.question, now, state)
        parts, tools = [], []
        pending = state.pending
        state.pending = None
        pending_parts = {}
        try:
            while True:
                step = agent.choose()
                if step is None:
                    if not parts:
                        parts.append(self._clarify(agent, state, now, tools))
                    break
                if step.name == "clarify" and any(
                    p["status"] == "clarify" for p in parts
                ):
                    break
                part = self._execute(step, turn.session_id, now, state, tools, agent)
                if step.name == "create_deadline":
                    key = agent.last_literal
                    if part["status"] == "clarify":
                        pending_parts[key] = part
                    elif part.get("deadlines") and key in pending_parts:
                        # Не показываем промежуточный отказ после успешного поиска занятия.
                        previous = pending_parts.pop(key)
                        parts = [p for p in parts if p is not previous]
                        if state.pending == step.text:
                            state.pending = None
                parts.append(part)
                if step.name == "clarify":
                    break
                agent.observe(part)
        except InvalidCall as exc:
            logging.getLogger(__name__).info(
                "tool_call_rejected reason=%s completed_steps=%d", str(exc), len(tools)
            )
            if not parts:
                state.pending = pending
            if not (
                str(exc) == "repeated_or_excess_call"
                and pending_parts
                and len(agent.calls) < MAX_STEPS
            ):
                parts.append(
                    _reply(
                        "Не удалось проверить следующий шаг. Уточни просьбу отдельным сообщением.",
                        "clarify",
                    )
                )
        except (ApiError, TimeoutError, psycopg.Error):
            parts.append(
                _reply(
                    "Не удалось выполнить следующий шаг. Попробуй позже.",
                    "temporary_error",
                )
            )

        if (
            CONDITIONAL_ACTION.search(turn.question)
            and all(p["status"] == "answer" for p in parts)
            and "create_deadline" not in tools
        ):
            parts.append(_reply(CONFIRM_TASK, "clarify"))
        _summarize_calendar(parts, agent.message)
        result = _merge(parts, tools)
        if result["status"] == "temporary_error":
            state.pending = pending
        else:
            state.selection = result.get("lessons", [])
            state.lesson = state.selection[0] if len(state.selection) == 1 else None
            state.previous_tasks = result.get("deadlines", [])
            state.recent.append(
                {
                    "message": turn.question[:400],
                    "tools": list(tools),
                    "outcome": result["status"],
                }
            )
        return result

    @staticmethod
    def _clarify(agent, state, now, tools):
        """Объясняет недостающее поле или ограничение. Не совершает действий за модель."""
        if agent:
            if agent.guidance:
                return _reply(agent.guidance, "clarify")
            if CONDITIONAL_ACTION.search(agent.message):
                return _reply(CONFIRM_TASK, "clarify")
            if len(agent.requests) == 1 and "create_deadline" not in tools:
                request = next(iter(agent.requests.values()))
                spec = parse_deadline(request, now, day_context=agent.message)
                if spec.reason in ("date", "time", "title", "lesson"):
                    state.pending = request
                    return _reply(spec.error, "clarify")
            # При сомнении можно подсказать, чего не хватает, без разрешения на запись.
            if not agent.requests and "create_deadline" not in tools:
                tail = message_fragments(agent.message)[-1]
                if (
                    is_deadline_write(tail)
                    and parse_deadline(tail, now).reason == "date"
                ):
                    return _reply(
                        "На какую дату и время поставить напоминание? Укажи дело и срок вместе.",
                        "clarify",
                    )
        if state.forms:
            if "draft_ready" in state.form_status.values():
                return _reply(
                    "Сообщение не отправляет заявку. Проверь данные и нажми «Подтвердить» на карточке.",
                    "clarify",
                )
            return _reply(
                "Уточни недостающие данные на карточке. После этого сможешь подтвердить заявку.",
                "clarify",
            )
        return _reply("Уточни, что нужно найти или сделать.", "clarify")

    def _execute(self, step, session, now, state, tools, agent=None):
        """Передаёт следующему шагу только однозначный результат расписания."""
        if step.name == "help":
            return _reply(HELP)
        if step.name == "clarify":
            return self._clarify(agent, state, now, tools)
        if step.name == "uncertain":
            return _reply(
                "Пропустил действие. Если оно нужно, отправь отдельную команду без условия.",
                "clarify",
            )
        if step.name == "no_action":
            return _reply("Пропустил это действие.")
        if step.name in ("schedule", "get_schedule", "get_breaks"):
            if step.name != "get_breaks":
                state.lesson = None
            try:
                lessons, demo = self.agenda.schedule(now)
            except ScheduleUnavailable:
                tools.append(step.name if agent else "get_schedule")
                return _reply("Расписание временно недоступно.", "temporary_error")
            query = step.text
            ref = step.lesson_ref
            if agent and step.name == "get_schedule" and not ref:
                # Интерпретируем явную отсылку только внутри уже выбранного моделью календаря.
                if agent.previous_list and re.search(
                    r"\b(?:из них|из этих|из названных|среди них)\b",
                    agent.message,
                    re.I,
                ):
                    ref = "previous_list"
                elif "previous" in agent.lessons and re.search(
                    r"\b(?:туда|на него|на не[её]|на эту пару)\b", agent.message, re.I
                ):
                    ref = "previous"
            if agent and step.name == "get_schedule" and ref:
                prior = (
                    agent.previous_list
                    if ref == "previous_list"
                    else [agent.lessons[ref]]
                )
                lessons = _refresh_lessons(prior, lessons)
                if ref == "previous_list" and not agent.requests:
                    query = agent.message
                if len(lessons) != len(prior):
                    tools.append(step.name)
                    return _reply(
                        "Расписание изменилось. Уточни занятие и дату.", "clarify"
                    )
            if (
                step.name == "get_schedule"
                and agent
                and not ref
                and not state.recent
                and not agent.requests
                and len(message_fragments(agent.message)) == 1
                and standalone_event(agent.message, lessons)
            ):
                # Для однозначного самостоятельного вопроса сохраняем исходные ограничения.
                # В частности, сегодняшняя дата не должна появляться при перефразировании.
                query = agent.message
            result = query_schedule(
                query,
                lessons,
                now,
                tool=step.name if agent else None,
                requested_fields=agent.message if agent else "",
                referenced=bool(ref),
            )
            tools.append(result.tool)
            if len(result.lessons) == 1:
                state.lesson = result.lessons[0]
            return _reply(result.text, lessons=result.lessons, demo=demo)
        if step.name == "list_deadlines":
            tools.append(step.name)
            tasks = [
                d
                for d in self.agenda.tasks.list(self.agenda.owner)
                if not d["completed"]
            ]
            lines = "\n".join(map(_task_text, tasks))
            return _reply(
                "Активные дедлайны\n" + lines if lines else "Активных дедлайнов нет.",
                deadlines=tasks,
            )
        if step.name == "create_deadline":
            lesson = agent.lessons.get(step.lesson_ref) if agent else state.lesson
            return self._create(step, now, state, tools, lesson, agent)
        if (
            agent is None
            and state.forms
            and re.fullmatch(
                r"(?i)(да|подтверждаю|отправь|отмена|отмени)[.! ]*", step.text
            )
        ):
            return _reply(
                "Используй кнопку на нужной карточке, чтобы подтвердить или отменить заявку.",
                "clarify",
            )
        tools.append(FORM_TOOLS.get(step.name, "search_documents"))
        query = step.text
        if (
            agent
            and step.name == DOCUMENTS
            and not state.recent
            and not agent.requests
            and not agent.forms
            and len(tools) == 1
            and agent.message.count("?") <= 1
        ):
            # При первом поиске не теряем цифры и условия в пересказе модели.
            query = agent.message
        reply = self.answer(
            session,
            query,
            now,
            target_route=step.name,
            budget=agent.deadline if agent else None,
            search_hint=step.text if query != step.text else None,
        )
        if card := reply.get("draft"):
            state.forms[card["route"]] = card["draft_id"]
            state.form_status[FORM_TOOLS[card["route"]]] = reply["status"]
        return reply

    def _create(self, step, now, state, tools, lesson, agent=None):
        """Записывает только полную задачу с однозначным будущим сроком."""
        explicit = step.lesson_ref and named_lesson(step.text)
        if step.use_lesson and lesson and (explicit or "get_schedule" not in tools):
            # Сверяем привязку даты с исходной просьбой, даже если модель перефразировала поиск.
            try:
                current, _ = self.agenda.schedule(now)
            except ScheduleUnavailable:
                return _reply(
                    "Не удалось проверить дату занятия. Дедлайн не добавлен.",
                    "temporary_error",
                )
            if lesson not in current:
                state.lesson = None
                return _reply(
                    "Расписание изменилось. Запроси занятие заново. Дедлайн не добавлен.",
                    "clarify",
                )
            if (
                explicit
                and not (
                    len(agent.lessons) == 1
                    and generic_lesson_reference(step.text, current)
                    and (
                        step.lesson_ref == "previous"
                        or matches_calendar_request(
                            [
                                p
                                for p in agent.parts
                                if p not in agent.requests.values()
                            ],
                            lesson,
                            current,
                            now,
                        )
                    )
                )
                and query_schedule(step.text, current, now, tool="get_schedule").lessons
                != [lesson]
            ):
                state.lesson = None
                lesson = None
        if step.use_lesson and not lesson:
            state.pending = step.text
            return _reply(
                "Дедлайн не добавлен. Уточни, к какому занятию его привязать.",
                "clarify",
            )
        task_ref = None
        if step.use_task:
            previous = agent.previous_tasks
            if len(previous) != 1 or previous[0] not in self.agenda.tasks.list(
                self.agenda.owner
            ):
                return _reply(
                    "Уточни задачу и её текущий срок. Напоминание не добавлено.",
                    "clarify",
                )
            task_ref = previous[0]
        spec = parse_deadline(
            step.text,
            now,
            lesson if step.use_lesson else None,
            task=task_ref,
            day_context=agent.message if agent else None,
            fields=step.deadline_fields,
        )
        if spec.error:
            if spec.reason in ("date", "time", "title"):
                state.pending = step.text
            return _reply(spec.error, "clarify")
        tools.append(step.name)
        task, created = self.agenda.tasks.add(self.agenda.owner, spec.title, spec.due)
        prefix = "Добавил в дедлайны" if created else "Уже в дедлайнах"
        return _reply(f"{prefix}\n{_task_text(task)}", deadlines=[task])
