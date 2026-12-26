"""One look for every page, on laptop and phone. To go back to the old look, remove init_theme(app) from app.py."""
import re

CSS = """<style id="theme">
:root:root{color-scheme:light;--bg:#f4f5fa;--card:#fff;--line:#e3e6f0;--ink:#171c33;--text:#171c33;--muted:#626a85;
 --brand:#3d4ed0;--brand2:#5b6be6;--brand-d:#171c33;--mark:#ffb629;--ok-bg:#dcfce7;--ok:#166534;--bad-bg:#fee2e2;--bad:#991b1b;
 --warn-bg:#fef3c7;--warn-ink:#92400e;--head:"Segoe UI",system-ui,-apple-system,Roboto,sans-serif}
html body{background:var(--bg);color:var(--ink);font-family:"Segoe UI",system-ui,-apple-system,Roboto,sans-serif}
html body .card,html body .box,html body .stat,html body .todo,html body dl,html body .steps li{border:1px solid var(--line);border-radius:14px;box-shadow:0 2px 10px rgba(23,28,51,.05);min-width:0}
html body button,html body .btn{border-radius:10px}
html body input:not([type=checkbox]),html body select,html body textarea{border-radius:10px}
html body .primary{box-shadow:none}
html body button:hover:not(.primary):not(.scan):not([data-view]):not([data-go]),html body .btn:hover{filter:brightness(.96)}
html body .btn:hover,html body .drop,html body tbody tr:hover,html body .tile:hover{background:#eef0fc}
html body .drop{border-radius:14px}
html body .kpis{-webkit-mask:none;mask:none}

/* bar with the user's name and Logout */
html body>div:first-child:not(.app):not(main){background:var(--brand-d)!important;gap:6px 14px!important;padding:8px 14px!important}
html body>div:first-child:not(.app) button{background:#ffffff1f;color:#fff;border:0;padding:6px 12px;width:auto}

/* menu */
html body .side{background:#232a4a;border-bottom:0}
html body .side nav button,html body .side nav a{background:transparent;border-radius:10px;color:#dfe3f7;transform:none}
html body .side nav button:hover,html body .side nav a:hover{background:#ffffff1f}
html body .side nav .on{background:var(--brand);color:#fff}
html body .side nav select{background:#fff;color:var(--ink)}
@media (min-width:900px){
 html body .app{display:grid;grid-template-columns:220px minmax(0,1fr);align-items:start;min-height:100vh}
 html body .side{position:sticky;top:0;height:100vh;overflow-y:auto;flex-direction:column;flex-wrap:nowrap;align-items:stretch;gap:12px;padding:18px 12px}
 html body .side nav{flex:none;flex-direction:column;flex-wrap:nowrap;align-items:stretch;gap:3px}
 html body .side nav button,html body .side nav a{text-align:left;padding:10px 12px}
 html body .side nav select{margin:0 0 8px}
 html body .content{width:100%}
}

/* home screen */
html body #v-home{background:linear-gradient(150deg,#3d4ed0,#232a4a);border-radius:18px}
html body .scan{box-shadow:0 6px 0 #c98a0c;border-radius:16px}
html body .tile{border-radius:14px}

/* login page */
html body .top .hero p{color:#e0e4ff}
html body header.top:has(.hero){background:linear-gradient(150deg,#3d4ed0,#232a4a)}

/* expenses page */
html body #add,html body #xl{background:var(--brand)}
html body main>p>a{color:var(--brand)}
html body .chips span{background:#eef0fc;border-color:var(--line)}

/* totals as separate boxes */
html body .kpis{background:transparent;border:0;padding:0;gap:10px}
html body .kpis .kpi{background:#fff;border:1px solid var(--line);border-radius:14px;padding:14px 18px}

@media (max-width:899px){
 html body .side nav{flex-wrap:wrap;overflow:visible}
 html body .side nav button,html body .side nav a{background:#ffffff14;padding:8px 11px;font-size:14px}
 html body .side nav .on{background:var(--brand)}
}
@media (max-width:760px){
 html body input,html body select,html body textarea{font-size:16px}
 html body .content,html body main{padding-left:12px;padding-right:12px;min-width:0}
 html body .side{padding:12px}
 html body .create{grid-template-columns:minmax(0,1fr)}
 html body .create input,html body .create select{width:100%;min-width:0}
 html body #tabbar{box-shadow:0 -4px 14px rgba(23,28,51,.08)}
 html body #tabbar button,html body #tabbar a{border-radius:0}
 html body #moreSheet{background:rgba(23,28,51,.6)}
}
</style>"""


def add_theme(html):
    m = re.search(r"</head>|<body[^>]*>", html, re.I)  # after the page's own styles
    return html[:m.start()] + CSS + html[m.start():] if m else html + CSS


def init_theme(app):
    @app.after_request
    def themed(resp):
        if resp.mimetype == "text/html" and not resp.direct_passthrough:
            resp.set_data(add_theme(resp.get_data(as_text=True)))
        return resp
