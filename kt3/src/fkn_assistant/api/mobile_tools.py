"""Последовательное исполнение плана Ворона в локальном HTTP-сервере iOS."""

import re
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import psycopg

from fkn_assistant.applications.deadlines import parse_deadline
from fkn_assistant.applications.schedule import ScheduleUnavailable, query_schedule
from fkn_assistant.applications.tool_plan import (
    DOCUMENTS,
    FORM_TOOLS,
    MAX_STEPS,
    clarify_deadline,
    build_plan,
)

WINDOW = timedelta(minutes=30)
MAX_SESSIONS = 128
MAX_REPLIES = 32
HELP = (
    "Могу найти ответ в документах ВШЭ, проверить занятия и перерывы, "
    "добавить дедлайн, подготовить справку или временный пропуск. "
    "Попробуй «Когда первый экзамен и напомни подготовиться за три дня до него»."
)


@dataclass
class Conversation:
    """Контекст одной сессии. Владелец фиксирован при запуске шлюза."""

    updated: datetime
    forms: dict = field(default_factory=dict)
    lesson: dict | None = None
    pending: str | None = None
    replies: OrderedDict = field(default_factory=OrderedDict)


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
    result = _reply("\n\n".join(p["text"] for p in parts), status, tools=tools)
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


def _task_text(task):
    """Показывает срок в том же часовом поясе, что и расписание."""
    due = datetime.fromisoformat(task["due"])
    return f"{task['title']} · {due:%d.%m в %H:%M} МСК"


class MobileTools:
    """Запускает только разрешённые действия из запроса, без исполнения текста ответа модели."""

    def __init__(self, agenda, answer):
        """Получает общее хранилище вкладок и проверенный вход в RAG и заявки."""
        self.agenda = agenda
        self.answer = answer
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
            return 200, reply
        if turn.request_id in state.replies:
            original, reply = state.replies[turn.request_id]
            if original != turn.question:
                return 422, {"code": "request_id_conflict"}
            return 200, reply
        steps = build_plan(turn.question, state.forms)
        if state.pending and len(steps) == 1:
            steps = clarify_deadline(state.pending, steps[0], now)
        state.pending = None
        # У Final до 15 секунд на вопрос. Оставляем запас до тайм-аута iOS.
        if len(steps) > MAX_STEPS or sum(s.name == DOCUMENTS for s in steps) > 2:
            return 200, _reply(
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
        reply = _merge(parts, tools)
        if len(steps) == 1 and steps[0].name == DOCUMENTS and not turn.request_id:
            reply.pop("tools")  # Формат ответа для предыдущей версии приложения.
        if turn.request_id and reply["status"] != "temporary_error":
            state.replies[turn.request_id] = (turn.question, reply)
            if len(state.replies) > MAX_REPLIES:
                state.replies.popitem(last=False)
        return 200, reply

    def _execute(self, step, session, now, state, tools):
        """Передаёт следующему шагу только однозначный результат расписания."""
        if step.name == "help":
            return _reply(HELP)
        if step.name == "uncertain":
            return _reply(
                "Пропустил действие. Если оно нужно, отправь отдельную команду без условия.",
                "clarify",
            )
        if step.name == "no_action":
            return _reply("Пропустил это действие.")
        if step.name == "schedule":
            state.lesson = None
            try:
                lessons, demo = self.agenda.schedule(now)
            except ScheduleUnavailable:
                tools.append("get_schedule")
                return _reply("Расписание временно недоступно.", "temporary_error")
            result = query_schedule(step.text, lessons, now)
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
            return self._create(step, now, state, tools)
        if state.forms and re.fullmatch(
            r"(?i)(да|подтверждаю|отправь|отмена|отмени)[.! ]*", step.text
        ):
            return _reply(
                "Используй кнопку на нужной карточке, чтобы подтвердить или отменить заявку.",
                "clarify",
            )
        tools.append(FORM_TOOLS.get(step.name, "search_documents"))
        reply = self.answer(session, step.text, now, target_route=step.name)
        if card := reply.get("draft"):
            state.forms[card["route"]] = card["draft_id"]
        return reply

    def _create(self, step, now, state, tools):
        """Записывает только полную задачу с однозначным будущим сроком."""
        if step.use_lesson and state.lesson and "get_schedule" not in tools:
            # Перед записью по ссылке из прошлого сообщения проверяем обновления календаря.
            try:
                current, _ = self.agenda.schedule(now)
            except ScheduleUnavailable:
                return _reply(
                    "Не удалось проверить дату занятия. Дедлайн не добавлен.",
                    "temporary_error",
                )
            if state.lesson not in current:
                state.lesson = None
                return _reply(
                    "Расписание изменилось. Запроси занятие заново. Дедлайн не добавлен.",
                    "clarify",
                )
        if step.use_lesson and not state.lesson:
            state.pending = step.text
            return _reply(
                "Дедлайн не добавлен. Уточни, к какому занятию его привязать.",
                "clarify",
            )
        spec = parse_deadline(step.text, now, state.lesson if step.use_lesson else None)
        if spec.error:
            if spec.reason in ("date", "title"):
                state.pending = step.text
            return _reply(spec.error, "clarify")
        tools.append(step.name)
        task, created = self.agenda.tasks.add(self.agenda.owner, spec.title, spec.due)
        prefix = "Добавил в дедлайны" if created else "Уже в дедлайнах"
        return _reply(f"{prefix}\n{_task_text(task)}", deadlines=[task])
