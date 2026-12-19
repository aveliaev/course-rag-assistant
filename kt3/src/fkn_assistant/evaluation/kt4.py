"""Pairwise KT4 evaluation. Private raw records stay in runs/."""

import argparse
import json
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from fkn_assistant.config import BASE, PACKAGE, REPO, RESOURCES
from fkn_assistant.evaluation.dataset import digest, snapshot, write_json
from fkn_assistant.evaluation.observation import Observed, first_token, traced_turn
from fkn_assistant.evaluation.rag_eval import attempt
from fkn_assistant.providers.gigachat import ApiError
from fkn_assistant.providers.streaming import Stream
from fkn_assistant.rag import FINAL_PROMPT, OPTIONS, PROMPT, Rag
from fkn_assistant.retrieval.course_search import CourseSearch
from fkn_assistant.retrieval.retrieval_config import calibration
from fkn_assistant.retrieval.search import Search

local = threading.local()


def init(search, client):
    """Готовит две версии приложения и экспорт трассировок для текущего рабочего потока."""
    provider = TracerProvider()
    local.export = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(local.export))
    local.tracer = provider.get_tracer("fkn.eval")

    local.apps = {}
    baseline, candidate = search
    for mode in ("reference", "final"):
        app = Rag(
            Observed(baseline if mode == "reference" else candidate, local.tracer),
            Observed(client, local.tracer),
            threshold=calibration()["threshold"],
            reference_only=mode == "reference",
            final=mode == "final",
        )
        if app.sandbox:
            app.sandbox = Observed(app.sandbox, local.tracer)
        # One root span per incoming turn, around the app only: the evaluator's gold
        # comparison and sandbox journal reads in attempt() stay outside user latency.
        local.apps[mode] = traced_turn(app, local.tracer, lambda: local.attrs)


def run_one(job):
    """Выполняет задание выбранного варианта и связывает результат с трассировкой хода."""
    path, mode, case, profile, i, run_id, split = job
    if path.exists():
        return
    attrs = dict(
        run_id=run_id,
        split=split,
        case_id=digest(case["id"].encode())[:16],
        task_id=path.stem.split("-")[0] + "-" + digest(path.name.encode())[:16],
        variant=mode,
        repeat=i,
    )
    local.export.clear()
    local.attrs = attrs
    app = local.apps[mode]
    row = attempt(app, case, profile, i, run_id + mode)
    error = row["error"] or {}
    if error.get("code") in (400, 401, 402, 403, 404, 429):
        raise ApiError(error["stage"], error["code"])
    span = app.last_span
    row.update(attrs)
    row["case_id"] = case["id"]
    row["trace_id"] = format(span.get_span_context().trace_id, "032x")
    row["spans"] = [json.loads(s.to_json()) for s in local.export.get_finished_spans()]
    write_json(path, row)


def main():
    """Создаёт или продолжает парный прогон КТ4 с проверкой набора данных и настроек."""
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--holdout", type=Path)
    parser.add_argument("--historical", action="store_true")
    parser.add_argument("--pilot", action="store_true")
    parser.add_argument("--workers", type=int, default=1)
    args = parser.parse_args()
    os.umask(0o077)
    raw = {"dev": snapshot(REPO, "dev_148.jsonl")}
    if args.holdout:
        raw["test"] = args.holdout.read_bytes()
    elif args.historical:
        raw["test"] = snapshot(REPO, "test_152.jsonl")
    profiles = {x["id"]: x for x in json.loads(snapshot(REPO, "students.json"))}
    manifest = dict(
        data={k: digest(v) for k, v in raw.items()},
        historical=args.historical,
        workers=args.workers,
        repeats=1 if args.pilot else 3,
        pilot=args.pilot,
        profiles=digest(snapshot(REPO, "students.json")),
        index=digest((BASE / ".cache/index.json").read_bytes()),
        calibration=calibration(),
        options=dict(OPTIONS, stream=True),
        prompt=digest(PROMPT.encode()),
        final_prompt=digest(FINAL_PROMPT.encode()),
        files={
            str(p.relative_to(PACKAGE)): digest(p.read_bytes())
            for p in PACKAGE.rglob("*")
            if p.is_file() and p.suffix in (".py", ".txt", ".json")
        },
    )
    args.out.mkdir(parents=True, exist_ok=True)
    meta = args.out / "run.json"
    if meta.exists():
        old = json.loads(meta.read_text())
        run_id = old.pop("run_id")
        if manifest != old:
            raise ValueError("Run configuration changed")
    else:
        run_id = uuid.uuid4().hex
        write_json(meta, dict(manifest, run_id=run_id))
    jobs = []
    ids = set()
    for split, data in raw.items():
        cases = list(map(json.loads, data.splitlines()))
        if not cases:
            raise ValueError(split)
        for c in cases:
            if (
                not re.fullmatch("[a-zA-Z0-9_-]+", c["id"])
                or c["id"] in ids
                or c["split"] != split
            ):
                raise ValueError("Check split and IDs")
            ids.add(c["id"])
        if args.pilot:
            cases = [
                c
                for c in cases
                if c["id"]
                in (
                    "E002",
                    "E004",
                    "E007",
                    "E018",
                    "E047",
                    "E127",
                    "E256",
                    "MVP-A001",
                    "E069",
                    "E001",
                )
            ]
        for i in range(1, manifest["repeats"] + 1):
            for j, c in enumerate(cases):
                for mode in (
                    ("reference", "final") if (i + j) % 2 else ("final", "reference")
                ):
                    path = args.out / f"{split}-{mode}-{c['id']}-{i}.json"
                    if not path.exists():
                        jobs.append(
                            (
                                path,
                                mode,
                                c,
                                profiles[c["student_profile_id"]],
                                i,
                                run_id,
                                split,
                            )
                        )
    print(len(jobs), "pending", flush=True)
    client = Stream(
        REPO / ".env",
        RESOURCES / "russian_trusted_root_ca_pem.crt",
        on_first_token=first_token,
    )
    with ThreadPoolExecutor(
        max_workers=args.workers,
        initializer=init,
        initargs=((Search(REPO), CourseSearch(REPO)), client),
    ) as pool:
        for i in range(0, len(jobs), args.workers):
            for retry in range(5):
                try:
                    list(pool.map(run_one, jobs[i : i + args.workers]))
                    break
                except ApiError as exc:
                    if exc.details["code"] != 429 or retry == 4:
                        raise
                    print("rate limit", i, retry, flush=True)
                    time.sleep(5 * 2**retry)
            if i % 30 == 0:
                print(i, flush=True)


if __name__ == "__main__":
    main()
