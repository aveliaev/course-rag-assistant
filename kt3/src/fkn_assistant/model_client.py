"""Provider-independent interfaces used by the pipeline and eval harness."""

import time
from dataclasses import dataclass
from typing import Protocol, TypedDict


class Message(TypedDict):
    role: str
    content: str


class GenerationOptions(TypedDict):
    model: str
    temperature: float
    max_tokens: int
    stream: bool
    function_call: str


@dataclass(frozen=True)
class Completion:
    text: str
    model: str
    usage: dict[str, int]
    finish_reason: str | None
    request_id: str | None


class ApiError(Exception):
    def __init__(self, stage: str, code: str | int, request_id: str | None = None):
        """Сохраняет этап, код ошибки и идентификатор запроса без содержимого диалога."""
        super().__init__(f"{stage}: {code}")
        self.details = {"stage": stage, "code": code, "request_id": request_id}


class Deadline:
    def __init__(self, seconds: float, *, clock=time.monotonic):
        """Фиксирует общий срок выполнения в секундах по монотонным часам."""
        self.clock = clock
        self.end = clock() + seconds

    def remaining(self, stage: str, cap: float) -> float:
        """Ограничивает тайм-аут этапа остатком бюджета. При исчерпании вызывает ApiError."""
        remaining = min(cap, self.end - self.clock())
        if remaining <= 0:
            raise ApiError(stage, "deadline_exceeded")
        return remaining


class Generator(Protocol):
    def generate(
        self,
        messages: list[Message],
        options: GenerationOptions,
        deadline: Deadline,
        *,
        timeout: float,
    ) -> Completion:
        """Возвращает результат генерации с учётом общего срока и отдельного тайм-аута вызова."""
        ...


class ToolChooser(Protocol):
    """Отдельный интерфейс выбора следующего действия в диалоге."""

    def choose_tool(
        self,
        messages: list[dict],
        functions: list[dict],
        deadline: Deadline,
        *,
        timeout: float,
    ) -> dict | None:
        """Возвращает сообщение assistant с вызовом функции или None при завершении."""
        ...


class ModelClient(Generator, Protocol):
    def count_tokens(
        self, model: str, pieces: list[str], deadline: Deadline
    ) -> list[int]:
        """Возвращает число токенов для каждого фрагмента в порядке передачи модели."""
        ...
