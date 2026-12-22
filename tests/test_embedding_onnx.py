"""مسار التضمين ONNX: نموذج وهمي صغير حقيقي + مُرمِّز حقيقي، بلا إنترنت.

نتحقق من المعالجة لا من جودة النموذج: الإدخالات الصحيحة لـ onnxruntime،
متوسط الرموز بالقناع، التطبيع، عدم تأثّر النتيجة بالحشو، والعمل داخل chroma.
جودة البحث الفعلية يحرسها eval_retrieval.py على النموذج الحقيقي.
"""

import numpy as np
import pytest

onnx = pytest.importorskip("onnx")
pytest.importorskip("onnxruntime")
pytest.importorskip("tokenizers")

from onnx import TensorProto, helper, numpy_helper  # noqa: E402

import rag_engine  # noqa: E402

# conftest يستبدل get_collection بكعب لاختبارات الـ API ولا يعيده؛
# نحتفظ بالأصل وقت الجمع (قبل أي اختبار) لاختبار النقل.
REAL_GET_COLLECTION = rag_engine.get_collection

VOCAB = {"<unk>": 0, "<pad>": 1, "اجازة": 2, "سنوية": 3, "راتب": 4, "شهري": 5, "عمل": 6}
H = 8


def _build_tokenizer(path):
    from tokenizers import Tokenizer, models, pre_tokenizers

    tok = Tokenizer(models.WordLevel(VOCAB, unk_token="<unk>"))
    tok.pre_tokenizer = pre_tokenizers.Whitespace()
    tok.save(str(path))


def _build_model(path, table):
    ids = helper.make_tensor_value_info("input_ids", TensorProto.INT64, ["B", "T"])
    mask = helper.make_tensor_value_info("attention_mask", TensorProto.INT64, ["B", "T"])
    out = helper.make_tensor_value_info("last_hidden_state", TensorProto.FLOAT, ["B", "T", H])
    # مثل النماذج الحقيقية: مواضع الحشو تُخرج متجهات غير صفرية،
    # فأي تجميع يتجاهل القناع يغيّر الاتجاه ويُكتشف.
    nodes = [
        helper.make_node("Gather", ["E", "input_ids"], ["g"]),
        helper.make_node("Cast", ["attention_mask"], ["mf"], to=TensorProto.FLOAT),
        helper.make_node("Unsqueeze", ["mf", "ax"], ["m3"]),
        helper.make_node("Mul", ["m3", "zero"], ["m0"]),
        helper.make_node("Add", ["g", "m0"], ["last_hidden_state"]),
    ]
    graph = helper.make_graph(
        nodes, "tiny", [ids, mask], [out],
        initializer=[numpy_helper.from_array(table, "E"),
                     numpy_helper.from_array(np.array([2], dtype=np.int64), "ax"),
                     numpy_helper.from_array(np.array(0.0, dtype=np.float32), "zero")],
    )
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)])
    model.ir_version = 8
    onnx.save(model, str(path))


@pytest.fixture()
def ef(tmp_path, monkeypatch):
    rng = np.random.default_rng(7)
    table = rng.normal(size=(len(VOCAB), H)).astype(np.float32)
    _build_tokenizer(tmp_path / "tokenizer.json")
    _build_model(tmp_path / "model.onnx", table)

    import huggingface_hub

    def fake_download(repo, filename, revision=None):
        return str(tmp_path / ("tokenizer.json" if filename == "tokenizer.json" else "model.onnx"))

    monkeypatch.setattr(huggingface_hub, "hf_hub_download", fake_download)
    f = rag_engine.E5OnnxEmbedding("test/repo", "model.onnx", "main")
    f._table = table
    return f


def _manual(table, words):
    v = np.mean([table[VOCAB[w]] for w in words], axis=0)
    return v / np.linalg.norm(v)


def test_mean_pooling_and_normalisation(ef):
    [v] = ef(["اجازة سنوية"])
    assert np.allclose(v, _manual(ef._table, ["اجازة", "سنوية"]), atol=1e-5)
    assert np.isclose(np.linalg.norm(v), 1.0, atol=1e-5)


def test_padding_does_not_change_vector(ef):
    alone = ef(["راتب"])[0]
    batched = ef(["راتب", "اجازة سنوية عمل راتب شهري"])[0]
    assert np.allclose(alone, batched, atol=1e-5)


def test_batches_larger_than_batch_size(ef, monkeypatch):
    monkeypatch.setattr(rag_engine, "EMBED_BATCH", 3)
    texts = ["راتب", "اجازة", "عمل شهري", "سنوية", "راتب شهري", "عمل", "اجازة سنوية"]
    out = ef(texts)
    assert len(out) == len(texts)
    assert np.allclose(out[6], _manual(ef._table, ["اجازة", "سنوية"]), atol=1e-5)


def test_truncation_keeps_last_token(ef, monkeypatch):
    monkeypatch.setattr(rag_engine, "EMBED_MAX_TOKENS", 3)
    [v] = ef(["راتب شهري عمل اجازة سنوية"])
    assert np.allclose(v, _manual(ef._table, ["راتب", "شهري", "سنوية"]), atol=1e-5)


def test_lazy_load(ef):
    assert ef._session is None
    ef(["عمل"])
    assert ef._session is not None
    assert ef._inputs == {"input_ids", "attention_mask"}


def test_works_inside_chroma(ef, tmp_path):
    import chromadb

    client = chromadb.PersistentClient(path=str(tmp_path / "vs"))
    col = client.get_or_create_collection(
        "tcol", embedding_function=ef, metadata={"hnsw:space": "cosine"}
    )
    col.add(ids=["a", "b"], documents=["اجازة سنوية", "راتب شهري"])
    res = col.query(query_texts=["سنوية اجازة"], n_results=1)
    assert res["ids"][0] == ["a"]
    assert res["distances"][0][0] < 1e-4

    # إعادة الفتح بنفس الدالة لا تتعارض مع الإعداد المحفوظ
    again = chromadb.PersistentClient(path=str(tmp_path / "vs")).get_or_create_collection(
        "tcol", embedding_function=ef, metadata={"hnsw:space": "cosine"}
    )
    assert again.count() == 2


def test_config_roundtrip():
    f = rag_engine.E5OnnxEmbedding("r", "f.onnx", "abc")
    g = rag_engine.E5OnnxEmbedding.build_from_config(f.get_config())
    assert (g.repo, g.file, g.revision) == ("r", "f.onnx", "abc")
    assert rag_engine.E5OnnxEmbedding.name() == "e5_onnx"


def test_migrate_reembeds_and_backs_up(ef, tmp_path, monkeypatch):
    import chromadb
    from chromadb.utils import embedding_functions

    import migrate_embeddings

    class OldEF(embedding_functions.EmbeddingFunction):
        def __init__(self):
            pass

        def __call__(self, input):
            return [np.ones(H, dtype=np.float32) for _ in input]

        @staticmethod
        def name():
            return "old_test_ef"

        def get_config(self):
            return {}

        @staticmethod
        def build_from_config(config):
            return OldEF()

    store = tmp_path / "vectorstore"
    monkeypatch.setattr(rag_engine, "VECTORSTORE_PATH", str(store))
    monkeypatch.setattr(rag_engine, "_EMBED_FN", ef)
    monkeypatch.setattr(rag_engine, "get_collection", REAL_GET_COLLECTION)

    old = chromadb.PersistentClient(path=str(store)).get_or_create_collection(
        rag_engine.COLLECTION_NAME, embedding_function=OldEF(),
        metadata={"hnsw:space": "cosine"},
    )
    old.add(ids=["a", "b"], documents=["اجازة سنوية", "راتب شهري"],
            metadatas=[{"doc_hash": "h1"}, {"doc_hash": "h2"}])

    # قبل النقل: الفتح بالدالة الجديدة يعطي رسالة واضحة لا خطأ مبهماً
    with pytest.raises(RuntimeError, match="migrate_embeddings"):
        rag_engine.get_collection()

    assert migrate_embeddings.migrate() == 0
    assert list(tmp_path.glob("vectorstore.bak-*")), "لم تُنشأ نسخة احتياطية"

    col = rag_engine.get_collection()
    assert col.count() == 2
    got = col.get(ids=["a"], include=["metadatas", "embeddings"])
    assert got["metadatas"][0]["doc_hash"] == "h1"
    assert np.allclose(got["embeddings"][0], _manual(ef._table, ["اجازة", "سنوية"]), atol=1e-5)
