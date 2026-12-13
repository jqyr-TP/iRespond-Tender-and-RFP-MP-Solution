"""
Draft Exporter - writes generated proposal sections to Word files.

Layout rules (example template, expected to be edited later):
- One subfolder per draft run: Draft Proposals/<TenderName>
  Later runs for the same tender never overwrite earlier ones:
  Draft Proposals/<TenderName>_2nd_draft, <TenderName>_3rd_draft, ...
- One file per annex: <TenderName>_<AnnexName>.docx (no date or time in the name)
- Document content: large annex title, date (YYYY/MM/DD), body, sign-off with company name only.
- No generation statistics in the document.
"""
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Optional

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_DRAFTS_ROOT = BASE_DIR / "Draft Proposals"
DEFAULT_TENDERS_DIR = BASE_DIR / "Tender Documents (Combined)" / "Preprocessed Tenders"


# ---------------------------------------------------------------- naming helpers

def _safe_name(text: str) -> str:
    """Make text safe for a Windows file/folder name: words joined by underscores."""
    text = text.replace("&", "and")
    text = re.sub(r"[^A-Za-z0-9]+", "_", text)
    return text.strip("_")


def ordinal(n: int) -> str:
    """1 -> 1st, 2 -> 2nd, 3 -> 3rd, 4 -> 4th, 11 -> 11th, 21 -> 21st."""
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def get_tender_name(tender_id: str, tenders_dir: Path = DEFAULT_TENDERS_DIR) -> str:
    """
    Tender name taken from the preprocessed tender folder, e.g.
    '009_HDB_Application_Development' -> 'HDB_Application_Development'.
    Falls back to 'Tender_<id>' if no folder matches.
    """
    tenders_dir = Path(tenders_dir)
    if tenders_dir.exists():
        for folder in sorted(tenders_dir.iterdir()):
            if folder.is_dir() and folder.name.startswith(f"{tender_id}_"):
                name = _safe_name(folder.name[len(tender_id) + 1:])
                if name:
                    return name
    logger.warning(f"No tender folder found for {tender_id}; using generic name")
    return f"Tender_{tender_id}"


def create_draft_folder(tender_name: str, drafts_root: Path = DEFAULT_DRAFTS_ROOT) -> Path:
    """
    Create and return the folder for a new draft run. Existing drafts are never touched.
      first run : <root>/<tender_name>
      later runs: <root>/<tender_name>_2nd_draft, _3rd_draft, _4th_draft, ...
    """
    drafts_root = Path(drafts_root)
    drafts_root.mkdir(parents=True, exist_ok=True)

    folder = drafts_root / tender_name
    n = 1
    while folder.exists():
        n += 1
        folder = drafts_root / f"{tender_name}_{ordinal(n)}_draft"

    folder.mkdir(parents=False, exist_ok=False)
    return folder


# ---------------------------------------------------------------- text cleanup

_GREETING = re.compile(r"^dear\b", re.I)
_SIGNOFF_LINE = re.compile(
    r"^(sincerely|best regards|kind regards|warm regards|regards|respectfully|"
    r"yours (sincerely|faithfully|truly))\s*[,.!]?$", re.I)
_PLACEHOLDER_SIGNATURE = re.compile(
    r"^\[(your )?(name|title|position|designation|signature|contact)[^\]]*\]$", re.I)
_THANKS_LINE = re.compile(r"^thank you for (considering|your consideration|reviewing)\b.*$", re.I)


def _plain(line: str) -> str:
    """Line with markdown emphasis, heading marks and trailing colon removed."""
    line = re.sub(r"^#+\s*", "", line.strip())
    line = line.replace("**", "").replace("__", "").strip()
    return line.rstrip(":").strip()


def clean_body(text: str, title: str, company_name: str) -> list:
    """
    Remove things the document template adds itself and return cleaned lines:
    - a repeated title/heading at the start
    - a greeting ('Dear ...') at the start
    - a sign-off, thank-you line, or signature placeholder at the end
    """
    lines = [l.rstrip() for l in text.strip().splitlines()]

    def is_blank(l):
        return not l.strip()

    # Leading: blank lines, repeated title, greeting
    while lines:
        if is_blank(lines[0]):
            lines.pop(0)
        elif _plain(lines[0]).lower() == title.lower():
            lines.pop(0)
        elif _GREETING.match(lines[0].strip()):
            lines.pop(0)
        else:
            break

    # Trailing: blanks, sign-off words, signature placeholders, thank-you, company name
    company_re = re.compile(rf"^{re.escape(company_name)}(\s+pte\.?\s+ltd\.?)?\.?$", re.I)
    while lines:
        last = _plain(lines[-1])
        if (is_blank(lines[-1]) or _SIGNOFF_LINE.match(last)
                or _PLACEHOLDER_SIGNATURE.match(last) or _THANKS_LINE.match(last)
                or company_re.match(last)):
            lines.pop()
        else:
            break

    return lines


_BOLD_SPLIT = re.compile(r"(\*\*[^*]+\*\*)")


def _add_inline(paragraph, text: str):
    """Add text to a paragraph, turning **bold** markdown into real bold runs."""
    for part in _BOLD_SPLIT.split(text):
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            paragraph.add_run(part[2:-2]).bold = True
        elif part:
            paragraph.add_run(part.replace("**", ""))


def _add_body(doc, lines: list):
    """Write cleaned lines into the document: headings, bullets, paragraphs."""
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue

        # Whole-line bold or markdown heading -> bold sub-heading paragraph
        whole_bold = re.fullmatch(r"\*\*(.+?)\*\*:?", stripped)
        if stripped.startswith("#") or whole_bold:
            p = doc.add_paragraph()
            p.add_run(_plain(stripped)).bold = True
            continue

        bullet = re.match(r"^[-*\u2022]\s+(.*)$", stripped)
        if bullet:
            _add_inline(doc.add_paragraph(style="List Bullet"), bullet.group(1))
            continue

        _add_inline(doc.add_paragraph(), stripped)


# ---------------------------------------------------------------- document

def save_draft(content: str, annex_title: str, tender_name: str, folder: Path,
               company_name: str = "Hosho Digital",
               written_on: Optional[datetime] = None) -> Path:
    """
    Save one annex as a Word file in `folder`.
    File name: <tender_name>_<annex_name>.docx
    """
    written_on = written_on or datetime.now()
    doc = Document()
    doc.core_properties.author = company_name
    doc.core_properties.title = f"{tender_name} - {annex_title}"

    # Large annex title
    doc.add_heading(annex_title, level=0)

    # Date only, YYYY/MM/DD
    doc.add_paragraph(f"Date: {written_on.strftime('%Y/%m/%d')}")

    # Body
    _add_body(doc, clean_body(content, annex_title, company_name))

    # Sign-off: company name only
    doc.add_paragraph()
    signoff = doc.add_paragraph()
    signoff.alignment = WD_ALIGN_PARAGRAPH.LEFT
    signoff.add_run(company_name).bold = True

    path = Path(folder) / f"{tender_name}_{_safe_name(annex_title)}.docx"
    doc.save(str(path))
    return path
