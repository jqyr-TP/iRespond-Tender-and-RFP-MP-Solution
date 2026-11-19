#!/usr/bin/env python3
"""
iRespond preprocessing prototype.

Turns each tender folder (many files: cover letter, instructions, annexes, forms,
spreadsheets...) into ONE master Markdown file plus a manifest, so the extraction
step can read a whole tender in a single place and cite file + page for every fact.

Usage:
    python preprocess_tenders.py "<folder with one sub-folder per tender>" "<output folder>"

Needs: poppler-utils (pdftotext, pdfinfo), openpyxl, and LibreOffice (only for legacy .doc).
For .docx it calls the `extract-text` helper if present, otherwise falls back to pandoc.
"""
import csv, json, os, re, shutil, subprocess, sys, tempfile
from collections import Counter

# ---------- 1. document roles (used for ordering and for routing extraction later) ----------
ROLE_RULES = [  # first match wins
    ("cover",        r"cover(ing)?[ _-]*letter|covering"),
    ("qna",          r"q\s*n\s*a|clarification|addend|amendment|corrigend"),
    ("evaluation",   r"evaluation"),
    ("instructions", r"instruction|submission information|guidelines? for (tender|quot)|pre ?q"),
    ("form",         r"form of tender|particulars? of tenderer|tenderer information|statement of (compliance|conformance)|"
                     r"documents for quotation|templates? for annex|track record|reference sites|personnel|"
                     r"list of establishments|peak periods|liquidated damages"),
    ("price",        r"price|schedule of (rates|breakdown)|breakdown cost|preambles"),
    ("legal",        r"conditions? of (contract|quotation)|\bcoc\b|pcoc|egurant|sustainability goals"),
    ("requirements", r"requirement|specification|scope of services|scope|general req|functional|technical|"
                     r"cyber|design and operations|master content|\bapp(endix)?\b|appendices|annex"),
]
ROLE_ORDER = ["cover", "instructions", "evaluation", "requirements", "form", "price", "legal", "qna", "other", "combined"]


def classify(fname):
    n = re.sub(r"[_\-.()]+", " ", fname.lower())      # "COC_Good_Services" -> "coc good services"
    for role, pat in ROLE_RULES:
        if re.search(pat, n):
            return role
    return "other"


def natural_key(s):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


# ---------- 2. file -> list of (page_no or None, text) ----------
def read_pdf(path):
    out = subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    pages = out.split("\f")
    if pages and not pages[-1].strip():
        pages = pages[:-1]
    return [(i + 1, p) for i, p in enumerate(pages)]


def read_docx(path):
    txt = ""
    if shutil.which("extract-text"):
        txt = subprocess.run(["extract-text", path], capture_output=True, text=True,
                             encoding="utf-8", errors="replace").stdout
    elif shutil.which("pandoc"):
        txt = subprocess.run(["pandoc", "-t", "gfm", "--wrap=none", path], capture_output=True, text=True,
                             encoding="utf-8", errors="replace").stdout
    else:                                            # pip install python-docx
        import docx
        d = docx.Document(path)
        lines = [p.text for p in d.paragraphs]
        for t in d.tables:
            for row in t.rows:
                lines.append("| " + " | ".join(c.text.replace("\n", " ").strip() for c in row.cells) + " |")
        txt = "\n".join(lines)
    return [(None, txt)]          # Word has no fixed pages; see "page numbers" note in the guide


def find_soffice():
    for c in (shutil.which("soffice"), shutil.which("libreoffice"),
              r"C:\Program Files\LibreOffice\program\soffice.exe",
              r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"):
        if c and os.path.exists(c):
            return c
    return None


def read_doc(path):
    """Legacy .doc -> .docx via LibreOffice, then read as .docx."""
    soffice = find_soffice()
    if not soffice:
        print(f"  ! LibreOffice not found, skipping legacy .doc file: {os.path.basename(path)}")
        return [(None, "")]
    tmp = tempfile.mkdtemp()
    subprocess.run([soffice, "--headless", "--convert-to", "docx", "--outdir", tmp, path], capture_output=True)
    for f in os.listdir(tmp):
        if f.endswith(".docx"):
            return read_docx(os.path.join(tmp, f))
    return [(None, "")]


def fmt_cell(v):
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.10g}"        # 1.1000000000000001 -> 1.1  (still check clause numbers like 1.10!)
    return str(v).replace("\n", " ").replace("|", "/").strip()


def read_xlsx(path):
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    pages = []
    for ws in wb.worksheets:
        lines = [f"### Sheet: {ws.title}"]
        for row in ws.iter_rows(values_only=True):
            cells = [fmt_cell(c) for c in row]
            if any(cells):
                lines.append("| " + " | ".join(cells).rstrip(" |") + " |")
        pages.append((None, "\n".join(lines)))
    return pages


READERS = {".pdf": read_pdf, ".docx": read_docx, ".doc": read_doc, ".xlsx": read_xlsx}


# ---------- 3. cleaning ----------
NOISE = re.compile(r"^\s*(page\s*\d+(\s*of\s*\d+)?|\d+\s*/\s*\d+|official\s*\((open|closed)\)|non-?sensitive)\s*$", re.I)


def clean_pages(pages):
    """Drop running headers/footers (lines repeated on many pages), page numbers, extra blank lines."""
    n = len(pages)
    norm = lambda l: re.sub(r"\d+", "#", re.sub(r"\s+", " ", l.strip().lower()))
    counts = Counter()
    for _, t in pages:
        for l in {norm(x) for x in t.splitlines() if x.strip()}:
            counts[l] += 1
    cleaned = []
    for pno, t in pages:
        keep = []
        for l in t.splitlines():
            s = l.strip()
            if not s:
                keep.append("")
                continue
            if NOISE.match(s):
                continue
            if n >= 4 and len(s) < 120 and counts[norm(l)] >= max(3, 0.5 * n) and "|" not in s:
                continue                      # repeated on at least half the pages => header/footer
            keep.append(re.sub(r"[ \t]{2,}", "  ", l.rstrip()))
        txt = re.sub(r"\n{3,}", "\n\n", "\n".join(keep)).strip()
        txt = re.sub(r"(\w)-\n(\w)", r"\1\2", txt)         # de-hyphenate line-end splits
        cleaned.append((pno, txt))
    return cleaned


# ---------- 4. annex / appendix cross-reference check ----------
REF = re.compile(r"\b(Annex|Appendix|Schedule)\s+([A-Z]{1,2}|\d{1,2}[A-Z]?|[IVX]{1,4})\b|\bPart\s+(\d[A-E]?)\b")


def find_refs(text):
    refs = set()
    for m in REF.finditer(text):
        refs.add(f"{m.group(1)} {m.group(2)}" if m.group(1) else f"Part {m.group(3)}")
    return refs


def resolved(ref, docs):
    kind, tok = ref.split(" ", 1)
    alias = {"Appendix": r"(?:appendix|app)", "Annex": r"annex", "Schedule": r"schedule", "Part": r"part"}[kind]
    suffix = r"[A-E]?" if kind == "Part" else ""            # "Part 1" is satisfied by a file called "Part 1A"
    fname_pat = re.compile(rf"(?<![A-Za-z0-9]){alias}[ _\-]*{re.escape(tok)}{suffix}(?![A-Za-z0-9])", re.I)
    head_pat = re.compile(rf"^\W*{re.escape(kind)}\s+{re.escape(tok)}{suffix}(?![A-Za-z0-9])", re.I | re.M)
    range_pat = re.compile(rf"{kind}[ _]*[A-Z]\s*(-|to)\s*[A-Z]", re.I)   # e.g. "Annex A - D" bundled in one file
    for d in docs:
        if fname_pat.search(d["file"]) or head_pat.search(d["text"]) or range_pat.search(d["file"]):
            return True
    return False


# ---------- 5. build one tender package ----------
def build_package(pkg_dir, out_dir):
    files = []
    for dp, _, fn in os.walk(pkg_dir):
        for f in fn:
            if os.path.splitext(f)[1].lower() in READERS and not f.startswith("~$"):
                files.append(os.path.join(dp, f))
    docs = []
    for path in files:
        ext = os.path.splitext(path)[1].lower()
        fname = os.path.basename(path)
        pages = clean_pages(READERS[ext](path))
        chars = sum(len(t) for _, t in pages)
        scanned = ext == ".pdf" and pages and chars / len(pages) < 200      # almost no text layer => needs OCR
        docs.append({
            "file": fname, "ext": ext, "role": classify(fname), "pages": pages,
            "n_pages": len(pages) if ext == ".pdf" else None, "scanned_suspect": bool(scanned),
            "text": "\n".join(t for _, t in pages),
        })
    if len(docs) == 1:
        docs[0]["role"] = "combined"            # one file holds every part -> must be split by headings later
    docs.sort(key=lambda d: (ROLE_ORDER.index(d["role"]) if d["role"] in ROLE_ORDER else 99, natural_key(d["file"])))

    pkg = os.path.basename(pkg_dir.rstrip("/"))
    os.makedirs(out_dir, exist_ok=True)
    manifest, parts = [], [f"# TENDER PACKAGE: {pkg}\n"]
    for i, d in enumerate(docs, 1):
        did = f"D{i:02d}"
        manifest.append({"doc_id": did, "file": d["file"], "role": d["role"], "type": d["ext"],
                         "pages": d["n_pages"], "words": len(d["text"].split()),
                         "scanned_suspect": d["scanned_suspect"]})
        parts.append(f'\n[[DOC {did} | role={d["role"]} | file="{d["file"]}"]]\n')
        for pno, t in d["pages"]:
            if t:
                parts.append(f"[[PAGE {did}:{pno if pno else '-'}]]\n{t}\n")
    master = "\n".join(parts)
    open(os.path.join(out_dir, "master.md"), "w", encoding="utf-8").write(master)

    # completeness check: annexes mentioned in the non-legal documents but not found anywhere in the package
    mentioned = set()
    for d in docs:
        if d["role"] != "legal":
            mentioned |= find_refs(d["text"])
    unresolved = sorted(r for r in mentioned if not resolved(r, docs))
    summary = {"package": pkg, "files": len(docs), "words": len(master.split()),
               "scanned_suspects": [d["file"] for d in docs if d["scanned_suspect"]],
               "legacy_doc_files": [d["file"] for d in docs if d["ext"] == ".doc"],
               "roles_missing": [r for r in ("instructions", "evaluation", "requirements") if r not in {d["role"] for d in docs}],
               "refs_mentioned": len(mentioned), "refs_unresolved": unresolved}
    json.dump({"summary": summary, "documents": manifest}, open(os.path.join(out_dir, "manifest.json"), "w"), indent=2)
    return summary


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit('Usage: python preprocess_tenders.py "<tenders folder>" "<output folder>"')
    root, out = sys.argv[1], sys.argv[2]
    if not shutil.which("pdftotext"):
        sys.exit("pdftotext not found. Install Poppler and add its 'bin' folder to PATH.")
    if os.path.abspath(out).startswith(os.path.abspath(root) + os.sep):
        sys.exit("Please put the output folder OUTSIDE the tenders folder, otherwise it is treated as a tender.")
    if not os.path.isdir(root):
        sys.exit(f"Tenders folder not found: {root}")
    rows = []
    for name in sorted(os.listdir(root)):
        p = os.path.join(root, name)
        if os.path.isdir(p):
            s = build_package(p, os.path.join(out, re.sub(r"[^A-Za-z0-9_-]+", "_", name)))
            rows.append(s)
            print(f"{name[:48]:48s} files={s['files']:3d} words={s['words']:7d} "
                  f"unresolved_refs={len(s['refs_unresolved'])} scanned={len(s['scanned_suspects'])}")
    json.dump(rows, open(os.path.join(out, "summary.json"), "w"), indent=2)
