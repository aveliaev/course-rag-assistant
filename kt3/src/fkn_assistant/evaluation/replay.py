"""Record a turn's dependencies, then replay it offline by trace_id.

Recording wraps the search, the model client and the sandbox state store of a
real Rag. For every call it keeps the call order, SHA-256 of each argument and
the exact result or exception. Replay builds the same Rag with players instead
of those dependencies, blocks the network and PostgreSQL, runs the ordinary
Rag.turn and checks every call against the record. Any change in the order of
steps or in an argument stops the check with the step number and the argument.

A record keeps the question, the synthetic profile reference, document
excerpts and model output, but only hashes of call arguments. Confirmation
tokens, credentials and values copied from the profile are replaced by
markers, the same way at recording and at replay. Raw records are written
with mode 0600.

    python -m fkn_assistant.evaluation.replay check RECORD.json [--trace-id ID]
    python -m fkn_assistant.evaluation.replay find TRACE_ID --dir DIR
    python -m fkn_assistant.evaluation.replay record OUT.json --script SCRIPT.json
"""

import argparse
import contextlib
import copy
import dataclasses
import json
import os
import socket
import sys
import uuid
from datetime import date, datetime, timedelta
from hashlib import sha256
from pathlib import Path

import psycopg
from qdrant_client.http.exceptions import ApiException, ResponseHandlingException

from fkn_assistant.model_client import ApiError, Completion, Deadline

FORMAT = "fkn-replay/1"
SECRET_KEYS = {"confirmation", "token", "authorization", "password", "secret", "credentials", "api_key"}
CODE_FILES = (
    "rag.py",
    "responses.py",
    "retrieval/search.py",
    "retrieval/answer_policy.py",
    "retrieval/course_context.py",
    "applications/forms.py",
    "rag_answer.py",
    "decisions.py",
    "retrieval/ranking.py",
    "resources/grounded_prompt.txt",
    "resources/rag_prompt.txt",
)
PACKAGE_DIR = Path(__file__).resolve().parents[1]


class ReplayError(Exception):
    """The replay differs from the record or the record cannot be used."""


class CorruptRecord(ReplayError):
    pass


class ReplayMismatch(ReplayError):
    pass


class NetworkBlocked(RuntimeError):
    pass


def sha(data):
    """Возвращает контрольную сумму строки UTF-8 или уже закодированных байтов."""
    return sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()


def canonical(value):
    """Сериализует данные в компактный JSON с устойчивым порядком ключей."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class Redactor:
    """Replace secrets and profile values by stable markers."""

    def __init__(self, profile=None):
        """Создаёт таблицу замен для строковых значений синтетического профиля."""
        self.profile = {
            str(v): f"<profile:{k}>"
            for k, v in (profile or {}).items()
            if isinstance(v, str) and len(v) >= 3 and k != "is_synthetic"
        }

    def __call__(self, value, key=None):
        """Рекурсивно заменяет секреты и известные значения профиля стабильными метками."""
        if isinstance(value, str):
            if value.startswith("<redacted:") or value.startswith("<profile:"):
                return value
            if key is not None and str(key).lower() in SECRET_KEYS:
                return f"<redacted:{sha(value)[:12]}>"
            return self.profile.get(value, value)
        if isinstance(value, dict):
            return {str(k): self(v, k) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self(v) for v in value]
        return value


def to_json(value):
    """Plain JSON for results and arguments; tuples become lists."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, datetime):
        return {"__datetime__": value.isoformat()}
    if isinstance(value, date):
        return {"__date__": value.isoformat()}
    if isinstance(value, Deadline):
        return "<deadline>"
    if isinstance(value, Completion):
        return {"__completion__": dataclasses.asdict(value)}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {"__dataclass__": type(value).__name__, "data": to_json(dataclasses.asdict(value))}
    if hasattr(value, "model_dump"):
        return {"__model__": type(value).__name__, "data": value.model_dump(mode="json")}
    if isinstance(value, dict):
        return {str(k): to_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [to_json(v) for v in value]
    raise TypeError(f"cannot record {type(value).__name__}")


def from_json(value):
    """Восстанавливает даты и Completion из записи и отклоняет неизвестные типы объектов."""
    if isinstance(value, list):
        return [from_json(v) for v in value]
    if isinstance(value, dict):
        if "__completion__" in value:
            return Completion(**value["__completion__"])
        if "__datetime__" in value:
            return datetime.fromisoformat(value["__datetime__"])
        if "__date__" in value:
            return date.fromisoformat(value["__date__"])
        if "__dataclass__" in value or "__model__" in value:
            raise CorruptRecord(f"cannot restore {value.get('__dataclass__') or value.get('__model__')}")
        return {k: from_json(v) for k, v in value.items()}
    return value


def arg_hashes(args, kwargs, redact):
    """Вычисляет раздельные отпечатки очищенных позиционных и именованных аргументов."""
    norm = lambda v: sha(canonical(redact(to_json(v))))  # noqa: E731
    return [norm(a) for a in args], {k: norm(v) for k, v in sorted(kwargs.items())}


def exception_record(exc):
    """Сохраняет тип исключения, структурированные детали и ограниченный по длине текст."""
    details = getattr(exc, "details", None)
    return {
        "type": type(exc).__name__,
        "module": type(exc).__module__,
        "details": to_json(details) if isinstance(details, dict) else None,
        "message": str(exc)[:200],
    }


def restore_exception(rec):
    """Восстанавливает исключение из поддерживаемого набора при повторе вызова."""
    kind, message = rec["type"], rec["message"]
    if kind == "ApiError":
        d = rec["details"] or {}
        return ApiError(d.get("stage"), d.get("code"), d.get("request_id"))
    if kind == "TimeoutError":
        return TimeoutError(message)
    if kind == "Exhausted":
        from fkn_assistant.rag import Exhausted

        return Exhausted(message)
    if kind == "ResponseHandlingException":
        return ResponseHandlingException(RuntimeError(message))
    if kind == "ApiException" or rec["module"].startswith("qdrant_client"):
        return ApiException(message)
    cls = getattr(psycopg, kind, None) or getattr(psycopg.errors, kind, None)
    if isinstance(cls, type) and issubclass(cls, psycopg.Error):
        return cls(message)
    for base in (ValueError, KeyError, RuntimeError):
        if kind == base.__name__:
            return base(message)
    raise CorruptRecord(f"unsupported recorded exception {rec['module']}.{kind}")


class Tape:
    """Calls of one recording. Arguments are hashed after full redaction.

    Results of search and model calls keep everything except secrets, so the
    replayed app sees exactly what it saw; sandbox results also lose values
    copied from the synthetic profile.
    """

    def __init__(self, redact):
        """Создаёт журнал вызовов и два режима очистки ответов от секретов и полей профиля."""
        self.calls = []
        self.redact = redact
        self.secrets_only = Redactor()

    def result(self, dep, value):
        """Сериализует результат зависимости и дополнительно скрывает данные владельца для
        заявок.
        """
        return (self.redact if dep == "sandbox" else self.secrets_only)(to_json(value))


class Recorder:
    """Pass calls through to a real dependency and keep their results."""

    def __init__(self, name, obj, tape):
        """Подключает реальную зависимость к общему журналу вызовов."""
        self._name, self._obj, self._tape = name, obj, tape

    def __getattr__(self, method):
        """Возвращает обёртку для записи обращения к методу реальной зависимости."""
        target = getattr(self._obj, method)
        if not callable(target):
            raise AttributeError(f"replay records calls only, not {self._name}.{method}")

        def call(*args, **kwargs):
            """Записывает отпечатки аргументов и фактический результат или исключение вызова."""
            entry = {"dep": self._name, "method": method}
            entry["args"], entry["kwargs"] = arg_hashes(args, kwargs, self._tape.redact)
            try:
                value = target(*args, **kwargs)
            except Exception as exc:
                entry["raise"] = exception_record(exc)
                self._tape.calls.append(entry)
                raise
            entry["result"] = self._tape.result(self._name, value)
            self._tape.calls.append(entry)
            return value

        return call


class Player:
    """Answer calls from the record in order; refuse anything else."""

    def __init__(self, name, cursor):
        """Привязывает имитатор зависимости к общей позиции в записи."""
        self._name, self._cursor = name, cursor

    def __getattr__(self, method):
        """Возвращает воспроизводимый метод вместо обращения к внешнему сервису."""
        if method.startswith("__"):
            raise AttributeError(method)

        def call(*args, **kwargs):
            """Проверяет метод и аргументы, затем возвращает копию результата или повторяет
            исключение.
            """
            index, entry = self._cursor.next(self._name, method)
            got_args, got_kwargs = arg_hashes(args, kwargs, self._cursor.redact)
            for i, (want, got) in enumerate(zip(entry["args"], got_args)):
                if want != got:
                    raise ReplayMismatch(
                        f"step {index}: {self._name}.{method} argument #{i} differs "
                        f"(recorded {want[:12]}, replayed {got[:12]})"
                    )
            if len(entry["args"]) != len(got_args) or entry["kwargs"] != got_kwargs:
                raise ReplayMismatch(
                    f"step {index}: {self._name}.{method} called with a different argument set "
                    f"({len(entry['args'])} positional and {sorted(entry['kwargs'])} recorded, "
                    f"{len(got_args)} positional and {sorted(got_kwargs)} replayed)"
                )
            if "raise" in entry:
                raise restore_exception(entry["raise"])
            return from_json(copy.deepcopy(entry["result"]))

        return call


class Cursor:
    def __init__(self, calls, redact):
        """Инициализирует последовательное чтение вызовов с теми же правилами очистки."""
        self.calls, self.pos, self.redact = calls, 0, redact

    def next(self, dep, method):
        """Проверяет имя зависимости и порядок вызовов перед переходом к следующему шагу."""
        if self.pos >= len(self.calls):
            raise ReplayMismatch(f"step {self.pos}: unexpected extra call {dep}.{method}")
        entry = self.calls[self.pos]
        if (entry["dep"], entry["method"]) != (dep, method):
            raise ReplayMismatch(
                f"step {self.pos}: expected {entry['dep']}.{entry['method']}, got {dep}.{method}"
            )
        self.pos += 1
        return self.pos - 1, entry


@contextlib.contextmanager
def offline():
    """Block sockets, DNS and PostgreSQL for the duration of a replay."""

    def blocked(*args, **kwargs):
        """Останавливает автономную проверку при попытке открыть сетевое соединение."""
        raise NetworkBlocked("network and database access are disabled during replay")

    patched = [
        (socket.socket, "connect"),
        (socket.socket, "connect_ex"),
        (socket, "create_connection"),
        (socket, "getaddrinfo"),
        (psycopg, "connect"),
        (psycopg.Connection, "connect"),
    ]
    missing = object()
    saved = [(obj, name, obj.__dict__.get(name, missing)) for obj, name in patched]
    for obj, name in patched:
        setattr(obj, name, blocked)
    try:
        yield
    finally:
        for obj, name, value in saved:
            if value is missing:
                delattr(obj, name)
            else:
                setattr(obj, name, value)


def summarize(answer, trace, redact):
    """Извлекает очищенные признаки ответа и решения этапов для сравнения при повторе."""
    return redact(
        to_json(
            {
                "answer": answer,
                "steps": list(trace.get("steps") or []),
                "decisions": trace.get("decisions") or [],
                "error": trace.get("error"),
                "fallback": trace.get("fallback"),
                "validation_error": trace.get("validation_error"),
                "context": [h["citation_id"] for h in trace.get("context") or []],
            }
        )
    )


def code_versions():
    """Фиксирует отпечатки исходных файлов и промптов, влияющих на ход диалога."""
    return {name: sha((PACKAGE_DIR / name).read_bytes()) for name in CODE_FILES if (PACKAGE_DIR / name).exists()}


def attach(app, tape):
    """Wrap the dependencies of a real Rag with recorders."""
    app.search = Recorder("search", app.search, tape)
    if app.client is not None:
        app.client = Recorder("client", app.client, tape)
    if app.sandbox is not None:
        app.sandbox = Recorder("sandbox", app.sandbox, tape)
    return app


def record_turn(app, tape, space, session, profile, text, now, button=None, trace_id=None):
    """Выполняет реальный ход и возвращает ответ, трассировку и относящиеся к ходу вызовы."""
    start = len(tape.calls)
    answer, trace = app.turn(space, session, profile, text, now, button)
    turn = {
        "trace_id": trace_id or uuid.uuid4().hex,
        "input": tape.redact(to_json({"space": space, "session": session, "text": text, "now": now, "button": button})),
        "calls": tape.calls[start:],
        "output": summarize(answer, trace, tape.redact),
    }
    return answer, trace, turn


def make_record(config, profile, turns, profile_ref=None):
    """Связывает ходы, версию кода и профиль в запись с контрольной суммой."""
    body = {
        "format": FORMAT,
        "recorded_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "config": {**config, "code": code_versions()},
        "profile": {"ref": profile_ref, "sha": sha(canonical(to_json(profile)))}
        if profile_ref
        else {"inline": to_json(profile)},
        "turns": turns,
    }
    body["checksum"] = sha(canonical({k: v for k, v in body.items() if k != "checksum"}))
    return body


def write_record(path, record):
    """Сохраняет запись с ограниченным доступом и восстанавливает прежнюю маску прав."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    old = os.umask(0o077)
    try:
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.chmod(path, 0o600)
    finally:
        os.umask(old)


def load_record(path):
    """Проверяет формат и контрольную сумму файла до воспроизведения."""
    try:
        record = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CorruptRecord(f"{path}: cannot read record ({exc})") from exc
    if record.get("format") != FORMAT:
        raise CorruptRecord(f"{path}: unknown format {record.get('format')!r}")
    want = record.get("checksum")
    got = sha(canonical({k: v for k, v in record.items() if k != "checksum"}))
    if want != got:
        raise CorruptRecord(f"{path}: checksum mismatch, the record was changed after recording")
    return record


def resolve_profile(record, profiles=None):
    """Загружает встроенный или указанный по ссылке профиль и проверяет его версию."""
    p = record["profile"]
    if "inline" in p:
        return from_json(p["inline"])
    if profiles is None:
        from fkn_assistant.config import REPO
        from fkn_assistant.evaluation.dataset import snapshot

        profiles = {x["id"]: x for x in json.loads(snapshot(REPO, "students.json"))}
    profile = profiles.get(p["ref"])
    if profile is None or sha(canonical(to_json(profile))) != p["sha"]:
        raise CorruptRecord(f"synthetic profile {p['ref']} is missing or differs from the recorded one")
    return profile


def build_player_app(record, cursor):
    """Создаёт приложение с записанными ответами поиска, модели и хранилища."""
    from fkn_assistant.rag import Rag

    cfg = record["config"]
    reference = cfg["variant"] == "reference"
    return Rag(
        Player("search", cursor),
        Player("client", cursor),
        sandbox=None if reference else Player("sandbox", cursor),
        threshold=cfg["threshold"],
        reference_only=reference,
        final=cfg["variant"] == "final",
    )


def replay(record, trace_id=None, profiles=None):
    """Replay all turns of the task up to trace_id; return a report dict."""
    profile = resolve_profile(record, profiles)
    redact = Redactor(profile)
    turns = record["turns"]
    if trace_id is not None:
        ids = [t["trace_id"] for t in turns]
        if trace_id not in ids:
            raise ReplayMismatch(f"trace_id {trace_id} is not in this record")
        turns = turns[: ids.index(trace_id) + 1]
    drift = sorted(k for k, v in code_versions().items() if record["config"]["code"].get(k) != v)
    report = {"turns": [], "code_changed": drift}
    with offline():
        for n, turn in enumerate(turns):
            cursor = Cursor(turn["calls"], redact)
            app = build_player_app(record, cursor)
            inp = from_json(turn["input"])
            answer, trace = app.turn(
                inp["space"], inp["session"], profile, inp["text"], inp["now"], inp["button"]
            )
            if cursor.pos != len(cursor.calls):
                rest = cursor.calls[cursor.pos]
                raise ReplayMismatch(
                    f"turn {n} ({turn['trace_id']}): replay stopped before step {cursor.pos} "
                    f"{rest['dep']}.{rest['method']} of {len(cursor.calls)}"
                )
            got = summarize(answer, trace, redact)
            want = turn["output"]
            diff = sorted(k for k in want if canonical(want[k]) != canonical(got.get(k)))
            if diff:
                raise ReplayMismatch(f"turn {n} ({turn['trace_id']}): output differs in {', '.join(diff)}")
            writes = [c for c in turn["calls"] if c["dep"] == "sandbox" and c["method"] in ("handle", "remember")]
            report["turns"].append(
                {
                    "trace_id": turn["trace_id"],
                    "status": got["answer"]["status"],
                    "steps": got["steps"],
                    "calls": len(turn["calls"]),
                    "state_calls_replayed_without_db": len(writes),
                    "decision": (got["decisions"] or [{}])[-1].get("rule"),
                }
            )
    return report


def find(directory, trace_id):
    """Ищет запись диалога по идентификатору трассировки в каталоге."""
    for path in sorted(Path(directory).glob("*.json")):
        try:
            record = load_record(path)
        except CorruptRecord:
            continue
        if any(t["trace_id"] == trace_id for t in record["turns"]):
            return path
    raise ReplayMismatch(f"no record with trace_id {trace_id} in {directory}")


def record_script(out, script, repo=None):
    """Record a synthetic dialogue with the real search, GigaChat and PostgreSQL."""
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    from fkn_assistant.config import REPO, RESOURCES
    from fkn_assistant.evaluation.dataset import snapshot
    from fkn_assistant.evaluation.observation import Observed, traced_turn
    from fkn_assistant.providers.gigachat import GigaChat
    from fkn_assistant.rag import Rag
    from fkn_assistant.retrieval.course_search import CourseSearch
    from fkn_assistant.retrieval.retrieval_config import calibration

    repo = repo or REPO
    spec = json.loads(Path(script).read_text(encoding="utf-8"))
    profiles = {p["id"]: p for p in json.loads(snapshot(repo, "students.json"))}
    profile = profiles[spec.get("student", "demo-student-001")]
    variant = spec.get("variant", "final")
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("fkn.replay")
    threshold = calibration()["threshold"]
    app = Rag(
        CourseSearch(repo),
        GigaChat(REPO / ".env", RESOURCES / "russian_trusted_root_ca_pem.crt"),
        threshold=threshold,
        reference_only=variant == "reference",
        final=variant == "final",
    )
    tape = Tape(Redactor(profile))
    attach(app, tape)
    app.search = Observed(app.search, tracer)
    app.client = Observed(app.client, tracer)
    if app.sandbox is not None:
        app.sandbox = Observed(app.sandbox, tracer)
    attrs = {"variant": variant, "task_id": spec.get("task_id", "replay-demo"), "source_case": spec.get("source_case", "")}
    traced_turn(app, tracer, lambda: attrs)
    space = spec.get("space", f"replay-{uuid.uuid4().hex[:12]}")
    session = spec.get("session", "dialog")
    base = datetime.fromisoformat(spec.get("now", "2026-10-27T10:00:00+03:00"))
    turns, previous = [], None
    for i, step in enumerate(spec["turns"]):
        button = None
        if step.get("button"):
            button = {k: (previous or {}).get(k) for k in ("draft_id", "revision", "confirmation")}
            button["action"] = step["button"]
        exporter.clear()
        now = (base + timedelta(minutes=i)).isoformat()
        start = len(tape.calls)
        answer, trace = app.turn(space, session, profile, step.get("text", ""), now, button)
        trace_id = format(app.last_span.get_span_context().trace_id, "032x")
        turns.append(
            {
                "trace_id": trace_id,
                "source_case": spec.get("source_case", ""),
                "input": tape.redact(to_json({"space": space, "session": session, "text": step.get("text", ""), "now": now, "button": button})),
                "calls": tape.calls[start:],
                "output": summarize(answer, trace, tape.redact),
                "spans": [json.loads(s.to_json()) for s in exporter.get_finished_spans()],
            }
        )
        previous = answer
        print(trace_id, answer["status"], file=sys.stderr)
    from fkn_assistant.providers.gigachat import MODEL

    record = make_record(
        {"variant": variant, "threshold": threshold, "model": MODEL, "script": Path(script).name},
        profile,
        turns,
        profile_ref=profile["id"],
    )
    write_record(out, record)
    return record


def main(argv=None):
    """Разбирает команды записи, поиска и автономной проверки диалогов."""
    parser = argparse.ArgumentParser(description="Record and replay turns without network.")
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("check", help="replay a record offline and compare with the recorded run")
    c.add_argument("record", type=Path)
    c.add_argument("--trace-id")
    f = sub.add_parser("find", help="find the record that holds a trace_id")
    f.add_argument("trace_id")
    f.add_argument("--dir", type=Path, required=True)
    r = sub.add_parser("record", help="record a synthetic dialogue with live dependencies")
    r.add_argument("out", type=Path)
    r.add_argument("--script", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "find":
            print(find(args.dir, args.trace_id))
        elif args.command == "record":
            record = record_script(args.out, args.script)
            print(json.dumps([t["trace_id"] for t in record["turns"]]))
        else:
            if args.record.is_dir():
                args.record = find(args.record, args.trace_id)
            report = replay(load_record(args.record), args.trace_id)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            print("REPLAY OK", len(report["turns"]), "turns", file=sys.stderr)
    except ReplayError as exc:
        print(f"REPLAY FAILED: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
