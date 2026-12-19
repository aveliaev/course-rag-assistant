"""Snapshot prompts. Optional explicit sync to a local Langfuse instance only."""

import json
import os
import sys
from urllib.parse import urlparse

import httpx

from fkn_assistant import rag
from fkn_assistant.applications import planner
from fkn_assistant.config import BASE
from fkn_assistant.evaluation.dataset import digest
from fkn_assistant.retrieval import rewrite


def versions(client=None):
    """Готовит версии промптов и параметров. При явной передаче клиента сверяет их с Langfuse."""
    result = {}
    for name, module, experiments in [
        ("answer", rag, ["rag-b0", "rag-b1", "rag-b0-reference", "rag-b1-rewrite"]),
        ("rewrite", rewrite, ["rag-b1-rewrite"]),
        ("intent", planner, ["rag-b1"]),
    ]:
        sha = digest(module.PROMPT.encode())
        record = dict(
            name="fkn-" + name,
            prompt=module.PROMPT,
            type="text",
            config=dict(options=module.OPTIONS, experiments=experiments, sha256=sha),
            labels=["review-" + sha[:12]],
        )
        if client:
            path = "/api/public/v2/prompts"
            r = client.get(
                path + "/" + record["name"], params={"label": record["labels"][0]}
            )
            if r.status_code == 404:
                r = client.post(path, json=record)
            r.raise_for_status()
            saved = r.json()
            if (
                saved["prompt"] != record["prompt"]
                or saved["config"] != record["config"]
            ):
                raise ValueError("Langfuse version mismatch")
            record["version"] = saved["version"]
        result[name] = record
    return result


if __name__ == "__main__":
    if sys.argv[1:] == ["--sync-local"]:
        url = os.environ["LANGFUSE_BASE_URL"]
        if urlparse(url).hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("Local Langfuse only")
        with httpx.Client(
            base_url=url,
            auth=(os.environ["LANGFUSE_PUBLIC_KEY"], os.environ["LANGFUSE_SECRET_KEY"]),
            trust_env=False,
        ) as client:
            result = versions(client)
        path = BASE / "runs/langfuse-versions.json"
    else:
        result = versions()
        path = BASE / "evidence/feedback/prompts.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
