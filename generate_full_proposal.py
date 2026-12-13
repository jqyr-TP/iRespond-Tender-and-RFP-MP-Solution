"""
Generate draft proposal sections for a tender and save them as Word files.

Usage:
    python generate_full_proposal.py [TENDER_ID]      (default: 005)

Output: Draft Proposals/<TenderName>/<TenderName>_<AnnexName>.docx
A repeat run for the same tender writes to <TenderName>_2nd_draft, _3rd_draft, ...
and never touches earlier drafts.
"""
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))
from app.services import OllamaClient, ChunkRetriever, ProposalGenerator
from app.services.draft_exporter import get_tender_name, create_draft_folder, save_draft
from app.prompts.hosho_profile import get_hosho_profile, get_company_name

DEFAULT_TENDER_ID = "005"

# (section id, annex title shown in the document, target words)
SECTIONS = [
    ("executive_summary", "Executive Summary", 400),
    ("scope_of_work", "Scope of Work", 600),
    ("team_experience", "Team & Experience", 500),
    ("about_us", "About Us", 400),
    ("commercials", "Commercials", 400),
]

logging.basicConfig(level=logging.WARNING)


def main():
    tender_id = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_TENDER_ID
    company = get_company_name()

    ollama = OllamaClient(model="llama3.2")
    if not ollama.is_available():
        print("ERROR: Ollama not running. Start with: ollama serve")
        sys.exit(1)

    retriever = ChunkRetriever("SQLite DB/tenders.db")
    if not retriever.search("", tender_id, field="scope", k=1):
        print(f"ERROR: Tender {tender_id} not found in database")
        sys.exit(1)

    generator = ProposalGenerator(ollama, retriever, company_profile=get_hosho_profile())

    tender_name = get_tender_name(tender_id)
    folder = create_draft_folder(tender_name)
    print(f"Tender {tender_id}: {tender_name}")
    print(f"Saving to: {folder}\n")

    saved = 0
    for section_id, annex_title, target_words in SECTIONS:
        print(f"Generating {annex_title}... ", end="", flush=True)
        try:
            result = generator.generate_section(tender_id, section_id, target_words=target_words)
            path = save_draft(result["content"], annex_title, tender_name, folder, company)
            print(f"saved {path.name}")
            saved += 1
        except Exception as e:
            print(f"FAILED: {e}")

    print(f"\n{saved}/{len(SECTIONS)} annexes saved in {folder}")


if __name__ == "__main__":
    main()
