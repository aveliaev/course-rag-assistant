"""Порог уверенности для применимых документов."""

import os

from fkn_assistant.retrieval.ranking import expand, stems, title_terms


def evidence_threshold(query, hits, threshold, linked):
    """Use only the original, version-filtered evidence for admission."""
    confidence = max((hit["score"] for hit in hits), default=0)
    floor = min(threshold, float(os.getenv("RAG_BORDERLINE_THRESHOLD", "0.50")))
    focus = stems(query + " " + expand(query))
    for hit in hits:
        if hit["score"] < floor:
            continue
        overlap = focus & stems(hit["text"])
        if hit["doc_kind"] == "syllabus":
            title_match = linked or focus & title_terms(hit)
            if title_match and (overlap or linked):
                return confidence, floor
        elif len(overlap) >= 2:
            return confidence, floor
    return confidence, threshold

