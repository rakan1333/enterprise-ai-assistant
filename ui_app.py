"""غلاف Streamlit يقدّم ui.html.

وظيفته واحدة: عرض الصفحة بكامل ارتفاع النافذة مع تمرير يعمل.
كل المنطق في الواجهة، ولا شيء هنا سوى التقديم.

التمرير سبب وجود هذا الملف بصيغته الحالية. components.html يضع
الصفحة في إطار بارتفاع ثابت، وبذلك مشكلتان لا واحدة:

  1. scrolling=False افتراضاً، فيُقصّ ما تجاوز الارتفاع بلا شريط
     تمرير ولا رسالة.
  2. وحدات svh داخل الإطار تقاس بارتفاع الإطار لا بارتفاع
     النافذة. فإطار ارتفاعه 2000 بكسل يجعل الشريط الجانبي
     2000 بكسل أيضاً، ويبطل التثبيت اللاصق.

فالعلاج: إطار بارتفاع النافذة تماماً (100dvh بـ CSS)، وتمرير
مفعّل داخله. عندها تطابق svh ما ينبغي، وتتصرّف الصفحة كأنها
في تبويب مستقلّ.
"""

import pathlib

import streamlit as st
import streamlit.components.v1 as components

HERE = pathlib.Path(__file__).parent

# الاسم المعتمد أولاً، ثم أسماء بديلة شاعت أثناء التطوير —
# أرخص من رسالة خطأ لمن نسي إعادة التسمية.
CANDIDATES = ("ui.html", "ui_v2.html", "ui_L4.html")


def find_page() -> pathlib.Path | None:
    for name in CANDIDATES:
        p = HERE / name
        if p.exists():
            return p
    return None


def api_base() -> str:
    """عنوان الـ API.

    على نفس الجهاز هو المنفذ 8000. وعند النشر تصير الواجهة والـ API
    على أصل واحد، فتُضبط القيمة إلى نصّ فارغ في secrets.toml:

        API_BASE = ""
    """
    try:
        value = st.secrets["API_BASE"]
    except Exception:
        return "http://localhost:8000"
    return "" if value is None else str(value)


st.set_page_config(
    page_title="مساحة العمل",
    page_icon="◉",
    layout="wide",
    initial_sidebar_state="collapsed",
)

# إخفاء هيكل Streamlit وتثبيت الإطار على ارتفاع النافذة.
# !important لازم: أنماط Streamlit تأتي بعد هذي في ترتيب الصفحة.
st.markdown(
    """
    <style>
      header[data-testid="stHeader"] { display: none; }
      #MainMenu, footer { display: none; }

      [data-testid="stAppViewContainer"] > .main { padding: 0 !important; }
      .block-container {
        padding: 0 !important;
        margin: 0 !important;
        max-width: 100% !important;
      }
      [data-testid="stVerticalBlock"] { gap: 0 !important; }
      [data-testid="stElementContainer"] { margin: 0 !important; }

      /* الغلاف والإطار معاً بارتفاع النافذة.
         الغلاف وحده كان الخلل: Streamlit يعطيه الارتفاع الممرَّر
         إلى components.html ويقصّ ما تجاوزه. فإطارٌ بـ 100dvh
         داخل غلافٍ بـ 900 بكسل يعني أن الفارق يُقصّ، ولا يُمرَّر
         أيضاً لأن المستند يطابق الإطار تماماً فلا شيء يفيض.
         قياساً: نافذة 1100 وغلاف 900 ← 200 بكسل لا تُرى أبداً. */
      [data-testid="stIFrame"],
      [data-testid="stCustomComponentV1"],
      .element-container:has(> iframe),
      [data-testid="stElementContainer"]:has(iframe) {
        height: 100dvh !important;
        max-height: 100dvh !important;
        overflow: hidden !important;
      }

      iframe[title="streamlit.components.v1.html"],
      iframe[title="streamlit.components.v1.iframe"],
      [data-testid="stIFrame"] iframe,
      [data-testid="stCustomComponentV1"] iframe {
        height: 100% !important;
        min-height: 100% !important;
        width: 100% !important;
        display: block;
        border: 0;
      }

      html, body { overflow: hidden; }
    </style>
    """,
    unsafe_allow_html=True,
)

page_file = find_page()
if page_file is None:
    st.error(
        "لم يُعثر على ملف الواجهة بجانب هذا الملف. "
        "المتوقّع أحد: " + "، ".join(CANDIDATES)
    )
    st.stop()

page = page_file.read_text(encoding="utf-8")

# حقن عنوان الـ API قبل أول سكربت في الصفحة. الواجهة تقرأ
# window.API_BASE، ونصّ فارغ يعني "نفس الأصل" لا "غير مضبوط" —
# ولذلك تفحصه الواجهة بـ !== undefined لا بـ ||.
page = page.replace(
    "<body>",
    "<body>\n<script>window.API_BASE = " + repr(api_base()) + ";</script>",
    1,
)

# الارتفاع هنا قيمة أوّلية يدهسها CSS أعلاه؛ و scrolling=True هو
# ما يسمح للإطار بشريط تمرير خاصّ به.
components.html(page, height=900, scrolling=True)
