#!/usr/bin/env python3
"""
iRespond step 2 (v4): master.md -> chunks in SQLite + field-aware search.

What changed in v4 (from the 19 Nov retrieval checks)
  1. Field search is now candidates -> rerank.  Candidates come from ALL roles; every candidate is scored on
     keyword relevance, how many distinct concepts it covers (e.g. closing + date/time + submit), exact phrases,
     patterns (a time, a %, a $ amount), heading match, and a role bonus.  Preferred roles are a bonus, not a gate,
     so the right chunk in another role can still win.  Table-of-contents chunks, tenderer "describe your ..."
     forms, boilerplate and very short chunks are pushed down.  `--explain` shows every score component.
  2. `eval` reads a source-verified answer key: hit@1/3/5, MRR, rank when the answer is further down,
     alternative phrases (a || b), and missing-answer rows (expect=none).
  3. Big tables are split into row groups and the table header (+ separator row) is repeated in every part.
  4. More page-furniture cleanup: repeated lines, header/footer lines found at page edges (digits ignored),
     furniture-like and TOC-like chunks, and an optional furniture.txt of lines to strip (`audit` suggests them).
  5. Citations for Word/Excel: every chunk gets a `location` (p.2 / section "3.2 Eligibility" /
     sheet "Price", rows 12-40).  Row numbers need the optional [[ROW n]] markers from preprocess_tenders.py.
  6. Direct matches vs added context are kept apart (kind = match | context), also in `--json` output.
  7. Text cleaning (`clean_text`): garbled characters (U+FFFD), emoji, private-use bullets, control and invisible
     characters are fixed or removed when master.md is read.  Placeholder text ("INTENTIONALLY LEFT BLANK",
     "Click here to enter text.") is KEPT in the stored text but left out of the search index, so it cannot
     match a query or distort ranking.  Extra placeholder patterns can go in placeholders.txt next to the DB.

Usage
    python chunk_tenders.py build  "<Preprocessed Output folder>"  tenders.db [--furniture furniture.txt] [--placeholders placeholders.txt]
    python chunk_tenders.py stats  tenders.db
    python chunk_tenders.py audit  tenders.db [--tender 009]
    python chunk_tenders.py docs   tenders.db [--tender 009]
    python chunk_tenders.py show   tenders.db --tender 009 [--roles evaluation] [--chars 200]
    python chunk_tenders.py search tenders.db "closing date" --tender 009 [--field deadlines] [--roles ..] [--k 5]
                                   [--explain] [--full] [--no-expand] [--json]
    python chunk_tenders.py probe  tenders.db --tender 009
    python chunk_tenders.py eval   tenders.db gold.csv [--k 5]

No extra packages needed (built-in sqlite3 with FTS5).  Rebuild the DB with `build` after upgrading.
"""
import argparse, csv, glob, hashlib, json, os, re, sqlite3, sys, unicodedata
from collections import Counter, defaultdict

DOC_RE = re.compile(r'^\[\[DOC (D\d+) \| role=(\w+) \| file="(.*)"\]\]\s*$')
PAGE_RE = re.compile(r'^\[\[PAGE (D\d+):(\S+)\]\]\s*$')
ROW_RE = re.compile(r'\s*\[\[ROW (\d+)\]\]\s*$')          # optional: spreadsheet row marker at end of a line
HEADING_RE = re.compile(
    r'^(#{1,6}\s+.{3,100}'                                   # markdown heading
    r'|\d{1,2}(\.\d{1,2}){0,3}\.?\s+[A-Z][^|]{3,90}'          # 3.2 Eligibility
    r'|(Part|Section|Annex|Appendix|Schedule)\s+[0-9A-Z]{1,3}\b.{0,80}'
    r'|[A-Z][A-Z0-9 ,&/()\-]{6,80})$')                        # ALL-CAPS line
SEP_RE = re.compile(r'^\|[\s:\-|]+\|?$')                      # markdown table separator row  |---|---|
TARGET, MAX_WORDS = 150, 350
MIN_CHUNK_WORDS = 25          # smaller chunks are merged into their neighbour
HEAD_MAX_WORDS = 60           # table header repeated in split table parts only if it is this short

# ================================================================= cleaning
NOISE_PATTERNS = [
    re.compile(r"^(.*\s)?page\s*\d+\s*(of|/)\s*\d+$", re.I),          # "... Page 1 of 2"
    re.compile(r"(\.\s?){5,}\s*[0-9ivx]{1,4}$", re.I),                # "Introduction ........ 3"
    re.compile(r"^(table of )?contents$", re.I),                      # "Contents"
]
CUSTOM_EXACT, CUSTOM_RE = set(), []                                   # filled from furniture.txt


def norm_line(s):
    return re.sub(r"\s+", " ", s.strip().lower())


def load_furniture(path):
    """furniture.txt: one line per entry. Plain text = whole line to strip (case-insensitive);
    're:<regex>' = regex that must match the whole line; lines starting with # are comments."""
    CUSTOM_EXACT.clear(); CUSTOM_RE.clear()
    if not path or not os.path.exists(path):
        return 0
    for raw in open(path, encoding="utf-8-sig"):
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if s.lower().startswith("re:"):
            CUSTOM_RE.append(re.compile(s[3:].strip(), re.I))
        else:
            CUSTOM_EXACT.add(norm_line(s))
    return len(CUSTOM_EXACT) + len(CUSTOM_RE)


def is_noise(line):
    s = line.strip()
    if not s or s.startswith("|"):
        return False
    if norm_line(s) in CUSTOM_EXACT or any(p.fullmatch(s) for p in CUSTOM_RE):
        return True
    return len(s) <= 130 and any(p.search(s) for p in NOISE_PATTERNS)


def is_table_row(line):
    return line.lstrip().startswith("|")


# ================================================================= text cleaning
CLEAN_STATS = Counter()
_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_LIGATURES = {"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl",
              "\ufb05": "st", "\ufb06": "st"}
# punctuation made consistent (also helps later quote-matching against the source); bullets become "-";
# tick / cross marks become words so a compliance matrix does not silently lose its meaning
_MAP = {}
for _k in "\u2018\u2019\u201a\u201b\u2032":
    _MAP[ord(_k)] = "'"
for _k in "\u201c\u201d\u201e\u201f\u2033":
    _MAP[ord(_k)] = '"'
for _k in "\u2010\u2011\u2012\u2013\u2014\u2015\u2212":
    _MAP[ord(_k)] = "-"
_MAP[0x2026] = "..."
for _k in "\u2022\u2023\u25e6\u2043\u2219\u25cf\u25cb\u25aa\u25ab\u25a0\u25a1\u27a2\u27a4":
    _MAP[ord(_k)] = "-"
for _k in "\u2713\u2714\u2705\u2611":
    _MAP[ord(_k)] = "[tick]"
for _k in "\u2717\u2718\u2612\u274c":
    _MAP[ord(_k)] = "[cross]"
for _k in "\u2028\u2029":
    _MAP[ord(_k)] = " "
KEEP_SYMBOLS = set("\u00b0\u00a9\u00ae\u2122")          # degree, copyright, registered, trademark


def _fix_replacement_chars(s, stats):
    """U+FFFD is what a PDF reader leaves for a glyph it could not decode - in tenders almost always a curly
    quote, apostrophe or dash.  Guess it from the neighbours; anything unclear is removed."""
    n0 = s.count("\ufffd")
    s = re.sub(r"(?<=[A-Za-z])\ufffd(?=[a-z])", "'", s)                 # don\ufffdt, Authority\ufffds
    s = re.sub(r"(?<=\d)\ufffd(?=\d)", "-", s)                          # 2024\ufffd2025
    # a matched pair on one line becomes a pair of quotes; a single unmatched one is just removed
    s = re.sub(r"(?<![\w\ufffd])\ufffd(?=\w)([^\ufffd\n]{1,120}?)(?<=[\w.,;:)\]])\ufffd(?![\w\ufffd])",
               r'"\1"', s)
    s = re.sub(r"(?<=\S)\ufffd+(?=\S)", " ", s)
    left = s.count("\ufffd")
    s = s.replace("\ufffd", "")
    stats["garbled chars fixed from context"] += n0 - left
    stats["garbled chars removed"] += left
    return s


def clean_text(s, stats=None):
    """Return s without garbled or non-text characters.  Letters, digits, punctuation, currency and maths
    symbols are kept (accents and non-Latin scripts too).  Fixed/removed: U+FFFD, emoji and dingbats,
    box-drawing and other symbols, private-use bullets (-> '-' at line start), control and invisible
    characters, ligatures (fi -> fi), odd spaces.  Safe to call repeatedly."""
    if not s:
        return s
    st = CLEAN_STATS if stats is None else stats
    if s.isascii() and not _CTRL_RE.search(s):
        return s.replace("\t", " ") if "\t" in s else s
    s = unicodedata.normalize("NFC", s)
    for k, v in _LIGATURES.items():
        if k in s:
            s = s.replace(k, v)
    s = s.translate(_MAP)
    if "\ufffd" in s:
        s = _fix_replacement_chars(s, st)
    out, line_start, removed = [], True, False
    for ch in s:
        o, cat = ord(ch), unicodedata.category(ch)
        if ch == "\n":
            out.append(ch); line_start = True; removed = False
        elif ch == "\t" or cat == "Zs":
            if not (removed and out and out[-1] == " "):          # no double space where something was removed
                out.append(" ")
        elif cat[0] in "LMN" and not (0xFE00 <= o <= 0xFE0F or 0xE0100 <= o <= 0xE01EF or o == 0x20E3):
            out.append(ch); line_start = False; removed = False
        elif cat[0] == "P" or cat in ("Sm", "Sc") or (cat == "Sk" and o < 128) or ch in KEEP_SYMBOLS:
            out.append(ch); line_start = False; removed = False
        elif cat == "Co" and line_start:                          # Wingdings/Symbol bullet at the start of a line
            out.append("-"); line_start = False; st["private-use bullets -> '-'"] += 1
        elif cat == "Co":
            st["private-use characters removed"] += 1; removed = True
        elif cat in ("Cc", "Cf", "Cs", "Cn", "Zl", "Zp") or 0xFE00 <= o <= 0xFE0F or o == 0x20E3:
            st["control/invisible characters removed"] += 1
        else:
            st["emoji/symbols removed"] += 1; removed = True
    return "".join(out)


# ================================================================= placeholder text
# Kept in the stored text, left out of the search index and the word counts used for ranking.
PLACEHOLDER_PATTERNS = [
    r"(?:this\s+page\s+(?:is\s+)?)?intentionally\s+(?:left\s+)?blank\.?",
    r"click\s+(?:or\s+tap\s+)?(?:here\s+)?to\s+enter\s+(?:text|a\s+date|date|a\s+number|number)\.?",
    r"choose\s+an\s+item\.?",
    r"_{3,}",
]
PLACEHOLDER_RE = re.compile("|".join(f"(?:{p})" for p in PLACEHOLDER_PATTERNS), re.I)


def load_placeholders(path):
    """placeholders.txt: one regex per line (case-insensitive), # = comment.  Added to the built-in list."""
    global PLACEHOLDER_RE
    pats = list(PLACEHOLDER_PATTERNS)
    extra = 0
    if path and os.path.exists(path):
        for raw in open(path, encoding="utf-8-sig"):
            t = raw.strip()
            if t and not t.startswith("#"):
                pats.append(t); extra += 1
    PLACEHOLDER_RE = re.compile("|".join(f"(?:{p})" for p in pats), re.I)
    return extra


def strip_placeholders(s):
    return re.sub(r"\s+", " ", PLACEHOLDER_RE.sub(" ", s)).strip()


def content_len(s):
    return len(strip_placeholders(s).split()) if PLACEHOLDER_RE.search(s) else len(s.split())


def norm_words(s):
    return re.sub(r"[^a-z0-9$%]+", " ", s.lower()).strip()


def drop_furniture(lines):
    """lines: (page, text, row). Two passes, always keeping the FIRST copy:
       1. a line of 20+ chars repeated on several pages of the same document (running title);
       2. a line found in the top/bottom 3 lines of several pages, comparing with digits ignored
          (running header/footer such as 'Tender No. X - Section 3 - Page 4')."""
    pgs = {p for p, _, _ in lines if p is not None}
    if len(pgs) < 2:
        return lines, 0
    n = len(pgs)
    need1 = 2 if n <= 3 else max(3, -(-n // 4))
    need2 = 2 if n <= 3 else max(3, -(-n // 3))
    cand = lambda t: len(t.strip()) >= 20 and not t.lstrip().startswith("|")
    where = defaultdict(set)
    for p, t, _ in lines:
        if cand(t):
            where[norm_line(t)].add(p)
    seen, out, dropped = set(), [], 0
    for p, t, r in lines:
        if cand(t) and len(where[norm_line(t)]) >= need1:
            k = norm_line(t)
            if k in seen:
                dropped += 1
                continue
            seen.add(k)
        out.append((p, t, r))
    # pass 2: page edges
    by_page = defaultdict(list)
    for i, (p, t, _) in enumerate(out):
        if p is not None and t.strip() and not is_table_row(t):
            by_page[p].append(i)
    edge = {}
    for idxs in by_page.values():
        for i in idxs[:3] + idxs[-3:]:
            edge[i] = re.sub(r"\d+", "#", norm_line(out[i][1]))
    # digits are ignored, so only LONG lines that do not look like numbered headings may count as furniture
    # (otherwise "Annex 2", "Annex 3" or "2.0 Section 2" page titles would be wrongly removed)
    ok_key = lambda k: 25 <= len(k) <= 120 and not re.match(
        r"^(#|\d|(part|section|annex|appendix|schedule|chapter|item|clause|table|figure)\b)", k)
    pages_with = defaultdict(set)
    for i, k in edge.items():
        if ok_key(k):
            pages_with[k].add(out[i][0])
    seen2, final = set(), []
    for i, item in enumerate(out):
        k = edge.get(i)
        if k and ok_key(k) and len(pages_with[k]) >= need2:
            if k in seen2:
                dropped += 1
                continue
            seen2.add(k)
        final.append(item)
    return final, dropped


# ================================================================= chunk quality helpers
MODAL_RE = re.compile(r"\b(must|shall|should|will|may|is|are|be)\b", re.I)
TOP_NUM_RE = re.compile(r"^\d{1,2}(\.0)?\.?\s+[A-Z]")          # "2." / "2.0 Other Criteria" = top-level


def heading_kind(s):
    """None, 'strong' (starts a new chunk once big enough) or 'weak' (numbered sub-clause that looks like a
    title; only updates the heading label). Numbered CLAUSES ("1.2 The tenderer must ...") are not headings."""
    if len(s) >= 110 or s.endswith((",", ";")) or not HEADING_RE.match(s):
        return None
    if s.startswith("#") or not re.match(r"^\d", s):
        return "strong"
    rest = re.sub(r"^\d{1,2}(\.\d{1,2}){0,3}\.?\s+", "", s)
    if TOP_NUM_RE.match(s) and len(rest.split()) <= 10 and not MODAL_RE.search(rest):
        return "strong"
    if len(rest.split()) <= 8 and not s.endswith((".", ":")) and not MODAL_RE.search(rest) \
            and not re.search(r"\d|\(\w\)", rest):
        return "weak"
    return None


def sentence_like(l):
    return len(l.split()) >= 7 and (l.rstrip().endswith((".", ";")) or bool(MODAL_RE.search(l)))


def furniture_like(text, words):
    """Short chunk made only of CAPS / short title-like lines and no real sentence = page furniture."""
    if words >= 60:
        return False
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if not lines or any(sentence_like(l) for l in lines):
        return False
    capsy = sum(1 for l in lines if (l.upper() == l and any(c.isalpha() for c in l)) or len(l) < 40)
    return capsy / len(lines) >= 0.7


def toc_like(text, heading=""):
    """Table-of-contents style chunk: many short lines that end in a page number."""
    if re.search(r"\bcontents\b", heading, re.I):
        return True
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if len(lines) < 5:
        return False
    ends_num = sum(1 for l in lines if len(l) < 90 and re.search(r"\s\d{1,3}$", l) and not sentence_like(l))
    return ends_num >= 5 and ends_num / len(lines) >= 0.5


# ================================================================= chunking
def chunk_document(lines):
    """lines: list of (page, text, row). Yields dicts: text, page_start/end, heading, words, sheet, row_start/end.
    Tables stay together, but a table over MAX_WORDS is split into row groups and its header row
    (+ separator row) is repeated at the top of every part."""
    heading, buf, words, p0, p1 = "", [], 0, None, None
    sheet, sheet0, r0, r1 = "", "", None, None
    in_table, table_head = False, []

    def flush():
        nonlocal buf, words, p0, p1, r0, r1
        text = "\n".join(buf).strip()
        if text:                                       # tiny chunks are merged later, never discarded
            yield {"text": text, "page_start": p0, "page_end": p1, "heading": heading, "words": len(text.split()),
                   "sheet": sheet0, "row_start": r0, "row_end": r1}
        buf, words, p0, p1, r0, r1 = [], 0, None, None, None, None

    for page, line, row in lines:
        s = line.strip()
        if not s:
            if words >= TARGET and not in_table:         # paragraph boundary: cut once the chunk is big enough
                yield from flush()
            elif buf:
                buf.append("")
            continue
        if s.startswith("### Sheet:"):                   # never let a chunk span two spreadsheet sheets
            yield from flush()
            sheet = s.split(":", 1)[1].strip()
            in_table, table_head = False, []
        table = is_table_row(s)
        if table and not in_table:
            table_head = [line.rstrip()]
        elif table and len(table_head) == 1 and SEP_RE.match(s):
            table_head.append(line.rstrip())
        head_words = sum(len(h.split()) for h in table_head)
        head = table_head if (head_words <= HEAD_MAX_WORDS and table_head) else []
        kind = None if (table or not strip_placeholders(s).strip(" .:-_")) else heading_kind(s)
        if kind == "strong":
            if words >= 80:
                yield from flush()
            heading = s.lstrip("# ").strip()
        elif kind == "weak":
            if words >= TARGET:
                yield from flush()
            heading = s.strip()
        if table and words >= MAX_WORDS and sum(1 for b in buf if is_table_row(b)) > max(len(head), 1):
            yield from flush()                            # split a big table here ...
            buf, words, p0, p1, sheet0 = list(head), sum(len(h.split()) for h in head), page, page, sheet
        if p0 is None:
            p0, sheet0 = page, sheet
        p1 = page
        buf.append(line.rstrip())
        words += content_len(s)                          # placeholder text does not count towards chunk size
        if row is not None:
            r0 = row if r0 is None else min(r0, row)
            r1 = row if r1 is None else max(r1, row)
        in_table = table
        if words >= MAX_WORDS and not table:
            yield from flush()
    yield from flush()


def merge_tiny(chunks, min_words=MIN_CHUNK_WORDS):
    """Merge tiny or furniture-like chunks into the previous chunk (or the next if first), unless the
    spreadsheet sheet differs. They no longer stand alone as top-ranked search results."""
    out, pending, merged = [], None, 0
    for c in chunks:
        c = dict(c)
        if pending:
            c["text"] = pending["text"] + "\n" + c["text"]
            c["words"] += pending["words"]
            c["heading"] = c["heading"] or pending["heading"]
            if pending["page_start"] is not None:
                c["page_start"] = pending["page_start"]
            pending = None
            merged += 1
        small = c["words"] < min_words or furniture_like(c["text"], c["words"])
        if small and out and out[-1].get("sheet") == c.get("sheet"):
            p = out[-1]
            p["text"] += "\n" + c["text"]
            p["words"] += c["words"]
            if c["page_end"] is not None:
                p["page_end"] = c["page_end"]
            if c.get("row_end") is not None:
                p["row_end"] = max(p["row_end"] or 0, c["row_end"])
            merged += 1
            continue
        if small and not out:
            pending = c
            continue
        out.append(c)
    if pending:
        out.append(pending)
    return out, merged


def parse_master(path):
    docs, cur, page = {}, None, None
    with open(path, encoding="utf-8", errors="replace") as f:
        for raw in f:
            line = raw.rstrip("\n")
            m = DOC_RE.match(line)
            if m:
                cur = {"doc_id": m.group(1), "role": m.group(2), "file": m.group(3), "lines": []}
                docs[cur["doc_id"]] = cur
                page = None
                continue
            m = PAGE_RE.match(line)
            if m:
                page = None if m.group(2) == "-" else int(m.group(2))
                continue
            if cur is None:
                continue
            line = clean_text(line)
            row = None
            m = ROW_RE.search(line)
            if m:
                row, line = int(m.group(1)), line[:m.start()]
            if not is_noise(line):
                cur["lines"].append((page, line, row))
    for d in docs.values():
        d["lines"], d["dropped"] = drop_furniture(d["lines"])
    return docs


def norm_hash(text, words):
    if words < 30:
        return None
    return hashlib.md5(re.sub(r"\W+", " ", text.lower()).strip().encode()).hexdigest()


def make_location(c, file, idx=1, total=1):
    """Human-readable citation position: page for PDFs, sheet+rows for Excel, section for Word
    (or 'part N of M' for Word chunks that have no heading)."""
    ext = os.path.splitext(file)[1].lower()
    a, b = c["page_start"], c["page_end"]
    if a is not None:
        return f"p.{a}" if (b is None or a == b) else f"pp.{a}-{b}"
    if ext in (".xlsx", ".xlsm", ".xls"):
        s = f'sheet "{c["sheet"]}"' if c.get("sheet") else "sheet"
        r0, r1 = c.get("row_start"), c.get("row_end")
        if r0:
            s += f", row {r0}" if r0 == r1 else f", rows {r0}-{r1}"
        return s
    return f'section "{c["heading"]}"' if c["heading"] else f"part {idx} of {total}"


def build(src, db_path, furniture=None, placeholders=None):
    here = os.path.dirname(os.path.abspath(db_path))
    furniture = furniture or os.path.join(here, "furniture.txt")
    placeholders = placeholders or os.path.join(here, "placeholders.txt")
    n_custom = load_furniture(furniture)
    if n_custom:
        print(f"furniture list: {n_custom} entries from {furniture}")
    n_ph = load_placeholders(placeholders)
    if n_ph:
        print(f"placeholder list: {n_ph} extra patterns from {placeholders}")
    CLEAN_STATS.clear()
    if os.path.exists(db_path):
        os.remove(db_path)
    con = sqlite3.connect(db_path)
    con.executescript("""
        CREATE TABLE documents(tender_id TEXT, doc_id TEXT, role TEXT, file TEXT, words INT);
        CREATE TABLE chunks(chunk_id TEXT PRIMARY KEY, tender_id TEXT, doc_id TEXT, role TEXT, file TEXT,
                            page_start INT, page_end INT, heading TEXT, text TEXT, words INT,
                            text_hash TEXT, dup_tenders INT DEFAULT 1, location TEXT, flags TEXT DEFAULT '',
                            content_words INT, search_text TEXT);
        CREATE TABLE meta(key TEXT, value TEXT);
        INSERT INTO meta VALUES ('schema', '4');
    """)
    try:
        con.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5("
                    "heading, text, file, chunk_id UNINDEXED, tokenize='porter unicode61')")
    except sqlite3.OperationalError:
        sys.exit("This Python's SQLite has no FTS5 support. Install a newer Python from python.org.")
    n = dropped = merged_total = split_parts = 0
    for mpath in sorted(glob.glob(os.path.join(src, "*", "master.md"))):
        folder = os.path.basename(os.path.dirname(mpath))
        tender_id = folder.split("_")[0]
        for d in parse_master(mpath).values():
            dropped += d["dropped"]
            wc = sum(len(t.split()) for _, t, _r in d["lines"])
            con.execute("INSERT INTO documents VALUES (?,?,?,?,?)", (tender_id, d["doc_id"], d["role"], d["file"], wc))
            chunks, merged = merge_tiny(list(chunk_document(d["lines"])))
            merged_total += merged
            for i, c in enumerate(chunks, 1):
                cid = f"{tender_id}:{d['doc_id']}:{i:03d}"
                search_text = strip_placeholders(c["text"])          # what the search index sees
                cw = len(search_text.split())
                flags = []
                if toc_like(c["text"], c["heading"]):
                    flags.append("toc")
                if cw < c["words"] and cw < 15:
                    flags.append("placeholder")                        # (almost) nothing but placeholder text
                con.execute("INSERT INTO chunks(chunk_id, tender_id, doc_id, role, file, page_start, page_end, heading, "
                            "text, words, text_hash, dup_tenders, location, flags, content_words, search_text) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?,?,1,?,?,?,?)",
                            (cid, tender_id, d["doc_id"], d["role"], d["file"], c["page_start"], c["page_end"],
                             c["heading"], c["text"], c["words"], norm_hash(c["text"], c["words"]),
                             make_location(c, d["file"], i, len(chunks)), " ".join(flags), cw, search_text))
                con.execute("INSERT INTO chunks_fts(heading, text, file, chunk_id) VALUES (?,?,?,?)",
                            (strip_placeholders(c["heading"]), search_text, d["file"], cid))
                n += 1
        print(f"{folder[:50]:50s} done")
    con.execute("CREATE INDEX idx_hash ON chunks(text_hash)")
    con.execute("CREATE INDEX idx_tender_role ON chunks(tender_id, role)")
    con.execute("UPDATE chunks SET dup_tenders = (SELECT COUNT(DISTINCT c2.tender_id) FROM chunks c2 "
                "WHERE c2.text_hash = chunks.text_hash) WHERE text_hash IS NOT NULL")
    con.commit()
    print(f"\n{n} chunks written to {db_path}  (header/footer lines removed: {dropped}; tiny/furniture chunks merged: {merged_total})")
    if CLEAN_STATS:
        print("text cleaning: " + "; ".join(f"{k}: {v}" for k, v in CLEAN_STATS.most_common()))
    else:
        print("text cleaning: nothing to fix")


def check_schema(con):
    try:
        con.execute("SELECT location, flags, content_words, search_text FROM chunks LIMIT 1")
    except sqlite3.OperationalError:
        sys.exit("This database was built by an older chunk_tenders.py. Rebuild it:  python chunk_tenders.py build <folder> <db>")


# ================================================================= query plans
STOP = set("a an the of for to in on and or is are be by with from as at that this it its any all "
           "what which who when where how do does will can".split())
SYN_GROUPS = [
    ("criteria", "criterion"),
    ("tender", "bid", "quotation"),
    ("tenderer", "bidder", "vendor", "supplier", "contractor"),
    ("deadline", "closing", "due"),
    ("price", "cost", "fee"),
    ("eligibility", "eligible", "qualification"),
    ("requirement", "specification"),
    ("weightage", "weight", "weighting", "marks", "points"),
    ("budget", "funding"),
]
SYN = {w: g for g in SYN_GROUPS for w in g}

# Each field = several CONCEPT groups (a good chunk covers most groups), exact phrases, regex patterns
# (a time, a %, a $ amount ...), phrases that make a chunk LESS likely to be the answer, and preferred roles
# (a bonus, not a filter).  Tune these words with `eval`.
_MON = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_DATE = r"\b\d{1,2}(?:st|nd|rd|th)?\s+" + _MON + r"\s+20\d\d\b"
_TIME = r"\b\d{1,2}(?:[:.]\d{2})?\s?(?:am|pm)\b"
_DATETIME = _DATE + r".{0,60}?" + _TIME + "|" + _TIME + r".{0,60}?" + _DATE

FIELDS = {
    "deadlines": {
        "groups": [["closing", "deadline", "close", "closed", "expire", "expiry"],
                   ["date", "time", "pm", "am", "noon", "hrs", "hours"],
                   ["submit", "submission", "submitted", "received", "latest"]],
        "phrases": ["closing date", "closing time", "closing date and time", "not later than", "no later than",
                    "specified in gebiz", "time specified in gebiz", "tender closes", "tenders close", "late tenders"],
        "patterns": [r"\b\d{1,2}[:.]?\d{0,2}\s?(am|pm|hrs|hours)\b", _DATE, _DATETIME, r"\bgebiz\b"],
        "strong": [_DATETIME],
        "roles": ["cover", "instructions", "qna"]},
    "eligibility": {
        "groups": [["eligible", "eligibility", "qualify", "qualification", "qualified"],
                   ["tenderer", "bidder", "supplier", "contractor", "company"],
                   ["registered", "registration", "grade", "workhead", "certified", "certification", "experience",
                    "track record", "debarred", "insolvent", "bankrupt"]],
        "phrases": ["eligibility criteria", "eligibility requirements", "must be registered", "years of experience",
                    "track record", "similar projects"],
        "patterns": [r"\b(grade|workhead)\s+[a-z]?\d", r"\b\d+\s+years?\b", r"\biso\s?\d{4,5}\b"],
        "roles": ["instructions", "evaluation", "cover"]},
    "evaluation": {
        "groups": [["evaluation", "evaluate", "evaluated", "assessment"],
                   ["criteria", "criterion"],
                   ["weightage", "weighting", "weight", "marks", "score", "scoring", "percent"]],
        "phrases": ["evaluation criteria", "price quality", "weightage", "most advantageous", "lowest price",
                    "quality score", "price score"],
        "patterns": [r"\b\d{1,3}\s?%", r"\b\d{1,3}\s+marks\b", r"\bweightage\b"],
        "strong": [r"\b\d{1,3}\s?%.{0,120}?\b\d{1,3}\s?%"],
        "roles": ["evaluation", "instructions"]},
    "mandatory": {
        "groups": [["mandatory", "compulsory", "critical"],
                   ["requirement", "requirements", "criteria", "criterion"],
                   ["shall", "must", "will", "fail", "disqualified", "non-compliance", "compliance", "comply"]],
        "phrases": ["mandatory requirements", "critical criteria", "critical evaluation", "failure to comply",
                    "will be disqualified", "considered mandatory", "considered as mandatory"],
        "patterns": [r"\b(shall|must)\b", r"\bdisqualif"],
        "roles": ["evaluation", "requirements", "instructions"]},
    "scope": {
        "groups": [["scope", "requirement", "requirements", "objective", "objectives", "purpose"],
                   ["services", "works", "project", "system", "solution", "deliverables", "deliverable"],
                   ["background", "overview", "provide", "provision", "develop", "convert", "design"]],
        "phrases": ["scope of services", "scope of work", "scope of works", "the requirement is to",
                    "requirement is to", "the scope", "project overview", "objectives of", "purpose of this"],
        "patterns": [r"\bscope of (services|work|works)\b", r"\bthe (requirement|objective|purpose) (is|of)\b"],
        "avoid": ["describe your", "describe the tenderer", "appreciation of", "scope of appreciation",
                  "approach and scope of", "tenderer shall describe", "tenderers shall describe",
                  "tenderers are to describe", "to be completed by", "please describe"],
        "roles": ["requirements", "cover"]},
    "budget": {
        "groups": [["budget", "estimated", "ceiling", "maximum", "cap"],
                   ["value", "cost", "price", "sum", "amount", "fee"],
                   ["contract", "tender", "project", "quotation"]],
        "phrases": ["estimated contract value", "budget ceiling", "maximum price", "not exceed", "contract sum"],
        "patterns": [r"\$\s?[\d,]+", r"\bs\$\s?[\d,]+", r"\bsgd\s?[\d,]+"],
        "roles": ["cover", "instructions", "price"]},
    "submission": {
        "groups": [["submit", "submission", "submitted", "submitting"],
                   ["gebiz", "electronic", "electronically", "hardcopy", "hard copy", "copies", "portal", "email"],
                   ["documents", "forms", "format", "checklist", "required", "annex"]],
        "phrases": ["submitted through gebiz", "submission of tender", "tender submission", "documents to be submitted",
                    "documents required", "submitted via gebiz", "submission requirements", "submission instructions"],
        "patterns": [r"\bgebiz\b", r"\bsubmi(t|ssion|tted)\b", r"\bcopies\b"],
        "roles": ["instructions", "cover", "form"]},
}

# ranking weights (tune with `eval`; `search --explain` shows every component)
W = {"rel": 1.0, "cov": 1.5, "phrase": 0.8, "pattern": 0.5, "strong": 1.0, "head": 0.4, "role": 0.35, "exact_head": 1.2}
PEN = {"short": 0.6, "boiler": 0.5, "toc": 0.35, "avoid": 0.6, "placeholder": 0.2, "form_template": 0.4}
POOL = 60

# Form template detection patterns
FORM_PATTERNS = [
    r"Name of Staff\s*:",
    r"Designation\s*:",
    r"Citizenship\s*:",
    r"Country of Residence\s*:",
    r"Number of years of\s*:",
    r"to be completed by",
    r"please fill in",
    r"insert your",
]
FORM_RE = re.compile("|".join(f"(?:{p})" for p in FORM_PATTERNS), re.I)

# Forward reference patterns (chunk may be incomplete)
FORWARD_REF_PATTERNS = [
    r"\b(stated|shown|listed|detailed|specified|provided|outlined|described)\s+(below|in\s+the\s+table|in\s+annex|in\s+appendix)",
    r"\bsee\s+(table|annex|appendix|section|clause)",
    r"\brefer\s+to\s+(table|annex|appendix|section|clause)",
    r"\bas\s+(follows|below|detailed)",
]
FORWARD_REF_RE = re.compile("|".join(f"(?:{p})" for p in FORWARD_REF_PATTERNS), re.I)


def query_terms(q):
    toks = [t.lower() for t in re.findall(r"[A-Za-z0-9]+", q)]
    kept = [t for t in toks if t not in STOP]
    seen, out = set(), []
    for t in (kept or toks):
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out


def make_plan(query="", field=None):
    plan = {"groups": [], "phrases": [], "patterns": [], "strong": [], "avoid": [], "roles": None}
    if field:
        p = FIELDS[field]
        plan.update(groups=[list(g) for g in p["groups"]], phrases=list(p["phrases"]),
                    patterns=list(p["patterns"]), strong=list(p.get("strong", [])),
                    avoid=list(p.get("avoid", [])), roles=list(p["roles"]))
    for t in query_terms(query):                         # the user's own words become extra concepts
        plan["groups"].append(list(SYN.get(t, (t,))))
    raw = re.findall(r"[a-z0-9]+", query.lower())
    if not field and 2 <= len(raw) <= 6:
        plan["phrases"].append(" ".join(raw))
    plan["phrases_n"] = [norm_words(p) for p in plan["phrases"]]
    plan["avoid_n"] = [norm_words(p) for p in plan["avoid"]]
    return plan


def fts_match(plan):
    parts = []
    for g in plan["groups"]:
        ws = [re.sub(r"[^a-z0-9 ]", " ", w).strip() for w in g]
        ws = [w for w in ws if w]
        if ws:
            parts.append("(" + " OR ".join(f'"{w}"' for w in ws) + ")")
    for p in plan["phrases"]:
        q = re.sub(r"[^a-z0-9 ]", " ", p).strip()
        if q:
            parts.append(f'"{q}"')
    return " OR ".join(parts) or '""'


# ================================================================= search = candidates -> rerank
COLS = ("c.chunk_id, c.tender_id, c.doc_id, c.role, c.file, c.page_start, c.page_end, c.heading, c.text, "
        "c.words, c.dup_tenders, c.text_hash, c.location, c.flags, c.content_words, c.search_text")


def _candidates(con, match, tender, roles, limit):
    sql = (f"SELECT {COLS}, bm25(chunks_fts, 3.0, 1.0, 0.5) AS bm FROM chunks_fts "
           "JOIN chunks c ON c.chunk_id = chunks_fts.chunk_id WHERE chunks_fts MATCH ?")
    args = [match]
    if tender:
        sql += " AND c.tender_id = ?"; args.append(tender)
    if roles:
        sql += f" AND c.role IN ({','.join('?' * len(roles))})"; args += list(roles)
    sql += " ORDER BY bm LIMIT ?"; args.append(limit)
    return [dict(r) for r in con.execute(sql, args).fetchall()]


def word_in(w, flat, toks):
    wn = norm_words(w)
    if not wn:
        return False
    if " " in wn:
        return f" {wn} " in f" {flat} "
    if wn in toks or wn + "s" in toks:
        return True
    return len(wn) >= 6 and any(t.startswith(wn[:5]) for t in toks)


def rerank(cands, plan, pref_roles):
    if not cands:
        return []
    mx = max(-c["bm"] for c in cands) or 1.0
    n_groups = len(plan["groups"]) or 1
    for c in cands:
        body = c["search_text"] or c["text"]              # placeholder text is ignored when scoring
        flat = norm_words(body)
        toks = set(flat.split())
        hflat = norm_words(c["heading"])
        htoks = set(hflat.split())
        matched = sum(1 for g in plan["groups"] if any(word_in(w, flat, toks) for w in g))
        
        # Check for exact heading match with query phrases
        exact_head_match = 0.0
        for p in plan["phrases"]:
            p_norm = norm_words(p)
            if p_norm and len(p_norm.split()) >= 2:  # multi-word phrases only
                if p_norm in hflat or hflat in p_norm:  # bidirectional substring match
                    exact_head_match = 1.0
                    break
        
        parts = {
            "rel": (-c["bm"]) / mx,
            "cov": matched / n_groups,
            # graded, not yes/no: two different phrases / patterns = full marks, one = half
            "phrase": min(1.0, sum(1 for p in plan["phrases_n"] if p and f" {p} " in f" {flat} ") / 2),
            "pattern": (min(1.0, sum(1 for p in plan["patterns"] if re.search(p, body, re.I | re.S))
                            / min(2, len(plan["patterns"]))) if plan["patterns"] else 0.0),
            # a chunk that STATES the answer (a real date+time, several percentages) beats one that only refers to it
            "strong": 1.0 if any(re.search(p, body, re.I | re.S) for p in plan["strong"]) else 0.0,
            "head": 1.0 if hflat and any(word_in(w, hflat, htoks) for g in plan["groups"] for w in g) else 0.0,
            "exact_head": exact_head_match,  # NEW: exact heading match bonus
            "role": 1.0 if pref_roles and c["role"] in pref_roles else 0.0,
        }
        pen, why = 1.0, []
        if (c["content_words"] if c["content_words"] is not None else c["words"]) < 40:
            pen *= PEN["short"]; why.append("short")
        if "placeholder" in (c["flags"] or ""):
            pen *= PEN["placeholder"]; why.append("placeholder")
        if (c["dup_tenders"] or 0) >= 3:
            pen *= PEN["boiler"]; why.append("boilerplate")
        if "toc" in (c["flags"] or ""):
            pen *= PEN["toc"]; why.append("toc")
        if any(a and f" {a} " in f" {flat} {hflat} " for a in plan["avoid_n"]):
            pen *= PEN["avoid"]; why.append("avoid-phrase")
        # NEW: Penalize form templates
        if FORM_RE.search(body):
            pen *= PEN["form_template"]; why.append("form-template")
        # NEW: Flag forward references (not a penalty, just for context expansion)
        c["has_forward_ref"] = bool(FORWARD_REF_RE.search(body))
        
        c["score"] = sum(W[k] * v for k, v in parts.items()) * pen
        c.update(parts=parts, penalty=pen, penalty_why=why, matched=matched, n_groups=len(plan["groups"]),
                 cov=matched / n_groups)
    return sorted(cands, key=lambda c: -c["score"])


def search(con, query="", tender=None, roles=None, k=5, field=None, auto_expand_short=True):
    """Returns (hits, plan). roles = hard filter; field = profile whose roles are only a bonus.
    hit['tier'] is 2 when the hit comes from a role the field profile does not prefer (shown as *).
    auto_expand_short: if top result is <100 words with forward reference, include next chunk."""
    plan = make_plan(query, field)
    if not plan["groups"] and not plan["phrases"]:
        return [], plan
    pref = plan["roles"] if (field and not roles) else None
    ranked = rerank(_candidates(con, fts_match(plan), tender, roles, max(POOL, k * 3)), plan, pref)
    hits, seen_text = [], set()
    for h in ranked:
        if h["text_hash"] and h["text_hash"] in seen_text:
            continue                                      # identical text already in the results
        if h["text_hash"]:
            seen_text.add(h["text_hash"])
        h["tier"] = 2 if (pref and h["role"] not in pref) else 1
        h["kind"] = "match"
        hits.append(h)
        if len(hits) >= k:
            break
    
    # NEW: Auto-expand short chunks with forward references
    if auto_expand_short and hits and hits[0]["words"] < 100 and hits[0].get("has_forward_ref"):
        next_chunk = con.execute(
            "SELECT chunk_id, tender_id, doc_id, role, file, page_start, page_end, heading, text, words, "
            "location, text_hash FROM chunks WHERE tender_id = ? AND doc_id = ? AND chunk_id > ? "
            "ORDER BY chunk_id LIMIT 1",
            (hits[0]["tender_id"], hits[0]["doc_id"], hits[0]["chunk_id"])
        ).fetchone()
        if next_chunk:
            expanded = dict(next_chunk)
            expanded["kind"] = "auto_expansion"
            expanded["why"] = "short chunk with forward reference"
            expanded["tier"] = hits[0]["tier"]
            # Insert right after the first hit
            hits.insert(1, expanded)
    
    return hits, plan


def expand(con, hits, ctx=1, small_words=1200):
    """CONTEXT, not matches: a hit in a small file pulls in the whole file; a hit in a big file pulls in
    its neighbouring chunks (+/- ctx). Every returned dict has kind='context' and a 'why'."""
    have = {h["chunk_id"] for h in hits}
    extra = []
    for h in hits:
        rows = [dict(r) for r in con.execute(
            "SELECT chunk_id, tender_id, doc_id, role, file, page_start, page_end, heading, text, words, location "
            "FROM chunks WHERE tender_id = ? AND doc_id = ? ORDER BY chunk_id", (h["tender_id"], h["doc_id"]))]
        idx = next((i for i, r in enumerate(rows) if r["chunk_id"] == h["chunk_id"]), 0)
        if sum(r["words"] for r in rows) <= small_words:
            pick, why = range(len(rows)), "rest of a small file"
        else:
            pick, why = range(max(0, idx - ctx), min(len(rows), idx + ctx + 1)), "neighbouring chunk"
        for i in pick:
            r = rows[i]
            if r["chunk_id"] not in have:
                have.add(r["chunk_id"])
                r.update(kind="context", why=why)
                extra.append(r)
    return sorted(extra, key=lambda r: r["chunk_id"])


def snippet(text, plan_or_terms, width):
    flat = re.sub(r"\s+", " ", text)
    low = flat.lower()
    words = []
    if isinstance(plan_or_terms, dict):
        for g in plan_or_terms["groups"]:
            words += g
        words += plan_or_terms["phrases"]
    else:
        words = list(plan_or_terms)
    pos = [low.find(w[:5].lower()) for w in words if w and low.find(w[:5].lower()) >= 0]
    start = max(0, (min(pos) if pos else 0) - width // 4)
    s = flat[start:start + width]
    return ("..." if start else "") + s + ("..." if start + width < len(flat) else "")


def loc(r):
    return r.get("location") or "-"


def record(h):
    return {"chunk_id": h["chunk_id"], "kind": h.get("kind", "match"), "why": h.get("why"), "tender": h["tender_id"],
            "doc_id": h["doc_id"], "file": h["file"], "role": h["role"], "location": h.get("location"),
            "page_start": h["page_start"], "page_end": h["page_end"], "heading": h["heading"],
            "score": round(h["score"], 3) if "score" in h else None,
            "matched_concepts": f"{h['matched']}/{h['n_groups']}" if "matched" in h else None, "text": h["text"]}


# ================================================================= commands
def stats(con):
    check_schema(con)
    one = lambda q: con.execute(q).fetchone()
    print("tenders:", one("SELECT COUNT(DISTINCT tender_id) FROM documents")[0],
          "| documents:", one("SELECT COUNT(*) FROM documents")[0],
          "| chunks:", one("SELECT COUNT(*) FROM chunks")[0])
    print("words per chunk (min/avg/max):", one("SELECT MIN(words), CAST(AVG(words) AS INT), MAX(words) FROM chunks"))
    print("chunks without a page number:", one("SELECT COUNT(*) FROM chunks WHERE page_start IS NULL")[0])
    print("chunks without a heading:", one("SELECT COUNT(*) FROM chunks WHERE heading = ''")[0])
    print("chunks over 450 words:", one("SELECT COUNT(*) FROM chunks WHERE words > 450")[0],
          "| over 600:", one("SELECT COUNT(*) FROM chunks WHERE words > 600")[0])
    print("table-of-contents chunks:", one("SELECT COUNT(*) FROM chunks WHERE flags LIKE '%toc%'")[0],
          "| boilerplate chunks (same text in 3+ tenders):", one("SELECT COUNT(*) FROM chunks WHERE dup_tenders >= 3")[0])
    print("chunks containing placeholder text (kept, but not searchable):",
          one("SELECT COUNT(*) FROM chunks WHERE content_words < words")[0],
          "| placeholder-only chunks:", one("SELECT COUNT(*) FROM chunks WHERE flags LIKE '%placeholder%'")[0])
    for role, n in con.execute("SELECT role, COUNT(*) FROM chunks GROUP BY role ORDER BY 2 DESC"):
        print(f"   {role:13s}{n:6d}")


def cmd_docs(con, tender):
    q = "SELECT doc_id, role, words, file FROM documents" + (" WHERE tender_id = ?" if tender else "") + " ORDER BY tender_id, doc_id"
    for row in con.execute(q, (tender,) if tender else ()):
        print(f"{row[0]}  role={row[1]:13s} words={row[2]:6d}  {row[3][:70]}")


def cmd_show(con, tender, roles, chars):
    check_schema(con)
    sql = "SELECT chunk_id, role, location, heading, words, flags, text FROM chunks WHERE tender_id = ?"
    args = [tender]
    if roles:
        sql += f" AND role IN ({','.join('?' * len(roles))})"; args += roles
    for cid, role, location, heading, words, flags, text in con.execute(sql + " ORDER BY chunk_id", args):
        body = text if not chars else re.sub(r"\s+", " ", text)[:chars]
        print(f"[{cid}] role={role} loc={location} words={words}{' [' + flags + ']' if flags else ''} | {heading}\n{body}\n{'-' * 70}")


def print_hit(i, h, plan, full, chars, explain):
    marks = ("  (boilerplate)" if "boilerplate" in h.get("penalty_why", []) else "") + \
            ("  (table-of-contents)" if "toc" in h.get("penalty_why", []) else "") + \
            ("  (form-template)" if "form-template" in h.get("penalty_why", []) else "") + \
            ("  [auto-expanded]" if h.get("kind") == "auto_expansion" else "")
    score_str = f"score={h['score']:.2f} " if "score" in h else ""
    match_str = f"match {h['matched']}/{h['n_groups']} " if "matched" in h else ""
    print(f"#{i} [{h['chunk_id']}]{'*' if h.get('tier') == 2 else ''} {match_str}"
          f"{score_str}role={h['role']} loc={loc(h)} file={h['file'][:40]}{marks}")
    print(f"   heading: {h['heading'][:80]}")
    if explain and "parts" in h:
        p = h["parts"]
        print("   explain: " + " ".join(f"{k}={v:.2f}" for k, v in p.items()) +
              f" penalty={h['penalty']:.2f}{' (' + ','.join(h['penalty_why']) + ')' if h['penalty_why'] else ''}")
    print("   " + (h["text"].replace("\n", "\n   ") if full else snippet(h["text"], plan, chars)) + "\n")


def cmd_search(con, a):
    check_schema(con)
    roles = a.roles.split(",") if a.roles else None
    if not a.query and not a.field:
        sys.exit("Give a query or --field.")
    hits, plan = search(con, a.query, a.tender, roles, a.k, a.field)
    extra = [] if a.no_expand or not hits else expand(con, hits, a.context, a.small_words)
    if a.json:
        print(json.dumps([record(h) for h in hits] + [record(e) for e in extra], indent=2, ensure_ascii=False))
        return
    if not hits:
        print("No results.")
        return
    print(f"{len(hits)} direct match(es)  (concepts: {len(plan['groups'])}; * = from a role the field does not prefer)\n")
    for i, h in enumerate(hits, 1):
        print_hit(i, h, plan, a.full, a.chars, a.explain)
    if extra:
        print("CONTEXT ONLY (not keyword matches - part of the same small file or right next to a match):")
        for r in extra:
            print(f"   [{r['chunk_id']}] ({r['why']}) loc={loc(r)} {r['words']}w | {r['heading'][:60]}")
            if a.full:
                print("      " + r["text"].replace("\n", "\n      "))


def cmd_probe(con, tender, k):
    check_schema(con)
    rows = con.execute("SELECT role, COUNT(*) FROM documents WHERE tender_id = ? GROUP BY role", (tender,)).fetchall()
    print(f"Tender {tender} roles present:", ", ".join(f"{r}({n})" for r, n in rows) or "NONE - check the tender id")
    for name in FIELDS:
        hits, plan = search(con, "", tender, None, k, name)
        print(f"\n== {name} ==")
        for i, h in enumerate(hits, 1):
            print(f"  {i}. [{h['chunk_id']}]{'*' if h['tier'] == 2 else ''} m={h['matched']}/{h['n_groups']} "
                  f"{h['role']} {loc(h)} | {h['heading'][:40]} | {snippet(h['text'], plan, 100)}")
        if not hits:
            print("  (no hits)")


def is_header_like(text, words):
    lines = [l for l in text.splitlines() if l.strip()]
    caps = sum(1 for l in lines if l.upper() == l and any(c.isalpha() for c in l))
    return bool(lines) and words < 80 and (caps / len(lines) >= 0.6 or re.search(r"page\s*\d+\s*(of|/)\s*\d+", text, re.I))


def cmd_audit(con, tender=None):
    check_schema(con)
    w, a = (" WHERE tender_id = ?", (tender,)) if tender else ("", ())
    wa = " AND tender_id = ?" if tender else ""
    q = lambda sql, args=a: con.execute(sql, args).fetchall()
    print("== SIZE ==")
    print("chunks:", q(f"SELECT COUNT(*) FROM chunks{w}")[0][0],
          "| <25 words:", q(f"SELECT COUNT(*) FROM chunks WHERE words < 25{wa}")[0][0],
          "| 25-49:", q(f"SELECT COUNT(*) FROM chunks WHERE words BETWEEN 25 AND 49{wa}")[0][0],
          "| >450:", q(f"SELECT COUNT(*) FROM chunks WHERE words > 450{wa}")[0][0],
          "| >600:", q(f"SELECT COUNT(*) FROM chunks WHERE words > 600{wa}")[0][0])
    print("largest:")
    for cid, role, words, loc_, text in q(f"SELECT chunk_id, role, words, location, text FROM chunks{w} ORDER BY words DESC LIMIT 6"):
        print(f"   [{cid}] {role} {words}w {loc_} | {re.sub(chr(10), ' ', text)[:70]}")
    print("\n== HEADER-LIKE CHUNKS (short, mostly CAPITALS or 'Page x of y') ==")
    n = 0
    for cid, role, words, text in q(f"SELECT chunk_id, role, words, text FROM chunks WHERE words < 80{wa}"):
        if is_header_like(text, words):
            n += 1
            if n <= 10:
                print(f"   [{cid}] {role} {words}w | {re.sub(chr(10), ' ', text)[:90]}")
    print(f"   total: {n}")
    print("\n== TEXT CLEANLINESS (should be empty after a rebuild) ==")
    bad = Counter()
    for (text,) in q(f"SELECT text FROM chunks{w}"):
        c = clean_text(text, Counter())
        if c != text:
            for ch in set(text) - set(c):
                bad[ch] += 1
    if bad:
        for ch, n in bad.most_common(10):
            print(f"   U+{ord(ch):04X} {unicodedata.name(ch, 'unnamed')[:40]:40s} in {n} chunk(s)")
    else:
        print("   no garbled, control or emoji characters found")
    n_ph = q(f"SELECT COUNT(*) FROM chunks WHERE content_words < words{wa}")[0][0]
    print(f"   chunks with placeholder text (kept, excluded from search): {n_ph}")
    print("\n== TABLE-OF-CONTENTS CHUNKS ==")
    for cid, role, words, heading in q(f"SELECT chunk_id, role, words, heading FROM chunks WHERE flags LIKE '%toc%'{wa} LIMIT 8"):
        print(f"   [{cid}] {role} {words}w | {heading[:60]}")
    print("\n== MOST REPEATED LINES (candidates for furniture.txt) ==")
    cnt, tenders, orig = Counter(), defaultdict(set), {}
    for tid, text in q(f"SELECT tender_id, text FROM chunks{w}"):
        for l in text.splitlines():
            if len(l.strip()) >= 20 and not l.lstrip().startswith("|") and not strip_placeholders(l) == "":
                k = norm_line(l)
                cnt[k] += 1; tenders[k].add(tid); orig.setdefault(k, l.strip())
    shown = 0
    for line, c in cnt.most_common(40):
        if c >= 4 and shown < 15:
            print(f"   {c:4d}x in {len(tenders[line]):2d} tender(s) | {orig[line][:100]}")
            shown += 1
    if not shown:
        print("   none repeated 4+ times")
    print("   (to strip a line everywhere, add it as a line in furniture.txt next to tenders.db, then rebuild)")
    print("\n== CITATIONS BY FILE TYPE ==")
    by = defaultdict(lambda: [0, 0, 0])
    for file, page, location, heading in q(f"SELECT file, page_start, location, heading FROM chunks{w}"):
        ext = os.path.splitext(file)[1].lower() or "?"
        by[ext][0] += 1
        by[ext][1] += page is not None
        by[ext][2] += bool(heading) or (location or "").startswith("sheet") or page is not None
    for ext, (tot, pg, cited) in sorted(by.items()):
        print(f"   {ext:6s} chunks={tot:5d}  with page={pg:5d}  with some citation (page/heading/sheet)={cited:5d}")
    print("\n== ROLE COVERAGE PER TENDER ==")
    for tid, in q(f"SELECT DISTINCT tender_id FROM documents{w} ORDER BY 1"):
        roles = dict(con.execute("SELECT role, COUNT(*) FROM documents WHERE tender_id = ? GROUP BY role", (tid,)).fetchall())
        chunks = con.execute("SELECT COUNT(*) FROM chunks WHERE tender_id = ?", (tid,)).fetchone()[0]
        missing = [r for r in ("instructions", "evaluation", "requirements") if r not in roles]
        flag = " ".join(f"{r}={roles[r]}" for r in ("other", "combined") if r in roles)
        print(f"   {tid}  files={sum(roles.values()):3d} chunks={chunks:4d}  missing: {', '.join(missing) or '-':32s} {flag}")


def cmd_eval(con, gold_path, k):
    """gold.csv columns:  tender, field, query, contains, expect, note
       field   : one of the field profiles, or empty (then give query)
       query   : extra words (with a field) or the whole query (without one)
       contains: distinctive phrase copied from the source; use  a || b  for alternatives
       expect  : answer (default) or none  (the document does NOT contain the answer)
       note    : free text"""
    check_schema(con)
    rows = list(csv.DictReader(open(gold_path, encoding="utf-8-sig")))
    ranks, by_field, none_rows, none_ok = [], defaultdict(list), 0, 0
    print(f"{'#':>2} {'tender':6} {'field':12} {'result':14} | phrase")
    for i, row in enumerate(rows, 1):
        tid = (row.get("tender") or "").strip()
        if tid.isdigit() and not con.execute("SELECT 1 FROM chunks WHERE tender_id = ? LIMIT 1", (tid,)).fetchone():
            tid = tid.zfill(3)
        field, query = (row.get("field") or "").strip(), (row.get("query") or "").strip()
        expect = (row.get("expect") or "answer").strip().lower()
        label = field or "query"
        if field and field not in FIELDS:
            print(f"{i:>2} {tid:6} {field:12} SKIPPED        | unknown field (use: {', '.join(sorted(FIELDS))})"); continue
        if not (field or query):
            print(f"{i:>2} {tid:6} {'-':12} SKIPPED        | needs a field or a query"); continue
        hits, plan = search(con, query, tid, None, 30, field or None)
        if expect == "none":
            none_rows += 1
            top = hits[0] if hits else None
            ok = top is None or top["cov"] < 0.67
            none_ok += ok
            print(f"{i:>2} {tid:6} {label:12} {'NONE-OK' if ok else 'NONE-FALSEHIT':14} | (answer not in documents) "
                  f"top concepts {top['matched']}/{top['n_groups'] if top else 0}" if top else
                  f"{i:>2} {tid:6} {label:12} NONE-OK         | (answer not in documents) nothing retrieved")
            continue
        alts = [norm_words(p) for p in (row.get("contains") or "").split("||") if norm_words(p)]
        if not alts:
            print(f"{i:>2} {tid:6} {label:12} SKIPPED        | needs 'contains'"); continue
        has = lambda text: any(f" {p} " in f" {norm_words(text)} " for p in alts)
        home = [(cid, role) for cid, role, text in con.execute(
            "SELECT chunk_id, role, text FROM chunks WHERE tender_id = ?", (tid,)) if has(text)]
        if not home:
            print(f"{i:>2} {tid:6} {label:12} BADGOLD        | phrase not in any chunk of this tender: {alts[0][:50]}")
            continue
        rank = next((j for j, h in enumerate(hits, 1) if has(h["text"])), None)
        ranks.append(rank)
        by_field[label].append(rank)
        status = f"HIT@{rank}" if rank and rank <= k else (f"MISS (rank {rank})" if rank else "MISS (not top 30)")
        print(f"{i:>2} {tid:6} {label:12} {status:14} | {alts[0][:50]}")
        if not rank or rank > 1:
            top = hits[0] if hits else None
            print(f"     answer lives in: {', '.join(f'[{c}] {r}' for c, r in home[:3])}")
            if top and rank != 1:
                print(f"     top result was:  [{top['chunk_id']}] {top['role']} | {top['heading'][:40]} | "
                      f"m={top['matched']}/{top['n_groups']} score={top['score']:.2f}")
    n = len(ranks)
    if n:
        at = lambda m, rs: sum(1 for r in rs if r and r <= m)
        print(f"\nSCORE over {n} answer rows: hit@1 {at(1, ranks)}/{n}  hit@3 {at(3, ranks)}/{n}  hit@5 {at(5, ranks)}/{n}  "
              f"MRR {sum(1 / r for r in ranks if r) / n:.2f}")
        for f, rs in sorted(by_field.items()):
            print(f"   {f:12s} hit@1 {at(1, rs)}/{len(rs)}  hit@3 {at(3, rs)}/{len(rs)}  hit@5 {at(5, rs)}/{len(rs)}")
    if none_rows:
        print(f"MISSING-ANSWER rows: {none_ok}/{none_rows} correctly low-confidence (top chunk covers < 2/3 of the concepts)")
    if not n and not none_rows:
        print("\nNo scorable rows.")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build"); b.add_argument("src"); b.add_argument("db"); b.add_argument("--furniture")
    b.add_argument("--placeholders")
    s = sub.add_parser("search"); s.add_argument("db"); s.add_argument("query", nargs="?", default="")
    s.add_argument("--tender"); s.add_argument("--roles"); s.add_argument("--k", type=int, default=5)
    s.add_argument("--field", choices=sorted(FIELDS)); s.add_argument("--full", action="store_true")
    s.add_argument("--chars", type=int, default=300); s.add_argument("--context", type=int, default=1)
    s.add_argument("--no-expand", action="store_true"); s.add_argument("--small-words", type=int, default=1200)
    s.add_argument("--explain", action="store_true"); s.add_argument("--json", action="store_true")
    t = sub.add_parser("stats"); t.add_argument("db")
    d = sub.add_parser("docs"); d.add_argument("db"); d.add_argument("--tender")
    w = sub.add_parser("show"); w.add_argument("db"); w.add_argument("--tender", required=True)
    w.add_argument("--roles"); w.add_argument("--chars", type=int, default=0)
    p = sub.add_parser("probe"); p.add_argument("db"); p.add_argument("--tender", required=True)
    p.add_argument("--k", type=int, default=3)
    u = sub.add_parser("audit"); u.add_argument("db"); u.add_argument("--tender")
    e = sub.add_parser("eval"); e.add_argument("db"); e.add_argument("gold"); e.add_argument("--k", type=int, default=5)
    a = ap.parse_args()
    if a.cmd == "build":
        return build(a.src, a.db, a.furniture, a.placeholders)
    con = sqlite3.connect(a.db)
    con.row_factory = sqlite3.Row if a.cmd in ("search", "probe", "eval") else None
    if a.cmd == "stats":
        stats(con)
    elif a.cmd == "docs":
        cmd_docs(con, a.tender)
    elif a.cmd == "show":
        cmd_show(con, a.tender, a.roles.split(",") if a.roles else None, a.chars)
    elif a.cmd == "audit":
        cmd_audit(con, a.tender)
    elif a.cmd == "eval":
        cmd_eval(con, a.gold, a.k)
    elif a.cmd == "probe":
        cmd_probe(con, a.tender, a.k)
    else:
        cmd_search(con, a)


if __name__ == "__main__":
    main()