"""
Prompt Templates for Proposal Section Generation

Each section has a specialized prompt template optimized for that content type.
Templates include placeholders for tender context, company profile, and formatting instructions.
"""

EXECUTIVE_SUMMARY_PROMPT = """You are writing the Executive Summary section for a tender proposal.

COMPANY PROFILE:
{company_profile}

TENDER CONTEXT (from tender documents):
{tender_context}

Write a compelling Executive Summary ({target_words} words) that:
1. Briefly introduces our company and demonstrates our qualifications
2. Shows clear understanding of the tender requirements and objectives
3. Highlights our key value propositions and competitive advantages
4. Summarizes our proposed approach and expected outcomes
5. Conveys confidence, professionalism, and enthusiasm for the project

IMPORTANT INSTRUCTIONS:
- Use professional business tone
- Reference specific requirements from the tender where relevant (cite the page/section)
- Focus on benefits and value to the client
- Be concise and impactful - every sentence should add value
- Target length: {target_words} words (aim for {min_words}-{max_words} words)
- Do NOT use placeholder text like "[Company Name]" - use the actual company name from the profile

Write the Executive Summary now:"""

ABOUT_US_PROMPT = """You are writing the "About Us" section for a tender proposal.

COMPANY PROFILE:
{company_profile}

TENDER CONTEXT (what they're looking for):
{tender_context}

Write an "About Us" section ({target_words} words) that:
1. Introduces our company with key facts (established, size, locations)
2. Describes our core capabilities and areas of expertise
3. Highlights relevant experience and track record
4. Showcases certifications, accreditations, and industry recognition
5. Demonstrates why we're qualified for this specific tender

IMPORTANT INSTRUCTIONS:
- Use confident but factual tone
- Include specific numbers and achievements where available
- Relate our capabilities to tender requirements
- Target length: {target_words} words (aim for {min_words}-{max_words} words)
- Structure with clear paragraphs

Write the About Us section now:"""

SCOPE_OF_WORK_PROMPT = """You are writing the "Scope of Work / Technical Approach" section for a tender proposal.

COMPANY PROFILE:
{company_profile}

TENDER REQUIREMENTS (from tender documents):
{tender_context}

Write a comprehensive Scope of Work section ({target_words} words) that:
1. Demonstrates clear understanding of the project scope and objectives
2. Outlines our proposed technical approach and methodology
3. Describes key deliverables and milestones
4. Explains how we will meet each major technical requirement
5. Highlights our relevant technical capabilities and tools
6. Addresses any specific challenges or considerations mentioned in the tender

IMPORTANT INSTRUCTIONS:
- Use clear, technical but accessible language
- Include specific references to tender requirements (e.g., "As specified in Section 3.2...")
- Structure logically: Understanding → Approach → Deliverables → Implementation
- Be specific about HOW we will deliver, not just WHAT we will deliver
- Target length: {target_words} words (aim for {min_words}-{max_words} words)

Write the Scope of Work section now:"""

TEAM_EXPERIENCE_PROMPT = """You are writing the "Team & Experience" section for a tender proposal.

COMPANY PROFILE:
{company_profile}

TENDER REQUIREMENTS (team requirements from tender):
{tender_context}

Write a Team & Experience section ({target_words} words) that:
1. Describes our proposed project team structure and roles
2. Highlights relevant qualifications, certifications, and experience
3. Showcases our team's track record with similar projects
4. Demonstrates we meet any specific personnel requirements from the tender
5. Conveys our team's capability, reliability, and commitment

IMPORTANT INSTRUCTIONS:
- Use confident but professional tone
- Reference specific tender requirements for team composition
- Include relevant years of experience and certifications
- Mention past projects of similar scope if applicable
- Target length: {target_words} words (aim for {min_words}-{max_words} words)

Write the Team & Experience section now:"""

COMMERCIALS_PROMPT = """You are writing the "Commercials" section for a tender proposal.

COMPANY PROFILE:
{company_profile}

TENDER REQUIREMENTS (pricing requirements from tender):
{tender_context}

Write a Commercials section ({target_words} words) that:
1. Presents our pricing approach clearly and transparently
2. Explains our pricing breakdown and what's included
3. Addresses any specific pricing requirements from the tender
4. Highlights value for money and cost-effectiveness
5. Mentions payment terms and any relevant commercial details

IMPORTANT INSTRUCTIONS:
- Use clear, straightforward language
- Reference tender's pricing schedule format if mentioned
- Emphasize value and ROI, not just cost
- Address any cost-related requirements from tender
- Target length: {target_words} words (aim for {min_words}-{max_words} words)
- Note: Actual prices will be filled in separate price schedule

Write the Commercials section now:"""

APPENDIX_PROMPT = """You are writing the "Appendix" section introduction for a tender proposal.

COMPANY PROFILE:
{company_profile}

TENDER REQUIREMENTS (documents required from tender):
{tender_context}

Write a brief Appendix section introduction ({target_words} words) that:
1. Lists the supporting documents included in the appendix
2. References any mandatory submission documents mentioned in the tender
3. Provides context for how these documents support our proposal

IMPORTANT INSTRUCTIONS:
- Use clear, organized format (bullet points or numbered list acceptable)
- Reference specific tender requirements for submission documents
- Be concise and factual
- Target length: {target_words} words (aim for {min_words}-{max_words} words)

Write the Appendix section introduction now:"""


OUTPUT_FORMAT_RULES = """

OUTPUT FORMAT RULES (apply to everything you write):
- Write the body text only. Do NOT start with a title or heading (the document adds the title).
- Do NOT write a greeting, a closing line, "Sincerely", "Thank you for considering our proposal", or any signature or name. The document adds the sign-off.
- Do NOT use markdown symbols such as ** or #. Use plain paragraphs. For lists, start each item with "- ".
- Items in [SQUARE BRACKETS] in the company profile are placeholders. Copy them exactly as written, in brackets. Never invent company facts, numbers, clients or certifications that are not in the profile.
- Do NOT commit the company to contractual obligations (such as paying liquidated damages or accepting specific clauses). Describe the approach only."""


def get_section_prompt(section_name: str, tender_context: str, 
                      company_profile: str, 
                      min_words: int = 300, 
                      target_words: int = 500, 
                      max_words: int = 800) -> str:
    """
    Get the prompt template for a specific section with values filled in.
    
    Args:
        section_name: Section name (executive_summary, scope_of_work, etc.)
        tender_context: Formatted tender chunks
        company_profile: Company profile text
        min_words: Minimum word count
        target_words: Target word count
        max_words: Maximum word count
        
    Returns:
        Complete prompt ready for LLM
    """
    # Map section names to prompt templates
    prompts = {
        'executive_summary': EXECUTIVE_SUMMARY_PROMPT,
        'about_us': ABOUT_US_PROMPT,
        'scope_of_work': SCOPE_OF_WORK_PROMPT,
        'technical_approach': SCOPE_OF_WORK_PROMPT,  # Same as scope
        'team_experience': TEAM_EXPERIENCE_PROMPT,
        'commercials': COMMERCIALS_PROMPT,
        'appendix': APPENDIX_PROMPT
    }
    
    template = prompts.get(section_name)
    if not template:
        raise ValueError(f"Unknown section: {section_name}. Available: {list(prompts.keys())}")
    
    # Fill in template
    prompt = template.format(
        company_profile=company_profile,
        tender_context=tender_context,
        min_words=min_words,
        target_words=target_words,
        max_words=max_words
    )
    return prompt + OUTPUT_FORMAT_RULES


# Example company profile for testing
EXAMPLE_COMPANY_PROFILE = """
Company Name: ACME Digital Solutions Pte Ltd
Established: 2005
Registration: 201234567A

About ACME:
ACME Digital Solutions is a leading IT solutions provider in Singapore with over 20 years of experience delivering innovative technology solutions to government agencies and enterprises. We specialize in cloud infrastructure, data center management, cybersecurity, and digital transformation.

Core Capabilities:
- Cloud Infrastructure & Migration (AWS, Azure, Google Cloud)
- Data Center Design & Operations
- Cybersecurity Solutions & Compliance
- IT Service Management (ITIL certified)
- Application Development & Integration

Track Record:
- Successfully delivered 150+ projects for public sector clients
- Managed 50+ data centers across APAC region
- ISO 27001:2013 certified for Information Security
- ISO 9001:2015 certified for Quality Management
- Certified by CSA (Cyber Security Agency of Singapore)

Team:
- 200+ IT professionals
- 50+ certified cloud architects
- 30+ cybersecurity specialists
- Average team experience: 10+ years

Certifications:
- ISO 27001:2013 (Information Security)
- ISO 9001:2015 (Quality Management)
- ISO 20000-1:2018 (IT Service Management)
- AWS Advanced Consulting Partner
- Microsoft Gold Partner
"""

if __name__ == "__main__":
    # Test prompt generation
    section = "executive_summary"
    tender_context = """
    [From: Instructions to Tenderers, p.5]
    The objective is to implement a comprehensive data center monitoring system
    that provides 24/7 visibility into server performance, network health, and
    environmental conditions.
    
    [From: Evaluation Criteria, section 3.2]
    Technical capability will be weighted at 70%. Price will be weighted at 30%.
    """
    
    prompt = get_section_prompt(
        section_name=section,
        tender_context=tender_context,
        company_profile=EXAMPLE_COMPANY_PROFILE,
        target_words=500
    )
    
    print("Generated Prompt:")
    print("=" * 70)
    print(prompt)
    print("=" * 70)
