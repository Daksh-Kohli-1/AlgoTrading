"""All styling lives here: backgrounds, headings, buttons, mobile layout, login page."""
from urllib.parse import quote
import streamlit as st

GREY, GREEN, RED, BLUE = "#64748b", "#16a34a", "#dc2626", "#1d4ed8"


def svg(body, w, h):
    text = f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">{body}</svg>'
    return f'url("data:image/svg+xml,{quote(text)}")'


def line(colour, points="5,90 45,65 80,78 120,40 160,55 215,10"):
    return svg(f'<polyline points="{points}" fill="none" stroke="{colour}" stroke-width="4"/>', 220, 100)


def candles(up, down):
    body = ""
    for i, (y, h, c) in enumerate([(60, 30, up), (45, 25, up), (50, 30, down), (30, 35, up),
                                   (40, 20, down), (15, 35, up)]):
        x = 10 + i * 32
        body += (f'<path d="M{x + 8} {y - 10}V{y + h + 10}" stroke="{c}" stroke-width="2"/>'
                 f'<rect x="{x}" y="{y}" width="16" height="{h}" fill="{c}"/>')
    return svg(body, 200, 110)


def pie(a, b, c):
    ring = 'cx="60" cy="60" r="40" fill="none" stroke-width="26" pathLength="100"'
    return svg(f'<circle {ring} stroke="{a}" stroke-dasharray="55 45"/>'
               f'<circle {ring} stroke="{b}" stroke-dasharray="30 70" stroke-dashoffset="-55"/>'
               f'<circle {ring} stroke="{c}" stroke-dasharray="15 85" stroke-dashoffset="-85"/>', 120, 120)


def bars(up, down):
    body = "".join(f'<rect x="{10 + i * 30}" y="{100 - h}" width="20" height="{h}" fill="{c}"/>'
                   for i, (h, c) in enumerate([(40, up), (65, up), (30, down), (80, up), (50, down)]))
    return svg(body, 160, 100)


BASE = f"""
.stApp{{background-color:#fff}}
[data-testid="stHeader"]{{background:transparent}}
h1,h2,h3{{color:{BLUE}!important}}
h1,h2,h3{{border-bottom:2px solid #bfdbfe;padding-bottom:.35rem!important;margin-bottom:.6rem}}
.stButton button,.stDownloadButton button{{font-weight:700;border:1px solid #93b4e8;border-radius:10px;
 background:#fff;box-shadow:0 4px 10px rgba(30,64,175,.22);transition:transform .1s,box-shadow .1s}}
.stButton button p,.stDownloadButton button p{{font-weight:700}}
.stButton button:hover,.stDownloadButton button:hover{{background:#dbeafe;color:#0b3d91;transform:translateY(-1px)}}
.stButton button:active{{transform:translateY(2px);box-shadow:0 1px 3px rgba(30,64,175,.3)}}
.stButton button[kind="primary"]{{background:{BLUE};color:#fff;border-color:{BLUE}}}
.stButton button[kind="primary"]:hover{{background:#0b3d91;color:#fff}}
.stButton button:disabled{{box-shadow:none;opacity:.55}}
[data-testid="stSidebar"]{{background:#eff6ff}}
[data-testid="stMetric"]{{background:rgba(255,255,255,.92);border:1px solid #cfe0f5;border-radius:10px;
 padding:12px;box-shadow:0 3px 8px rgba(30,64,175,.10)}}
@media(max-width:640px){{
 .block-container{{padding:3.2rem .8rem 2rem!important}}
 h1{{font-size:1.6rem!important}} h2,h3{{font-size:1.2rem!important}}
 .stButton button,.stDownloadButton button{{width:100%;min-height:44px}}
 [data-testid="stMetricValue"]{{font-size:1.3rem}}
}}
"""


def app_style():
    """White page with still, faint grey charts."""
    images = ",".join([line(GREY), pie(GREY, "#94a3b8", "#cbd5e1"), candles(GREY, "#cbd5e1"), bars(GREY, "#cbd5e1")])
    st.markdown(f"""<style>{BASE}
.stApp::before{{content:"";position:fixed;inset:0;pointer-events:none;opacity:.11;background-repeat:no-repeat;
 background-image:{images};background-position:96% 12%,4% 88%,92% 90%,50% 55%;
 background-size:min(320px,50vw),min(190px,32vw),min(300px,45vw),min(240px,40vw)}}
</style>""", unsafe_allow_html=True)


def login_screen():
    """Floating coloured charts behind a centred heading and branding."""
    items = [  # image, left %, top %, width px, seconds
        (line(GREEN), 4, 8, 260, 9), (pie(BLUE, GREEN, RED), 78, 7, 150, 11),
        (candles(GREEN, RED), 72, 68, 250, 10), (bars(GREEN, RED), 7, 72, 200, 12),
        (line(RED, "5,15 45,40 80,30 120,65 160,55 215,92"), 70, 40, 220, 13),
        (pie(GREEN, RED, "#f59e0b"), 10, 40, 110, 8)]
    css, divs = "", ""
    for i, (image, x, y, w, sec) in enumerate(items):
        css += (f".f{i}{{left:{x}%;top:{y}%;width:min({w}px,34vw);height:min({w // 2 + 40}px,22vh);"
                f"background-image:{image};animation-duration:{sec}s}}")
        divs += f'<div class="float f{i}"></div>'
    st.markdown(f"""<style>{BASE}
.float{{position:fixed;background-repeat:no-repeat;background-size:contain;opacity:.3;pointer-events:none;
 animation:drift ease-in-out infinite alternate}}
@keyframes drift{{from{{transform:translateY(-14px)}}to{{transform:translateY(18px)}}}}
@media(prefers-reduced-motion:reduce){{.float{{animation:none}}}}
{css}
.block-container{{max-width:460px!important;margin:auto;padding-top:22vh!important;position:relative;z-index:1}}
.brand{{text-align:center;margin-bottom:1rem}}
.brand .title{{font-size:clamp(1.8rem,8vw,2.6rem);font-weight:800;color:{BLUE};line-height:1.2}}
.brand .tag{{color:{GREY};margin:.4rem 0}}
.brand .by{{font-weight:700;color:#0f172a;border-top:2px solid #bfdbfe;padding-top:.7rem;margin-top:.8rem}}
</style>{divs}
<div class="brand"><div class="title">Trading dashboard</div>
<div class="tag">Gap scanner, live charts and trade records</div>
<div class="by">Made by Daksh Kohli</div></div>""", unsafe_allow_html=True)