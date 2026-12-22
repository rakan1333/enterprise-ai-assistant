# النشر على Railway

خدمة واحدة: FastAPI تقدّم الواجهة على `/` والـ API معاً، فالرابط واحد للجميع.
كل البيانات في قرص دائم على `/data`.

## 1) قبل النشر (على جهازك، مرة واحدة)

```
python migrate_embeddings.py --check
python migrate_embeddings.py
python eval_retrieval.py
pytest
```

الأول يقارن النموذج القديم بالجديد، والثاني ينقل قاعدة المتجهات (مع نسخة احتياطية)،
والثالث يتأكد أن جودة البحث ما تغيّرت.

## 2) إنشاء الخدمة

1. railway.com ← New Project ← Deploy from GitHub ← اختر المستودع.
2. أضف Volume للخدمة ومساره: `/data`
3. Variables:

| المتغير | القيمة |
|---|---|
| `APP_ENV` | `production` |
| `AUTH_SECRET` | ولّده جديداً: `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `GROQ_API_KEY` | مفتاحك |
| `LLM_MODEL` | `openai/gpt-oss-120b` |
| `ADMIN_USERNAME` | اسم دخولك |
| `ADMIN_PASSWORD` | 12 محرفاً أو أكثر |
| `ADMIN_NAME` | اسمك |
| `EMBED_WARMUP` | `1` |

4. Settings ← Networking ← Generate Domain.
5. Usage Limits: حد أعلى للفاتورة (مثلاً 10 دولار).

## 3) بعد أول تشغيل

1. ادخل من الرابط بحساب المسؤول، ثم **احذف `ADMIN_PASSWORD`** من Variables.
2. المواقع: أضف موقع العمل ونصف القطر.
3. المعرفة: ارفع المستندات.
4. الموظفون ← موظف جديد: يُنشأ السجل والحساب معاً. سلّم كل موظف بياناته بنفسك.
5. الإعدادات ← نسخة احتياطية: نزّلها أسبوعياً واحفظها عندك.

## تنبيهات

- لا ترفع `.env` ولا `.auth_secret` ولا `*.db`.
- الحضور يسجّل الموقع: أبلغ الموظفين بذلك كتابياً (نظام حماية البيانات الشخصية).
- السجل للمتابعة لا للإثبات: لا يُعتمد عليه وحده في الرواتب أو الجزاءات.
- عامل واحد فقط (`--workers 1`) ونسخة واحدة: SQLite وحدود المعدل في الذاكرة.
