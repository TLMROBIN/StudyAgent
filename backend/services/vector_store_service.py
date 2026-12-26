from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import TYPE_CHECKING, Any

from backend.config import Settings, get_settings
from backend.services.embed_service import EmbedService, embed_service
from backend.subjects import SUBJECT_SET, is_valid_subject

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from backend.models.knowledge import KnowledgeChunk


SUBJECT_COLLECTION_NAMES = {
    "语文": "chinese",
    "数学": "math",
    "英语": "english",
    "物理": "physics",
    "化学": "chemistry",
    "生物": "biology",
    "政治": "politics",
    "历史": "history",
    "地理": "geography",
}
if set(SUBJECT_COLLECTION_NAMES) != SUBJECT_SET:
    raise RuntimeError("SUBJECT_COLLECTION_NAMES must match the supported subject set")


@dataclass
class VectorMatch:
    chunk_id: int
    distance: float | None = None
    metadata: dict[str, Any] | None = None


class VectorStoreService:
    def __init__(self, settings: Settings | None = None, embedder: EmbedService | None = None) -> None:
        self.settings = settings or get_settings()
        self.embedder = embedder or embed_service
        self._client = None
        self._backend_name = "chromadb-http" if self.settings.chromadb_mode == "http" else "chromadb-persistent"

    def integration_collection(self, name: str, scope: str, dimension: int):
        """Public resources have string IDs, separate from the knowledge chunks."""
        from uuid import uuid4
        if name not in ("edusimu_physics_animations", "hsp_physics_questions") or dimension < 2:
            raise ValueError("Invalid resource collection")
        client = self._ensure_client()
        collection = client.get_or_create_collection(
            name=name, metadata={"hnsw:space": "cosine", "scope": scope, "dimension": dimension},
            embedding_function=None,
        )
        metadata = collection.metadata or {}
        if metadata.get("scope") != scope or metadata.get("dimension") != dimension:
            raise ValueError("Rebuild the integration index in a new namespace")
        # A collection metadata label alone does not establish the distance metric.
        marker = str(uuid4())
        ids = [f"probe:{marker}:{i}" for i in range(3)]
        vectors = [[x, y] + [0.0] * (dimension - 2) for x, y in ((1., 0.), (0., 1.), (-1., 0.))]
        try:
            collection.upsert(ids=ids, embeddings=vectors, metadatas=[{"probe": marker}] * 3)
            hit = collection.query(query_embeddings=[vectors[0]], n_results=3, where={"probe": marker}, include=["distances"])
            if hit["ids"][0] != ids or not all(abs(d - i) <= 1e-4 for i, d in enumerate(hit["distances"][0])):
                raise ValueError("Cosine probe failed")
        finally:
            collection.delete(ids=ids)
        return collection

    def get_collection(self, subject: str):
        client = self._ensure_client()
        collection_name = self._collection_name(subject)
        return client.get_or_create_collection(
            name=collection_name,
            metadata={"subject": subject, "distance": "cosine"},
        )

    def upsert_chunks(self, subject: str, chunks: list["KnowledgeChunk"]) -> None:
        if not chunks:
            return
        collection = self.get_collection(subject)
        documents = [chunk.content for chunk in chunks]
        embeddings = self.embedder.embed_texts(documents)
        collection.upsert(
            ids=[str(chunk.id) for chunk in chunks],
            documents=documents,
            embeddings=embeddings,
            metadatas=[self._build_metadata(chunk) for chunk in chunks],
        )

    def delete_document(self, subject: str, document_id: int) -> None:
        try:
            collection = self.get_collection(subject)
            collection.delete(where={"document_id": str(document_id)})
        except Exception as exc:
            logger.warning("Failed to delete vectors for document %s: %s", document_id, exc)

    def query(self, subject: str, question: str, top_k: int) -> list[VectorMatch]:
        collection = self.get_collection(subject)
        query_embedding = self.embedder.embed_text(question)
        result = collection.query(
            query_embeddings=[query_embedding],
            n_results=top_k,
            include=["metadatas", "distances"],
        )
        ids = result.get("ids", [[]])[0]
        distances = result.get("distances", [[]])[0]
        metadatas = result.get("metadatas", [[]])[0]
        matches: list[VectorMatch] = []
        for index, chunk_id in enumerate(ids):
            metadata = metadatas[index] if index < len(metadatas) else {}
            distance = distances[index] if index < len(distances) else None
            matches.append(VectorMatch(chunk_id=int(chunk_id), distance=distance, metadata=metadata or {}))
        return matches

    def health_snapshot(self) -> dict[str, str | int | bool]:
        return {
            "backend": self._backend_name,
            "mode": self.settings.chromadb_mode,
            "loaded": self._client is not None,
            "path": self.settings.chromadb_path if self.settings.chromadb_mode == "persistent" else "",
            "host": self.settings.chromadb_host if self.settings.chromadb_mode == "http" else "",
            "port": self.settings.chromadb_port if self.settings.chromadb_mode == "http" else 0,
        }

    def _ensure_client(self):
        if self._client is not None:
            return self._client

        try:
            import chromadb
        except ImportError as exc:
            raise RuntimeError("chromadb 未安装，无法初始化向量库") from exc

        if self.settings.chromadb_mode == "http":
            self._client = chromadb.HttpClient(
                host=self.settings.chromadb_host,
                port=self.settings.chromadb_port,
                ssl=self.settings.chromadb_ssl,
            )
            self._backend_name = "chromadb-http"
        else:
            self._client = chromadb.PersistentClient(path=self.settings.chromadb_path)
            self._backend_name = "chromadb-persistent"
        return self._client

    def _collection_name(self, subject: str) -> str:
        if not is_valid_subject(subject):
            raise ValueError(f"Unsupported subject: {subject!r}")
        safe_subject = SUBJECT_COLLECTION_NAMES[subject]
        return f"{self.settings.chromadb_collection_prefix}-{safe_subject}"

    def _build_metadata(self, chunk: "KnowledgeChunk") -> dict[str, Any]:
        metadata = {
            "chunk_id": chunk.id,
            "document_id": str(chunk.document_id),
            "subject": chunk.subject,
            "chunk_index": chunk.chunk_index,
        }
        source = chunk.metadata_json or {}
        retrieval = source.get("retrieval_metadata")
        retrieval_metadata = dict(retrieval) if isinstance(retrieval, dict) else {}
        scalar_keys = (
            "resource_type",
            "grade",
            "chapter",
            "section",
            "difficulty",
            "chunk_kind",
            "question_number",
            "chapter_key",
            "section_key",
            "page_start",
            "page_end",
            "structure_source",
            "structure_confidence",
        )
        for key in scalar_keys:
            value = retrieval_metadata.get(key)
            if value in (None, ""):
                value = source.get(key)
            if value is None or value == "":
                continue
            metadata[key] = value
        structure_path = retrieval_metadata.get("structure_path") or source.get("structure_path") or []
        if isinstance(structure_path, list) and structure_path:
            metadata["structure_path_text"] = " > ".join(str(item) for item in structure_path[:3] if str(item).strip())
        tags = source.get("tags") or []
        if isinstance(tags, list) and tags:
            metadata["tags_text"] = ",".join(str(item) for item in tags[:8])
        return metadata


vector_store_service = VectorStoreService()
