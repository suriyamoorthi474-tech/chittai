"""Adds the Purchase / Sales switch to index.html.

Usage (same folder as index.html):   python patch_index.py
A copy of the old file is saved as index.html.bak. If any text is not found, nothing is changed.
"""
import shutil
import sys

PATH = "index.html"
src = open(PATH, encoding="utf-8").read()
EDITS = []


def edit(old, new, count=1):
    EDITS.append((old, new, count))


# ---------- HTML ----------
edit('<button data-view="dash" class="on">📊 Dashboard</button>',
     '<select id="kind" style="margin:0 0 10px;padding:9px;border-radius:8px;border:0;font:inherit">'
     '<option value="purchase">🛒 Purchase</option><option value="sales">💼 Sales</option></select>\n'
     '      <button data-view="dash" class="on">📊 Dashboard</button>')
edit('<button data-view="recon">', '<button data-view="recon" id="navRecon">')
edit('<a href="/payables">💳 Payables</a>', '<a href="/payables" id="navPay">💳 Payables</a>')
edit('<a class="btn primary" href="/api/excel">', '<a class="btn primary" id="xlsLink" href="/api/excel">')
edit('<div><small>Total GST</small><b id="kGst"></b></div>',
     '<div><small id="kGstL">Total GST</small><b id="kGst"></b></div>')
edit('<div><small>Average bill</small><b id="kAvg"></b></div></div>',
     '<div><small>Average bill</small><b id="kAvg"></b></div></div>\n'
     '          <div class="card kpi"><div class="ic" style="background:#dcfce7">⚖️</div>'
     '<div><small>Net GST payable (sales − purchase)</small><b id="kNet"></b></div></div>')
edit('<h3>Tally purchase vouchers (XML)</h3>', '<h3 id="tallyTitle">Tally purchase vouchers (XML)</h3>')
edit('<label>Purchase ledger<input id="tPur" value="Purchase"></label>',
     '<label><span id="tPurL">Purchase ledger</span><input id="tPur" value="Purchase"></label>')

# ---------- JS ----------
edit('const $ = id => document.getElementById(id);',
     'const $ = id => document.getElementById(id);\n'
     'let KIND = "purchase";\n'
     'try { KIND = localStorage.getItem("kind") === "sales" ? "sales" : "purchase"; } catch (e) {}')
edit('const d = await api("/api/bills");', 'const d = await api("/api/bills?kind=" + KIND);', count=2)
edit('.map(r => ({...r.fields, items: r.items}));', '.map(r => ({...r.fields, items: r.items, kind: KIND}));')
edit('form.append("lang", $("lang").value);', 'form.append("lang", $("lang").value);\n    form.append("kind", KIND);')
edit('const mark = () => input.classList.toggle("warn", !OPTIONAL.has(k) && !input.value.trim());',
     'const mark = () => input.classList.toggle("warn", !(OPTIONAL.has(k) || (KIND === "sales" && k === "gstin")) && !input.value.trim());')
edit('const res = await fetch("/api/tally?" + p);', 'p.set("kind", KIND);\n    const res = await fetch("/api/tally?" + p);')
edit('a.download = "tally_purchase_vouchers.xml";', 'a.download = "tally_" + KIND + "_vouchers.xml";')
edit('ALL = d.rows;', 'ALL = d.rows;\n    loadNet();')

edit('show(["read","saved","recon","items"].includes(location.hash.slice(1)) ? location.hash.slice(1) : "dash");',
     '''/* ---------- purchase / sales switch ---------- */
async function loadNet() {
  try { $("kNet").textContent = money((await api("/api/gst-net")).net_payable); } catch (e) {}
}
function applyKind() {
  const s = KIND === "sales";
  $("kind").value = KIND;
  $("navPay").href = "/payables?kind=" + KIND;
  $("navPay").textContent = s ? "💳 Receivables" : "💳 Payables";
  $("xlsLink").href = "/api/excel?kind=" + KIND;
  $("navRecon").hidden = s;  // GSTR-2B is for purchases only
  $("kGstL").textContent = s ? "Output GST" : "Total GST";
  $("tallyTitle").textContent = s ? "Tally sales vouchers (XML)" : "Tally purchase vouchers (XML)";
  $("tPurL").textContent = s ? "Sales ledger" : "Purchase ledger";
  $("tPur").value = s ? "Sales" : "Purchase";
  ["Cgst", "Sgst", "Igst"].forEach(t => $("t" + t).value = (s ? "Output " : "Input ") + t.toUpperCase());
}
$("kind").onchange = () => {
  KIND = $("kind").value;
  try { localStorage.setItem("kind", KIND); } catch (e) {}
  applyKind();
  $("editBody").replaceChildren();  // rows read under the other kind
  $("checkCard").hidden = true;
  const cur = document.querySelector(".side nav button.on").dataset.view;
  show(cur === "recon" && KIND === "sales" ? "dash" : cur);
};
applyKind();
show(["read","saved","recon","items"].includes(location.hash.slice(1)) ? location.hash.slice(1) : "dash");''')

out = src
for old, new, count in EDITS:
    found = out.count(old)
    if found != count:
        sys.exit(f"STOPPED, nothing changed. Expected {count} match(es) but found {found} for:\n  {old[:90]}")
    out = out.replace(old, new)

shutil.copy(PATH, PATH + ".bak")
open(PATH, "w", encoding="utf-8").write(out)
print(f"Done. {len(EDITS)} changes applied. Old file saved as {PATH}.bak")