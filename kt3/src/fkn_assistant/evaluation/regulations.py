"""Локальная выборка действующих общеуниверситетских положений для проверки чата."""

import csv
import json
from contextlib import closing

from qdrant_client import QdrantClient, models as qm

from fkn_assistant.config import REPO
from fkn_assistant.index import Encoder, corpus_db, sparse
from fkn_assistant.retrieval.course_search import CourseSearch


class RegulationSearch(CourseSearch):
    """Использует те же фильтры, E5 и BM25 на выбранной части реестра без внешнего Qdrant."""

    def __init__(self):
        """Берёт все текущие положения из реестра до чтения вопросов и строит индекс в памяти."""
        root = REPO / "tmp_dataset"
        with (root / "registry.csv").open() as f:
            registry = list(csv.DictReader(f))
        with (root / "programs/programs.csv").open() as f:
            self.programs = list(csv.DictReader(f))
        self.syllabus_urls = {
            r["source_url"].rstrip("/"): (r["doc_id"], r["academic_year"])
            for r in registry
            if r["doc_kind"] == "syllabus" and r["source_url"]
        }
        docs = {
            r["doc_id"]
            for r in registry
            if r["scope"] == "university"
            and r["is_current"] == "true"
            and r["doc_kind"] == "regulation"
        }
        db, release, _ = corpus_db(REPO)
        with closing(db):
            placeholders = ",".join("?" for _ in docs)
            rows = db.execute(
                "SELECT id, payload, passage, length FROM chunk WHERE "
                f"json_extract(payload, '$.doc_id') IN ({placeholders}) ORDER BY length,id",
                tuple(docs),
            ).fetchall()
        if not rows or {json.loads(r[1])["doc_id"] for r in rows} != docs:
            raise ValueError("Не все положения представлены в индексе")
        name = f"live_regulations_{release}"
        average = sum(row[3] for row in rows) / len(rows)
        self.index = dict(
            collection=name,
            documents=len(docs),
            chunks=len(rows),
            average_length=average,
        )
        self.encoder = Encoder()
        self.client = QdrantClient(":memory:")
        try:
            self.client.create_collection(
                name,
                vectors_config={
                    "dense": qm.VectorParams(size=768, distance=qm.Distance.COSINE)
                },
                sparse_vectors_config={
                    "bm25": qm.SparseVectorParams(modifier=qm.Modifier.IDF)
                },
            )
            for offset in range(0, len(rows), 12):
                batch = rows[offset : offset + 12]
                vectors = self.encoder.encode(["passage: " + row[2] for row in batch])
                self.client.upsert(
                    name,
                    points=[
                        qm.PointStruct(
                            id=row[0],
                            payload=json.loads(row[1]),
                            vector={
                                "dense": vector.tolist(),
                                "bm25": sparse(row[2], average),
                            },
                        )
                        for row, vector in zip(batch, vectors, strict=True)
                    ],
                    wait=True,
                )
            if self.client.count(name, exact=True).count != len(rows):
                raise ValueError("В индексе не хватает фрагментов")
        except BaseException:
            self.client.close()
            raise

    def _rank(self, question, condition, deadline, diagnostics=None):
        """Контролирует время локального поиска без переключения на сетевой клиент."""
        if deadline:
            deadline.remaining("search", 3)
        hits = super()._rank(question, condition, None, diagnostics)
        if deadline:
            deadline.remaining("search", 3)
        return hits
