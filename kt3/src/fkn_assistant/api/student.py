"""Доступ к расписанию и задачам текущего студента из чата и вкладок приложения."""

from functools import cached_property
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    TypeAdapter,
)

from fkn_assistant.applications.deadlines import DeadlineStore, TITLE_LIMIT
from fkn_assistant.applications.schedule import ScheduleUnavailable


class Overview(BaseModel):
    """Получение обеих вкладок без выбора владельца на клиенте."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    action: Literal["overview"]


class Complete(Overview):
    """Отметка существующей задачи по её идентификатору."""

    action: Literal["set_completed"]
    id: UUID
    completed: StrictBool


class Add(Overview):
    """Ручной ввод срока в приложении с обязательным часовым поясом."""

    action: Literal["add_deadline"]
    title: str = Field(min_length=1, max_length=TITLE_LIMIT, pattern=r"^[^\x00]+$")
    due: AwareDatetime


_OPERATION = TypeAdapter(
    Annotated[Overview | Complete | Add, Field(discriminator="action")]
)


class Agenda:
    """Общие данные одного серверного профиля для мобильного шлюза."""

    def __init__(self, owner, db, schedule_provider):
        """Привязывает источники к владельцу при запуске сервера."""
        self.owner = owner
        self.db = db
        self.schedule_provider = schedule_provider

    @cached_property
    def tasks(self):
        """Открывает хранилище при первом обращении к дедлайнам."""
        return DeadlineStore(self.db)

    def schedule(self, now):
        """Загружает текущую версию расписания для данного профиля."""
        return self.schedule_provider(self.owner, now)

    def post(self, body, now):
        """Применяет действие и возвращает вкладки, даже если календарь временно недоступен."""
        op = _OPERATION.validate_json(body)
        if isinstance(op, Complete):
            if not self.tasks.set_completed(self.owner, op.id, op.completed):
                return 422, {"code": "invalid_deadline"}
        elif isinstance(op, Add):
            if op.due.replace(microsecond=0) <= now:
                return 422, {"code": "invalid_deadline"}
            self.tasks.add(self.owner, op.title, op.due)
        result = {"deadlines": self.tasks.list(self.owner)}
        try:
            result["lessons"], result["demo"] = self.schedule(now)
        except ScheduleUnavailable:
            result.update(
                lessons=[], demo=False, schedule_error="Расписание временно недоступно."
            )
        return 200, result
