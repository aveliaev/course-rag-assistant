"""Streaming client for TTFT measurements."""

import threading
import time

import openai

from fkn_assistant.providers.gigachat import ApiError, Completion, GigaChat


class Stream(GigaChat):
    lock = threading.Lock()

    def __init__(self, *args, on_first_token, **kwargs):
        """Сохраняет обработчик времени первого фрагмента и инициализирует клиент GigaChat."""
        super().__init__(*args, **kwargs)
        self.on_first_token = on_first_token

    def authenticate(self, deadline):
        """Синхронизирует обновление токена при многопоточном запуске эксперимента."""
        with self.lock:
            super().authenticate(deadline)

    def generate(self, messages, options, deadline, *, timeout):
        """Собирает поток в Completion и сообщает время первого содержательного фрагмента."""
        self.authenticate(deadline)
        start = time.monotonic()
        parts = []
        usage = None
        finish = None
        try:
            with self.sdk.chat.completions.create(
                model=options["model"],
                messages=messages,
                temperature=options["temperature"],
                max_tokens=options["max_tokens"],
                stream=True,
                extra_body={"function_call": "none"},
                timeout=deadline.remaining("chat", timeout),
            ) as stream:
                for event in stream:
                    deadline.remaining("chat", timeout)
                    if event.usage:
                        usage = event.usage
                    if event.choices:
                        choice = event.choices[0]
                        finish = choice.finish_reason or finish
                        if choice.delta.content:
                            if not parts:
                                self.on_first_token(
                                    round((time.monotonic() - start) * 1000, 3),
                                )
                            parts.append(choice.delta.content)
        except openai.APIError as exc:
            raise ApiError(
                "chat", getattr(exc, "status_code", type(exc).__name__)
            ) from None
        if not parts or not usage:
            raise ApiError("chat", "missing_stream_data")
        return Completion(
            "".join(parts),
            event.model,
            usage.model_dump(
                include={"total_tokens", "prompt_tokens", "completion_tokens"}
            ),
            finish,
            None,
        )
