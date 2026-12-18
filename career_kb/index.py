"""Build / open a versioned, idempotent career-KB index on the unchanged Resume AI RAG stack.

    python -m career_kb.index build  --kb KB_ROOT [--layer resume|private|all] [--provider minilm|hashing]
    python -m career_kb.index verify --kb KB_ROOT

Layout (all private, 0700):
    KB/18_RAG_INGESTION/index/<corpus_version>/<layer>/<scope>.sqlite3   SQLite reference vector store
    KB/18_RAG_INGESTION/index/<corpus_version>/<layer>/manifest.json      counts, hashes, model, config
    KB/18_RAG_INGESTION/index/CURRENT                                     pointer, rewritten only after verify
    KB/18_RAG_INGESTION/embedding_cache.sqlite3                           (model identity, text sha256) -> vector

Idempotency: a fixed ingestion clock derived from the corpus version makes every ledger, chunk and
embedding id deterministic, so rebuilding an unchanged corpus produces byte-identical ids and the store
upsert is a no-op. Incremental update: only card texts absent from the embedding cache are encoded.
A new corpus version gets a new directory; older indexes are never overwritten (rollback = repoint CURRENT).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sqlite3
import struct
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from resume_ai.rag.chunking.chunker import CandidateChunks
from resume_ai.rag.chunking.policy import ChunkPolicy
from resume_ai.rag.domain import Scope, canonical
from resume_ai.rag.embeddings.cache import ChunkEmbedder
from resume_ai.rag.embeddings.models import EmbeddingConfig
from resume_ai.rag.ingestion import MemoryLedger, NoClaims
from resume_ai.rag.reranking.base import CitationTextResolver
from resume_ai.rag.retrieval import CandidateEvidenceRetriever, RetrievalConfig
from resume_ai.rag.retrieval.lexical import tokens
from resume_ai.rag.vectorstore.config import StoreConfig
from resume_ai.rag.vectorstore.models import ChunkReference, EmbeddingSpace
from resume_ai.rag.vectorstore.sqlite_reference import SQLiteVectorStore

from .adapter import LAYERS, CareerCorpus, cards

SCOPE = Scope("career-kb", "candidate")           # no personal identifiers in index metadata
# Stage 3B adopted 640/96 for prose. Career cards are denser (up to 0.34 MiniLM tokens/char measured on
# 438 cards), so 640 chars + title/section prefix can exceed the pinned 256-token budget, which the provider
# refuses rather than truncating. 560/80 keeps the measured worst case near 215 tokens. (ADR-INT-01)
POLICY = ChunkPolicy(name='career-card', max_size=560, overlap=80)
INPUT_STRATEGY = "title-section-v1"                # Stage 3C decision
MINILM = {"model": "sentence-transformers/all-MiniLM-L6-v2",
          "revision": "1110a243fdf4706b3f48f1d95db1a4f5529b4d41",   # pinned in Stage 3C-3J
          "max_tokens": 256, "document_prefix": "", "query_prefix": ""}
HF_CACHE = Path(os.environ.get("HF_HUB_CACHE", Path.home() / ".cache" / "huggingface" / "hub"))


class HashingProvider:
    """Deterministic stdlib stand-in (same as examples/run_demo.py) for tests without torch. Not semantic."""
    DIM = 256
    config = EmbeddingConfig("hashing-demo-v1", "feature-hashing", "v1", DIM, True)

    def _vec(self, text):
        v = [0.0] * self.DIM
        for t in tokens(text):
            h = hashlib.sha256(t.encode()).digest()
            v[int.from_bytes(h[:4], "big") % self.DIM] += 1.0 if h[4] & 1 else -1.0
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        if not any(v):
            v[0], n = 1.0, 1.0
        return tuple(x / n for x in v)

    def embed_documents(self, texts):
        return [self._vec(t) for t in texts]

    def embed_queries(self, texts):
        return [self._vec(t) for t in texts]


class CachedProvider:
    """Persistent (model identity, text) -> vector cache in front of any provider. Same config object,
    so EmbeddingSpace identity and the store's provenance checks are unchanged."""

    def __init__(self, inner, path: Path):
        self.inner, self.config = inner, inner.config
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = sqlite3.connect(path)
        self.db.execute("CREATE TABLE IF NOT EXISTS v (k TEXT PRIMARY KEY, vec BLOB NOT NULL)")
        self.ident = hashlib.sha256(canonical([self.config.provider, self.config.model, self.config.revision,
                                               self.config.configuration_json]).encode()).hexdigest()
        self.hits = self.misses = 0

    def _key(self, kind, text):
        return hashlib.sha256(f"{self.ident}\0{kind}\0{text}".encode()).hexdigest()

    def _embed(self, texts, kind, fn):
        keys = [self._key(kind, t) for t in texts]
        found = {}
        for k in keys:
            row = self.db.execute("SELECT vec FROM v WHERE k=?", (k,)).fetchone()
            if row:
                found[k] = struct.unpack("<" + "d" * (len(row[0]) // 8), row[0])
        todo = [(k, t) for k, t in zip(keys, texts) if k not in found]
        self.hits += len(texts) - len(todo)
        self.misses += len(todo)
        if todo:
            vecs = fn([t for _, t in todo])
            with self.db:
                for (k, _), vec in zip(todo, vecs):
                    found[k] = tuple(vec)
                    self.db.execute("INSERT OR REPLACE INTO v VALUES (?,?)", (k, struct.pack("<" + "d" * len(vec), *vec)))
        return [found[k] for k in keys]

    def embed_documents(self, texts):
        return self._embed(list(texts), "doc", self.inner.embed_documents)

    def embed_queries(self, texts):
        return self._embed(list(texts), "query", self.inner.embed_queries)


def make_provider(name: str, kb_root: Path):
    if name == "hashing":
        inner = HashingProvider()
    elif name == "minilm":
        from resume_ai.rag.embeddings.local import LocalTransformerProvider
        inner = LocalTransformerProvider(MINILM, str(HF_CACHE))
    else:
        raise ValueError("provider must be minilm or hashing")
    return CachedProvider(inner, kb_root / "18_RAG_INGESTION" / f"embedding_cache_{name}.sqlite3")


@dataclass
class CareerIndex:
    corpus: CareerCorpus
    layer: str
    ledger: object
    chunks: CandidateChunks
    store: SQLiteVectorStore
    provider: object
    space: EmbeddingSpace
    embedding_ids: list
    card_of_embedding: dict          # embedding_id -> card_id (claim_id or CARD-PRJ-*)
    meta_of_card: dict               # card_id -> metadata dict
    manifest: dict

    def retriever(self, strategy="semantic", semantic_budget=60, lexical_budget=60):
        return CandidateEvidenceRetriever(self.store, self.provider, self.space, self.chunks, self.embedding_ids,
                                          RetrievalConfig(strategy=strategy, semantic_budget=semantic_budget,
                                                          lexical_budget=lexical_budget))

    def resolver(self):
        return CitationTextResolver(self.store, self.chunks)

    def close(self):
        self.store.close()


def open_index(kb_root: str | Path, layer: str = "resume", provider: str = "minilm", corpus: CareerCorpus | None = None,
               index_root: Path | None = None) -> CareerIndex:
    kb_root = Path(kb_root)
    corpus = corpus or CareerCorpus.load(kb_root)
    version = corpus.version()
    clock_value = "2026-01-01T00:00:00+00:00"       # fixed: ids depend on content only
    ledger = MemoryLedger(clock=lambda: clock_value).for_candidate(SCOPE)
    chunk_service = CandidateChunks(ledger)
    prov = make_provider(provider, kb_root)
    space = EmbeddingSpace(prov.config, INPUT_STRATEGY)
    build_cfg = hashlib.sha256(canonical([POLICY.max_size, POLICY.overlap, POLICY.name, INPUT_STRATEGY,
                                          prov.config.model, prov.config.revision]).encode()).hexdigest()[:8]
    root = (index_root or kb_root / "18_RAG_INGESTION" / "index") / f"{version}-{provider}-{build_cfg}" / layer
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(root, 0o700)
    for parent in (root.parent, root.parent.parent):
        os.chmod(parent, 0o700)
    store = SQLiteVectorStore(StoreConfig(root), SCOPE)
    embedder = ChunkEmbedder(SCOPE, prov, clock=lambda: clock_value)
    ids, card_of, meta_of = [], {}, {}
    t0 = time.perf_counter()
    n_cards = n_chunks = 0
    card_hash = hashlib.sha256()
    for adapter, extractor in cards(corpus, layer):
        doc = adapter.read()
        card_hash.update(doc.raw)
        item = ledger.ingest(adapter, extractor or NoClaims())
        cs = chunk_service.generate(item.evidence.evidence_id, POLICY)
        recs = embedder.embed(cs, INPUT_STRATEGY)
        store.register_chunks([ChunkReference.from_citation(chunk_service.cite(c.chunk_id, c.revision_id)) for c in cs])
        store.upsert_embeddings(recs)
        # Idempotent activation: pass the current active version as the optimistic-concurrency token;
        # re-activating the same evidence id is a no-op inside the store.
        current = store._db.execute("SELECT evidence_id FROM source_versions WHERE source_id=? AND state='active'",
                                    (item.evidence.source_id,)).fetchone()
        store.activate_source_version(item.evidence.source_id, item.evidence.evidence_id,
                                      expected_current=current[0] if current else None)
        for r in recs:
            ids.append(r.record_id)
            card_of[r.record_id] = adapter.card_id
        meta_of[adapter.card_id] = adapter.metadata
        n_cards += 1
        n_chunks += len(cs)
    manifest = {"corpus_version": version, "layer": layer, "provider": provider,
                "embedding_config": json.loads(canonical(prov.config.__dict__)),
                "input_strategy": INPUT_STRATEGY, "chunk_policy": {"max_size": POLICY.max_size, "overlap": POLICY.overlap},
                "cards": n_cards, "chunks": n_chunks, "embeddings": len(ids),
                "cards_sha256": card_hash.hexdigest(), "cache_hits": prov.hits, "cache_misses": prov.misses,
                "build_seconds": round(time.perf_counter() - t0, 3), "store_path": str(store.path.name)}
    (root / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return CareerIndex(corpus, layer, ledger, chunk_service, store, prov, space, ids, card_of, meta_of, manifest)


def _has_table(store, name):
    return store._db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def verify(kb_root: Path, provider="minilm") -> dict:
    """Integrity checks: every resume-layer card is eligible; every embedding resolves to a card; rebuild
    of the same corpus yields identical embedding ids (idempotency)."""
    report = {}
    for layer in LAYERS:
        a = open_index(kb_root, layer, provider)
        ids_a = sorted(a.embedding_ids)
        report["index_dir"] = a.store.path.parent.parent.name
        bad = [cid for cid, m in a.meta_of_card.items()
               if layer == "resume" and m.get("kb_record_type") == "claim" and not m.get("resume_eligible")]
        stored = a.store.count(a.space)
        if stored != len(ids_a):
            report.setdefault("errors", []).append(f"{layer}: {stored} active vectors but {len(ids_a)} in this build (stale store)")
        a.close()
        b = open_index(kb_root, layer, provider)
        same = ids_a == sorted(b.embedding_ids)
        report[layer] = {"cards": a.manifest["cards"], "embeddings": len(ids_a), "stored_active": stored,
                         "non_eligible_in_resume_layer": bad, "idempotent_rebuild": same,
                         "second_build_cache_misses": b.manifest["cache_misses"]}
        b.close()
    ok = not report.get("errors") and all(r["idempotent_rebuild"] and not r["non_eligible_in_resume_layer"]
                                          for k, r in report.items() if k in LAYERS)
    report["ok"] = ok
    if ok:
        corpus = CareerCorpus.load(kb_root)
        (kb_root / "18_RAG_INGESTION" / "index" / "CURRENT").write_text(report["index_dir"] + "\n")
    return report


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["build", "verify"])
    ap.add_argument("--kb", required=True)
    ap.add_argument("--layer", default="all")
    ap.add_argument("--provider", default="minilm")
    a = ap.parse_args(argv)
    kb = Path(a.kb)
    if a.cmd == "build":
        for layer in (LAYERS if a.layer == "all" else [a.layer]):
            idx = open_index(kb, layer, a.provider)
            print(json.dumps(idx.manifest, indent=2))
            idx.close()
    else:
        r = verify(kb, a.provider)
        print(json.dumps(r, indent=2))
        return 0 if r["ok"] else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
