"""محرّك RAG — منفصل تماماً عن الواجهة."""
import time
from logging_config import get_logger
import hashlib
import io
import os

import chromadb
import docx
import fitz
import httpx
import openpyxl
from chromadb.utils import embedding_functions
from dotenv import load_dotenv
from langchain_text_splitters import RecursiveCharacterTextSplitter

load_dotenv()
log = get_logger(__name__)
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
MODEL = os.getenv("LLM_MODEL", "openai/gpt-oss-120b")
EMBED_MODEL = "intfloat/multilingual-e5-base"
VECTORSTORE_PATH = "./vectorstore"
COLLECTION_NAME = "company_docs"

CHUNK_SIZE = 500
CHUNK_OVERLAP = 100
MAX_DISTANCE = 0.178
TOP_K = 3

SYSTEM_PROMPT = """أنت مساعد مؤسسي. أجب على السؤال بالاعتماد على السياق المرفق فقط.

قواعد إلزامية:
- لا تستخدم أي معرفة خارج السياق المرفق.
- إذا لم يحتوِ السياق على الإجابة، قل: "لا تحتوي المستندات المتاحة على إجابة لهذا السؤال."
- لا تخمّن ولا تستنتج معلومات غير مذكورة صراحة.
- أشر إلى رقم المصدر الذي اعتمدت عليه، مثل [مصدر 1].
- أجب بإيجاز."""


# ---------- قاعدة البيانات ----------

# ---------- التضمين ----------
# نفس النموذج (multilingual-e5-base) لكن بصيغة ONNX مضغوطة int8 بدل PyTorch:
# الذاكرة تنزل من ~1.5 جيجا إلى ~0.5، ولا نحتاج torch في النشر.
# المعالجة مطابقة لـ sentence-transformers: متوسط الرموز ثم تطبيع L2.
EMBED_ONNX_REPO = os.getenv("EMBED_ONNX_REPO", "Xenova/multilingual-e5-base")
EMBED_ONNX_FILE = os.getenv("EMBED_ONNX_FILE", "onnx/model_quantized.onnx")
EMBED_ONNX_REVISION = os.getenv("EMBED_ONNX_REVISION", "main")
EMBED_MAX_TOKENS = 512
EMBED_BATCH = 16


class E5OnnxEmbedding(embedding_functions.EmbeddingFunction):
    """e5 عبر onnxruntime. يُحمَّل النموذج عند أول استخدام فقط."""

    def __init__(self, repo: str = EMBED_ONNX_REPO, file: str = EMBED_ONNX_FILE,
                 revision: str = EMBED_ONNX_REVISION):
        self.repo, self.file, self.revision = repo, file, revision
        self._session = None
        self._tokenizer = None
        self._inputs: set[str] = set()
        self._pad_id = 1

    def _load(self):
        if self._session is not None:
            return
        import onnxruntime as ort
        from huggingface_hub import hf_hub_download
        from tokenizers import Tokenizer

        model_path = hf_hub_download(self.repo, self.file, revision=self.revision)
        tok_path = hf_hub_download(self.repo, "tokenizer.json", revision=self.revision)

        tok = Tokenizer.from_file(tok_path)
        pad_id = tok.token_to_id("<pad>")
        self._pad_id = 1 if pad_id is None else pad_id

        opts = ort.SessionOptions()
        threads = int(os.getenv("EMBED_THREADS", "0"))
        if threads > 0:
            opts.intra_op_num_threads = threads
        session = ort.InferenceSession(
            model_path, sess_options=opts, providers=["CPUExecutionProvider"]
        )
        self._inputs = {i.name for i in session.get_inputs()}
        self._tokenizer = tok
        self._session = session
        log.info("embedding model loaded: %s/%s", self.repo, self.file)

    def _embed_batch(self, texts: list[str]):
        import numpy as np

        # القصّ والحشو يدوياً: واجهتهما تغيّرت بين إصدارات tokenizers.
        # عند القصّ نُبقي آخر رمز (</s>) كما يفعل sentence-transformers.
        seqs = []
        for e in self._tokenizer.encode_batch(texts):
            ids_ = list(e.ids)
            if len(ids_) > EMBED_MAX_TOKENS:
                ids_ = ids_[:EMBED_MAX_TOKENS - 1] + ids_[-1:]
            seqs.append(ids_)
        width = max(len(x) for x in seqs)
        ids = np.full((len(seqs), width), self._pad_id, dtype=np.int64)
        mask = np.zeros((len(seqs), width), dtype=np.int64)
        for r, x in enumerate(seqs):
            ids[r, :len(x)] = x
            mask[r, :len(x)] = 1
        feeds = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self._inputs:
            feeds["token_type_ids"] = np.zeros_like(ids)
        hidden = self._session.run(None, feeds)[0]          # [B, T, H]
        m = mask[..., None].astype(np.float32)
        pooled = (hidden * m).sum(axis=1) / np.clip(m.sum(axis=1), 1e-9, None)
        norms = np.linalg.norm(pooled, axis=1, keepdims=True)
        return pooled / np.clip(norms, 1e-12, None)

    def __call__(self, input):
        self._load()
        texts = list(input)
        out = []
        for i in range(0, len(texts), EMBED_BATCH):
            out.extend(self._embed_batch(texts[i:i + EMBED_BATCH]))
        return out

    @staticmethod
    def name() -> str:
        return "e5_onnx"

    def get_config(self) -> dict:
        return {"repo": self.repo, "file": self.file, "revision": self.revision}

    @staticmethod
    def build_from_config(config: dict) -> "E5OnnxEmbedding":
        return E5OnnxEmbedding(
            config.get("repo", EMBED_ONNX_REPO),
            config.get("file", EMBED_ONNX_FILE),
            config.get("revision", EMBED_ONNX_REVISION),
        )

    def default_space(self):
        return "cosine"


try:  # تسجيله يسمح لـ chroma بإعادة بنائه من إعداد المجموعة المحفوظ
    embedding_functions.register_embedding_function(E5OnnxEmbedding)
except (AttributeError, ValueError):
    pass

_EMBED_FN = None


def embedding_function() -> E5OnnxEmbedding:
    global _EMBED_FN
    if _EMBED_FN is None:
        _EMBED_FN = E5OnnxEmbedding()
    return _EMBED_FN


def get_collection():
    client = chromadb.PersistentClient(path=VECTORSTORE_PATH)
    try:
        return client.get_or_create_collection(
            name=COLLECTION_NAME,
            embedding_function=embedding_function(),
            metadata={"hnsw:space": "cosine"},
        )
    except ValueError as e:
        if "embedding function" not in str(e).lower():
            raise
        raise RuntimeError(
            "قاعدة المتجهات مبنية بنسخة التضمين القديمة. "
            "شغّل مرة واحدة: python migrate_embeddings.py"
        ) from e


# ---------- استخراج النص ----------

def extract_pdf(file_bytes: bytes) -> list[tuple[int, str, str]]:
    """يعيد (رقم تسلسلي، وصف الموقع، نص)."""
    doc = fitz.open(stream=file_bytes, filetype="pdf")
    out = [(i + 1, f"صفحة {i + 1}", page.get_text()) for i, page in enumerate(doc)]
    doc.close()
    return out
def extract_docx(file_bytes: bytes) -> list[tuple[int, str, str]]:
    """يقسّم المستند حسب العناوين، فيصبح لكل قسم موقع مميز."""
    d = docx.Document(io.BytesIO(file_bytes))

    sections = []
    current_title = "المقدمة"
    current_parts = []

    for p in d.paragraphs:
        text = p.text.strip()
        if not text:
            continue
        style_name = p.style.name if p.style else ""
        if style_name.startswith("Heading") or style_name == "Title":
            if current_parts:
                sections.append((current_title, "\n".join(current_parts)))
            current_title = text
            current_parts = []
        else:
            current_parts.append(text)

    if current_parts:
        sections.append((current_title, "\n".join(current_parts)))

    for t_idx, table in enumerate(d.tables, start=1):
        rows = [
            " | ".join(cell.text.strip() for cell in row.cells)
            for row in table.rows
        ]
        sections.append((f"جدول {t_idx}", "\n".join(rows)))

    return [
        (i, f"قسم: {title}", text)
        for i, (title, text) in enumerate(sections, start=1)
        if text.strip()
    
    ]

def extract_xlsx(file_bytes: bytes) -> list[tuple[int, str, str]]:
    """كل صف قطعة مستقلة. يتوقف عند أول عمود فارغ في صف العناوين."""
    wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True)
    out = []

    for idx, sheet in enumerate(wb.worksheets, start=1):
        rows = list(sheet.iter_rows(values_only=True))
        if not rows:
            continue

        # نقتصر على الأعمدة المتصلة من بداية صف العناوين
        headers = []
        for c in rows[0]:
            if c is None or not str(c).strip():
                break
            headers.append(str(c).strip())

        if not headers:
            continue

        n = len(headers)
        for row_num, row in enumerate(rows[1:], start=2):
            pairs = [
                f"{headers[i]}: {row[i]}"
                for i in range(min(n, len(row)))
                if row[i] is not None
            ]
            if pairs:
                text = f"[{sheet.title}] " + "، ".join(pairs)
                out.append((idx, f"ورقة: {sheet.title}، صف {row_num}", text))

    wb.close()
    return out

EXTRACTORS = {
    "pdf": extract_pdf,
    "docx": extract_docx,
    "xlsx": extract_xlsx,
}

SUPPORTED_TYPES = list(EXTRACTORS.keys())


def extract_any(file_bytes: bytes, filename: str) -> list[tuple[int, str, str]]:
    ext = filename.rsplit(".", 1)[-1].lower()
    extractor = EXTRACTORS.get(ext)
    if extractor is None:
        raise ValueError(f"صيغة غير مدعومة: .{ext}")
    return extractor(file_bytes)


# ---------- التقطيع ----------

def chunk_sections(sections: list[tuple[int, str, str]]) -> list[tuple[int, str, str]]:
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=CHUNK_SIZE,
        chunk_overlap=CHUNK_OVERLAP,
        separators=["\n\n", "\n", ". ", "، ", " ", ""],
    )
    out = []
    for num, location, text in sections:
        if not text.strip():
            continue
        for chunk in splitter.split_text(text):
            out.append((num, location, chunk))
    return out


# ---------- إدارة المستندات ----------

def file_hash(file_bytes: bytes) -> str:
    return hashlib.md5(file_bytes).hexdigest()[:12]


def document_exists(collection, doc_hash: str) -> bool:
    res = collection.get(where={"doc_hash": doc_hash}, limit=1)
    return len(res["ids"]) > 0

def ingest_file(collection, file_bytes: bytes, filename: str) -> dict:
    doc_hash = file_hash(file_bytes)
    log.info("محاولة رفع: %s (بصمة: %s، حجم: %d بايت)", filename, doc_hash, len(file_bytes))

    if document_exists(collection, doc_hash):
        log.warning("ملف مكرر مرفوض: %s", filename)
        return {"status": "duplicate", "filename": filename, "chunks": 0}

    sections = extract_any(file_bytes, filename)
    chunks = chunk_sections(sections)

    if not chunks:
        log.warning("لا يوجد نص قابل للاستخراج: %s", filename)
        return {"status": "empty", "filename": filename, "chunks": 0}

    collection.add(
        documents=[c[2] for c in chunks],
        metadatas=[
            {
                "source": filename,
                "page": c[0],
                "location": c[1],
                "doc_hash": doc_hash,
            }
            for c in chunks
        ],
        ids=[f"{doc_hash}_{i}" for i in range(len(chunks))],
    )
    log.info("تم رفع %s — %d قطعة من %d قسم", filename, len(chunks), len(sections))
    return {"status": "added", "filename": filename, "chunks": len(chunks)}


def delete_document(collection, doc_hash: str) -> None:
    collection.delete(where={"doc_hash": doc_hash})


def list_documents(collection) -> dict[str, dict]:
    res = collection.get(include=["metadatas"])
    docs = {}
    for meta in res["metadatas"]:
        h = meta.get("doc_hash", "legacy")
        if h not in docs:
            docs[h] = {"filename": meta.get("source", "غير معروف"), "chunks": 0}
        docs[h]["chunks"] += 1
    return docs


# ---------- الاسترجاع والتوليد ----------
def retrieve(collection, question: str) -> list[dict]:
    if collection.count() == 0:
        log.warning("القاعدة فارغة — لا يمكن الاسترجاع")
        return []
    res = collection.query(query_texts=[question], n_results=TOP_K)
    chunks = [
        {"text": d, "meta": m, "distance": dist}
        for d, m, dist in zip(
            res["documents"][0], res["metadatas"][0], res["distances"][0]
        )
    ]
    kept = [c for c in chunks if c["distance"] <= MAX_DISTANCE]
    log.info(
        "استرجاع: %d من %d قطعة اجتازت العتبة | أقرب مسافة: %.3f",
        len(kept), len(chunks), chunks[0]["distance"] if chunks else -1,
    )
    return kept
def build_context(chunks: list[dict]) -> str:
    return "\n\n".join(
        f"[مصدر {i}] (ملف: {c['meta']['source']}، {c['meta'].get('location', '')})\n{c['text']}"
        for i, c in enumerate(chunks, start=1)
    )

def ask_rag(collection, question: str) -> dict:
    start = time.perf_counter()
    log.info("سؤال جديد: %s", question[:100])

    chunks = retrieve(collection, question)

    if not chunks:
        log.info("رُفض السؤال — لا توجد مصادر ذات صلة (%.2f ثانية)", time.perf_counter() - start)
        return {
            "answer": "لا تحتوي المستندات المتاحة على معلومات ذات صلة بهذا السؤال.",
            "sources": [],
        }

    r = httpx.post(
        GROQ_URL,
        headers={"Authorization": f"Bearer {os.getenv('GROQ_API_KEY')}"},
        json={
            "model": MODEL,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": f"السياق:\n{build_context(chunks)}\n\nالسؤال: {question}",
                },
            ],
            "temperature": 0.0,
        },
        timeout=60,
    )

    if r.status_code != 200:
        log.error("فشل استدعاء النموذج | الحالة: %s | الرد: %s", r.status_code, r.text[:200])
        raise RuntimeError(f"LLM error {r.status_code}: {r.text}")

    data = r.json()
    usage = data.get("usage", {})
    log.info(
        "تمت الإجابة في %.2f ثانية | %d مصدر | %d رمز",
        time.perf_counter() - start,
        len(chunks),
        usage.get("total_tokens", 0),
    )

    return {
        "answer": data["choices"][0]["message"]["content"],
        "sources": chunks,
    }