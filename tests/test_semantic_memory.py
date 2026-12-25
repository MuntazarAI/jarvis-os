"""Real embeddings in the memory palace, with the hash fallback everywhere.

Deterministic: a fake keyword embedder, tmp homes, no network, no model.
"""

from __future__ import annotations

import pytest

from jarvis.core.config import JarvisConfig
from jarvis.core.loop import Jarvis
from jarvis.memory.palace import MemoryPalace, cosine, embed


def _fake_embedder(dim: int = 4):
    """Deterministic keyword-driven vectors with a stable tag.

    "computer" and "machine" map to the same dimension on purpose: that
    is exactly the synonym behaviour real embeddings provide and the
    hash fallback cannot.
    """
    def embedder(text: str):
        vec = [0.0] * dim
        low = text.lower()
        if "computer" in low or "machine" in low:
            vec[0] = 1.0
        if "banana" in low:
            vec[1] = 1.0
        if "i3" in low:
            vec[2] = 1.0
        if "laptop" in low:
            vec[3] = 1.0
        return vec, "fake-emb"
    return embedder


def test_remember_uses_the_injected_embedder(tmp_path):
    palace = MemoryPalace(str(tmp_path / "m.db"), embedder=_fake_embedder())
    try:
        mem = palace.store_fact("My machine has an i3 processor.")
        assert mem.embedder == "fake-emb"
        assert mem.vector == [1.0, 0.0, 1.0, 0.0]
        hits = palace.search("machine", limit=3)
        assert hits and hits[0][0].id == mem.id
    finally:
        palace.close()


def test_embedder_failure_falls_back_to_hash(tmp_path):
    def broken(text: str):
        raise RuntimeError("backend down")

    palace = MemoryPalace(str(tmp_path / "m.db"), embedder=broken)
    try:
        mem = palace.store_fact("some fact to store")
        assert mem.embedder == f"hash{palace.dim}"
        assert mem.vector == embed("some fact to store", palace.dim)
    finally:
        palace.close()


def test_hash_is_the_default_without_an_embedder(tmp_path):
    palace = MemoryPalace(str(tmp_path / "m.db"))
    try:
        mem = palace.store_fact("note about laptops")
        assert mem.embedder == f"hash{palace.dim}"
        hits = palace.search("laptops", limit=3)
        assert hits and hits[0][0].id == mem.id
    finally:
        palace.close()


def test_legacy_rows_without_a_tag_still_match_the_hash(tmp_path):
    palace = MemoryPalace(str(tmp_path / "m.db"))
    try:
        mem = palace.store_fact("note about laptops")
        with palace._lock:
            palace._conn.execute(
                "UPDATE memories SET embedder = '' WHERE id = ?", (mem.id,))
            palace._conn.commit()
        # An empty tag means "legacy hash row": still searchable.
        hits = palace.search("laptops", limit=3)
        assert hits and hits[0][0].id == mem.id
    finally:
        palace.close()


def test_vectors_from_different_embedders_score_zero(tmp_path):
    palace = MemoryPalace(str(tmp_path / "m.db"), embedder=_fake_embedder())
    try:
        mem = palace.store_fact("My machine has an i3 processor.")
        # A row that kept an older, differently-sized embedding.
        with palace._lock:
            palace._conn.execute(
                "UPDATE memories SET vector = ? WHERE id = ?",
                ("[1.0, 0.0]", mem.id))
            palace._conn.commit()
        row = palace.get(mem.id)
        assert cosine([1.0, 0.0, 0.0, 0.0], row.vector) == 0.0
        # Search still works; the vector part simply contributes nothing.
        hits = palace.search("machine", limit=3)
        assert hits and hits[0][0].id == mem.id
    finally:
        palace.close()


def test_reindex_switches_rows_to_the_new_embedder(tmp_path):
    path = str(tmp_path / "m.db")
    old = MemoryPalace(path)
    mem = old.store_fact("My machine has an i3 processor.")
    old.close()

    new = MemoryPalace(path, embedder=_fake_embedder())
    try:
        row = new.get(mem.id)
        assert row.embedder == f"hash{new.dim}"     # legacy row
        assert new.reindex(limit=10) >= 1
        row = new.get(mem.id)
        assert row.embedder == "fake-emb"
        assert row.vector == [1.0, 0.0, 1.0, 0.0]
        assert new.reindex(limit=10) >= 0           # bounded, repeatable
    finally:
        new.close()


def test_update_reembeds_edited_content(tmp_path):
    palace = MemoryPalace(str(tmp_path / "m.db"), embedder=_fake_embedder())
    try:
        mem = palace.store_fact("My machine has an i3 processor.")
        updated = palace.update(mem.id, content="Banana machine with an i3.")
        assert updated.embedder == "fake-emb"
        assert updated.vector == [1.0, 1.0, 1.0, 0.0]
    finally:
        palace.close()


def test_loop_wiring_hash_by_default(tmp_path):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    config = JarvisConfig()
    config.paths.home = str(home)
    jarvis = Jarvis(config=config)
    try:
        assert jarvis.palace._embedder is None
        mem = jarvis.palace.store_fact("fact one")
        assert mem.embedder == f"hash{jarvis.palace.dim}"
    finally:
        jarvis.close()


def test_semantic_memory_without_a_backend_degrades_to_hash(tmp_path):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    config = JarvisConfig()
    config.paths.home = str(home)
    config.models.semantic_memory = True
    config.models.ollama_enabled = False   # no embedding backend anywhere
    jarvis = Jarvis(config=config)
    try:
        assert jarvis._memory_embedder() is None
        mem = jarvis.palace.store_fact("fact one")
        assert mem.embedder == f"hash{jarvis.palace.dim}"
    finally:
        jarvis.close()
