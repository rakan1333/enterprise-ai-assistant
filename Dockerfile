# صورة الخدمة: FastAPI + الواجهة + نموذج البحث (ONNX). بلا torch.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/opt/hf

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

# النموذج داخل الصورة: لا تنزيل عند كل إقلاع، ولا اعتماد على Hugging Face وقت التشغيل.
# التحميل هنا يتحقق أيضاً أن الملف يعمل قبل النشر.
RUN python -c "import rag_engine as r; f = r.embedding_function(); print(len(f(['اختبار'])[0]))"
ENV HF_HUB_OFFLINE=1

# كل الحالة (قاعدة البيانات، المتجهات، السجلات) نسبية لمجلد التشغيل،
# فنشغّل من القرص الدائم /data. وعامل واحد: SQLite وحدود المعدل في الذاكرة.
ENV DATA_DIR=/data
CMD mkdir -p "$DATA_DIR" && cd "$DATA_DIR" && \
    exec uvicorn --app-dir /app api:app --host 0.0.0.0 --port "${PORT:-8000}" \
         --workers 1 --proxy-headers --forwarded-allow-ips="*"
