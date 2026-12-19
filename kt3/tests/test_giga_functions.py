"""Протокол выбора действий GigaChat v1 без соединения с Сбером."""

import json
import unittest
from unittest.mock import Mock, patch

from fkn_assistant.config import REPO, RESOURCES
from fkn_assistant.model_client import ApiError, Deadline
from fkn_assistant.providers.gigachat import CHAT, MODEL, OPTIONS, GigaChat

FUNCTIONS = [
    {
        "name": "get_schedule",
        "description": "Получить занятия студента",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    }
]
MESSAGES = [{"role": "user", "content": "Когда первый экзамен?"}]
CALL = {
    "role": "assistant",
    "content": "",
    "function_call": {
        "name": "get_schedule",
        "arguments": {"query": "первый экзамен"},
    },
    "functions_state_id": "77d3fb14-457a-46ba-937e-8d856156d003",
}


def response(reason, message):
    """Формирует ответ chat/completions c идентификатором HTTP-запроса."""
    return {"choices": [{"message": message, "finish_reason": reason}]}, "fixture-id"


class GigaFunctionTests(unittest.TestCase):
    def setUp(self):
        """Подменяет запросы OAuth и чата до первого обращения к провайдеру."""
        with patch.dict("os.environ", {"GIGACHAT_CREDENTIALS": "fixture"}):
            self.client = GigaChat(
                REPO / ".env", RESOURCES / "russian_trusted_root_ca_pem.crt"
            )
        self.addCleanup(self.client.close)
        self.client.post = Mock()
        self.token = (
            {"access_token": "fixture-token", "expires_at": 4_000_000_000_000},
            "auth-id",
        )

    def test_round_trip(self):
        """Возвращает нативный вызов, сохраняет состояние для следующего шага и завершает цикл."""
        self.client.post.side_effect = [
            self.token,
            response(
                "function_call", CALL | {"content": "discard me", "internal": True}
            ),
            response("stop", {"role": "assistant", "content": "Готово."}),
        ]
        deadline = Deadline(20)
        call = self.client.choose_tool(MESSAGES, FUNCTIONS, deadline, timeout=5)
        self.assertEqual(call, CALL)
        history = MESSAGES + [
            call,
            {
                "role": "function",
                "name": "get_schedule",
                "content": json.dumps({"found": 1}),
            },
        ]
        self.assertIsNone(
            self.client.choose_tool(history, FUNCTIONS, deadline, timeout=5)
        )
        auth, first, second = self.client.post.call_args_list
        self.assertEqual(auth.args[0], "oauth")
        for sent, expected in ((first, MESSAGES), (second, history)):
            stage, url, data, bearer, mime, timeout = sent.args
            self.assertEqual(
                (stage, url, mime, timeout), ("tools", CHAT, "application/json", 5)
            )
            self.assertEqual(bearer, "Bearer fixture-token")
            request = json.loads(data)
            self.assertEqual(request["model"], MODEL)
            self.assertEqual(request["messages"], expected)
            self.assertEqual(request["functions"], FUNCTIONS)
            self.assertEqual(request["function_call"], "auto")
            self.assertFalse(request["stream"])
        self.assertEqual(OPTIONS["function_call"], "none")

    def test_optional_state(self):
        """Поддерживает ответ без идентификатора состояния."""
        call = {k: v for k, v in CALL.items() if k != "functions_state_id"}
        self.client.post.side_effect = [self.token, response("function_call", call)]
        self.assertEqual(
            self.client.choose_tool(MESSAGES, FUNCTIONS, Deadline(15), timeout=5), call
        )

    def test_malformed_or_undeclared_call(self):
        """Останавливается при обрыве, неразрешённом действии и неверном формате аргументов."""
        bad = [
            ({}, "fixture-id"),
            ({"choices": []}, "fixture-id"),
            response("length", CALL),
            response("blacklist", CALL),
            response("stop", CALL),
            response("function_call", {"role": "assistant"}),
            response("function_call", CALL | {"role": "user"}),
            response("function_call", CALL | {"functions_state_id": 17}),
            response(
                "function_call",
                CALL | {"function_call": {"name": "submit", "arguments": {}}},
            ),
        ]
        for invalid in [None, [], '{"query":"первый экзамен"}']:
            call = CALL["function_call"] | {"arguments": invalid}
            bad.append(response("function_call", CALL | {"function_call": call}))
        self.client.post.side_effect = [self.token, *bad]
        for item in bad:
            with self.subTest(response=item), self.assertRaises(ApiError) as error:
                self.client.choose_tool(MESSAGES, FUNCTIONS, Deadline(15), timeout=5)
            self.assertEqual(
                error.exception.details,
                {
                    "stage": "tools",
                    "code": "invalid_provider_response",
                    "request_id": "fixture-id",
                },
            )

    def test_no_retry_or_implicit_builtin_tools(self):
        """Не вызывает API без доступных функций или после срока и не повторяет HTTP 429."""
        for funcs, budget in (([], 15), (FUNCTIONS, 0)):
            with self.assertRaises(ApiError):
                self.client.choose_tool(MESSAGES, funcs, Deadline(budget), timeout=5)
            self.client.post.assert_not_called()
        self.client.post.side_effect = [self.token, ApiError("tools", 429)]
        with self.assertRaises(ApiError) as error:
            self.client.choose_tool(MESSAGES, FUNCTIONS, Deadline(15), timeout=5)
        self.assertEqual(error.exception.details["code"], 429)
        self.assertEqual(self.client.post.call_count, 2)

    def test_timeout_retries_only_the_decision_with_remaining_time(self):
        """Вторая попытка получает тот же контекст без повторения уже выполненных шагов."""
        self.client.post.side_effect = [
            self.token,
            ApiError("tools", "TimeoutError"),
            response("function_call", CALL),
        ]
        clock = Mock(side_effect=[0, 0, 0, 6, 7])
        result = self.client.choose_tool(
            MESSAGES, FUNCTIONS, Deadline(10, clock=clock), timeout=6
        )
        self.assertEqual(result, CALL)
        auth, first, retry = self.client.post.call_args_list
        self.assertEqual(auth.args[0], "oauth")
        self.assertEqual(first.args[:-1], retry.args[:-1])
        self.assertEqual((first.args[-1], retry.args[-1]), (6, 4))

    def test_timeout_retry_is_bounded(self):
        """Лимит времени и два таймаута любой длительности останавливают запрос."""
        for ticks, count, code in (
            ([0, 0, 0, 10], 2, "deadline_exceeded"),
            ([0, 0, 0, 4], 3, "TimeoutError"),
        ):
            with self.subTest(ticks=ticks):
                self.client.expires = 0
                self.client.post.reset_mock()
                self.client.post.side_effect = [
                    self.token,
                    ApiError("tools", "TimeoutError"),
                    ApiError("tools", "TimeoutError"),
                ]
                with self.assertRaises(ApiError) as err:
                    self.client.choose_tool(
                        MESSAGES,
                        FUNCTIONS,
                        Deadline(10, clock=Mock(side_effect=ticks)),
                        timeout=5,
                    )
                self.assertEqual(err.exception.details["code"], code)
                self.assertEqual(self.client.post.call_count, count)

    def test_late_call_discarded(self):
        """Не передаёт исполнителю действие, полученное после истечения общего бюджета."""
        clock = Mock(side_effect=[0, 0, 0, 16])
        self.client.post.side_effect = [self.token, response("function_call", CALL)]
        with self.assertRaises(ApiError) as error:
            self.client.choose_tool(
                MESSAGES, FUNCTIONS, Deadline(15, clock=clock), timeout=15
            )
        self.assertEqual(error.exception.details["code"], "deadline_exceeded")
