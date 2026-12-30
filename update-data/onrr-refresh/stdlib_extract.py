# Rebuild the ONRR association extract with the same join logic as
# the original ONRR extractor, using only the standard library
# so the scheduled refresh Python (no openpyxl) can run it.
import csv, json, subprocess, sys, zipfile
from xml.etree import ElementTree as ET

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}

def col_index(cell_ref):
    letters = "".join(ch for ch in cell_ref if ch.isalpha())
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch.upper()) - 64)
    return n - 1

def load_shared(z):
    if "xl/sharedStrings.xml" not in z.namelist():
        return []
    root = ET.fromstring(z.read("xl/sharedStrings.xml"))
    out = []
    for si in root.findall("m:si", NS):
        texts = [t.text or "" for t in si.findall(".//m:t", NS)]
        out.append("".join(texts))
    return out

def sheet_rows(path):
    z = zipfile.ZipFile(path)
    shared = load_shared(z)
    root = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
    rows = []
    for row in root.findall("m:sheetData/m:row", NS):
        values = {}
        max_i = -1
        for c in row.findall("m:c", NS):
            ref = c.get("r") or ""
            i = col_index(ref) if ref else max_i + 1
            max_i = max(max_i, i)
            t = c.get("t")
            v = c.find("m:v", NS)
            if t == "s" and v is not None and v.text is not None:
                val = shared[int(v.text)]
            elif t == "inlineStr":
                val = "".join(x.text or "" for x in c.findall(".//m:t", NS))
            elif v is None or v.text is None:
                val = None
            else:
                raw = v.text
                if t == "b":
                    val = raw == "1"
                elif t in ("str", "e"):
                    val = raw
                else:
                    try:
                        num = float(raw)
                        val = int(num) if num.is_integer() else num
                    except ValueError:
                        val = raw
            values[i] = val
        if max_i < 0:
            rows.append(tuple())
        else:
            rows.append(tuple(values.get(i) for i in range(max_i + 1)))
    return rows

def cell(row, i):
    return row[i] if i < len(row) else None

def build(src, datadir, out, node):
    lease_bridge = {}
    for r in sheet_rows(src + "/ALwState.xlsx")[6:]:
        if r and cell(r, 2) and cell(r, 3):
            lease_bridge[str(cell(r, 2)).strip().upper()] = str(cell(r, 3)).strip().upper()

    ag_bridge = {}
    for r in sheet_rows(src + "/saaname.xlsx")[8:]:
        if r and cell(r, 3):
            mlrs = str(cell(r, 3)).strip().upper()
            for v in (cell(r, 1), cell(r, 2)):
                if v:
                    ag_bridge[str(v).strip().upper()] = mlrs

    js = subprocess.run([node, "-e", r'''
const fs=require("fs"); global.window={};
eval(fs.readFileSync(process.argv[1],"utf8")); eval(fs.readFileSync(process.argv[2],"utf8")); eval(fs.readFileSync(process.argv[3],"utf8"));
const grab=o=>(o.features||o).map(x=>x.properties.nr);
console.log(JSON.stringify({agreements:grab(window.NM_AGREEMENTS), participating:grab(window.NM_PARTICIPATING), leases:grab(window.NM_LEASES)}));
''', datadir + "/agreements.js", datadir + "/participating.js", datadir + "/leases.js"], capture_output=True, text=True)
    if js.returncode != 0:
        raise RuntimeError("node failed: " + (js.stderr or "")[:400])
    m = json.loads(js.stdout)
    ag, pa, ls = set(m["agreements"]), set(m["participating"]), set(m["leases"])

    def norm(s):
        return (s or "").strip().upper()

    rows = []
    with open(src + "/XREF.txt", newline="", encoding="utf-8", errors="replace") as f:
        for r in csv.DictReader(f, delimiter="|"):
            cn, aan = norm(r["Contract Number"]), norm(r["Agreement Agency Number"])
            key = None
            for cand in (cn, aan, ag_bridge.get(cn, ""), ag_bridge.get(aan, "")):
                if cand in ag or cand in pa:
                    key = cand
                    break
            if not key:
                continue
            lag = norm(r["Lease Agency Number"])
            mlrs_lease = lag if lag in ls else lease_bridge.get(lag, "")
            rows.append({
                "agreement": key,
                "kind": "PA" if key in pa else "AGREEMENT",
                "onrr_agreement_nbr": norm(r["Contract Number"]),
                "agreement_agency_nbr": aan,
                "onrr_lease_nbr": norm(r["Related Con Nbr"]),
                "contract_name": r["Contract Name"],
                "contract_type": r["Contract Type"],
                "pa_form_name": r["PA/Form Name"],
                "subdivision": r["Subdivision Number"],
                "lease_agency": lag,
                "lease_mlrs": mlrs_lease,
                "lease_in_map": mlrs_lease in ls,
                "area_pct": r["Area Percentage"],
                "area_amount": r["Area Amount"],
                "status": r["Status"],
                "eff_date": r["Con XRef Eff Date"],
            })
    if not rows:
        raise RuntimeError("extract produced no rows")
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    print("rows:", len(rows))
    return len(rows)

if __name__ == "__main__":
    build(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4])
