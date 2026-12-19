"""Входные события, общие для мобильного чата и API заявок."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class Button(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["confirm", "cancel"]
    draft_id: UUID
    revision: int = Field(strict=True, ge=1)
    confirmation: str | None = Field(default=None, max_length=128)
