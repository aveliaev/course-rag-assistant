"""Safe span attributes for experiment dependencies."""

from opentelemetry import trace

from fkn_assistant.evaluation.dataset import digest


def first_token(ms):
    trace.get_current_span().set_attribute("ttft_ms", ms)


class Observed:
    def __init__(self, obj, tracer):
        self.tracer = tracer
        self.obj = obj

    def __getattr__(self, key):
        fn = getattr(self.obj, key)
        if key not in (
            "handle",
            "remember",
            "history",
            "retrieve",
            "_rank",
            "count_tokens",
            "generate",
        ):
            return fn

        def call(*args, **kwargs):
            name = "search" if key in ("retrieve", "_rank") else key
            with self.tracer.start_as_current_span(
                name, record_exception=False
            ) as span:
                try:
                    value = fn(*args, **kwargs)
                except Exception as exc:
                    span.set_attribute("error", type(exc).__name__)
                    raise
                if name == "search":
                    span.set_attribute("query_sha", digest(args[0].encode()))
                    span.set_attribute("chunks", [h["citation_id"] for h in value])
                    if key == "_rank":
                        span.set_attribute(
                            "filters", args[1].model_dump_json(exclude_none=True)
                        )
                    else:
                        span.set_attribute("period", args[2] or "")
                elif name == "generate":
                    span.set_attributes(
                        {
                            "model": value.model,
                            "prompt_sha": digest(args[0][0]["content"].encode()),
                            "output_sha": digest(value.text.encode()),
                            **value.usage,
                        }
                    )
                elif name == "handle":
                    span.set_attribute(
                        "route", value["route"] if value else "rag_answer"
                    )
                elif name == "history":
                    span.set_attribute("read", len(value))
                elif name == "remember":
                    span.set_attribute("written", True)
                elif name == "count_tokens":
                    span.set_attribute("sizes", value)
                return value

        return call
