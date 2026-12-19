"""Loopback transport for the iOS client. Use the same Final pipeline as fkn-ask."""

import argparse
import json
import os
import re
from contextlib import ExitStack
from datetime import datetime
from http.server import HTTPServer
from urllib.parse import urlsplit
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from fkn_assistant.api.contracts import Button
from fkn_assistant.api.http import handler_for
from fkn_assistant.api.mobile_tools import MobileTools
from fkn_assistant.api.student import Agenda
from fkn_assistant.applications.forms import Sandbox
from fkn_assistant.applications.schedule import load_schedule
from fkn_assistant.applications.tool_plan import DOCUMENTS
from fkn_assistant.config import REPO, RESOURCES
from fkn_assistant.providers.gigachat import GigaChat
from fkn_assistant.rag import Rag
from fkn_assistant.retrieval.course_search import CourseSearch
from fkn_assistant.retrieval.retrieval_config import calibration
from fkn_assistant.snapshot import snapshot


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    session_id: UUID
    request_id: UUID | None = None
    question: str = Field(default="", max_length=2000)
    button: Button | None = None

    @model_validator(mode="after")
    def check_action(self):
        """Требует ровно одно действие. Для подтверждения дополнительно нужен токен карточки."""
        if bool(self.question) == bool(self.button) or "\x00" in self.question:
            raise ValueError("Supply either a question or a button")
        if (
            self.button
            and self.button.action == "confirm"
            and not self.button.confirmation
        ):
            raise ValueError("Missing confirmation")
        return self


def source_link(value):
    """Возвращает только HTTPS-адрес ВШЭ без имени пользователя и нестандартного порта."""
    if not isinstance(value, str):
        return None
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
        if (
            parts.scheme == "https"
            and parts.username is None
            and parts.port in (None, 443)
            and (host == "hse.ru" or host.endswith(".hse.ru"))
        ):
            return value
    except ValueError:
        pass
    return None


_SEPARATOR = r"\s*(?:[,;]|и|and)\s*"
_MARKERS = rf"S[1-5](?:{_SEPARATOR}S[1-5])*"
_BRACKETED = rf"\[\s*{_MARKERS}\s*\]"
_SOURCE = r"(?:источники?|sources?)"
_REFERENCE = rf"\s*(?:(?:пп?\.|см\.|{_SOURCE})\s*:?\s*)?{_MARKERS}\s*"
_INLINE_CITATION = re.compile(
    rf"[ \t]*(?:\[{_REFERENCE}\]|\({_REFERENCE}\)|【{_REFERENCE}】)", re.I
)
# Обособленная подпись в конце ответа может содержать метки без скобок.
_SOURCE_LINE = re.compile(
    rf"(?:^|(?<=[.!?])\s+|\n+){_SOURCE}\s*:\s*"
    rf"(?:{_MARKERS}|{_BRACKETED}(?:{_SEPARATOR}{_BRACKETED})*)\.?\s*$",
    re.I,
)


def _display_text(text, labels):
    """Убирает из текста только ссылки на уже показанные карточки источников."""

    def remove_verified(match):
        """Сохраняет упоминания, отсутствующие в проверенном списке ссылок."""
        referenced = set(re.findall(r"S[1-5]", match[0].upper()))
        return "" if referenced <= labels else match[0]

    body = _SOURCE_LINE.sub(remove_verified, text)
    return _INLINE_CITATION.sub(remove_verified, body).strip() or text


def mobile_reply(answer, trace):
    # Return only citations selected and checked by Rag.generate. Keep the trace
    # (including the prompt, file paths and discarded passages) on the server.
    """Готовит публичный ответ iOS без внутренней трассировки и путей к файлам.

    Передаёт клиенту поля активной заявки и версию карточки, необходимые для следующего
    нажатия.
    """
    context = {
        hit["citation_id"]: (f"S{i}", hit["title"])
        for i, hit in enumerate(trace["context"], 1)
    }
    sources = []
    labels = set()
    for ref in answer["citations"]:
        if ref.get("source_kind") == "synthetic":
            continue
        label, title = context.get(ref["citation_id"], (None, None))
        if label:
            labels.add(label)
        source = {
            "title": title or ref["doc_id"],
            "clause": ref["clause_id"],
            "version": ref["version"],
            "url": source_link(ref.get("source_url")),
        }
        if source not in sources:
            sources.append(source)
    text = _display_text(answer["answer"], labels) if labels else answer["answer"]
    reply = {"status": answer["status"], "text": text, "sources": sources}
    if answer.get("draft_id") and answer["status"] in ("clarify", "draft_ready"):
        reply["draft"] = {
            "route": answer["route"],
            "draft_id": answer["draft_id"],
            "revision": answer["revision"],
            "confirmation": answer.get("confirmation"),
            "fields": {
                k: str(v) for k, v in answer["fields"].items() if k != "student_id"
            },
        }
    if answer.get("number"):
        reply["number"] = answer["number"]
    return reply


class MobileGateway:
    def __init__(
        self,
        rag,
        profile,
        *,
        clock=None,
        schedule_provider=load_schedule,
        tools_only=False,
    ):
        """Закрепляет за локальным шлюзом один проверенный синтетический профиль."""
        if not profile.get("is_synthetic"):
            raise ValueError("Expected a synthetic profile")
        self.rag = rag
        self.profile = profile

        self.clock = clock or (lambda: datetime.now(ZoneInfo("Europe/Moscow")))
        self.agenda = Agenda(str(profile["id"]), rag.sandbox.db, schedule_provider)
        if not tools_only and rag.client is None:
            raise ValueError("Для выбора инструментов нужен клиент GigaChat")
        self.tools = MobileTools(
            self.agenda, self._answer, chooser=None if tools_only else rag.client
        )

    def _answer(
        self,
        session,
        text,
        now,
        button=None,
        target_route=None,
        budget=None,
        search_hint=None,
    ):
        """Сохраняет правила Final для цитат, версий карточек и подтверждения кнопкой."""
        if target_route == DOCUMENTS and self.rag.search is None:
            return {
                "status": "refuse",
                "text": "В этом режиме поиск по документам отключён. Доступны расписание, дедлайны и заявки.",
                "sources": [],
            }
        answer, trace = self.rag.turn(
            "ios-demo",
            str(session),
            self.profile,
            text,
            now.isoformat(),
            button,
            target_route=target_route,
            budget=budget,
            detailed_sources=target_route == DOCUMENTS,
            search_hint=search_hint,
        )
        reply = mobile_reply(answer, trace)
        if button:
            reply["route"] = answer["route"]
        return reply

    def post(self, path, body):
        """Один ход чата и все его инструменты используют общее серверное время."""
        now = self.clock()
        try:
            if path == "/api/student":
                return self.agenda.post(body, now)
            if path == "/api/chat":
                return self.tools.run(Turn.model_validate_json(body), now)
        except ValidationError:
            return 422, {"code": "invalid_request"}
        return 404, {"code": "unknown_operation"}


def main():
    """Подключает GigaChat, Qdrant и учебную базу и запускает последовательную обработку на
    loopback.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18084)
    parser.add_argument("--student", default="demo-student-001")
    parser.add_argument(
        "--tools-only",
        action="store_true",
        help="Только расписание, дедлайны и учебные заявки без модели и индекса",
    )
    args = parser.parse_args()
    token = os.environ.get("KT3_MOBILE_TOKEN", "")
    if len(token) < 24 or not token.isascii() or any(c.isspace() for c in token):
        parser.error("Задай KT3_MOBILE_TOKEN длиной от 24 символов ASCII без пробелов.")
    profiles = {p["id"]: p for p in json.loads(snapshot(REPO, "students.json"))}
    if args.student not in profiles or not profiles[args.student].get("is_synthetic"):
        parser.error("Нужен синтетический профиль КТ2.")
    with ExitStack() as stack:
        sandbox = Sandbox()
        stack.callback(sandbox.db.close)
        if args.tools_only:
            rag = Rag(None, None, sandbox=sandbox, final=True)
            print("Локальные инструменты · поиск по документам отключён", flush=True)
        else:
            client = GigaChat(
                REPO / ".env", RESOURCES / "russian_trusted_root_ca_pem.crt"
            )
            stack.callback(client.close)
            threshold = calibration()["threshold"]
            search = CourseSearch(REPO)
            stack.callback(search.client.close)
            rag = Rag(search, client, sandbox=sandbox, final=True, threshold=threshold)
        gateway = MobileGateway(rag, profiles[args.student], tools_only=args.tools_only)
        # Serialize turns for this local demo's single PostgreSQL connection.
        server = stack.enter_context(
            HTTPServer(("127.0.0.1", args.port), handler_for(gateway, token))
        )
        print(f"Ворон · http://127.0.0.1:{server.server_port}/api/chat", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
