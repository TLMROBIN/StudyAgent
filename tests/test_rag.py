from pathlib import Path
import base64
import zipfile

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from backend.config import Settings
from backend.database import Base
from backend.models import agent_config, audit_log, conversation, knowledge, user  # noqa: F401
from backend.models.knowledge import KnowledgeChunk, KnowledgeDocument, ResourceType
from backend.services.embed_service import EmbedService
from backend.services.pdf_parse_types import ExtractedAsset, PDFBlock, PDFParseResult
from backend.services.rag_service import RagService
from backend.services.vector_store_service import VectorStoreService

LEGACY_OLE_OBJECT_FALLBACK_B64 = (
    "0M8R4KGxGuEAAAAAAAAAAAAAAAAAAAAAIQADAP7/CQAGAAAAAAAAAAAAAAABAAAAAwAAAAAAAAAAEAAAAgAAAAEA"
    "AAD+////AAAAAAUAAAD///////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////8BAAACCAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAQD+/wMKAAD/////A84CAAAAAADAAAAAAAAARhYAAABNYXRoVHlwZSA2LjAgRXF1YXRpb24ADAAAAE1hdGhUeXBlIEVGAA8AAABFcXVhdGlvbi5EU01UNAD0ObJxAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAMAAQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAHAAAAAIAjcFIAQAAlDkoAPDXVAAAAAAAHAAoAAUBAAYJRFNNVDYAARNXaW5BbGxCYXNpY0NvZGVQYWdlcwARBVRpbWVzIE5ldyBSb21hbgARA1N5bWJvbAARBUNvdXJpZXIgTmV3ABEETVQgRXh0cmEAE1dpbkFsbENvZGVQYWdlcwARBsvOzOUAEgAIIS8n8l8hjyEvR19BUPIfHkFQ9BUPQQD0RfQl9I9CX0EA9BAPQ19BAPIfIKXyCiX0jyH0EA9BAPQPSPQX9I9BAPIaX0RfRfRfRfRfQQ8MAQABAAECAgICAAIAAQEBAAMAAQAEAAUACgEAEAAAAAAAAAAPAQIAg3UAAgSGPQA9AgCIMQACAIgxAAIAiDAAAwAKAAAPAAEADwECAIgyAAALAQEACgICgnMAAgCCaQACAIJuAAIAiDIAAgCIMAACAIHAAwIAg3QAAgCCKAACAIFWAAIAgikAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA/v///wIAAAD+/////v///wUAAAAGAAAABwAAAAgAAAAJAAAA/v///wAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAABSAG8AbwB0ACAARQBuAHQAcgB5AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAFgAFAf//////////AQAAAAPOAgAAAAAAwAAAAAAAAEYAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAACAAgAAAAAAAAEATwBsAGUAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAKAAIB/////wIAAAD/////AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAABQAAAAAAAAAAQBDAG8AbQBwAE8AYgBqAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAABIAAgH/////AwAAAP////8AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAABAAAAaQAAAAAAAAADAE8AYgBqAEkAbgBmAG8AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAEgACAf////8EAAAA/////wAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAMAAAAGAAAAAAAAAEUAcQB1AGEAdABpAG8AbgAgAE4AYQB0AGkAdgBlAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAgAAIB////////////////AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAABAAAAGQBAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAH///////////////8AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAf///////////////wAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAB////////////////AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAQAAAP7////+////BAAAAP7////9//////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////8="
)
LEGACY_OLE_OBJECT_TEX_B64 = (
    "0M8R4KGxGuEAAAAAAAAAAAAAAAAAAAAAIQADAP7/CQAGAAAAAAAAAAAAAAABAAAABQAAAAAAAAAAEAAABAAAAAEA"
    "AAD+////AAAAAAcAAAD///////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////8BAAACCAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAQD+/wMKAAD/////A84CAAAAAADAAAAAAAAARhYAAABNYXRoVHlwZSA2LjAgRXF1YXRpb24ADAAAAE1hdGhUeXBlIEVGAA8AAABFcXVhdGlvbi5EU01UNAD0ObJxAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAMAAQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA/////wMAAAAEAAAAAQAAAP////8AAAAAAAAAAP8DAAA0AgAA6AMAAAEACQAAA/QBAAAHAK0AAAAAAAUAAAACAQEAAAAFAAAAAQL///8ABQAAAC4BGQAAAAUAAAALAgAAAAAFAAAADAIAAqADCwAAACYGDwAMAE1hdGhUeXBlAAAwABIAAAAmBg8AGgD/////AAAQAAAAwP///6r///9gAwAAqgEAAAgAAAD6AgAAAAAAAAAAAAIEAAAALQEAAAUAAAAUAkkB7wAFAAAAEwI2AREBBQAAABMCugFjAQUAAAATAl4AuwEFAAAAEwJeAH0CBwAAAPwCAAAAAAACAAAEAAAALQEBAAgAAAD6AgUAAQAAAAAAAAAEAAAALQECABoAAAAkAwsA7QBFARkBLAFjAZoBtgFWAH0CVgB9AmYAwQFmAGsBugFbAboBCQFBAfIATgEEAAAALQEAAAUAAAAJAgAAAAIFAAAAFAKgATsAHAAAAPsCsP4AAAAAAACQAQAAAAAAAgAQVGltZXMgTmV3IFJvbWFuAOzYEgD3TL53oDDBdy0SZkcEAAAALQEDAAoAAAAyCgAAAAACAAAAMjKQAaACBQAAABQCoAGSAhwAAAD7ArD+AAAAAAAAkAEBAAAAAAIAEFRpbWVzIE5ldyBSb21hbgDs2BIA90y+d6AwwXctEmZHBAAAAC0BBAAEAAAA8AEDAAkAAAAyCgAAAAABAAAAQTKgAq0AAAAmBg8ATwFBcHBzTUZDQwEAKAEAACgBAABEZXNpZ24gU2NpZW5jZSwgSW5jLgAFAQAGCURTTVQ2AAFmHlRlWCBJbnB1dCBMYW5ndWFnZQAyXHNxcnR7Mn1BABNXaW5BbGxCYXNpY0NvZGVQYWdlcwARBVRpbWVzIE5ldyBSb21hbgARA1N5bWJvbAARBUNvdXJpZXIgTmV3ABEETVQgRXh0cmEAE1dpbkFsbENvZGVQYWdlcwARBsvOzOUAEgAIIQpfRY9EL0FQ9BAPR19BUPIfHkFQ9BUPQQD0RfQl9I9CX0EA9BAPQ19BAPSPRfQqX0j0j0EA9BAPQPSPQX9I9BAPQSpfRF9F9F9F9F9BDwwBAAEAAQICAgIAAgABAQEAAwABAAQABQAKAQAQAAAAAAAAAA8BAgCIMgADAAoAAA8AAQAPAQIAiDIAAAsBAQAKAgCDQQAAAAAKAAAAJgYPAAoA/////wEAAAAAAAgAAAD6AgAAAAAAAAAAAAAEAAAALQEDAAcAAAD8AgAAAAAAAAAABAAAAC0BBQAcAAAA+wIQAAcAAAAAALwCAAAAhgECAiJTeXN0ZW0AAC0SZkcAAAoAIQCKAQAAAAD/////IOMSAAQAAAAtAQYABAAAAPABBAADAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAcAAAAAgCuwigBAACsALkA8NdUAAAAAAAMALkABQEABglEU01UNgABZh5UZVggSW5wdXQgTGFuZ3VhZ2UAMlxzcXJ0ezJ9QQATV2luQWxsQmFzaWNDb2RlUGFnZXMAEQVUaW1lcyBOZXcgUm9tYW4AEQNTeW1ib2wAEQVDb3VyaWVyIE5ldwARBE1UIEV4dHJhABNXaW5BbGxDb2RlUGFnZXMAEQbLzszlABIACCEKX0WPRC9BUPQQD0dfQVDyHx5BUPQVD0EA9EX0JfSPQl9BAPQQD0NfQQD0j0X0Kl9I9I9BAPQQD0D0j0F/SPQQD0EqX0RfRfRfRfRfQQ8MAQABAAECAgICAAIAAQEBAAMAAQAEAAUACgEAEAAAAAAAAAAPAQIAiDIAAwAKAAAPAAEADwECAIgyAAALAQEACgIAgUEAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAP7///8CAAAA/v////7///8FAAAABgAAAAcAAAAIAAAACQAAAAoAAAALAAAADAAAAA0AAAAOAAAADwAAABAAAAARAAAAEgAAABMAAAAUAAAA/v///xYAAAAXAAAAGAAAABkAAAAaAAAA/v///wAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAUgBvAG8AdAAgAEUAbgB0AHIAeQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAABYABQH//////////wEAAAADzgIAAAAAAMAAAAAAAABGAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAwAYAAAAAAAABAE8AbABlAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAACgACAf////8CAAAA/////wAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAUAAAAAAAAAAEAQwBvAG0AcABPAGIAagAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAASAAIB/////wMAAAD/////AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAQAAAGkAAAAAAAAAAwBPAGIAagBJAG4AZgBvAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAABIAAgH/////BAAAAP////8AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAADAAAABgAAAAAAAAACAE8AbABlAFAAcgBlAHMAMAAwADAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAGAACAf////8FAAAA/////wAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAQAAAAQBAAAAAAAAEUAcQB1AGEAdABpAG8AbgAgAE4AYQB0AGkAdgBlAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAgAAIB////////////////AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAFQAAAEQBAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAH///////////////8AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAf///////////////wAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAEAAAACAAAAAwAAAP7////+////BgAAAP7////9////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////"
)


def build_rag_service(tmp_path: Path) -> RagService:
    settings = Settings(
        CHROMADB_MODE="persistent",
        CHROMADB_PATH=str(tmp_path / "chromadb"),
        CHROMADB_COLLECTION_PREFIX="studyagent-test",
        TASK_ARTIFACT_PATH=str(tmp_path / "tasks"),
        UPLOAD_PATH=str(tmp_path / "uploads"),
        EMBEDDING_MODEL_NAME="BAAI/bge-m3",
        EMBEDDING_BACKEND="hash",
        EMBEDDING_DEVICE="cpu",
        EMBEDDING_FALLBACK_TO_HASH=True,
    )
    embedder = EmbedService(settings)
    vector_store = VectorStoreService(settings, embedder)
    return RagService(settings=settings, embedder=embedder, vector_store=vector_store)


def test_retrieve_uses_keyword_fallback_without_holding_db_or_embedding(tmp_path, monkeypatch):
    rag_service = build_rag_service(tmp_path)

    def fail_embedding(*args, **kwargs):
        pytest.fail("The database fallback must not run embedding")

    monkeypatch.setattr(rag_service.embedder, "embed_text", fail_embedding)
    monkeypatch.setattr(rag_service.embedder, "embed_texts", fail_embedding)

    def fail_vector_query(*args, **kwargs):
        assert not session.in_transaction()
        raise RuntimeError("chroma unavailable")

    original_rerank = rag_service._rerank_rows

    def rerank_after_release(**kwargs):
        assert not session.in_transaction()
        return original_rerank(**kwargs)

    monkeypatch.setattr(rag_service, "_rerank_rows", rerank_after_release)

    logged_exceptions: list[str] = []

    def record_exception(message, *args, **kwargs):
        logged_exceptions.append(message % args)

    monkeypatch.setattr(rag_service.vector_store, "query", fail_vector_query)
    monkeypatch.setattr("backend.services.rag_service.logger.exception", record_exception)

    engine = create_engine("sqlite:///:memory:")
    TestingSession = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)
    session = TestingSession()
    try:
        document = KnowledgeDocument(
            subject="物理",
            filename="fallback.txt",
            file_path="/tmp/fallback.txt",
            mime_type="text/plain",
            size_bytes=32,
        )
        session.add(document)
        session.flush()
        contents = ["牛顿第二定律描述合外力与加速度的关系。", "速度描述物体运动快慢。"]
        session.add_all(
            [
                KnowledgeChunk(document_id=document.id, subject="物理", chunk_index=index, content=content)
                for index, content in enumerate(contents)
            ]
        )
        session.commit()

        result = rag_service.retrieve(session, "物理", "牛顿第二定律", close_read_session=True)

        assert result.chunks
        assert [row.content for row in result.chunks] == contents[:1]
        assert logged_exceptions == ["Vector retrieval failed for subject=物理; using database fallback"]
    finally:
        session.close()


def test_retrieve_oversamples_twice_the_effective_top_k(tmp_path, monkeypatch):
    rag_service = build_rag_service(tmp_path)
    requested_top_k: list[int] = []

    def record_vector_query(subject: str, question: str, top_k: int):
        requested_top_k.append(top_k)
        return []

    monkeypatch.setattr(rag_service.vector_store, "query", record_vector_query)

    engine = create_engine("sqlite:///:memory:")
    TestingSession = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)
    session = TestingSession()
    try:
        assert not rag_service.retrieve(session, "物理", "牛顿第二定律").chunks
        assert requested_top_k == []
        document = KnowledgeDocument(subject="物理", filename="a.txt", file_path="a.txt", mime_type="text/plain", size_bytes=1)
        session.add(document)
        session.flush()
        session.add(KnowledgeChunk(document_id=document.id, subject="物理", chunk_index=0, content="牛顿第二定律"))
        session.commit()
        rag_service.retrieve(session, "物理", "牛顿第二定律")
        assert requested_top_k == [rag_service._effective_top_k("物理") * 2]
    finally:
        session.close()


def build_legacy_docx(
    path: Path,
    *,
    paragraphs: list[str],
    ole_payloads: dict[str, bytes] | None = None,
    include_math_block: bool = False,
) -> None:
    body_parts: list[str] = []
    object_index = 1
    for paragraph in paragraphs:
        segments = paragraph.split("{{OLE}}")
        parts: list[str] = ['<w:p>']
        for index, segment in enumerate(segments):
            if segment:
                parts.append(f"<w:r><w:t>{segment}</w:t></w:r>")
            if index < len(segments) - 1:
                rid = f"rIdOle{object_index}"
                parts.append(
                    "<w:r><w:object>"
                    f'<v:shape id="_x0000_i{1024 + object_index}" type="#_x0000_t75" alt="legacy-equation-{object_index}" o:ole="">'
                    f'<v:imagedata o:title="legacy-equation-{object_index}" />'
                    "</v:shape>"
                    f'<o:OLEObject Type="Embed" ProgID="Equation.DSMT4" ShapeID="_x0000_i{1024 + object_index}" DrawAspect="Content" r:id="{rid}" />'
                    "</w:object></w:r>"
                )
                object_index += 1
        parts.append("</w:p>")
        body_parts.append("".join(parts))
    if include_math_block:
        body_parts.append(
            "<w:p>"
            "<w:r><w:t>混合公式：</w:t></w:r>"
            "<m:oMath><m:sSup><m:e><m:r><m:t>x</m:t></m:r></m:e><m:sup><m:r><m:t>2</m:t></m:r></m:sup></m:sSup></m:oMath>"
            "</w:p>"
        )
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document '
        'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:v="urn:schemas-microsoft-com:vml" '
        'xmlns:o="urn:schemas-microsoft-com:office:office" '
        'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">'
        f'<w:body>{"".join(body_parts)}</w:body>'
        '</w:document>'
    )
    rels = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">',
    ]
    ole_payloads = ole_payloads or {}
    for index, name in enumerate(ole_payloads, start=1):
        rels.append(
            f'<Relationship Id="rIdOle{index}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/oleObject" '
            f'Target="embeddings/{name}" />'
        )
    rels.append("</Relationships>")
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", document_xml)
        archive.writestr("word/_rels/document.xml.rels", "".join(rels))
        for name, payload in ole_payloads.items():
            archive.writestr(f"word/embeddings/{name}", payload)


def test_embedding_normalization_expands_common_latex_tokens():
    embedder = EmbedService(Settings(EMBEDDING_BACKEND="hash", EMBEDDING_DEVICE="cpu"))
    normalized = embedder._normalize_text_for_embedding(r"已知 \frac{a}{b}=c，求 x^2 和 v_0")

    assert "分式" in normalized
    assert "平方" in normalized
    assert "下标" in normalized


def test_failed_embedding_load_is_not_retried_for_every_query(monkeypatch):
    import sys
    from types import SimpleNamespace

    attempts = []

    def unavailable_model(*args, **kwargs):
        attempts.append(True)
        raise OSError("model is unavailable offline")

    monkeypatch.setitem(sys.modules, "sentence_transformers", SimpleNamespace(SentenceTransformer=unavailable_model))
    embedder = EmbedService(Settings(EMBEDDING_BACKEND="sentence-transformers", EMBEDDING_DEVICE="cpu"))
    first = embedder.embed_text("圆周运动")
    second = embedder.embed_text("圆周运动")
    assert first == second
    assert attempts == [True]
    assert embedder.health_snapshot()["backend"] == "hash-fallback"


def test_hash_fallback_dimension_matches_bge_m3_runtime_contract():
    embedder = EmbedService(
        Settings(
            EMBEDDING_MODEL_NAME="BAAI/bge-m3",
            EMBEDDING_BACKEND="sentence-transformers",
            EMBEDDING_DIMENSION=128,
            EMBEDDING_DEVICE="cpu",
        )
    )

    assert embedder._hash_embedding_dimension() == 1024


def test_split_text_returns_multiple_chunks_for_long_content(tmp_path):
    rag_service = build_rag_service(tmp_path)
    text = "函数单调性" * 200
    chunks = rag_service.split_text(text)
    assert len(chunks) >= 2


def test_split_text_keeps_display_formula_intact(tmp_path):
    rag_service = build_rag_service(tmp_path)
    text = ("位移分析。" * 90) + "\n$$s=v_0t+\\frac{1}{2}at^2$$\n" + ("受力分析。" * 90)
    chunks = rag_service.split_text(text)

    assert chunks
    assert sum(chunk.count("$$s=v_0t+\\frac{1}{2}at^2$$") for chunk in chunks) == 1
    assert all("$$s=v_0t+\\frac{1}{2}at^2" not in chunk or "$$s=v_0t+\\frac{1}{2}at^2$$" in chunk for chunk in chunks)


def test_retrieve_prefers_relevant_subject_chunk(tmp_path):
    rag_service = build_rag_service(tmp_path)
    engine = create_engine("sqlite:///:memory:")
    TestingSession = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)
    session = TestingSession()
    try:
        doc = KnowledgeDocument(
            subject="数学",
            filename="demo.txt",
            file_path="/tmp/demo.txt",
            mime_type="text/plain",
            size_bytes=12,
        )
        session.add(doc)
        session.commit()
        session.refresh(doc)
        rag_service.ingest_document_text(session, doc, "函数单调性需要先看定义域，再比较自变量变化时函数值的变化。")
        result = rag_service.retrieve(session, "数学", "函数单调性第一步看什么")
        assert result.chunks
        assert "定义域" in result.context
    finally:
        session.close()


def test_retrieve_prefers_matching_grade_document(tmp_path):
    rag_service = build_rag_service(tmp_path)
    engine = create_engine("sqlite:///:memory:")
    TestingSession = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)
    session = TestingSession()
    try:
        grade1_doc = KnowledgeDocument(
            subject="物理",
            filename="grade1.txt",
            file_path="/tmp/grade1.txt",
            mime_type="text/plain",
            size_bytes=12,
            grade=1,
        )
        grade3_doc = KnowledgeDocument(
            subject="物理",
            filename="grade3.txt",
            file_path="/tmp/grade3.txt",
            mime_type="text/plain",
            size_bytes=12,
            grade=3,
        )
        session.add_all([grade1_doc, grade3_doc])
        session.commit()
        session.refresh(grade1_doc)
        session.refresh(grade3_doc)

        content = "牛顿第二定律描述合外力、质量和加速度之间的关系。"
        rag_service.ingest_document_text(session, grade1_doc, content)
        rag_service.ingest_document_text(session, grade3_doc, content)

        result = rag_service.retrieve(session, "物理", "牛顿第二定律是什么意思", student_grade=1)
        assert result.chunks
        assert result.chunks[0].document_id == grade1_doc.id
    finally:
        session.close()


def test_retrieve_prefers_matching_grade_tag_document(tmp_path):
    rag_service = build_rag_service(tmp_path)
    engine = create_engine("sqlite:///:memory:")
    TestingSession = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)
    session = TestingSession()
    try:
        grade2_doc = KnowledgeDocument(
            subject="物理",
            filename="grade2-tag.txt",
            file_path="/tmp/grade2-tag.txt",
            mime_type="text/plain",
            size_bytes=12,
            tags_json=["高二", "牛顿定律"],
        )
        grade3_doc = KnowledgeDocument(
            subject="物理",
            filename="grade3-tag.txt",
            file_path="/tmp/grade3-tag.txt",
            mime_type="text/plain",
            size_bytes=12,
            tags_json=["高三", "牛顿定律"],
        )
        session.add_all([grade2_doc, grade3_doc])
        session.commit()
        session.refresh(grade2_doc)
        session.refresh(grade3_doc)

        content = "牛顿第二定律描述合外力、质量和加速度之间的关系。"
        rag_service.ingest_document_text(session, grade2_doc, content)
        rag_service.ingest_document_text(session, grade3_doc, content)

        result = rag_service.retrieve(session, "物理", "牛顿第二定律是什么意思", student_grade=2)
        assert result.chunks
        assert result.chunks[0].document_id == grade2_doc.id
    finally:
        session.close()


def test_ingest_document_detects_chapter_heading_metadata(tmp_path):
    rag_service = build_rag_service(tmp_path)
    engine = create_engine("sqlite:///:memory:")
    TestingSession = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)
    session = TestingSession()
    try:
        doc = KnowledgeDocument(
            subject="物理",
            filename="textbook.txt",
            file_path="/tmp/textbook.txt",
            mime_type="text/plain",
            size_bytes=12,
            resource_type=ResourceType.TEXTBOOK.value,
        )
        session.add(doc)
        session.commit()
        session.refresh(doc)

        rag_service.ingest_document_text(
            session,
            doc,
            "第一章 力\n力是物体间的相互作用。\n第二章 运动\n加速度描述速度变化快慢。",
        )
        rows = session.query(KnowledgeChunk).filter(KnowledgeChunk.document_id == doc.id).order_by(KnowledgeChunk.chunk_index.asc()).all()
        assert rows
        assert rows[0].metadata_json.get("chapter") == "第一章 力"
        assert any(row.metadata_json.get("chapter") == "第二章 运动" for row in rows)
    finally:
        session.close()


def test_pdf_quality_score_prefers_cleaner_text(tmp_path):
    rag_service = build_rag_service(tmp_path)
    noisy = "物理教材目�录\n第二章 ~~ 机械振动"
    cleaner = "物理\n普通高中教科书\n第二章 机械振动"
    assert rag_service._score_extracted_text(cleaner) > rag_service._score_extracted_text(noisy)


def test_pdf_normalization_drops_short_noisy_lines(tmp_path):
    rag_service = build_rag_service(tmp_path)
    text = "qco~)魉易\n物理\n\n第二章 机械振动"
    normalized = rag_service._normalize_pdf_text(text)
    assert "qco~)魉易" not in normalized
    assert "第二章 机械振动" in normalized


def test_pdf_without_text_layer_returns_explicit_scan_error(tmp_path, monkeypatch):
    rag_service = build_rag_service(tmp_path)
    rag_service.settings.pdf_parser_backend = "legacy"
    source_file = tmp_path / "scan.pdf"
    source_file.write_bytes(b"%PDF-1.4")
    monkeypatch.setattr(rag_service, "_pdf_has_text_layer", lambda _: False)
    monkeypatch.setattr(rag_service, "_extract_pdf_candidates", lambda _: [])

    try:
        rag_service.extract_text(str(source_file), "application/pdf")
    except RuntimeError as exc:
        assert "无可用文本层" in str(exc)
    else:
        raise AssertionError("expected explicit scan error")


def test_extract_content_routes_pdf_to_mineru_when_pdf_parser_backend_is_mineru(tmp_path, monkeypatch):
    rag_service = build_rag_service(tmp_path)
    rag_service.settings.pdf_parser_backend = "mineru"
    source_file = tmp_path / "demo.pdf"
    source_file.write_bytes(b"%PDF-1.4")

    asset = ExtractedAsset(
        asset_id="image-001",
        filename="image-001.png",
        content_type="image/png",
        storage_path=str(tmp_path / "image-001.png"),
        public_url="/api/knowledge/documents/7/assets/image-001.png",
        title="示意图",
        description="images/example.png",
    )
    parsed_pdf = PDFParseResult(
        text="第1题\n\n题目：已知受力图。\n[[asset:image-001]]\n【答案】A\n【解析】由受力分析可得。",
        assets=[asset],
        blocks=[
            PDFBlock(page_index=0, block_type="paragraph", text="1. 已知受力图。"),
            PDFBlock(page_index=0, block_type="image", text="[[asset:image-001]]", asset_id="image-001"),
            PDFBlock(page_index=0, block_type="paragraph", text="【答案】A"),
            PDFBlock(page_index=0, block_type="paragraph", text="【解析】由受力分析可得。"),
        ],
    )

    calls: list[tuple[str, int, int]] = []

    def fake_parse(file_path: str, *, task_id: int, document_id: int):
        calls.append((file_path, task_id, document_id))
        return parsed_pdf

    monkeypatch.setattr("backend.services.rag_service.mineru_service.parse_pdf", fake_parse)
    monkeypatch.setattr(rag_service, "_extract_pdf_text", lambda _: (_ for _ in ()).throw(AssertionError("legacy path should not run")))

    extracted = rag_service.extract_content(str(source_file), "application/pdf", document_id=7, task_id=9)

    assert calls == [(str(source_file), 9, 7)]
    assert extracted.text == parsed_pdf.text
    assert extracted.parsed_pdf is parsed_pdf
    assert extracted.assets[0].asset_id == "image-001"


def test_extract_content_routes_pdf_to_legacy_when_pdf_parser_backend_is_legacy(tmp_path, monkeypatch):
    rag_service = build_rag_service(tmp_path)
    rag_service.settings.pdf_parser_backend = "legacy"
    source_file = tmp_path / "demo.pdf"
    source_file.write_bytes(b"%PDF-1.4")

    monkeypatch.setattr(rag_service, "_extract_pdf_text", lambda _: "legacy pdf text")
    monkeypatch.setattr("backend.services.rag_service.mineru_service.parse_pdf", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("mineru path should not run")))

    extracted = rag_service.extract_content(str(source_file), "application/pdf", document_id=7, task_id=9)

    assert extracted.text == "legacy pdf text"
    assert extracted.parsed_pdf is None


def test_extract_content_docx_and_txt_ignore_pdf_parser_backend(tmp_path, monkeypatch):
    rag_service = build_rag_service(tmp_path)
    rag_service.settings.pdf_parser_backend = "mineru"

    txt_file = tmp_path / "sample.txt"
    txt_file.write_text("文本内容", encoding="utf-8")
    assert rag_service.extract_content(str(txt_file), "text/plain").text == "文本内容"

    docx_file = tmp_path / "sample.docx"
    with zipfile.ZipFile(docx_file, "w") as archive:
        archive.writestr(
            "word/document.xml",
            """<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?><w:document xmlns:w=\"http://schemas.openxmlformats.org/wordprocessingml/2006/main\"><w:body><w:p><w:r><w:t>DOCX内容</w:t></w:r></w:p></w:body></w:document>""",
        )
    extracted = rag_service.extract_content(str(docx_file), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    assert "DOCX内容" in extracted.text


def test_extract_content_question_docx_routes_to_mineru_native_parser(tmp_path, monkeypatch):
    rag_service = build_rag_service(tmp_path)
    docx_file = tmp_path / "questions.docx"
    with zipfile.ZipFile(docx_file, "w") as archive:
        archive.writestr(
            "word/document.xml",
            """<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?><w:document xmlns:w=\"http://schemas.openxmlformats.org/wordprocessingml/2006/main\"><w:body><w:p><w:r><w:t>DOCX内容</w:t></w:r></w:p></w:body></w:document>""",
        )

    fake_asset = ExtractedAsset(
        asset_id="image-001",
        filename="figure.png",
        content_type="image/png",
        storage_path="/tmp/figure.png",
        public_url="/api/knowledge/documents/7/assets/figure.png",
    )
    recorded: dict[str, int | str] = {}

    def fake_parse_docx(file_path: str, *, task_id: int, document_id: int) -> PDFParseResult:
        recorded["file_path"] = file_path
        recorded["task_id"] = task_id
        recorded["document_id"] = document_id
        return PDFParseResult(
            text="1. 题干\n答案：A",
            assets=[fake_asset],
            parser_backend="pipeline",
            parser_provenance={"runtime_artifact": "data/tasks/9/mineru-runtime.json"},
        )

    monkeypatch.setattr("backend.services.rag_service.mineru_service.parse_docx", fake_parse_docx)

    extracted = rag_service.extract_content(
        str(docx_file),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        document_id=7,
        task_id=9,
        resource_type=ResourceType.QUESTION_SET.value,
    )

    assert recorded == {"file_path": str(docx_file), "task_id": 9, "document_id": 7}
    assert extracted.text == "1. 题干\n答案：A"
    assert extracted.assets == [fake_asset]
    assert extracted.parser_backend == "pipeline"
    assert extracted.parser_provenance == {"runtime_artifact": "data/tasks/9/mineru-runtime.json"}
    assert extracted.source_format == "docx"


def test_extract_content_question_docx_rejects_legacy_mathtype_formula(tmp_path, monkeypatch):
    rag_service = build_rag_service(tmp_path)
    source_file = tmp_path / "legacy-question.docx"
    build_legacy_docx(
        source_file,
        paragraphs=["电流有效值为{{OLE}}。"],
        ole_payloads={
            "oleObject1.bin": base64.b64decode(LEGACY_OLE_OBJECT_TEX_B64),
        },
    )

    monkeypatch.setattr(
        "backend.services.rag_service.mineru_service.parse_docx",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("legacy MathType DOCX should fail before MinerU parse")),
    )

    with pytest.raises(RuntimeError, match="MathType 类 legacy 公式"):
        rag_service.extract_content(
            str(source_file),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            document_id=7,
            task_id=9,
            resource_type=ResourceType.EXERCISE.value,
        )


def test_pdf_bridge_preserves_answer_explanation_and_asset_refs_when_building_prepared_chunks(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=21,
        subject="物理",
        filename="questions.pdf",
        file_path=str(tmp_path / "questions.pdf"),
        mime_type="application/pdf",
        size_bytes=128,
        resource_type=ResourceType.QUESTION_SET.value,
    )
    parsed_pdf = PDFParseResult(
        text="1. 如图所示，分析受力。\n[[asset:image-001]]\n【答案】A\n【解析】由受力分析可得。",
        assets=[
            ExtractedAsset(
                asset_id="image-001",
                filename="image-001.png",
                content_type="image/png",
                storage_path=str(tmp_path / "image-001.png"),
                public_url="/api/knowledge/documents/21/assets/image-001.png",
                title="受力图",
                description="figure-1",
            )
        ],
        blocks=[
            PDFBlock(page_index=0, block_type="paragraph", text="1. 如图所示，分析受力。"),
            PDFBlock(page_index=0, block_type="image", text="[[asset:image-001]]", asset_id="image-001"),
            PDFBlock(page_index=0, block_type="paragraph", text="【答案】A"),
            PDFBlock(page_index=0, block_type="paragraph", text="【解析】由受力分析可得。"),
        ],
        parser_backend="pipeline",
        parser_provenance={"runtime_artifact": "data/tasks/9/mineru-runtime.json"},
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, assets=parsed_pdf.assets, parsed_pdf=parsed_pdf)

    assert len(chunks) == 1
    metadata = chunks[0].metadata
    assert metadata["chunk_kind"] == "question_item"
    assert metadata["question_number"] == "1"
    assert metadata["answer_text"] == "A"
    assert metadata["explanation_text"] == "由受力分析可得。"
    assert metadata["parser_backend"] == "pipeline"
    assert metadata["parser_provenance"]["runtime_artifact"] == "data/tasks/9/mineru-runtime.json"
    assert metadata["source_format"] == "pdf"
    assert metadata["source_locator"] == "question:1|page:1"
    assert metadata["image_expectation"] == "required"
    assert metadata["image_binding_status"] == "bound"
    assert metadata["quality_flags"] == []
    assert metadata["question_uid"] == "qb:21:question:1|page:1"
    assert metadata["contains_images"] is True
    assert metadata["image_count"] == 1
    assert metadata["asset_refs"][0]["url"] == "/api/knowledge/documents/21/assets/image-001.png"
    assert "答案：" in chunks[0].content
    assert "解析：" in chunks[0].content


def test_pdf_bridge_uses_block_context_for_question_chunks_and_image_alignment(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=31,
        subject="物理",
        filename="structured-questions.pdf",
        file_path=str(tmp_path / "structured-questions.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.QUESTION_SET.value,
    )
    parsed_pdf = PDFParseResult(
        text=(
            "第一章 力与运动\n"
            "1.1 受力分析\n"
            "1. 如图所示，小球沿斜面下滑，求加速度。\n"
            "[[asset:image-001]]\n"
            "2. 已知 v-t 图像，求位移。\n"
            "参考答案\n"
            "1. 答案：a=g\\sin\\theta\n"
            "解析：由受力分析可得。\n"
            "2. 答案：位移等于图像与坐标轴围成的面积。"
        ),
        assets=[
            ExtractedAsset(
                asset_id="image-001",
                filename="image-001.png",
                content_type="image/png",
                storage_path=str(tmp_path / "image-001.png"),
                public_url="/api/knowledge/documents/31/assets/image-001.png",
                title="斜面示意图",
                description="figure-1",
            )
        ],
        blocks=[
            PDFBlock(page_index=0, block_type="title", text="第一章 力与运动"),
            PDFBlock(page_index=0, block_type="title", text="1.1 受力分析"),
            PDFBlock(page_index=0, block_type="paragraph", text="1. 如图所示，小球沿斜面下滑，求加速度。"),
            PDFBlock(page_index=0, block_type="image", text="[[asset:image-001]]", asset_id="image-001"),
            PDFBlock(page_index=1, block_type="paragraph", text="2. 已知 v-t 图像，求位移。"),
            PDFBlock(page_index=1, block_type="paragraph", text="参考答案"),
            PDFBlock(page_index=1, block_type="paragraph", text="1. 答案：a=g\\sin\\theta"),
            PDFBlock(page_index=1, block_type="paragraph", text="解析：由受力分析可得。"),
            PDFBlock(page_index=1, block_type="paragraph", text="2. 答案：位移等于图像与坐标轴围成的面积。"),
        ],
        parser_backend="pipeline",
        parser_provenance={"runtime_artifact": "data/tasks/31/mineru-runtime.json"},
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, assets=parsed_pdf.assets, parsed_pdf=parsed_pdf)

    assert len(chunks) == 2

    first = chunks[0].metadata
    assert first["question_number"] == "1"
    assert first["chapter"] == "第一章 力与运动"
    assert first["section"] == "1.1 受力分析"
    assert first["tags"] == ["第一章 力与运动", "1.1 受力分析", "mineru-pdf"]
    assert first["contains_images"] is True
    assert first["image_count"] == 1
    assert first["asset_refs"][0]["url"] == "/api/knowledge/documents/31/assets/image-001.png"
    assert first["answer_text"] == "a=g\\sin\\theta"
    assert first["explanation_text"] == "由受力分析可得。"
    assert first["page_start"] == 1
    assert first["page_end"] == 1
    assert first["source_pages"] == [1]
    assert first["source_format"] == "pdf"
    assert first["source_locator"] == "question:1|page:1"
    assert first["question_uid"] == "qb:31:question:1|page:1"
    assert first["image_expectation"] == "required"
    assert first["image_binding_status"] == "bound"
    assert first["quality_flags"] == []

    second = chunks[1].metadata
    assert second["question_number"] == "2"
    assert second["chapter"] == "第一章 力与运动"
    assert second["section"] == "1.1 受力分析"
    assert second["contains_images"] is False
    assert second["answer_text"] == "位移等于图像与坐标轴围成的面积。"
    assert second["page_start"] == 2
    assert second["page_end"] == 2
    assert second["source_pages"] == [2]
    assert second["source_locator"] == "question:2|page:2"
    assert second["question_uid"] == "qb:31:question:2|page:2"
    assert second["image_expectation"] == "optional"
    assert second["image_binding_status"] == "optional_unbound"


def test_pdf_bridge_adds_structure_and_page_metadata_for_textbook_chunks(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=41,
        subject="物理",
        filename="textbook.pdf",
        file_path=str(tmp_path / "textbook.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
        tags_json=["教材"],
    )
    parsed_pdf = PDFParseResult(
        text="第一章 力与运动\n1.1 牛顿第一定律\n惯性描述物体保持原有运动状态的性质。",
        blocks=[
            PDFBlock(page_index=0, block_type="title", text="第一章 力与运动"),
            PDFBlock(page_index=0, block_type="title", text="1.1 牛顿第一定律"),
            PDFBlock(page_index=1, block_type="paragraph", text="惯性描述物体保持原有运动状态的性质。"),
        ],
        parser_backend="pipeline",
        parser_provenance={"runtime_artifact": "data/tasks/41/mineru-runtime.json"},
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)

    assert len(chunks) == 1
    metadata = chunks[0].metadata
    assert metadata["chapter"] == "第一章 力与运动"
    assert metadata["section"] == "1.1 牛顿第一定律"
    assert metadata["tags"] == ["教材", "第一章 力与运动", "1.1 牛顿第一定律", "mineru-pdf"]
    assert metadata["page_start"] == 2
    assert metadata["page_end"] == 2
    assert metadata["source_pages"] == [2]
    assert metadata["source_block_types"] == ["paragraph"]
    assert metadata["structure_path"] == ["第一章 力与运动", "1.1 牛顿第一定律"]


def test_pdf_bridge_recovers_textbook_structure_from_toc_pages(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=42,
        subject="物理",
        filename="toc-textbook.pdf",
        file_path=str(tmp_path / "toc-textbook.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
        tags_json=["教材"],
    )
    parsed_pdf = PDFParseResult(
        text=(
            "目录\n第一章运动的描述 ........ 3\n1.质点参考系 ........ 4\n"
            "第一章 运动的描述\n质点是用来描述物体大小可忽略的理想模型。\n"
            "参考系用于描述物体的位置和运动。"
        ),
        blocks=[
            PDFBlock(page_index=0, block_type="title", text="目录"),
            PDFBlock(page_index=0, block_type="paragraph", text="第一章运动的描述 ........ 3"),
            PDFBlock(page_index=0, block_type="paragraph", text="1.质点参考系 ........ 4"),
            PDFBlock(page_index=1, block_type="title", text="第一章 运动的描述"),
            PDFBlock(page_index=1, block_type="paragraph", text="质点是用来描述物体大小可忽略的理想模型。"),
            PDFBlock(page_index=2, block_type="paragraph", text="参考系用于描述物体的位置和运动。"),
        ],
        parser_backend="pipeline",
        parser_provenance={"runtime_artifact": "data/tasks/42/mineru-runtime.json"},
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)

    assert len(chunks) == 2
    second = chunks[1].metadata
    assert second["chapter"] == "第一章运动的描述"
    assert second["section"] == "1.质点参考系"
    assert second["structure_path"] == ["第一章运动的描述", "1.质点参考系"]
    assert second["structure_source"] == "toc_page_map"
    assert second["structure_confidence"] == "medium"
    assert second["page_start"] == 3
    assert second["page_end"] == 3
    assert second["source_pages"] == [3]
    assert second["retrieval_metadata"]["chapter_key"] == "第一章运动的描述"
    assert second["retrieval_metadata"]["section_key"] == "1质点参考系"
    assert second["diagnostic_metadata"]["parser_backend"] == "pipeline"
    assert second["ingestion_metadata"]["toc_page_offset"] == -1
    assert second["page_start"] == 3
    assert second["page_end"] == 3
    assert second["source_pages"] == [3]


def test_extract_heading_context_supports_compact_textbook_titles_and_single_level_sections(tmp_path):
    rag_service = build_rag_service(tmp_path)

    chapter = rag_service._extract_heading_context("第一章运动的描述", ResourceType.TEXTBOOK.value)
    section = rag_service._extract_heading_context("1.质点参考系", ResourceType.TEXTBOOK.value)
    textbook_section = rag_service._extract_heading_context("第三节 加速度和力的关系", ResourceType.TEXTBOOK.value)

    assert chapter == {"chapter": "第一章运动的描述", "section": None}
    assert section == {"chapter": None, "section": "1.质点参考系"}
    assert textbook_section == {"chapter": None, "section": "第三节 加速度和力的关系"}


def test_pdf_bridge_keeps_textbook_chapter_anchor_for_section_titles(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=57,
        subject="物理",
        filename="textbook-chapter-section.pdf",
        file_path=str(tmp_path / "textbook-chapter-section.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
        tags_json=["教材"],
    )
    parsed_pdf = PDFParseResult(
        text=(
            "目录\n第三章 运动定律 ........ 74\n第三节 加速度和力的关系 ........ 79\n"
            "第三节 加速度和力的关系\n质量一定时加速度和力的关系是怎样的呢？"
        ),
        blocks=[
            PDFBlock(page_index=0, block_type="title", text="目录"),
            PDFBlock(page_index=0, block_type="paragraph", text="第三章 运动定律 ........ 74"),
            PDFBlock(page_index=0, block_type="paragraph", text="第三节 加速度和力的关系 ........ 79"),
            PDFBlock(page_index=78, block_type="title", text="第三节 加速度和力的关系"),
            PDFBlock(page_index=78, block_type="paragraph", text="质量一定时加速度和力的关系是怎样的呢？"),
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)

    assert len(chunks) == 1
    metadata = chunks[0].metadata
    assert metadata["chapter"] == "第三章 运动定律"
    assert metadata["section"] == "第三节 加速度和力的关系"
    assert metadata["structure_path"] == ["第三章 运动定律", "第三节 加速度和力的关系"]


def test_pdf_bridge_uses_page_header_chapter_context_before_late_page_header_block(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=58,
        subject="物理",
        filename="page-header-chapter.pdf",
        file_path=str(tmp_path / "page-header-chapter.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
        tags_json=["教材"],
    )
    parsed_pdf = PDFParseResult(
        text="第三节 加速度和力的关系\n质量一定时加速度和力的关系是怎样的呢？\n第三章 运动定律",
        blocks=[
            PDFBlock(page_index=79, block_type="title", text="第三节 加速度和力的关系"),
            PDFBlock(page_index=79, block_type="paragraph", text="质量一定时加速度和力的关系是怎样的呢？"),
            PDFBlock(page_index=79, block_type="page_header", text="第三章 运动定律"),
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)

    assert len(chunks) == 1
    metadata = chunks[0].metadata
    assert metadata["chapter"] == "第三章 运动定律"
    assert metadata["section"] == "第三节 加速度和力的关系"
    assert metadata["structure_source"] in {"page_header", "body_heading"}


def test_pdf_bridge_clears_stale_section_when_page_header_switches_chapter(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=61,
        subject="物理",
        filename="page-header-chapter-switch.pdf",
        file_path=str(tmp_path / "page-header-chapter-switch.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
        tags_json=["教材"],
    )
    parsed_pdf = PDFParseResult(
        text=(
            "目录\n第三章 运动定律 ........ 79\n第二节 旧章节 ........ 80\n第四章 曲线运动 ........ 81\n"
            "第二节 旧章节\n上一页正文\n第四章 曲线运动\n本页正文"
        ),
        blocks=[
            PDFBlock(page_index=0, block_type="title", text="目录"),
            PDFBlock(page_index=0, block_type="paragraph", text="第三章 运动定律 ........ 79"),
            PDFBlock(page_index=0, block_type="paragraph", text="第二节 旧章节 ........ 80"),
            PDFBlock(page_index=0, block_type="paragraph", text="第四章 曲线运动 ........ 81"),
            PDFBlock(page_index=79, block_type="title", text="第二节 旧章节"),
            PDFBlock(page_index=79, block_type="paragraph", text="上一页正文"),
            PDFBlock(page_index=80, block_type="page_header", text="第四章 曲线运动"),
            PDFBlock(page_index=80, block_type="paragraph", text="本页正文"),
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    switched_chunk = next(chunk for chunk in chunks if "本页正文" in chunk.content)

    assert switched_chunk.metadata["chapter"] == "第四章 曲线运动"
    assert switched_chunk.metadata["section"] is None
    assert switched_chunk.metadata["structure_source"] in {"page_header", "body_heading"}


def test_extract_heading_context_rejects_sentence_like_textbook_steps(tmp_path):
    rag_service = build_rag_service(tmp_path)

    assert rag_service._extract_heading_context("（2）“您这么早就来啦，抱歉！让您等了这么久。”", ResourceType.TEXTBOOK.value) == {
        "chapter": None,
        "section": None,
    }
    assert rag_service._extract_heading_context("（3）汽车在哪段时间驶离出发点，在哪段", ResourceType.TEXTBOOK.value) == {
        "chapter": None,
        "section": None,
    }
    assert rag_service._extract_heading_context("2.测量各计数点到起始点0的距离x，记录在表1中；", ResourceType.TEXTBOOK.value) == {
        "chapter": None,
        "section": None,
    }
    assert rag_service._extract_heading_context("4.根据 ", ResourceType.TEXTBOOK.value) == {
        "chapter": None,
        "section": None,
    }


def test_pdf_bridge_maps_back_matter_pages_to_back_matter_headings(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=43,
        subject="物理",
        filename="back-matter.pdf",
        file_path=str(tmp_path / "back-matter.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
        tags_json=["教材"],
    )
    parsed_pdf = PDFParseResult(
        text=(
            "目录\n"
            "6.超重和失重 ........ 109\n"
            "课题研究 ........ 116\n"
            "学生实验 ........ 121\n"
            "索引 ........ 125\n"
            "超重和失重\n"
            "课题研究\n"
            "请同学们根据兴趣自行选择研究课题。\n"
            "学生实验\n"
            "实验在中学物理中占有非常重要的地位。\n"
            "索引\n"
            "超重 110\n"
        ),
        blocks=[
            PDFBlock(page_index=0, block_type="title", text="目录"),
            PDFBlock(page_index=0, block_type="paragraph", text="6.超重和失重 ........ 109"),
            PDFBlock(page_index=0, block_type="paragraph", text="课题研究 ........ 116"),
            PDFBlock(page_index=0, block_type="paragraph", text="学生实验 ........ 121"),
            PDFBlock(page_index=0, block_type="paragraph", text="索引 ........ 125"),
            PDFBlock(page_index=1, block_type="title", text="超重和失重"),
            PDFBlock(page_index=7, block_type="title", text="课题研究"),
            PDFBlock(page_index=7, block_type="paragraph", text="请同学们根据兴趣自行选择研究课题。"),
            PDFBlock(page_index=12, block_type="title", text="学生实验"),
            PDFBlock(page_index=12, block_type="paragraph", text="实验在中学物理中占有非常重要的地位。"),
            PDFBlock(page_index=16, block_type="title", text="索引"),
            PDFBlock(page_index=16, block_type="paragraph", text="超重 110"),
        ],
        parser_backend="pipeline",
        parser_provenance={"runtime_artifact": "data/tasks/43/mineru-runtime.json"},
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)

    research_chunk = next(chunk for chunk in chunks if "自行选择研究课题" in chunk.content)
    experiment_chunk = next(chunk for chunk in chunks if "实验在中学物理中占有非常重要的地位" in chunk.content)
    index_chunk = next(chunk for chunk in chunks if "超重 110" in chunk.content)

    assert research_chunk.metadata["chapter"] == "课题研究"
    assert research_chunk.metadata["section"] is None
    assert research_chunk.metadata["structure_source"] == "body_heading"
    assert experiment_chunk.metadata["chapter"] == "学生实验"
    assert experiment_chunk.metadata["section"] is None
    assert index_chunk.metadata["chapter"] == "索引"
    assert index_chunk.metadata["section"] is None


def test_pdf_bridge_normalizes_html_table_markup_and_suppresses_repeated_footer_noise(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=44,
        subject="物理",
        filename="table-noise.pdf",
        file_path=str(tmp_path / "table-noise.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    table_markup = (
        "<table><tr><td rowspan=1 colspan=1>传感器名称</td><td rowspan=1 colspan=1>输入的物理量</td>"
        "<td rowspan=1 colspan=1>输出的物理量</td></tr>"
        "<tr><td rowspan=1 colspan=1>光敏电阻</td><td rowspan=1 colspan=1>光照强度</td>"
        "<td rowspan=1 colspan=1>电阻变化</td></tr></table>"
    )
    parsed_pdf = PDFParseResult(
        text=(
            "第一章 传感器\n"
            f"{table_markup}\n"
            "人民教育出版社\n"
            "表格说明\n"
            "人民教育出版社\n"
            "热敏电阻用于测温。\n"
            "人民教育出版社\n"
        ),
        blocks=[
            PDFBlock(page_index=0, block_type="title", text="第一章 传感器"),
            PDFBlock(page_index=0, block_type="paragraph", text=table_markup, metadata={"content_roles": ["table_body"]}),
            PDFBlock(page_index=0, block_type="paragraph", text="人民教育出版社", metadata={"content_roles": ["page_footer_content"]}),
            PDFBlock(page_index=1, block_type="paragraph", text="表格说明", metadata={"content_roles": ["table_caption"]}),
            PDFBlock(page_index=1, block_type="paragraph", text="人民教育出版社", metadata={"content_roles": ["page_footer_content"]}),
            PDFBlock(page_index=2, block_type="paragraph", text="热敏电阻用于测温。"),
            PDFBlock(page_index=2, block_type="paragraph", text="人民教育出版社", metadata={"content_roles": ["page_footer_content"]}),
        ],
        parser_backend="pipeline",
        parser_provenance={"runtime_artifact": "data/tasks/44/mineru-runtime.json"},
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert "<table" not in combined
    assert "<td" not in combined
    assert "传感器名称 | 输入的物理量 | 输出的物理量" in combined
    assert "光敏电阻 | 光照强度 | 电阻变化" in combined
    assert "人民教育出版社" not in combined
    assert "表格说明" in combined
    assert any(chunk.metadata["chapter"] == "第一章 传感器" for chunk in chunks)


def test_pdf_bridge_keeps_repeated_text_when_not_at_page_edge(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=45,
        subject="物理",
        filename="middle-repeat.pdf",
        file_path=str(tmp_path / "middle-repeat.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    repeated = "人民教育出版社"
    parsed_pdf = PDFParseResult(
        text="".join(
            f"第一页起始\n甲内容\n{repeated}\n乙内容\n第一页结尾\n"
            f"第二页起始\n丙内容\n{repeated}\n丁内容\n第二页结尾\n"
            f"第三页起始\n戊内容\n{repeated}\n己内容\n第三页结尾\n"
        ),
        blocks=[
            PDFBlock(page_index=0, block_type="paragraph", text="第一页起始"),
            PDFBlock(page_index=0, block_type="paragraph", text="甲内容"),
            PDFBlock(page_index=0, block_type="paragraph", text=repeated),
            PDFBlock(page_index=0, block_type="paragraph", text="乙内容"),
            PDFBlock(page_index=0, block_type="paragraph", text="第一页结尾"),
            PDFBlock(page_index=1, block_type="paragraph", text="第二页起始"),
            PDFBlock(page_index=1, block_type="paragraph", text="丙内容"),
            PDFBlock(page_index=1, block_type="paragraph", text=repeated),
            PDFBlock(page_index=1, block_type="paragraph", text="丁内容"),
            PDFBlock(page_index=1, block_type="paragraph", text="第二页结尾"),
            PDFBlock(page_index=2, block_type="paragraph", text="第三页起始"),
            PDFBlock(page_index=2, block_type="paragraph", text="戊内容"),
            PDFBlock(page_index=2, block_type="paragraph", text=repeated),
            PDFBlock(page_index=2, block_type="paragraph", text="己内容"),
            PDFBlock(page_index=2, block_type="paragraph", text="第三页结尾"),
        ],
        parser_backend="pipeline",
        parser_provenance={"runtime_artifact": "data/tasks/45/mineru-runtime.json"},
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert "人民教育出版社" in combined


def test_pdf_bridge_preserves_uncertain_footer_when_frequency_is_insufficient(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=46,
        subject="物理",
        filename="uncertain-footer.pdf",
        file_path=str(tmp_path / "uncertain-footer.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    repeated = "人民教育出版社"
    parsed_pdf = PDFParseResult(
        text="".join(
            f"第一页正文\n{repeated}\n"
            f"第二页正文\n{repeated}\n"
            "第三页正文\n不同页脚\n"
            "第四页正文\n另一个页脚\n"
        ),
        blocks=[
            PDFBlock(page_index=0, block_type="paragraph", text="第一页正文"),
            PDFBlock(page_index=0, block_type="paragraph", text=repeated, metadata={"content_roles": ["page_footer_content"]}),
            PDFBlock(page_index=1, block_type="paragraph", text="第二页正文"),
            PDFBlock(page_index=1, block_type="paragraph", text=repeated, metadata={"content_roles": ["page_footer_content"]}),
            PDFBlock(page_index=2, block_type="paragraph", text="第三页正文"),
            PDFBlock(page_index=2, block_type="paragraph", text="不同页脚", metadata={"content_roles": ["page_footer_content"]}),
            PDFBlock(page_index=3, block_type="paragraph", text="第四页正文"),
            PDFBlock(page_index=3, block_type="paragraph", text="另一个页脚", metadata={"content_roles": ["page_footer_content"]}),
        ],
        parser_backend="pipeline",
        parser_provenance={"runtime_artifact": "data/tasks/46/mineru-runtime.json"},
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert "人民教育出版社" in combined


def test_pdf_bridge_normalizes_equation_inline_into_renderable_latex(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=47,
        subject="物理",
        filename="formula-inline.pdf",
        file_path=str(tmp_path / "formula-inline.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    parsed_pdf = PDFParseResult(
        text="霍尔电压满足\n\nequation_inline\nU _ { \\mathrm { H } } = { \\frac { B I } { n e d } }",
        blocks=[
            PDFBlock(page_index=0, block_type="paragraph", text="霍尔电压满足"),
            PDFBlock(page_index=0, block_type="paragraph", text="equation_inline\nU _ { \\mathrm { H } } = { \\frac { B I } { n e d } }"),
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert "equation_inline" not in combined
    assert "$U_{\\mathrm{H}}" in combined
    assert "\\frac{" in combined


def test_pdf_bridge_repairs_split_symbolic_label_lines_for_chunk_text(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=66,
        subject="物理",
        filename="split-labels.pdf",
        file_path=str(tmp_path / "split-labels.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    parsed_pdf = PDFParseResult(
        text=(
            "2．图1.37表示用平行四边形法则求三个共点力\n"
            "$F_{1}$\n"
            "$F_{2}$\n"
            "$F_{3}$\n"
            "的合力F．先求出\n"
            "$F_{1}$\n"
            "和\n"
            "$F_{2}$\n"
            "的合力，再求出这个合力与\n"
            "$F_{3}$\n"
            "的合力F．"
        ),
        blocks=[
            PDFBlock(
                page_index=0,
                block_type="paragraph",
                text=(
                    "2．图1.37表示用平行四边形法则求三个共点力\n"
                    "$F_{1}$\n"
                    "$F_{2}$\n"
                    "$F_{3}$\n"
                    "的合力F．先求出\n"
                    "$F_{1}$\n"
                    "和\n"
                    "$F_{2}$\n"
                    "的合力，再求出这个合力与\n"
                    "$F_{3}$\n"
                    "的合力F．"
                ),
            )
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert "$F_{1}$ $F_{2}$ $F_{3}$ 的合力F．先求出 $F_{1}$ 和 $F_{2}$ 的合力" in combined
    assert "\n$F_{1}$\n$F_{2}$\n$F_{3}$\n" not in f"\n{combined}\n"
    assert "\n$F_{1}$\n和\n$F_{2}$\n" not in f"\n{combined}\n"


def test_pdf_bridge_keeps_non_index_symbol_lines_split_when_pattern_is_weak(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=67,
        subject="物理",
        filename="plain-symbol-lines.pdf",
        file_path=str(tmp_path / "plain-symbol-lines.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    parsed_pdf = PDFParseResult(
        text="如图所示，作图时依次标出\nA\nB\nC\n三点，再连接成线段。",
        blocks=[
            PDFBlock(
                page_index=0,
                block_type="paragraph",
                text="如图所示，作图时依次标出\nA\nB\nC\n三点，再连接成线段。",
            )
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert "\nA\nB\nC\n" in f"\n{combined}\n"
    assert "如图所示，作图时依次标出 A B C 三点" not in combined


def test_pdf_bridge_keeps_single_symbolic_label_line_when_no_continuation_exists(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=68,
        subject="物理",
        filename="single-symbolic-label.pdf",
        file_path=str(tmp_path / "single-symbolic-label.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    parsed_pdf = PDFParseResult(
        text="设未知量为\n$F_{1}$",
        blocks=[
            PDFBlock(
                page_index=0,
                block_type="paragraph",
                text="设未知量为\n$F_{1}$",
            )
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert combined.endswith("设未知量为\n$F_{1}$")
    assert "设未知量为 $F_{1}$" not in combined


def test_pdf_bridge_inlines_standalone_symbol_and_short_formula_between_prose_lines(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=69,
        subject="物理",
        filename="inline-symbol-formula.pdf",
        file_path=str(tmp_path / "inline-symbol-formula.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    parsed_pdf = PDFParseResult(
        text=(
            "合力的方向可以用合力跟原来任一个力的夹角表示出来．图中用\n"
            "F\n"
            "跟 $F_{1}$ 的夹角\n"
            "$\\phi$\n"
            "来表示．钢索NO与水平悬臂 MO 成\n"
            "$30^{\\circ}$\n"
            "角，当起重机吊着\n"
            "$4.0 \\times 10^{4}$\n"
            "牛的货物时。"
        ),
        blocks=[
            PDFBlock(
                page_index=0,
                block_type="paragraph",
                text=(
                    "合力的方向可以用合力跟原来任一个力的夹角表示出来．图中用\n"
                    "F\n"
                    "跟 $F_{1}$ 的夹角\n"
                    "$\\phi$\n"
                    "来表示．钢索NO与水平悬臂 MO 成\n"
                    "$30^{\\circ}$\n"
                    "角，当起重机吊着\n"
                    "$4.0 \\times 10^{4}$\n"
                    "牛的货物时。"
                ),
            )
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert "图中用 F 跟 $F_{1}$ 的夹角 $\\phi$ 来表示" in combined
    assert "成 $30^{\\circ}$ 角，当起重机吊着 $4.0 \\times 10^{4}$ 牛的货物时" in combined
    assert "\nF\n" not in f"\n{combined}\n"
    assert "\n$\\phi$\n" not in f"\n{combined}\n"
    assert "\n$30^{\\circ}$\n" not in f"\n{combined}\n"
    assert "\n$4.0 \\times 10^{4}$\n" not in f"\n{combined}\n"


def test_pdf_bridge_removes_sparse_array_empty_row_variant(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=70,
        subject="物理",
        filename="array-empty-row-variant.pdf",
        file_path=str(tmp_path / "array-empty-row-variant.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    parsed_pdf = PDFParseResult(
        text="\\begin{array}{r}{F_{1} = G \\sin \\theta ,} \\\\ {\\} \\\\ {F_{2} = G \\cos \\theta .} \\end{array}",
        blocks=[
            PDFBlock(
                page_index=0,
                block_type="paragraph",
                text="\\begin{array}{r}{F_{1} = G \\sin \\theta ,} \\\\ {\\} \\\\ {F_{2} = G \\cos \\theta .} \\end{array}",
            )
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert "{\\}" not in combined
    assert "$$\\begin{array}{r}" in combined
    assert "F_{1} = G \\sin \\theta" in combined
    assert "F_{2} = G \\cos \\theta" in combined


def test_pdf_bridge_normalizes_simple_table_rows_without_leaking_control_markers(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=59,
        subject="物理",
        filename="formula-simple-table.pdf",
        file_path=str(tmp_path / "formula-simple-table.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    parsed_pdf = PDFParseResult(
        text=(
            "<table><tr><td>F</td><td>a</td></tr>"
            "<tr><td>(kgf)</td><td> $\\left( \\mathrm { m } / \\mathrm { s } ^ { 2 } \\right)$ </td></tr>"
            "<tr><td>0.020</td><td>0.193</td></tr></table>\n"
            "simple_table\n1"
        ),
        blocks=[
            PDFBlock(
                page_index=0,
                block_type="table",
                text=(
                    "<table><tr><td>F</td><td>a</td></tr>"
                    "<tr><td>(kgf)</td><td> $\\left( \\mathrm { m } / \\mathrm { s } ^ { 2 } \\right)$ </td></tr>"
                    "<tr><td>0.020</td><td>0.193</td></tr></table>\n"
                    "simple_table\n1"
                ),
                metadata={"table_type": "simple_table"},
            )
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert "simple_table" not in combined
    assert "\n1\n" not in f"\n{combined}\n"
    assert "F | a" in combined
    assert "(kgf) | $" in combined
    assert "0.020 | 0.193" in combined
    assert "$0.020 | 0.193$" not in combined


def test_pdf_bridge_repairs_sparse_simple_table_rows_and_mixed_formula_headers(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=64,
        subject="物理",
        filename="sparse-simple-table.pdf",
        file_path=str(tmp_path / "sparse-simple-table.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    parsed_pdf = PDFParseResult(
        text=(
            "<table><tr><td>汽车型号</td><td>初速度  $v _ { 0 }$   $\\left( \\mathrm { { k m } / h } \\right)$ </td>"
            "<td>末速度  $v _ { t }$   $\\left( \\mathrm { { k m } / h } \\right)$ </td>"
            "<td>时间t加速度α (s)  $\\left( \\mathrm { m } / \\mathrm { s } ^ { 2 } \\right)$ </td></tr>"
            "<tr><td>某型号高级轿车</td><td>20</td><td>50 7</td><td></td></tr></table>"
        ),
        blocks=[
            PDFBlock(
                page_index=0,
                block_type="table",
                text=(
                    "<table><tr><td>汽车型号</td><td>初速度  $v _ { 0 }$   $\\left( \\mathrm { { k m } / h } \\right)$ </td>"
                    "<td>末速度  $v _ { t }$   $\\left( \\mathrm { { k m } / h } \\right)$ </td>"
                    "<td>时间t加速度α (s)  $\\left( \\mathrm { m } / \\mathrm { s } ^ { 2 } \\right)$ </td></tr>"
                    "<tr><td>某型号高级轿车</td><td>20</td><td>50 7</td><td></td></tr></table>"
                ),
                metadata={"table_type": "simple_table"},
            )
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert "汽车型号 | 初速度 $v_{0}$ $\\left( \\mathrm{km/h} \\right)$" in combined
    assert "末速度 $v_{t}$ $\\left( \\mathrm{km/h} \\right)$" in combined
    assert "某型号高级轿车 | 20 | 50 | 7" in combined


def test_pdf_bridge_does_not_treat_conditional_probability_as_pseudo_table(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=62,
        subject="数学",
        filename="probability.pdf",
        file_path=str(tmp_path / "probability.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    parsed_pdf = PDFParseResult(
        text=r"P(A|B) = \frac{P(A\cap B)}{P(B)}",
        blocks=[
            PDFBlock(page_index=0, block_type="paragraph", text=r"P(A|B) = \frac{P(A\cap B)}{P(B)}"),
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert r"P(A|B)" in combined
    assert "P(A |" not in combined


def test_pdf_bridge_does_not_treat_absolute_value_as_pseudo_table(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=63,
        subject="数学",
        filename="absolute-value.pdf",
        file_path=str(tmp_path / "absolute-value.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    parsed_pdf = PDFParseResult(
        text="|a|=1",
        blocks=[
            PDFBlock(page_index=0, block_type="paragraph", text="|a|=1"),
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert "|a|=1" in combined
    assert "a |" not in combined


def test_pdf_bridge_wraps_equation_inline_short_formula_expression(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=65,
        subject="物理",
        filename="short-formula-expression.pdf",
        file_path=str(tmp_path / "short-formula-expression.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    parsed_pdf = PDFParseResult(
        text="equation_inline\nG + m a",
        blocks=[
            PDFBlock(page_index=0, block_type="paragraph", text="equation_inline\nG + m a"),
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert "equation_inline" not in combined
    assert "$G + m a$" in combined


def test_pdf_bridge_removes_empty_array_row_artifacts(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=66,
        subject="物理",
        filename="array-empty-row.pdf",
        file_path=str(tmp_path / "array-empty-row.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    parsed_pdf = PDFParseResult(
        text="\\begin{array}{l}{{v_{t} = v_{0} - g t}} \\\\ {{\\}} \\\\ {{s = v_{0} t - {\\frac{1}{2}} g t^{2}}} \\end{array}",
        blocks=[
            PDFBlock(
                page_index=0,
                block_type="paragraph",
                text="\\begin{array}{l}{{v_{t} = v_{0} - g t}} \\\\ {{\\}} \\\\ {{s = v_{0} t - {\\frac{1}{2}} g t^{2}}} \\end{array}",
            )
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert "{{\\}}" not in combined
    assert "$$\\begin{array}{l}" in combined
    assert "s = v_{0} t - {\\frac{1}{2}} g t^{2}" in combined


def test_pdf_bridge_balances_unclosed_parenthesized_unit_formula(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=67,
        subject="物理",
        filename="unit-balance.pdf",
        file_path=str(tmp_path / "unit-balance.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    parsed_pdf = PDFParseResult(
        text="equation_inline\n\\mathrm { ( k g \\cdot m / s ^ { 2 } }",
        blocks=[
            PDFBlock(page_index=0, block_type="paragraph", text="equation_inline\n\\mathrm { ( k g \\cdot m / s ^ { 2 } }"),
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert "$\\mathrm{(kg\\cdotm/s^{2})}$" in combined


def test_pdf_bridge_wraps_raw_latex_without_existing_delimiters(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=51,
        subject="物理",
        filename="formula-raw-latex.pdf",
        file_path=str(tmp_path / "formula-raw-latex.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    parsed_pdf = PDFParseResult(
        text="加速度关系\n\\frac { v } { t } = a",
        blocks=[
            PDFBlock(page_index=0, block_type="paragraph", text="加速度关系"),
            PDFBlock(page_index=0, block_type="paragraph", text="\\frac { v } { t } = a"),
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert "$$\\frac{v}{t} = a$$" in combined


def test_pdf_bridge_normalizes_equation_inline_degree_payload(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=53,
        subject="物理",
        filename="formula-degree.pdf",
        file_path=str(tmp_path / "formula-degree.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    parsed_pdf = PDFParseResult(
        text="v与x轴成\nequation_inline\n6 0 ^ { \\circ }\n角",
        blocks=[
            PDFBlock(page_index=0, block_type="paragraph", text="v与x轴成"),
            PDFBlock(page_index=0, block_type="paragraph", text="equation_inline\n6 0 ^ { \\circ }\n角"),
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert "equation_inline" not in combined
    assert "$60^{\\circ}$" in combined


def test_pdf_bridge_wraps_equation_inline_greek_symbol_payload(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=54,
        subject="物理",
        filename="formula-greek.pdf",
        file_path=str(tmp_path / "formula-greek.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    parsed_pdf = PDFParseResult(
        text="磁通量的变化量为\nequation_inline\n\\Delta \\phi\n。",
        blocks=[
            PDFBlock(page_index=0, block_type="paragraph", text="磁通量的变化量为"),
            PDFBlock(page_index=0, block_type="paragraph", text="equation_inline\n\\Delta \\phi\n。"),
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert "equation_inline" not in combined
    assert "$\\Delta \\phi$" in combined


def test_pdf_bridge_removes_latex_marker_and_image_path_after_formula_normalization(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=48,
        subject="物理",
        filename="formula-image-pair.pdf",
        file_path=str(tmp_path / "formula-image-pair.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    parsed_pdf = PDFParseResult(
        text="F = q v B\nlatex\nimages/demo-formula.jpg",
        blocks=[
            PDFBlock(page_index=0, block_type="paragraph", text="F = q v B"),
            PDFBlock(page_index=0, block_type="paragraph", text="latex"),
            PDFBlock(page_index=0, block_type="paragraph", text="images/demo-formula.jpg"),
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert "latex" not in combined
    assert "images/demo-formula.jpg" not in combined
    assert "$F = q v B$" in combined


def test_pdf_bridge_normalizes_scientific_notation_in_formula_segments(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=49,
        subject="物理",
        filename="formula-scientific.pdf",
        file_path=str(tmp_path / "formula-scientific.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    parsed_pdf = PDFParseResult(
        text="equation_inline\n1 . 6 7 \\times 1 0 ^ { - 2 7 } ~ \\mathrm { k g }",
        blocks=[
            PDFBlock(page_index=0, block_type="paragraph", text="equation_inline\n1 . 6 7 \\times 1 0 ^ { - 2 7 } ~ \\mathrm { k g }"),
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert "$1.67 \\times 10^{-27} ~ \\mathrm{kg}$" in combined


def test_pdf_bridge_normalizes_array_environments_into_renderable_display_math(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=52,
        subject="物理",
        filename="formula-array.pdf",
        file_path=str(tmp_path / "formula-array.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    parsed_pdf = PDFParseResult(
        text="\\begin { array } { c } F = m a \\\\ p = m v \\end { array }",
        blocks=[
            PDFBlock(
                page_index=0,
                block_type="paragraph",
                text="\\begin { array } { c } F = m a \\\\ p = m v \\end { array }",
            ),
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert "$$\\begin{array}{c}" in combined
    assert "\\end{array}$$" in combined


def test_pdf_bridge_removes_bare_image_path_when_asset_is_already_bound(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=55,
        subject="物理",
        filename="asset-path-noise.pdf",
        file_path=str(tmp_path / "asset-path-noise.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    parsed_pdf = PDFParseResult(
        text="[[asset:image-001]]\nimages/demo-formula.jpg\n图1.3-2洛伦兹力演示仪示意图",
        assets=[
            ExtractedAsset(
                asset_id="image-001",
                filename="image-001.jpg",
                content_type="image/jpeg",
                storage_path=str(tmp_path / "image-001.jpg"),
                public_url="/api/knowledge/documents/55/assets/image-001.jpg",
                title="demo-formula",
                description="images/demo-formula.jpg",
            )
        ],
        blocks=[
            PDFBlock(
                page_index=0,
                block_type="image",
                text="[[asset:image-001]]\nimages/demo-formula.jpg\n图1.3-2洛伦兹力演示仪示意图",
                asset_id="image-001",
            ),
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, assets=parsed_pdf.assets, parsed_pdf=parsed_pdf)
    assert len(chunks) == 1
    combined = chunks[0].content

    assert "images/demo-formula.jpg" not in combined
    assert "【附图1：demo-formula】" in combined
    assert chunks[0].metadata["contains_images"] is True
    assert chunks[0].metadata["image_count"] == 1


def test_pdf_bridge_drops_equation_inline_marker_for_symbolic_segment_labels(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=56,
        subject="物理",
        filename="formula-symbolic-label.pdf",
        file_path=str(tmp_path / "formula-symbolic-label.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    parsed_pdf = PDFParseResult(
        text="通过\nequation_inline\na P\n段电阻丝的电流是多大？",
        blocks=[
            PDFBlock(page_index=0, block_type="paragraph", text="通过\nequation_inline\na P\n段电阻丝的电流是多大？"),
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert "equation_inline" not in combined
    assert "通过\na P 段电阻丝的电流是多大？" in combined
    assert "$a P$" not in combined


def test_pdf_bridge_drops_equation_inline_marker_for_axis_style_labels(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=60,
        subject="物理",
        filename="formula-axis-label.pdf",
        file_path=str(tmp_path / "formula-axis-label.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    parsed_pdf = PDFParseResult(
        text="根据实验数据作出\nequation_inline\na - 1 / m\n图象.",
        blocks=[
            PDFBlock(page_index=0, block_type="paragraph", text="根据实验数据作出\nequation_inline\na - 1 / m\n图象."),
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert "equation_inline" not in combined
    assert "根据实验数据作出\na - 1 / m 图象." in combined
    assert "$a - 1 / m$" not in combined


def test_pdf_bridge_preserves_uncertain_formula_like_text_when_signal_is_weak(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=50,
        subject="物理",
        filename="formula-uncertain.pdf",
        file_path=str(tmp_path / "formula-uncertain.pdf"),
        mime_type="application/pdf",
        size_bytes=256,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    text = "记号说明：equation_inline 表示系统内部标记，不是公式本身。"
    parsed_pdf = PDFParseResult(
        text=text,
        blocks=[
            PDFBlock(page_index=0, block_type="paragraph", text=text),
        ],
        parser_backend="pipeline",
    )

    chunks = rag_service.prepare_document_chunks(document, parsed_pdf.text, parsed_pdf=parsed_pdf)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert "equation_inline" in combined
    assert "$" not in combined


def test_extract_heading_context_skips_question_like_lines_for_textbook_chunks(tmp_path):
    rag_service = build_rag_service(tmp_path)

    result = rag_service._extract_heading_context("(2）当n =9，l=10.0 cm时，磁感应强度是多少？", ResourceType.TEXTBOOK.value)
    result_with_prompt = rag_service._extract_heading_context("2.写出这段长为ut的导线所受的安培力", ResourceType.TEXTBOOK.value)

    assert result == {"chapter": None, "section": None}
    assert result_with_prompt == {"chapter": None, "section": None}


def test_rerank_rows_prefers_chunk_level_structure_match_over_wrong_chapter(tmp_path):
    rag_service = build_rag_service(tmp_path)
    question = "第一章运动的描述里，1.质点参考系的定义是什么？"
    profile = rag_service._infer_question_profile(question)

    wrong_document = KnowledgeDocument(
        id=101,
        subject="物理",
        filename="wrong.pdf",
        file_path="/tmp/wrong.pdf",
        mime_type="application/pdf",
        size_bytes=12,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    matching_document = KnowledgeDocument(
        id=102,
        subject="物理",
        filename="matching.pdf",
        file_path="/tmp/matching.pdf",
        mime_type="application/pdf",
        size_bytes=12,
        resource_type=ResourceType.TEXTBOOK.value,
    )
    wrong_row = KnowledgeChunk(
        document_id=wrong_document.id,
        subject="物理",
        chunk_index=0,
        content="质点是用来描述物体运动的理想模型。",
        metadata_json={
            "document_id": wrong_document.id,
            "resource_type": ResourceType.TEXTBOOK.value,
            "chapter": "第二章 匀变速直线运动",
            "section": "1.速度变化快慢的描述",
            "structure_path": ["第二章 匀变速直线运动", "1.速度变化快慢的描述"],
        },
    )
    matching_row = KnowledgeChunk(
        document_id=matching_document.id,
        subject="物理",
        chunk_index=0,
        content="质点是用来描述物体运动的理想模型。",
        metadata_json={
            "document_id": matching_document.id,
            "resource_type": ResourceType.TEXTBOOK.value,
            "chapter": "第一章运动的描述",
            "section": "1.质点参考系",
            "structure_path": ["第一章运动的描述", "1.质点参考系"],
        },
    )
    wrong_row.document = wrong_document
    matching_row.document = matching_document

    ordered = rag_service._rerank_rows(
        question=question,
        profile=profile,
        scored_rows=[(1.0, wrong_row), (1.0, matching_row)],
        student_grade=None,
    )

    assert [row.document_id for row in ordered[:2]] == [matching_document.id, wrong_document.id]


def test_extract_text_supports_markdown_files(tmp_path):
    rag_service = build_rag_service(tmp_path)
    source_file = tmp_path / "formula.md"
    source_file.write_text(
        "# 机械能守恒\n\n"
        "公式：$$E\\_k\\=\\frac{1}{2}mv^2$$\n"
        "一个质量为\n"
        "$15kg$\n"
        "的\n"
        "$4$\n"
        "岁儿童从\n"
        "$9m$\n"
        "高处坠落。\n",
        encoding="utf-8",
    )

    extracted = rag_service.extract_text(str(source_file), "text/markdown")

    assert "机械能守恒" in extracted
    assert "$$E_k=\\frac{1}{2}mv^2$$" in extracted
    assert "一个质量为 $15kg$ 的 $4$ 岁儿童从 $9m$ 高处坠落。" in extracted


def test_prepare_chunks_keeps_inline_markdown_math_on_the_same_line(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=1,
        subject="物理",
        filename="时间与位移.md",
        file_path=str(tmp_path / "time.md"),
        mime_type="text/markdown",
        size_bytes=0,
        resource_type=ResourceType.KNOWLEDGE_NOTE.value,
    )
    text = (
        "一个质量为 $15kg$ 的 $4$ 岁儿童从 $9m$ 高处坠落，"
        "触手时刻的速度高达 $13.4m/s$。\n\n"
        "公式：$$E_k=\\frac{1}{2}mv^2$$"
    )

    chunks = rag_service.prepare_document_chunks(document, text)
    combined = "\n".join(chunk.content for chunk in chunks)

    assert "一个质量为 $15kg$ 的 $4$ 岁儿童从 $9m$ 高处坠落，触手时刻的速度高达 $13.4m/s$。" in combined


def test_extract_text_supports_native_docx_equations(tmp_path):
    rag_service = build_rag_service(tmp_path)
    source_file = tmp_path / "equation.docx"
    document_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document
  xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
  xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">
  <w:body>
    <w:p>
      <w:r><w:t>动能近似：</w:t></w:r>
      <m:oMath>
        <m:sSup>
          <m:e><m:r><m:t>x</m:t></m:r></m:e>
          <m:sup><m:r><m:t>2</m:t></m:r></m:sup>
        </m:sSup>
        <m:r><m:t>+</m:t></m:r>
        <m:f>
          <m:num><m:r><m:t>1</m:t></m:r></m:num>
          <m:den><m:r><m:t>2</m:t></m:r></m:den>
        </m:f>
      </m:oMath>
    </w:p>
    <w:p>
      <m:oMathPara>
        <m:oMath>
          <m:rad>
            <m:e>
              <m:r><m:t>a+b</m:t></m:r>
            </m:e>
          </m:rad>
        </m:oMath>
      </m:oMathPara>
    </w:p>
  </w:body>
</w:document>
"""
    with zipfile.ZipFile(source_file, "w") as archive:
        archive.writestr("word/document.xml", document_xml)

    extracted = rag_service.extract_text(
        str(source_file),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )

    assert "动能近似：" in extracted
    assert "${x}^{2}+\\frac{1}{2}$" in extracted
    assert "$$\\sqrt{a+b}$$" in extracted


def test_extract_text_supports_legacy_docx_equation_objects(tmp_path):
    rag_service = build_rag_service(tmp_path)
    source_file = tmp_path / "legacy-equation.docx"
    build_legacy_docx(
        source_file,
        paragraphs=["电流有效值为{{OLE}}。"],
        ole_payloads={
            "oleObject1.bin": base64.b64decode(LEGACY_OLE_OBJECT_TEX_B64),
        },
    )

    extracted = rag_service.extract_text(
        str(source_file),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )

    assert "电流有效值为" in extracted
    assert "$2\\sqrt{2}A$" in extracted


def test_extract_text_supports_mixed_docx_legacy_objects_and_omml(tmp_path):
    rag_service = build_rag_service(tmp_path)
    source_file = tmp_path / "mixed-equation.docx"
    build_legacy_docx(
        source_file,
        paragraphs=["交流电表达式{{OLE}}"],
        ole_payloads={
            "oleObject1.bin": base64.b64decode(LEGACY_OLE_OBJECT_TEX_B64),
        },
        include_math_block=True,
    )

    extracted = rag_service.extract_text(
        str(source_file),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )

    assert "$2\\sqrt{2}A$" in extracted
    assert "${x}^{2}$" in extracted
    assert extracted.index("$2\\sqrt{2}A$") < extracted.index("${x}^{2}$")


def test_extract_text_legacy_docx_equation_char_fallback_keeps_formula_like_text(tmp_path):
    rag_service = build_rag_service(tmp_path)
    source_file = tmp_path / "legacy-fallback.docx"
    build_legacy_docx(
        source_file,
        paragraphs=["电压{{OLE}}变化规律为{{OLE}}。"],
        ole_payloads={
            "oleObject1.bin": base64.b64decode(LEGACY_OLE_OBJECT_FALLBACK_B64),
            "oleObject2.bin": base64.b64decode(LEGACY_OLE_OBJECT_FALLBACK_B64),
        },
    )

    extracted = rag_service.extract_text(
        str(source_file),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )

    assert "$u=1102sin20t(V)$" in extracted


def test_recommend_questions_prefers_matching_grade_and_images_without_filler(tmp_path):
    rag_service = build_rag_service(tmp_path)
    engine = create_engine("sqlite:///:memory:")
    TestingSession = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)
    session = TestingSession()
    try:
        grade2_doc = KnowledgeDocument(
            subject="物理",
            filename="grade2.docx",
            file_path="/tmp/grade2.docx",
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            size_bytes=12,
            resource_type=ResourceType.QUESTION_SET.value,
            grade=2,
        )
        grade3_doc = KnowledgeDocument(
            subject="物理",
            filename="grade3.docx",
            file_path="/tmp/grade3.docx",
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            size_bytes=12,
            resource_type=ResourceType.QUESTION_SET.value,
            grade=3,
        )
        note_doc = KnowledgeDocument(
            subject="物理",
            filename="note.txt",
            file_path="/tmp/note.txt",
            mime_type="text/plain",
            size_bytes=12,
            resource_type=ResourceType.KNOWLEDGE_NOTE.value,
            grade=2,
        )
        session.add_all([grade2_doc, grade3_doc, note_doc])
        session.commit()
        session.refresh(grade2_doc)
        session.refresh(grade3_doc)
        session.refresh(note_doc)

        session.add_all(
            [
                KnowledgeChunk(
                    document_id=grade2_doc.id,
                    subject="物理",
                    chunk_index=0,
                    content="第1题\n\n题目：如图所示斜面受力分析，求加速度。",
                    metadata_json={
                        "document_id": grade2_doc.id,
                        "resource_type": grade2_doc.resource_type,
                        "grade": 2,
                        "chunk_kind": "question_item",
                        "question_number": "1",
                        "question_text": "如图所示斜面受力分析，求加速度。",
                        "contains_images": True,
                        "image_count": 1,
                        "asset_refs": [{"asset_id": "image-001", "filename": "image-001.png", "content_type": "image/png", "url": "/api/knowledge/documents/1/assets/image-001.png"}],
                    },
                ),
                KnowledgeChunk(
                    document_id=grade3_doc.id,
                    subject="物理",
                    chunk_index=0,
                    content="第2题\n\n题目：电磁感应综合题，求感应电流。",
                    metadata_json={
                        "document_id": grade3_doc.id,
                        "resource_type": grade3_doc.resource_type,
                        "grade": 3,
                        "chunk_kind": "question_item",
                        "question_number": "2",
                        "question_text": "电磁感应综合题，求感应电流。",
                        "contains_images": False,
                        "image_count": 0,
                    },
                ),
                KnowledgeChunk(
                    document_id=note_doc.id,
                    subject="物理",
                    chunk_index=0,
                    content="受力分析要先画受力图。",
                    metadata_json={
                        "document_id": note_doc.id,
                        "resource_type": note_doc.resource_type,
                        "grade": 2,
                    },
                ),
            ]
        )
        session.commit()

        result = rag_service.recommend_questions(session, "物理", "如图所示这道受力分析题怎么练", student_grade=2, limit=2)

        assert len(result) == 1
        assert result[0].document_id == grade2_doc.id
        assert result[0].metadata_json.get("contains_images") is True
        assert all(row.document.resource_type in {ResourceType.EXERCISE.value, ResourceType.QUESTION_SET.value} for row in result)
    finally:
        session.close()


def test_recommend_questions_prefers_matching_grade_tags_even_when_other_grade_has_images(tmp_path):
    rag_service = build_rag_service(tmp_path)
    engine = create_engine("sqlite:///:memory:")
    TestingSession = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)
    session = TestingSession()
    try:
        grade2_doc = KnowledgeDocument(
            subject="物理",
            filename="grade2-tags.docx",
            file_path="/tmp/grade2-tags.docx",
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            size_bytes=12,
            resource_type=ResourceType.QUESTION_SET.value,
            tags_json=["高二", "受力分析"],
        )
        grade3_doc = KnowledgeDocument(
            subject="物理",
            filename="grade3-tags.docx",
            file_path="/tmp/grade3-tags.docx",
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            size_bytes=12,
            resource_type=ResourceType.QUESTION_SET.value,
            tags_json=["高三", "受力分析"],
        )
        session.add_all([grade2_doc, grade3_doc])
        session.commit()
        session.refresh(grade2_doc)
        session.refresh(grade3_doc)

        session.add_all(
            [
                KnowledgeChunk(
                    document_id=grade2_doc.id,
                    subject="物理",
                    chunk_index=0,
                    content="第1题\n\n题目：如图所示斜面受力分析，求加速度。",
                    metadata_json={
                        "document_id": grade2_doc.id,
                        "resource_type": grade2_doc.resource_type,
                        "chunk_kind": "question_item",
                        "question_number": "1",
                        "question_text": "如图所示斜面受力分析，求加速度。",
                        "tags": ["高二", "受力分析"],
                        "contains_images": False,
                    },
                ),
                KnowledgeChunk(
                    document_id=grade3_doc.id,
                    subject="物理",
                    chunk_index=0,
                    content="第2题\n\n题目：如图所示斜面受力分析，求加速度。",
                    metadata_json={
                        "document_id": grade3_doc.id,
                        "resource_type": grade3_doc.resource_type,
                        "chunk_kind": "question_item",
                        "question_number": "2",
                        "question_text": "如图所示斜面受力分析，求加速度。",
                        "tags": ["高三", "受力分析"],
                        "contains_images": True,
                        "image_count": 1,
                    },
                ),
            ]
        )
        session.commit()

        result = rag_service.recommend_questions(session, "物理", "如图所示这道受力分析题怎么练", student_grade=2, limit=1)

        assert len(result) == 1
        assert result[0].document_id == grade2_doc.id
    finally:
        session.close()


def test_recommend_questions_suppresses_same_document_legacy_fallback_when_question_items_exist(tmp_path):
    rag_service = build_rag_service(tmp_path)
    engine = create_engine("sqlite:///:memory:")
    TestingSession = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)
    session = TestingSession()
    try:
        preferred_doc = KnowledgeDocument(
            subject="物理",
            filename="preferred.docx",
            file_path="/tmp/preferred.docx",
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            size_bytes=12,
            resource_type=ResourceType.QUESTION_SET.value,
            grade=2,
        )
        fallback_doc = KnowledgeDocument(
            subject="物理",
            filename="legacy.docx",
            file_path="/tmp/legacy.docx",
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            size_bytes=12,
            resource_type=ResourceType.QUESTION_SET.value,
            grade=2,
        )
        session.add_all([preferred_doc, fallback_doc])
        session.commit()
        session.refresh(preferred_doc)
        session.refresh(fallback_doc)

        preferred_row = KnowledgeChunk(
            document_id=preferred_doc.id,
            subject="物理",
            chunk_index=0,
            content="第1题\n\n题目：如图所示斜面受力分析，求加速度。",
            metadata_json={
                "document_id": preferred_doc.id,
                "resource_type": preferred_doc.resource_type,
                "grade": 2,
                "chunk_kind": "question_item",
                "question_number": "1",
                "question_text": "如图所示斜面受力分析，求加速度。",
                "contains_images": True,
                "image_count": 1,
                "asset_refs": [
                    {
                        "asset_id": "image-001",
                        "filename": "image-001.png",
                        "content_type": "image/png",
                        "url": "/api/knowledge/documents/1/assets/image-001.png",
                    }
                ],
            },
        )
        same_doc_legacy_row = KnowledgeChunk(
            document_id=preferred_doc.id,
            subject="物理",
            chunk_index=1,
            content="如图所示斜面受力分析练习（旧分块）",
            metadata_json={
                "document_id": preferred_doc.id,
                "resource_type": preferred_doc.resource_type,
                "grade": 2,
                "chunk_kind": "",
                "question_text": "如图所示斜面受力分析练习（旧分块）",
            },
        )
        fallback_row = KnowledgeChunk(
            document_id=fallback_doc.id,
            subject="物理",
            chunk_index=0,
            content="如图所示受力分析题（仅旧分块）",
            metadata_json={
                "document_id": fallback_doc.id,
                "resource_type": fallback_doc.resource_type,
                "grade": 2,
                "chunk_kind": "",
                "question_text": "如图所示受力分析题（仅旧分块）",
            },
        )
        session.add_all([preferred_row, same_doc_legacy_row, fallback_row])
        session.commit()
        session.refresh(preferred_row)
        session.refresh(same_doc_legacy_row)
        session.refresh(fallback_row)

        result = rag_service.recommend_questions(session, "物理", "如图所示这类斜面受力分析题再来一题", student_grade=2, limit=2)

        assert [row.id for row in result] == [preferred_row.id, fallback_row.id]
        assert all(row.id != same_doc_legacy_row.id for row in result)
    finally:
        session.close()


def test_recommend_questions_excludes_disabled_question_rows(tmp_path):
    rag_service = build_rag_service(tmp_path)
    engine = create_engine("sqlite:///:memory:")
    TestingSession = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)
    session = TestingSession()
    try:
        document = KnowledgeDocument(
            subject="物理",
            filename="questions.docx",
            file_path="/tmp/questions.docx",
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            size_bytes=12,
            resource_type=ResourceType.QUESTION_SET.value,
            grade=2,
        )
        session.add(document)
        session.commit()
        session.refresh(document)

        disabled_row = KnowledgeChunk(
            document_id=document.id,
            subject="物理",
            chunk_index=0,
            content="第1题\n\n题目：斜面受力分析。",
            is_disabled=True,
            metadata_json={
                "document_id": document.id,
                "resource_type": document.resource_type,
                "grade": 2,
                "chunk_kind": "question_item",
                "question_number": "1",
                "question_text": "斜面受力分析。",
            },
        )
        enabled_row = KnowledgeChunk(
            document_id=document.id,
            subject="物理",
            chunk_index=1,
            content="第2题\n\n题目：匀速直线运动。",
            metadata_json={
                "document_id": document.id,
                "resource_type": document.resource_type,
                "grade": 2,
                "chunk_kind": "question_item",
                "question_number": "2",
                "question_text": "匀速直线运动。",
            },
        )
        session.add_all([disabled_row, enabled_row])
        session.commit()

        result = rag_service.recommend_questions(
            session,
            "物理",
            "再给我一道受力或运动题",
            student_grade=2,
            limit=2,
        )

        assert [row.metadata_json.get("question_number") for row in result] == ["2"]
        assert all(row.is_disabled is False for row in result)
    finally:
        session.close()


def test_recommend_questions_returns_empty_when_no_candidate_passes_relevance_gate(tmp_path):
    rag_service = build_rag_service(tmp_path)
    engine = create_engine("sqlite:///:memory:")
    TestingSession = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)
    session = TestingSession()
    try:
        document = KnowledgeDocument(
            subject="数学",
            filename="questions.docx",
            file_path="/tmp/questions.docx",
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            size_bytes=12,
            resource_type=ResourceType.QUESTION_SET.value,
        )
        session.add(document)
        session.commit()
        session.refresh(document)

        session.add_all(
            [
                KnowledgeChunk(
                    document_id=document.id,
                    subject="数学",
                    chunk_index=0,
                    content="第1题\n\n题目：圆周率近似值。",
                    metadata_json={
                        "document_id": document.id,
                        "resource_type": document.resource_type,
                        "chunk_kind": "question_item",
                        "question_number": "1",
                        "question_text": "圆周率近似值。",
                    },
                ),
                KnowledgeChunk(
                    document_id=document.id,
                    subject="数学",
                    chunk_index=1,
                    content="第2题\n\n题目：古诗词默写。",
                    metadata_json={
                        "document_id": document.id,
                        "resource_type": document.resource_type,
                        "chunk_kind": "question_item",
                        "question_number": "2",
                        "question_text": "古诗词默写。",
                    },
                ),
            ]
        )
        session.commit()

        result = rag_service.recommend_questions(
            session,
            "数学",
            "牛顿第二定律的受力分析题",
            limit=3,
        )

        assert result == []
    finally:
        session.close()


def test_recommend_questions_allows_semantic_rescue_when_metadata_is_missing(tmp_path):
    rag_service = build_rag_service(tmp_path)
    engine = create_engine("sqlite:///:memory:")
    TestingSession = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)
    session = TestingSession()
    try:
        document = KnowledgeDocument(
            subject="物理",
            filename="questions.docx",
            file_path="/tmp/questions.docx",
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            size_bytes=12,
            resource_type=ResourceType.QUESTION_SET.value,
        )
        session.add(document)
        session.commit()
        session.refresh(document)

        row = KnowledgeChunk(
            document_id=document.id,
            subject="物理",
            chunk_index=0,
            content="第1题\n\n题目：斜面受力分析，求加速度。",
            metadata_json={
                "document_id": document.id,
                "resource_type": document.resource_type,
                "chunk_kind": "question_item",
                "question_number": "1",
                "question_text": "斜面受力分析，求加速度。",
            },
        )
        session.add(row)
        session.commit()

        result = rag_service.recommend_questions(
            session,
            "物理",
            "斜面受力分析，求加速度。",
            limit=3,
        )

        assert [item.id for item in result] == [row.id]
    finally:
        session.close()


def test_recommend_questions_switches_within_same_relevant_pool_by_difficulty(tmp_path):
    rag_service = build_rag_service(tmp_path)
    engine = create_engine("sqlite:///:memory:")
    TestingSession = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)
    session = TestingSession()
    try:
        document = KnowledgeDocument(
            subject="物理",
            filename="questions.docx",
            file_path="/tmp/questions.docx",
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            size_bytes=12,
            resource_type=ResourceType.QUESTION_SET.value,
            chapter="第三章 牛顿运动定律",
        )
        session.add(document)
        session.commit()
        session.refresh(document)

        basic_row = KnowledgeChunk(
            document_id=document.id,
            subject="物理",
            chunk_index=0,
            content="第1题\n\n题目：牛顿第二定律基础题。",
            metadata_json={
                "document_id": document.id,
                "resource_type": document.resource_type,
                "chunk_kind": "question_item",
                "question_number": "1",
                "question_text": "牛顿第二定律基础题。",
                "chapter": "第三章 牛顿运动定律",
                "difficulty": "basic",
                "tags": ["牛顿第二定律", "受力分析"],
            },
        )
        advanced_row = KnowledgeChunk(
            document_id=document.id,
            subject="物理",
            chunk_index=1,
            content="第2题\n\n题目：牛顿第二定律综合提高题。",
            metadata_json={
                "document_id": document.id,
                "resource_type": document.resource_type,
                "chunk_kind": "question_item",
                "question_number": "2",
                "question_text": "牛顿第二定律综合提高题。",
                "chapter": "第三章 牛顿运动定律",
                "difficulty": "advanced",
                "tags": ["牛顿第二定律", "受力分析"],
            },
        )
        session.add_all([basic_row, advanced_row])
        session.commit()

        easy_result = rag_service.recommend_questions(
            session,
            "物理",
            "第三章牛顿第二定律受力分析题",
            limit=3,
            difficulty_preference="basic",
        )
        hard_result = rag_service.recommend_questions(
            session,
            "物理",
            "第三章牛顿第二定律受力分析题",
            limit=3,
            difficulty_preference="advanced",
        )

        assert [item.id for item in easy_result][:1] == [basic_row.id]
        assert [item.id for item in hard_result] == [advanced_row.id]
    finally:
        session.close()


def test_prepare_question_chunks_keeps_docx_images_and_pairs_answers(tmp_path):
    rag_service = build_rag_service(tmp_path)
    source_file = tmp_path / "question_bank.docx"
    tiny_png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO7Z0L8AAAAASUVORK5CYII="
    )
    document_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document
  xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
  xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
  xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
  xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
  xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">
  <w:body>
    <w:p><w:r><w:t>1. 如图所示，小球沿斜面下滑，求加速度。</w:t></w:r></w:p>
    <w:p>
      <w:r>
        <w:drawing>
          <wp:inline>
            <wp:docPr id="1" name="斜面示意图" descr="斜面小球模型"/>
            <a:graphic>
              <a:graphicData>
                <pic:pic>
                  <pic:blipFill>
                    <a:blip r:embed="rId1"/>
                  </pic:blipFill>
                </pic:pic>
              </a:graphicData>
            </a:graphic>
          </wp:inline>
        </w:drawing>
      </w:r>
    </w:p>
    <w:p><w:r><w:t>2. 已知 v-t 图像，求位移。</w:t></w:r></w:p>
    <w:p><w:r><w:t>参考答案</w:t></w:r></w:p>
    <w:p><w:r><w:t>1. 答案：a=g\\sin\\theta</w:t></w:r></w:p>
    <w:p><w:r><w:t>解析：由受力分析可得。</w:t></w:r></w:p>
    <w:p><w:r><w:t>2. 答案：位移等于图像与坐标轴围成的面积。</w:t></w:r></w:p>
  </w:body>
</w:document>
"""
    rels_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/image1.png"/>
</Relationships>
"""
    with zipfile.ZipFile(source_file, "w") as archive:
        archive.writestr("word/document.xml", document_xml)
        archive.writestr("word/_rels/document.xml.rels", rels_xml)
        archive.writestr("word/media/image1.png", tiny_png)

    document = KnowledgeDocument(
        id=7,
        subject="物理",
        filename="question_bank.docx",
        file_path=str(source_file),
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        size_bytes=source_file.stat().st_size,
        resource_type=ResourceType.QUESTION_SET.value,
    )
    extracted = rag_service.extract_content(
        str(source_file),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        document_id=document.id,
    )

    prepared = rag_service.prepare_document_chunks(document, extracted.text, assets=extracted.assets)

    assert len(prepared) == 2
    assert extracted.assets
    assert (tmp_path / "tasks" / "knowledge" / "7" / "image-001.png").is_file()
    assert prepared[0].metadata["question_number"] == "1"
    assert prepared[0].metadata["contains_images"] is True
    assert prepared[0].metadata["asset_refs"][0]["url"] == "/api/knowledge/documents/7/assets/image-001.png"
    assert prepared[0].metadata["source_format"] == "docx"
    assert prepared[0].metadata["source_locator"]
    assert prepared[0].metadata["image_expectation"] == "required"
    assert prepared[0].metadata["image_binding_status"] == "bound"
    assert "missing_required_image" not in prepared[0].metadata.get("quality_flags", [])
    assert prepared[0].metadata["question_uid"]
    assert "quality_score" not in prepared[0].metadata
    assert "【附图1：斜面示意图】" in prepared[0].content
    assert "答案：" in prepared[0].content
    assert "解析：" in prepared[0].content
    assert prepared[1].metadata["question_number"] == "2"
    assert prepared[1].metadata["source_format"] == "docx"
    assert prepared[1].metadata["question_uid"] == "qb:7:question:2"
    assert prepared[1].metadata["image_expectation"] == "optional"
    assert prepared[1].metadata["image_binding_status"] == "optional_unbound"
    assert "位移等于图像与坐标轴围成的面积" in prepared[1].content


def test_prepare_question_chunks_normalizes_mineru_docx_formula_markers_and_prevents_false_splits(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=17,
        subject="物理",
        filename="mineru-question.docx",
        file_path=str(tmp_path / "mineru-question.docx"),
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        size_bytes=12,
        resource_type=ResourceType.QUESTION_SET.value,
    )
    assets = [
        ExtractedAsset(
            asset_id="image-001",
            filename="image-001.png",
            content_type="image/png",
            storage_path="/tmp/image-001.png",
            public_url="/api/knowledge/documents/17/assets/image-001.png",
            title="交变电流图像",
        )
    ]
    text = "\n".join(
        [
            '1．如图<<text style="italic">xoy</text>平面所示，周期和频率分别为（　　）',
            "[[asset:image-001]]",
            "images/9d7cd5b7cd4da2fb8c3d0878f89be5d9ba285413902a8c5902a05a8504b12f2d.png",
            "A．1∶1\tB．",
            "equation_inline",
            r"\sqrt{2}:1",
            "C．",
            "equation_inline",
            r"1:\sqrt{2}",
            "D．2∶1",
            "【答案】B",
            "【详解】周期",
            "equation_inline",
            "T=0.02s",
            "，频率",
            "equation_display",
            r"f=\frac{1}{T}=\frac{1}{0.02}Hz=50Hz",
            "故选B。",
            "2．下一题。",
            "【答案】A",
        ]
    )

    prepared = rag_service.prepare_document_chunks(
        document,
        text,
        assets=assets,
        source_format="docx",
        parser_backend="pipeline",
        parser_provenance={"runtime_artifact": "data/tasks/17/mineru-runtime.json"},
    )

    assert len(prepared) == 2
    first = prepared[0]
    assert first.metadata["question_number"] == "1"
    assert first.metadata["contains_images"] is True
    assert first.metadata["image_count"] == 1
    assert first.metadata["parser_backend"] == "pipeline"
    assert first.metadata["parser_provenance"]["runtime_artifact"] == "data/tasks/17/mineru-runtime.json"
    assert "images/" not in first.content
    assert "<text" not in first.content
    assert "xoy平面" in first.content
    assert "equation_inline" not in first.content
    assert "equation_display" not in first.content
    assert "\nA．1∶1\nB．" in first.content
    assert r"$\sqrt{2}:1$" in first.content
    assert r"$1:\sqrt{2}$" in first.content
    assert "$T=0.02s$" in first.content
    assert r"$$f=\frac{1}{T}=\frac{1}{0.02}Hz=50Hz$$" in first.content
    assert "【附图1：交变电流图像】" in first.content


def test_prepare_question_chunks_formats_compound_judgement_answers_on_new_lines(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=18,
        subject="物理",
        filename="judgement.docx",
        file_path=str(tmp_path / "judgement.docx"),
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        size_bytes=12,
        resource_type=ResourceType.QUESTION_SET.value,
    )

    prepared = rag_service.prepare_document_chunks(
        document,
        "\n".join(
            [
                "1．判断正误。",
                "（1）交流电压表测量的是有效值。(    )",
                "（2）交变电流的有效值一定是峰值的0.707倍。(    )",
                "【答案】正确     错误",
                "【详解】（1）正确。（2）错误。",
            ]
        ),
        source_format="docx",
    )

    assert len(prepared) == 1
    assert "答案：\n（1）正确\n（2）错误" in prepared[0].content
    assert prepared[0].metadata["answer_text"] == "（1）正确\n（2）错误"
    assert "题目：\n判断正误。\n\n（1）交流电压表测量的是有效值。(    )\n\n（2）交变电流的有效值一定是峰值的0.707倍。(    )" in prepared[0].content


def test_prepare_question_chunks_normalizes_prime_and_overbar_formulas(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=19,
        subject="物理",
        filename="formula-fix.docx",
        file_path=str(tmp_path / "formula-fix.docx"),
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        size_bytes=12,
        resource_type=ResourceType.QUESTION_SET.value,
    )

    prepared = rag_service.prepare_document_chunks(
        document,
        "\n".join(
            [
                "1．某题。",
                "【答案】A",
                "【详解】根据有效值定义得",
                "equation_display",
                r"I^{2}RT=I^{'}^{2}R\frac{T}{2}",
                "平均电压",
                "equation_inline",
                r"\overbar{U}=n\frac{\Delta \varphi}{\Delta t}",
            ]
        ),
        source_format="docx",
    )

    assert len(prepared) == 1
    assert r"$$I^{2}RT=I'^{2}R\frac{T}{2}$$" in prepared[0].content
    assert r"$\overline{U}=n\frac{\Delta \varphi}{\Delta t}$" in prepared[0].content


def test_prepare_question_chunks_marks_missing_required_images_without_quality_score(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=11,
        subject="物理",
        filename="missing-image.docx",
        file_path=str(tmp_path / "missing-image.docx"),
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        size_bytes=12,
        resource_type=ResourceType.QUESTION_SET.value,
    )

    prepared = rag_service.prepare_document_chunks(document, "1. 如图所示，分析小球在斜面上的受力。")

    assert len(prepared) == 1
    metadata = prepared[0].metadata
    assert metadata["source_format"] == "docx"
    assert metadata["source_locator"]
    assert metadata["image_expectation"] == "required"
    assert metadata["image_binding_status"] == "missing_required"
    assert "missing_required_image" in metadata["quality_flags"]
    assert metadata["question_uid"]
    assert "quality_score" not in metadata


def test_prepare_question_chunks_extracts_difficulty_and_tags_without_polluting_answer(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=12,
        subject="物理",
        filename="交流电.docx",
        file_path=str(tmp_path / "交流电.docx"),
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        size_bytes=12,
        resource_type=ResourceType.QUESTION_SET.value,
        chapter="第十一章 交变电流",
    )

    prepared = rag_service.prepare_document_chunks(
        document,
        "\n".join(
            [
                "1. 某正弦式交变电流的有效值是多少？",
                "【答案】D",
                "【难度】0.72",
                "【知识点】正弦式交流电,有效值",
                "【详解】由有效值定义可得。",
            ]
        ),
    )

    assert len(prepared) == 1
    metadata = prepared[0].metadata
    assert metadata["answer_text"] == "D"
    assert metadata["difficulty"] == "advanced"
    assert metadata["tags"] == ["正弦式交流电", "有效值"]
    assert metadata["chapter"] == "第十一章 交变电流"
    assert "【难度】" not in prepared[0].content
    assert "【知识点】" not in prepared[0].content
    assert metadata["explanation_text"] == "由有效值定义可得。"


def test_prepare_question_chunks_keeps_wrapped_subquestions_in_same_question(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=13,
        subject="物理",
        filename="subquestions.docx",
        file_path=str(tmp_path / "subquestions.docx"),
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        size_bytes=12,
        resource_type=ResourceType.QUESTION_SET.value,
    )

    prepared = rag_service.prepare_document_chunks(
        document,
        "\n".join(
            [
                "1. 已知某题。",
                "（1）求加速度。",
                "（2）求位移。",
                "【答案】略",
                "2. 下一题。",
                "【答案】A",
            ]
        ),
    )

    assert len(prepared) == 2
    assert "（1）求加速度。" in prepared[0].metadata["question_text"]
    assert "（2）求位移。" in prepared[0].metadata["question_text"]
    assert prepared[0].metadata["question_number"] == "1"
    assert prepared[1].metadata["question_number"] == "2"


def test_prepare_question_chunks_does_not_false_split_ratio_like_1_to_2(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=21,
        subject="物理",
        filename="ratio-inline.docx",
        file_path=str(tmp_path / "ratio-inline.docx"),
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        size_bytes=12,
        resource_type=ResourceType.QUESTION_SET.value,
    )

    prepared = rag_service.prepare_document_chunks(
        document,
        "\n".join(
            [
                "1. 两物体速度之比为1：2，求位移之比。",
                "【答案】1：2",
                "2. 下一题。",
                "【答案】A",
            ]
        ),
    )

    assert len(prepared) == 2
    assert prepared[0].metadata["question_number"] == "1"
    assert "速度之比为1：2" in prepared[0].metadata["question_text"]
    assert prepared[0].metadata["answer_text"] == "1：2"
    assert prepared[1].metadata["question_number"] == "2"


def test_prepare_question_chunks_drops_question_category_heading_between_questions(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=14,
        subject="物理",
        filename="sections.docx",
        file_path=str(tmp_path / "sections.docx"),
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        size_bytes=12,
        resource_type=ResourceType.QUESTION_SET.value,
    )

    prepared = rag_service.prepare_document_chunks(
        document,
        "\n".join(
            [
                "20. 上一题题干",
                "【答案】AC",
                "【详解】上一题解析",
                "三、解答题",
                "21. 下一题题干",
                "【答案】BD",
                "【详解】下一题解析",
            ]
        ),
    )

    assert len(prepared) == 2
    assert "三、解答题" not in prepared[0].content
    assert prepared[0].metadata["question_number"] == "20"
    assert prepared[1].metadata["question_number"] == "21"


def test_prepare_question_chunks_merges_repeated_numbered_answer_bank_at_document_end(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=20,
        subject="物理",
        filename="end-answer-bank.docx",
        file_path=str(tmp_path / "end-answer-bank.docx"),
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        size_bytes=12,
        resource_type=ResourceType.QUESTION_SET.value,
    )

    prepared = rag_service.prepare_document_chunks(
        document,
        "\n".join(
            [
                "1. 如图所示斜面受力分析，求加速度。",
                "2. 已知v-t图像，求位移。",
                "1. A",
                "解析：由牛顿第二定律可得。",
                "2. 位移等于图像与坐标轴围成的面积。",
            ]
        ),
        source_format="docx",
    )

    assert len(prepared) == 2
    assert prepared[0].metadata["question_number"] == "1"
    assert prepared[0].metadata["question_text"] == "如图所示斜面受力分析，求加速度。"
    assert prepared[0].metadata["answer_text"] == "A"
    assert prepared[0].metadata["explanation_text"] == "由牛顿第二定律可得。"
    assert prepared[1].metadata["question_number"] == "2"
    assert prepared[1].metadata["question_text"] == "已知v-t图像，求位移。"
    assert prepared[1].metadata["answer_text"] == "位移等于图像与坐标轴围成的面积。"


def test_prepare_question_chunks_parses_inline_numbered_answer_bank_with_section_markers(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=23,
        subject="物理",
        filename="inline-numbered-answer-bank.docx",
        file_path=str(tmp_path / "inline-numbered-answer-bank.docx"),
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        size_bytes=12,
        resource_type=ResourceType.QUESTION_SET.value,
    )

    prepared = rag_service.prepare_document_chunks(
        document,
        "\n".join(
            [
                "16. 运动具有_____性。",
                "17. 参考系的选取具有_____性。",
                "【答案】16．相对 17．任意",
                "【解析】16．描述运动总是相对于其他物体。 17．参考系可以按观察方便任意选取。",
            ]
        ),
        source_format="docx",
    )

    assert len(prepared) == 2
    assert prepared[0].metadata["question_number"] == "16"
    assert prepared[0].metadata["answer_text"] == "相对"
    assert "描述运动总是相对于其他物体" in (prepared[0].metadata["explanation_text"] or "")
    assert prepared[1].metadata["question_number"] == "17"
    assert prepared[1].metadata["answer_text"] == "任意"
    assert "参考系可以按观察方便任意选取" in (prepared[1].metadata["explanation_text"] or "")


def test_prepare_question_chunks_keeps_multiline_explanation_entries_bound_to_numbered_fillins(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=24,
        subject="物理",
        filename="multiline-fillin-answer-bank.docx",
        file_path=str(tmp_path / "multiline-fillin-answer-bank.docx"),
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        size_bytes=12,
        resource_type=ResourceType.QUESTION_SET.value,
    )

    prepared = rag_service.prepare_document_chunks(
        document,
        "\n".join(
            [
                "16. 运动与静止",
                "（1）自然界的一切物体都处于永恒的_____中，运动是_____的。",
                "（2）描述某个物体的位置随时间的变化，总是相对于其他物体而言的，这便是运动的_____性。",
                "17. 参考系的选择是_____（填“任意”或“唯一”）的。",
                "【答案】16．运动 绝对 相对 17．任意",
                "【解析】16．[1][2]自然界的一切物体都处于永恒的运动中，运动是绝对的。",
                "[3]描述某个物体的位置随时间的变化，总是相对于其他物体而言的，这便是运动的相对性。",
                "17．为了方便描述运动，根据不同的情况，可以选择不同的参考系，所以参考系的选择是任意的。",
            ]
        ),
        source_format="docx",
    )

    assert len(prepared) == 2
    assert prepared[0].metadata["question_number"] == "16"
    assert prepared[0].metadata["answer_text"] == "运动 绝对 相对"
    assert "[1][2]自然界的一切物体都处于永恒的运动中" in (prepared[0].metadata["explanation_text"] or "")
    assert "[3]描述某个物体的位置随时间的变化" in (prepared[0].metadata["explanation_text"] or "")
    assert prepared[1].metadata["question_number"] == "17"
    assert prepared[1].metadata["answer_text"] == "任意"
    assert "参考系的选择是任意的" in (prepared[1].metadata["explanation_text"] or "")


def test_prepare_question_chunks_does_not_false_split_wrapped_explanation_items_between_questions(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=25,
        subject="物理",
        filename="wrapped-explanation-items.docx",
        file_path=str(tmp_path / "wrapped-explanation-items.docx"),
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        size_bytes=12,
        resource_type=ResourceType.QUESTION_SET.value,
    )

    prepared = rag_service.prepare_document_chunks(
        document,
        "\n".join(
            [
                "20. 判断下列说法的正误。",
                "（1）时刻表示时间极短。(    )",
                "（2）在时间轴上，时刻用点表示。(    )",
                "【答案】（1）错误 （2）正确",
                "【详解】（1）时刻表示的是某一瞬间，故错误。",
                "（2）在时间轴上时刻用点表示，故正确。",
                "21. 下一题题干。",
                "【答案】A",
                "【详解】下一题解析。",
            ]
        ),
        source_format="docx",
    )

    assert [chunk.metadata["question_number"] for chunk in prepared] == ["20", "21"]
    assert "（1）错误" in (prepared[0].metadata["answer_text"] or "")
    assert "（2）在时间轴上时刻用点表示" in (prepared[0].metadata["explanation_text"] or "")
    assert prepared[1].metadata["answer_text"] == "A"
    assert prepared[1].metadata["explanation_text"] == "下一题解析。"


def test_prepare_question_chunks_ignores_exam_cover_block_before_real_questions(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=26,
        subject="物理",
        filename="exam-cover.docx",
        file_path=str(tmp_path / "exam-cover.docx"),
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        size_bytes=12,
        resource_type=ResourceType.QUESTION_SET.value,
    )

    prepared = rag_service.prepare_document_chunks(
        document,
        "\n".join(
            [
                "8.5. 实验：验证机械能守恒定律",
                "学校:___________姓名:___________班级:___________考号:___________",
                "一、实验题",
                "1. 某实验装置如图所示。",
                "【答案】A",
                "【详解】由机械能守恒分析可得。",
            ]
        ),
        source_format="docx",
    )

    assert len(prepared) == 1
    assert prepared[0].metadata["question_number"] == "1"
    assert prepared[0].metadata["answer_text"] == "A"
    assert prepared[0].metadata["explanation_text"] == "由机械能守恒分析可得。"


def test_prepare_question_chunks_groups_multi_question_blocks_with_shared_answer_sections(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=22,
        subject="物理",
        filename="grouped-question-blocks.docx",
        file_path=str(tmp_path / "grouped-question-blocks.docx"),
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        size_bytes=12,
        resource_type=ResourceType.QUESTION_SET.value,
    )

    prepared = rag_service.prepare_document_chunks(
        document,
        "\n".join(
            [
                "21. 第一组第1题。",
                "22. 第一组第2题。",
                "23. 第一组第3题。",
                "24. 第一组第4题。",
                "参考答案",
                "21. A 22. B 23. AB 24. C",
                "解析：",
                "21. 第一组解析一。",
                "22. 第一组解析二。",
                "23. 第一组解析三。",
                "24. 第一组解析四。",
                "25. 第二组第1题。",
                "26. 第二组第2题。",
                "27. 第二组第3题。",
                "28. 第二组第4题。",
                "29. 第二组第5题。",
                "参考答案",
                "25. D 26. C 27. A 28. B 29. ABC",
                "解析：",
                "25. 第二组解析一。",
                "26. 第二组解析二。",
                "27. 第二组解析三。",
                "28. 第二组解析四。",
                "29. 第二组解析五。",
            ]
        ),
    )

    assert len(prepared) == 2
    assert prepared[0].metadata["question_number"] == "21-24"
    assert "21. 第一组第1题。" in prepared[0].metadata["question_text"]
    assert "24. 第一组第4题。" in prepared[0].metadata["question_text"]
    assert "21. A 22. B 23. AB 24. C" in (prepared[0].metadata["answer_text"] or "")
    assert "21. 第一组解析一。" in (prepared[0].metadata["explanation_text"] or "")
    assert prepared[1].metadata["question_number"] == "25-29"
    assert "25. 第二组第1题。" in prepared[1].metadata["question_text"]
    assert "29. 第二组第5题。" in prepared[1].metadata["question_text"]
    assert "25. D 26. C 27. A 28. B 29. ABC" in (prepared[1].metadata["answer_text"] or "")
    assert "29. 第二组解析五。" in (prepared[1].metadata["explanation_text"] or "")


def test_prepare_question_chunks_reconciles_duplicate_question_number_within_same_group_and_suffixes_cross_group_ids(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=40,
        subject="物理",
        filename="duplicate-number-reconcile.docx",
        file_path=str(tmp_path / "duplicate-number-reconcile.docx"),
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        size_bytes=12,
        resource_type=ResourceType.QUESTION_SET.value,
    )

    prepared = rag_service.prepare_document_chunks(
        document,
        "\n".join(
            [
                "1. 第一组题干。",
                "参考答案",
                "1. A",
                "解析：1. 第一组解析。",
                "三、综合题",
                "1. 第二组题干。",
                "参考答案",
                "1. B",
                "解析：1. 第二组解析。",
            ]
        ),
        source_format="docx",
    )

    assert len(prepared) == 2
    assert prepared[0].metadata["question_number"] == "1"
    assert prepared[0].metadata["answer_text"] == "A"
    assert "第一组解析" in (prepared[0].metadata["explanation_text"] or "")
    assert prepared[0].metadata["source_locator"] == "question:1|v:1"
    assert prepared[0].metadata["question_uid"] == "qb:40:question:1|v:1"
    assert "group_id" not in prepared[0].metadata

    assert prepared[1].metadata["question_number"] == "1"
    assert prepared[1].metadata["answer_text"] == "B"
    assert "第二组解析" in (prepared[1].metadata["explanation_text"] or "")
    assert prepared[1].metadata["source_locator"] == "question:1|v:2"
    assert prepared[1].metadata["question_uid"] == "qb:40:question:1|v:2"
    assert "group_id" not in prepared[1].metadata


def test_prepare_question_chunks_ignores_repeated_number_prefixes_inside_answer_and_explanation_banks(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=42,
        subject="物理",
        filename="repeated-number-banks.docx",
        file_path=str(tmp_path / "repeated-number-banks.docx"),
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        size_bytes=12,
        resource_type=ResourceType.QUESTION_SET.value,
    )

    prepared = rag_service.prepare_document_chunks(
        document,
        "\n".join(
            [
                "21．第一题题干。",
                "22．第二题题干。",
                "【答案】19．旧答案 20．旧答案 21．A 22．B",
                "【解析】19．旧解析。",
                "20．旧解析。",
                "21．第一题解析。",
                "22．第二题解析。",
                "23．第三题题干。",
                "【答案】23．C",
                "【解析】23．第三题解析。",
            ]
        ),
        source_format="docx",
    )

    assert [chunk.metadata["question_number"] for chunk in prepared] == ["21", "22", "23"]
    assert prepared[0].metadata["answer_text"] == "A"
    assert "第一题解析" in (prepared[0].metadata["explanation_text"] or "")
    assert prepared[1].metadata["answer_text"] == "B"
    assert "第二题解析" in (prepared[1].metadata["explanation_text"] or "")
    assert prepared[2].metadata["answer_text"] == "C"
    assert "第三题解析" in (prepared[2].metadata["explanation_text"] or "")


def test_parse_answer_bank_assigns_inline_shared_answer_bank_back_to_each_expected_question(tmp_path):
    rag_service = build_rag_service(tmp_path)

    answer_lookup = rag_service._parse_answer_bank(
        "\n".join(
            [
                "【答案】37．C    38．D    39．B    40．0.02 0.12W 41．电流 电压 a 1.48 1.29",
                "【解析】37．旧题解析。38．第38题解析。39．第39题解析。40．第40题解析。41．第41题解析。",
            ]
        ),
        expected_numbers=["38", "39", "40", "41"],
    )

    assert answer_lookup["38"]["answer_text"] == "D"
    assert "解析" in answer_lookup["38"]["explanation_text"]
    assert answer_lookup["39"]["answer_text"] == "B"
    assert "解析" in answer_lookup["39"]["explanation_text"]
    assert "0.02" in answer_lookup["40"]["answer_text"]
    assert "解析" in answer_lookup["40"]["explanation_text"]
    assert "电流" in answer_lookup["41"]["answer_text"]
    assert "解析" in answer_lookup["41"]["explanation_text"]


def test_prepare_question_chunks_keeps_decimal_numeric_answers_when_question_number_matches_prefix(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=41,
        subject="物理",
        filename="decimal-answer.docx",
        file_path=str(tmp_path / "decimal-answer.docx"),
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        size_bytes=12,
        resource_type=ResourceType.QUESTION_SET.value,
    )

    prepared = rag_service.prepare_document_chunks(
        document,
        "\n".join(
            [
                "1. 求加速度大小。",
                "【答案】1.5 m/s",
            ]
        ),
        source_format="docx",
    )

    assert len(prepared) == 1
    assert prepared[0].metadata["question_number"] == "1"
    assert prepared[0].metadata["answer_text"] == "1.5 m/s"


def test_prepare_question_chunks_does_not_split_connector_label_like_1_and_3_as_new_question(tmp_path):
    rag_service = build_rag_service(tmp_path)
    document = KnowledgeDocument(
        id=43,
        subject="物理",
        filename="connector-label.docx",
        file_path=str(tmp_path / "connector-label.docx"),
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        size_bytes=12,
        resource_type=ResourceType.QUESTION_SET.value,
    )

    prepared = rag_service.prepare_document_chunks(
        document,
        "\n".join(
            [
                "32．如图所示，电流表 A 的量程为",
                "$0 \\textasciitilde 0.6A$",
                "D．将接线柱",
                "1、3",
                "接入电路时，改装成的电压表的量程为",
                "$0 \\textasciitilde 21V$",
                "【答案】AD",
                "【详解】A",
                "D．将接线柱1、3接入电路时，改装成的电压表量程为 21V。",
            ]
        ),
        source_format="docx",
    )

    assert len(prepared) == 1
    assert prepared[0].metadata["question_number"] == "32"
    assert "1、3" in prepared[0].metadata["question_text"]
    assert prepared[0].metadata["answer_text"] == "AD"


def test_vector_store_metadata_whitelists_structure_retrieval_fields(tmp_path):
    rag_service = build_rag_service(tmp_path)
    row = KnowledgeChunk(
        id=9,
        document_id=7,
        subject="物理",
        chunk_index=0,
        content="参考系用于描述物体的位置。",
        metadata_json={
            "resource_type": ResourceType.TEXTBOOK.value,
            "chapter": "第一章运动的描述",
            "section": "1.质点参考系",
            "structure_source": "toc_page_map",
            "parser_provenance": {"runtime_artifact": "data/tasks/42/mineru-runtime.json"},
            "retrieval_metadata": {
                "chapter_key": "第一章运动的描述",
                "section_key": "1质点参考系",
                "page_start": 3,
                "page_end": 3,
                "structure_path": ["第一章运动的描述", "1.质点参考系"],
            },
            "diagnostic_metadata": {"parser_backend": "pipeline"},
        },
    )

    metadata = rag_service.vector_store._build_metadata(row)

    assert metadata["chapter"] == "第一章运动的描述"
    assert metadata["section"] == "1.质点参考系"
    assert metadata["chapter_key"] == "第一章运动的描述"
    assert metadata["section_key"] == "1质点参考系"
    assert metadata["page_start"] == 3
    assert metadata["structure_path_text"] == "第一章运动的描述 > 1.质点参考系"
    assert "parser_provenance" not in metadata
    assert "diagnostic_metadata" not in metadata


def test_sync_document_metadata_preserves_question_level_contract_fields(tmp_path):
    rag_service = build_rag_service(tmp_path)
    engine = create_engine("sqlite:///:memory:")
    TestingSession = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)
    session = TestingSession()
    try:
        document = KnowledgeDocument(
            subject="物理",
            filename="questions.docx",
            file_path="/tmp/questions.docx",
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            size_bytes=12,
            resource_type=ResourceType.QUESTION_SET.value,
            chapter="第十一章 交变电流",
        )
        session.add(document)
        session.commit()
        session.refresh(document)

        row = KnowledgeChunk(
            document_id=document.id,
            subject=document.subject,
            chunk_index=0,
            content="第1题\n\n题目：某正弦式交变电流的有效值是多少？",
            metadata_json={
                "document_id": document.id,
                "resource_type": document.resource_type,
                "chunk_kind": "question_item",
                "question_number": "1",
                "question_text": "某正弦式交变电流的有效值是多少？",
                "answer_text": "D",
                "explanation_text": "由有效值定义可得。",
                "difficulty": "advanced",
                "tags": ["正弦式交流电", "有效值"],
                "chapter": "第十一章 交变电流",
                "section": "第一节 交变电流",
            },
        )
        session.add(row)
        session.commit()

        rag_service.sync_document_metadata(session, document)

        refreshed = session.get(KnowledgeChunk, row.id)
        assert refreshed is not None
        assert refreshed.metadata_json["difficulty"] == "advanced"
        assert refreshed.metadata_json["tags"] == ["正弦式交流电", "有效值"]
        assert refreshed.metadata_json["chapter"] == "第十一章 交变电流"
        assert refreshed.metadata_json["section"] == "第一节 交变电流"
    finally:
        session.close()


def test_retrieve_prefers_chunk_with_matching_chunk_level_structure(tmp_path):
    rag_service = build_rag_service(tmp_path)
    engine = create_engine("sqlite:///:memory:")
    TestingSession = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)
    session = TestingSession()
    try:
        doc = KnowledgeDocument(
            subject="物理",
            filename="textbook.txt",
            file_path="/tmp/textbook.txt",
            mime_type="text/plain",
            size_bytes=12,
            resource_type=ResourceType.TEXTBOOK.value,
        )
        session.add(doc)
        session.commit()
        session.refresh(doc)

        matching = KnowledgeChunk(
            document_id=doc.id,
            subject="物理",
            chunk_index=0,
            content="参考系用于描述物体的位置和运动。",
            metadata_json={
                "resource_type": ResourceType.TEXTBOOK.value,
                "chapter": "第一章运动的描述",
                "section": "1.质点参考系",
                "retrieval_metadata": {
                    "chapter": "第一章运动的描述",
                    "section": "1.质点参考系",
                    "chapter_key": "第一章运动的描述",
                    "section_key": "1质点参考系",
                    "structure_path": ["第一章运动的描述", "1.质点参考系"],
                    "structure_source": "toc_page_map",
                },
            },
        )
        other = KnowledgeChunk(
            document_id=doc.id,
            subject="物理",
            chunk_index=1,
            content="参考系用于描述物体的位置和运动。",
            metadata_json={
                "resource_type": ResourceType.TEXTBOOK.value,
                "chapter": "第二章匀变速直线运动的研究",
                "section": "1.速度变化快慢的描述",
                "retrieval_metadata": {
                    "chapter": "第二章匀变速直线运动的研究",
                    "section": "1.速度变化快慢的描述",
                    "chapter_key": "第二章匀变速直线运动的研究",
                    "section_key": "1速度变化快慢的描述",
                    "structure_path": ["第二章匀变速直线运动的研究", "1.速度变化快慢的描述"],
                    "structure_source": "toc_page_map",
                },
            },
        )
        session.add_all([matching, other])
        session.commit()
        session.refresh(matching)
        session.refresh(other)
        rag_service.vector_store.upsert_chunks("物理", [matching, other])

        result = rag_service.retrieve(session, "物理", "第一章运动的描述里1.质点参考系讲什么")

        assert result.chunks
        assert result.chunks[0].id == matching.id
    finally:
        session.close()


def test_retrieve_excludes_disabled_question_rows_from_final_context(tmp_path):
    rag_service = build_rag_service(tmp_path)
    engine = create_engine("sqlite:///:memory:")
    TestingSession = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)
    session = TestingSession()
    try:
        document = KnowledgeDocument(
            subject="物理",
            filename="questions.docx",
            file_path="/tmp/questions.docx",
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            size_bytes=12,
            resource_type=ResourceType.QUESTION_SET.value,
        )
        session.add(document)
        session.commit()
        session.refresh(document)

        disabled_row = KnowledgeChunk(
            document_id=document.id,
            subject="物理",
            chunk_index=0,
            content="第1题\n\n题目：斜面受力分析，求加速度。",
            is_disabled=True,
            metadata_json={
                "document_id": document.id,
                "resource_type": document.resource_type,
                "chunk_kind": "question_item",
                "question_number": "1",
                "question_text": "斜面受力分析，求加速度。",
            },
        )
        enabled_row = KnowledgeChunk(
            document_id=document.id,
            subject="物理",
            chunk_index=1,
            content="第2题\n\n题目：匀变速直线运动，求位移。",
            metadata_json={
                "document_id": document.id,
                "resource_type": document.resource_type,
                "chunk_kind": "question_item",
                "question_number": "2",
                "question_text": "匀变速直线运动，求位移。",
            },
        )
        session.add_all([disabled_row, enabled_row])
        session.commit()
        session.refresh(disabled_row)
        session.refresh(enabled_row)
        rag_service.vector_store.upsert_chunks("物理", [disabled_row, enabled_row])

        result = rag_service.retrieve(
            session,
            "物理",
            "给我一道斜面受力分析或者位移计算题",
        )

        assert result.chunks
        assert all(row.is_disabled is False for row in result.chunks)
        assert "第1题" not in result.context
    finally:
        session.close()


# ---- 分学科检索策略（SUBJECT_RETRIEVAL_POLICIES）----


def _make_chunk(subject: str, resource_type: str, content: str, metadata: dict | None = None) -> KnowledgeChunk:
    doc = KnowledgeDocument(
        subject=subject,
        filename="t.txt",
        file_path="t.txt",
        mime_type="text/plain",
        size_bytes=1,
        resource_type=resource_type,
    )
    chunk = KnowledgeChunk(subject=subject, chunk_index=0, content=content, metadata_json=metadata or {})
    chunk.document = doc
    return chunk


def test_subject_policy_defaults_are_equivalent_to_legacy_behavior(tmp_path, monkeypatch):
    import backend.services.rag_service as rag_module

    service = build_rag_service(tmp_path)
    monkeypatch.setattr(rag_module, "SUBJECT_RETRIEVAL_POLICIES", {})
    profile = service._infer_question_profile("函数单调性怎么判断")
    chunk = _make_chunk("数学", ResourceType.EXERCISE.value, "第1题 求函数最值", {"chunk_kind": "question_item"})

    with_subject = service._metadata_score(chunk, "函数单调性怎么判断", profile, None, recommendation_mode=False, subject="数学")
    without_subject = service._metadata_score(chunk, "函数单调性怎么判断", profile, None, recommendation_mode=False)

    assert with_subject == without_subject
    assert service._effective_top_k("数学") == service.settings.rag_top_k


def test_question_bank_bonus_promotes_question_item_rows(tmp_path):
    service = build_rag_service(tmp_path)
    profile = service._infer_question_profile("求这道题的解法")
    question_chunk = _make_chunk("数学", ResourceType.EXERCISE.value, "第1题 已知函数", {"chunk_kind": "question_item"})
    note_chunk = _make_chunk("数学", ResourceType.EXERCISE.value, "知识点整理", {})

    base = service._metadata_score(note_chunk, "求这道题的解法", profile, None, recommendation_mode=False, subject="数学")
    boosted = service._metadata_score(question_chunk, "求这道题的解法", profile, None, recommendation_mode=False, subject="数学")
    unboosted = service._metadata_score(question_chunk, "求这道题的解法", profile, None, recommendation_mode=False, subject="英语")

    assert boosted - base >= 0.12 - 1e-9
    assert boosted > unboosted


def test_source_material_bonus_and_top_k_for_liberal_arts(tmp_path):
    service = build_rag_service(tmp_path)
    profile = service._infer_question_profile("分析这段材料")
    note_chunk = _make_chunk("历史", ResourceType.KNOWLEDGE_NOTE.value, "史料原文与讲解", {})

    with_bonus = service._metadata_score(note_chunk, "分析这段材料", profile, None, recommendation_mode=False, subject="历史")
    without_bonus = service._metadata_score(note_chunk, "分析这段材料", profile, None, recommendation_mode=False)

    assert with_bonus - without_bonus >= 0.10 - 1e-9
    assert service._effective_top_k("语文") == 5
    assert service._effective_top_k("历史") == 5
    assert service._effective_top_k("英语") == service.settings.rag_top_k
    assert service._effective_top_k(None) == service.settings.rag_top_k


def test_env_json_overrides_builtin_policy(tmp_path):
    service = build_rag_service(tmp_path)
    service.settings.rag_subject_policies_json = '{"数学": {"question_bank_bonus": 0, "top_k": 6}}'
    service._env_subject_policies_cache = None

    policy = service._subject_policy("数学")
    assert policy["question_bank_bonus"] == 0
    assert service._effective_top_k("数学") == 6
    # 未覆盖的学科不受影响
    assert service._subject_policy("物理")["question_bank_bonus"] == 0.12


def test_invalid_env_json_falls_back_to_builtin_policy(tmp_path):
    service = build_rag_service(tmp_path)
    service.settings.rag_subject_policies_json = "{not valid json"
    service._env_subject_policies_cache = None

    assert service._subject_policy("数学")["question_bank_bonus"] == 0.12
    assert service._effective_top_k("语文") == 5


def test_min_base_score_filter_falls_back_to_all_rows_when_empty(tmp_path):
    service = build_rag_service(tmp_path)
    service.settings.rag_subject_policies_json = '{"生物": {"min_base_score": 0.9}}'
    service._env_subject_policies_cache = None
    profile = service._infer_question_profile("光合作用过程")
    low_a = (0.2, _make_chunk("生物", ResourceType.KNOWLEDGE_NOTE.value, "光合作用第一阶段", {}))
    low_b = (0.1, _make_chunk("生物", ResourceType.KNOWLEDGE_NOTE.value, "呼吸作用", {}))

    # 全部低于阈值 → 回退全量（不确定时保留）
    rows = service._rerank_rows(question="光合作用过程", profile=profile, scored_rows=[low_a, low_b], student_grade=None, subject="生物")
    assert len(rows) == 2

    # 部分达标 → 仅保留达标行
    high = (0.95, _make_chunk("生物", ResourceType.KNOWLEDGE_NOTE.value, "光合作用光反应", {}))
    rows = service._rerank_rows(question="光合作用过程", profile=profile, scored_rows=[low_a, high], student_grade=None, subject="生物")
    assert len(rows) == 1
