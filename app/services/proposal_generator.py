"""
Proposal Generator Service - RAG Pipeline (Retrieval-Augmented Generation)

Orchestrates the complete pipeline:
1. Retrieve relevant tender chunks (ChunkRetriever)
2. Format context for LLM
3. Build section-specific prompt
4. Generate content with Ollama
5. Return generated section

This is the core of the chunk-to-Ollama pipeline.
"""
import logging
from typing import Dict, Optional, List
from datetime import datetime

from .ollama_client import OllamaClient, OllamaError
from .chunk_retriever import ChunkRetriever, ChunkRetrieverError
from ..prompts.section_prompts import get_section_prompt, EXAMPLE_COMPANY_PROFILE

logger = logging.getLogger(__name__)


# Field mapping for different sections
SECTION_FIELD_MAPPING = {
    'executive_summary': 'scope',
    'about_us': None,  # No retrieval needed, uses company profile
    'scope_of_work': 'scope',
    'technical_approach': 'scope',
    'team_experience': 'mandatory',  # Personnel requirements (note: 'requirements' is not a valid field profile)
    'compliance_matrix': 'mandatory',
    'commercials': 'budget',
    'appendix': 'submission'
}

# Query hints for each section
SECTION_QUERY_HINTS = {
    'executive_summary': 'objectives purpose project overview',
    'scope_of_work': 'scope deliverables services requirements specifications',
    'technical_approach': 'technical requirements specifications methodology',
    'team_experience': 'personnel team qualifications experience certifications',
    'commercials': 'price budget payment terms cost',
    'appendix': 'submission documents required annexures'
}


class ProposalGenerator:
    """
    Service for generating proposal sections using RAG.
    
    Pipeline:
    1. Retrieve relevant chunks from tender
    2. Format as context
    3. Build prompt with context + company profile
    4. Generate with Ollama
    5. Return formatted result
    """
    
    def __init__(self, 
                 ollama_client: OllamaClient,
                 chunk_retriever: ChunkRetriever,
                 company_profile: Optional[str] = None):
        """
        Initialize proposal generator.
        
        Args:
            ollama_client: Initialized OllamaClient instance
            chunk_retriever: Initialized ChunkRetriever instance
            company_profile: Company profile text (uses example if not provided)
        """
        self.ollama = ollama_client
        self.retriever = chunk_retriever
        self.company_profile = company_profile or EXAMPLE_COMPANY_PROFILE
        
        logger.info("Initialized ProposalGenerator")
    
    def generate_section(self, 
                        tender_id: str,
                        section_name: str,
                        custom_query: Optional[str] = None,
                        min_words: int = 300,
                        target_words: int = 500,
                        max_words: int = 800,
                        temperature: float = 0.7,
                        retrieval_k: int = 5) -> Dict:
        """
        Generate a proposal section using RAG pipeline.
        
        Args:
            tender_id: Tender ID to retrieve chunks from
            section_name: Section name (executive_summary, scope_of_work, etc.)
            custom_query: Optional custom query for retrieval (overrides default)
            min_words: Minimum word count for section
            target_words: Target word count
            max_words: Maximum word count
            temperature: LLM temperature (0.0-1.0)
            retrieval_k: Number of chunks to retrieve
            
        Returns:
            Dict containing:
                - section_name: str
                - content: str (generated text)
                - word_count: int
                - retrieved_chunks: List[str] (chunk IDs used)
                - retrieval_query: str
                - generated_at: str (timestamp)
                - temperature: float
        """
        logger.info(f"Generating section '{section_name}' for tender {tender_id}")
        
        try:
            # Step 1: Retrieve relevant chunks
            field = SECTION_FIELD_MAPPING.get(section_name)
            query = custom_query or SECTION_QUERY_HINTS.get(section_name, '')
            
            if section_name == 'about_us':
                # About Us doesn't need tender retrieval, just company profile
                chunks = []
                tender_context = "[This section is based on company profile, not specific tender requirements]"
            else:
                logger.info(f"Retrieving chunks with field={field}, query='{query[:50]}...'")
                chunks = self.retriever.search(
                    query=query,
                    tender_id=tender_id,
                    field=field,
                    k=retrieval_k,
                    auto_expand=True
                )
                
                if not chunks:
                    logger.warning(f"No chunks retrieved for section {section_name}")
                    tender_context = "[Limited information found in tender documents for this section]"
                else:
                    tender_context = self.retriever.format_chunks_for_llm(chunks)
            
            # Step 2: Build prompt
            logger.info("Building prompt template")
            prompt = get_section_prompt(
                section_name=section_name,
                tender_context=tender_context,
                company_profile=self.company_profile,
                min_words=min_words,
                target_words=target_words,
                max_words=max_words
            )
            
            # Step 3: Generate with Ollama
            logger.info(f"Generating with Ollama (temp={temperature})")
            start_time = datetime.now()
            
            content = self.ollama.generate(
                prompt=prompt,
                temperature=temperature,
                max_tokens=max_words * 2  # Give LLM some headroom
            )
            
            elapsed = (datetime.now() - start_time).total_seconds()
            
            # Step 4: Post-process and return
            word_count = len(content.split())
            chunk_ids = [c['chunk_id'] for c in chunks]
            
            logger.info(f"Generated {word_count} words in {elapsed:.1f}s")
            
            if word_count < min_words:
                logger.warning(f"Generated content is below minimum ({word_count} < {min_words})")
            elif word_count > max_words:
                logger.warning(f"Generated content exceeds maximum ({word_count} > {max_words})")
            
            result = {
                'section_name': section_name,
                'content': content,
                'word_count': word_count,
                'retrieved_chunks': chunk_ids,
                'retrieval_query': query,
                'retrieval_field': field,
                'num_chunks_retrieved': len(chunks),
                'generated_at': datetime.now().isoformat(),
                'generation_time_seconds': elapsed,
                'temperature': temperature,
                'target_words': target_words,
                'prompt_length': len(prompt)
            }
            
            return result
            
        except ChunkRetrieverError as e:
            logger.error(f"Chunk retrieval failed: {e}")
            raise ProposalGeneratorError(f"Failed to retrieve chunks: {e}")
        
        except OllamaError as e:
            logger.error(f"Ollama generation failed: {e}")
            raise ProposalGeneratorError(f"Failed to generate section: {e}")
        
        except Exception as e:
            logger.error(f"Unexpected error in generate_section: {e}")
            raise ProposalGeneratorError(f"Unexpected error: {e}")
    
    def regenerate_section(self,
                          tender_id: str,
                          section_name: str,
                          custom_instruction: str,
                          previous_content: Optional[str] = None,
                          **kwargs) -> Dict:
        """
        Regenerate a section with custom instructions.
        
        Args:
            tender_id: Tender ID
            section_name: Section name
            custom_instruction: User's custom instruction (e.g., "Make it more concise")
            previous_content: Optional previous version to reference
            **kwargs: Additional arguments passed to generate_section
            
        Returns:
            Dict with generated section (same format as generate_section)
        """
        logger.info(f"Regenerating section '{section_name}' with custom instruction")
        
        # Build custom query that includes the instruction
        base_query = SECTION_QUERY_HINTS.get(section_name, '')
        custom_query = f"{base_query} {custom_instruction}"
        
        # If previous content provided, could include it in context
        # (For now, just using custom query)
        
        return self.generate_section(
            tender_id=tender_id,
            section_name=section_name,
            custom_query=custom_query,
            **kwargs
        )
    
    def generate_all_sections(self, tender_id: str, 
                             sections: Optional[List[str]] = None,
                             **kwargs) -> Dict[str, Dict]:
        """
        Generate multiple sections in sequence.
        
        Args:
            tender_id: Tender ID
            sections: List of section names (uses default 7 sections if None)
            **kwargs: Additional arguments for generate_section
            
        Returns:
            Dict mapping section_name to result dict
        """
        if sections is None:
            sections = [
                'about_us',
                'executive_summary',
                'scope_of_work',
                'team_experience',
                'commercials',
                'appendix'
            ]
        
        logger.info(f"Generating {len(sections)} sections for tender {tender_id}")
        
        results = {}
        for section_name in sections:
            try:
                logger.info(f"Generating section {section_name}...")
                result = self.generate_section(
                    tender_id=tender_id,
                    section_name=section_name,
                    **kwargs
                )
                results[section_name] = result
                logger.info(f"✓ Completed {section_name} ({result['word_count']} words)")
                
            except Exception as e:
                logger.error(f"Failed to generate {section_name}: {e}")
                results[section_name] = {
                    'error': str(e),
                    'section_name': section_name,
                    'generated_at': datetime.now().isoformat()
                }
        
        logger.info(f"Completed generation of {len(results)} sections")
        return results


class ProposalGeneratorError(Exception):
    """Custom exception for proposal generation errors"""
    pass


# Example usage
if __name__ == "__main__":
    import sys
    
    # Setup logging
    logging.basicConfig(
        level=logging.INFO,
        format='[%(asctime)s] %(levelname)s in %(module)s: %(message)s'
    )
    
    # Initialize components
    print("🤖 Initializing components...")
    
    ollama = OllamaClient(model="llama3.2")
    if not ollama.is_available():
        print("❌ Ollama is not running. Start it with: ollama serve")
        sys.exit(1)
    
    retriever = ChunkRetriever(db_path="SQLite DB/tenders.db")
    
    generator = ProposalGenerator(
        ollama_client=ollama,
        chunk_retriever=retriever
    )
    
    print("✅ Components initialized\n")
    
    # Test: Generate Executive Summary for tender 006
    print("📝 Generating Executive Summary for tender 006...")
    print("=" * 70)
    
    result = generator.generate_section(
        tender_id="006",
        section_name="executive_summary",
        target_words=400
    )
    
    print(f"\n✅ Generated {result['word_count']} words in {result['generation_time_seconds']:.1f}s")
    print(f"📊 Used {result['num_chunks_retrieved']} chunks from tender")
    print(f"🔍 Retrieval query: {result['retrieval_query']}")
    print(f"\n📄 Content:\n")
    print(result['content'])
    print("\n" + "=" * 70)
    
    # Show retrieved chunks used
    print(f"\n📚 Chunks used: {', '.join(result['retrieved_chunks'][:5])}")
