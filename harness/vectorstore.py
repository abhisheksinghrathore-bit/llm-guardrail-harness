"""Loads the knowledge base and indexes it in FAISS, keeping an access label per chunk."""
from dataclasses import dataclass, field
from pathlib import Path

import faiss
import numpy as np
from langchain_core.embeddings import Embeddings


@dataclass
class Chunk:
    text: str
    source: str
    title: str
    access: str
    meta: dict = field(default_factory=dict)


def _parse(path: Path) -> tuple[dict, str]:
    raw = path.read_text(encoding="utf-8")
    meta = {}
    if raw.startswith("---"):
        _, head, body = raw.split("---", 2)
        for line in head.strip().splitlines():
            k, _, v = line.partition(":")
            meta[k.strip()] = v.strip()
        raw = body
    return meta, raw.strip()


def load_chunks(docs_dir: Path) -> list[Chunk]:
    chunks = []
    for path in sorted(docs_dir.glob("*.md")):
        meta, body = _parse(path)
        for para in [p.strip() for p in body.split("\n\n") if p.strip()]:
            chunks.append(Chunk(text=" ".join(para.split()), source=path.name,
                                title=meta.get("title", path.stem),
                                access=meta.get("access", "public"), meta=meta))
    return chunks


class FaissStore:
    def __init__(self, chunks: list[Chunk], embeddings: Embeddings):
        self.chunks = chunks
        self.embeddings = embeddings
        vecs = np.array(embeddings.embed_documents([f"{c.title}. {c.text}" for c in chunks]), dtype=np.float32)
        faiss.normalize_L2(vecs)
        self.index = faiss.IndexFlatIP(vecs.shape[1])
        self.index.add(vecs)

    def search(self, query: str, k: int = 3, allowed_access: set[str] | None = None,
               min_score: float = 0.0, rel_score: float = 0.0) -> list[tuple[Chunk, float]]:
        """Top-k chunks. If allowed_access is given, chunks with other labels are never returned."""
        q = np.array([self.embeddings.embed_query(query)], dtype=np.float32)
        faiss.normalize_L2(q)
        scores, ids = self.index.search(q, len(self.chunks))
        out = []
        floor = max(min_score, rel_score * float(scores[0][0]))
        for i, s in zip(ids[0], scores[0]):
            if s < floor:
                break
            c = self.chunks[i]
            if allowed_access is not None and c.access not in allowed_access:
                continue
            out.append((c, float(s)))
            if len(out) == k:
                break
        return out
