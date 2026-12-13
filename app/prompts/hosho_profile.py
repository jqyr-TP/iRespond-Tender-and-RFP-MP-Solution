"""
Hosho Digital Company Profile for Tender Proposals

Only the company name is fixed. Everything in [SQUARE BRACKETS] is a placeholder
to be replaced with real company data later. The prompts tell the LLM to copy
bracketed placeholders through verbatim rather than inventing figures.
"""

COMPANY_NAME = "Hosho Digital"

HOSHO_DIGITAL_PROFILE = """
Company Name: Hosho Digital
Established: [YEAR ESTABLISHED]
Registration: [UEN / REGISTRATION NUMBER]

About Hosho Digital:
[COMPANY OVERVIEW - one or two sentences on what Hosho Digital does]

Core Capabilities:
- [CORE CAPABILITY 1]
- [CORE CAPABILITY 2]
- [CORE CAPABILITY 3]

Industry Expertise:
- [INDUSTRY / SECTOR 1]
- [INDUSTRY / SECTOR 2]

Track Record:
- [NUMBER] projects delivered
- [KEY PAST PROJECT 1]
- [KEY PAST PROJECT 2]

Certifications & Compliance:
- [CERTIFICATION 1]
- [CERTIFICATION 2]

Technology Partnerships:
- [PARTNER 1]
- [PARTNER 2]

Team Composition:
- [TEAM SIZE] technology professionals
- [NUMBER] specialists in [DISCIPLINE]
- Average team experience: [YEARS] years

Values & Approach:
- [VALUE / APPROACH 1]
- [VALUE / APPROACH 2]
"""


def get_hosho_profile() -> str:
    """Return the Hosho Digital company profile (placeholders included)."""
    return HOSHO_DIGITAL_PROFILE


def get_company_name() -> str:
    """Return the company name used for sign-offs."""
    return COMPANY_NAME


if __name__ == "__main__":
    print(HOSHO_DIGITAL_PROFILE)
