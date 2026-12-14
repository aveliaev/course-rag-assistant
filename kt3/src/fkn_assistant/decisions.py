"""Why a turn ended the way it did: stage, rule and safe details.

Rag.turn opens a log for each turn; rules anywhere in the pipeline add one
entry with ``note``. Details are codes, counts, scores and document IDs only:
never the question, the answer, profile fields, keys or confirmation tokens.
Outside a turn ``note`` does nothing, so policy functions stay pure in tests.
"""

import contextvars

_log = contextvars.ContextVar("fkn_decisions", default=None)


def begin(log):
    return _log.set(log)


def end(token):
    _log.reset(token)


def note(stage, rule, **details):
    log = _log.get()
    if log is not None:
        log.append({"stage": stage, "rule": rule, **details})
