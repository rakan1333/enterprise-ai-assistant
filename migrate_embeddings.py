"""نقل قاعدة المتجهات المحلية إلى تضمين ONNX — يُشغَّل مرة واحدة.

    python migrate_embeddings.py --check   # يقارن القديم بالجديد (يحتاج sentence-transformers)
    python migrate_embeddings.py           # يعيد تضمين كل المقاطع المخزّنة

لا يحتاج الملفات الأصلية: النصوص والبيانات الوصفية محفوظة داخل chroma.
قبل أي حذف تُنسخ القاعدة كاملة إلى vectorstore.bak-<وقت>.
"""

import argparse
import shutil
import sys
from datetime import datetime
from pathlib import Path

import chromadb
import numpy as np

import rag_engine as engine

BATCH = 64


def _read_all(col) -> dict:
    data = col.get(include=["documents", "metadatas"])
    return {"ids": data["ids"], "documents": data["documents"], "metadatas": data["metadatas"]}


def _old_collection(client):
    # بدون دالة تضمين: القراءة لا تحتاج تضمين، فلا يُحمَّل النموذج القديم
    return client.get_collection(engine.COLLECTION_NAME)


def check(sample: int) -> int:
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError:
        print("sentence-transformers غير مثبّت — المقارنة تحتاجه.")
        return 1
    client = chromadb.PersistentClient(path=engine.VECTORSTORE_PATH)
    docs = _read_all(_old_collection(client))["documents"][:sample]
    docs = docs or ["ما شروط العمل عن بعد؟", "كم يوماً الإجازة السنوية؟"]
    old = SentenceTransformer(engine.EMBED_MODEL).encode(docs, normalize_embeddings=True)
    new = np.array(engine.embedding_function()(docs))
    cos = (old * new).sum(axis=1)
    print(f"مقاطع: {len(docs)}  أدنى تشابه: {cos.min():.4f}  متوسط: {cos.mean():.4f}")
    print("ممتاز" if cos.min() > 0.98 else "انتبه: الفرق أكبر من المتوقع — شغّل eval_retrieval.py بعد النقل")
    return 0


def migrate() -> int:
    store = Path(engine.VECTORSTORE_PATH)
    if not store.exists():
        print("لا توجد قاعدة متجهات — لا شيء لنقله.")
        return 0

    client = chromadb.PersistentClient(path=str(store))
    names = [c.name if hasattr(c, "name") else c for c in client.list_collections()]
    if engine.COLLECTION_NAME not in names:
        print("المجموعة غير موجودة — لا شيء لنقله.")
        return 0

    data = _read_all(_old_collection(client))
    n = len(data["ids"])
    print(f"مقاطع للنقل: {n}")

    backup = store.with_name(f"{store.name}.bak-{datetime.now():%Y%m%d-%H%M%S}")
    del client
    shutil.copytree(store, backup)
    print(f"نسخة احتياطية: {backup}")

    client = chromadb.PersistentClient(path=str(store))
    client.delete_collection(engine.COLLECTION_NAME)
    col = client.create_collection(
        engine.COLLECTION_NAME,
        embedding_function=engine.embedding_function(),
        metadata={"hnsw:space": "cosine"},
    )
    for i in range(0, n, BATCH):
        col.add(
            ids=data["ids"][i:i + BATCH],
            documents=data["documents"][i:i + BATCH],
            metadatas=data["metadatas"][i:i + BATCH],
        )
        print(f"  {min(i + BATCH, n)}/{n}")

    assert col.count() == n, "عدد المقاطع بعد النقل لا يطابق"
    print("تم. جرّب: python eval_retrieval.py")
    return 0


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--check", action="store_true")
    p.add_argument("--sample", type=int, default=50)
    a = p.parse_args()
    sys.exit(check(a.sample) if a.check else migrate())
