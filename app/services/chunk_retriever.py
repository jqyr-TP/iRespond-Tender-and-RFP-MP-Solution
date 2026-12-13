"""
Chunk Retriever Service - Wrapper around chunk_tenders.py search

Provides clean interface for retrieving tender chunks with field-aware search.
Formats results for LLM consumption with proper citations.
"""
import logging
import sqlite3
import sys
from pathlib import Path
from typing import List, Dict, Optional
from datetime import datetime, timedelta

# Add scripts directory to path to import chunk_tenders
scripts_path = Path(__file__).resolve().parent.parent.parent / "scripts"
sys.path.insert(0, str(scripts_path))

try:
    from chunk_tenders import search, expand
except ImportError as e:
    logging.error(f"Failed to import chunk_tenders.py: {e}")
    raise

logger = logging.getLogger(__name__)


class ChunkRetriever:
    """Service for retrieving tender chunks with field-aware search"""
    
    def __init__(self, db_path: str, cache_ttl: int = 3600):
        """
        Initialize chunk retriever.
        
        Args:
            db_path: Path to chunks SQLite database
            cache_ttl: Cache time-to-live in seconds (default: 1 hour)
        """
        self.db_path = db_path
        self.cache_ttl = cache_ttl
        self._cache = {}  # Simple in-memory cache
        
        # Test database connection
        try:
            con = sqlite3.connect(db_path)
            con.close()
            logger.info(f"Initialized ChunkRetriever with database: {db_path}")
        except Exception as e:
            logger.error(f"Failed to connect to database {db_path}: {e}")
            raise
    
    def search(self, query: str, tender_id: str, 
               field: Optional[str] = None,
               k: int = 5, 
               auto_expand: bool = True) -> List[Dict]:
        """
        Search for chunks using field-aware retrieval.
        
        Args:
            query: Search query string
            tender_id: Tender ID to search within
            field: Optional field profile (deadlines, eligibility, evaluation, etc.)
            k: Number of top results to return
            auto_expand: Whether to auto-expand short chunks with forward refs
            
        Returns:
            List of chunk dictionaries with text, location, role, etc.
        """
        # Check cache
        cache_key = f"{tender_id}:{field}:{query}:{k}"
        if cache_key in self._cache:
            cached_time, cached_results = self._cache[cache_key]
            if datetime.now() - cached_time < timedelta(seconds=self.cache_ttl):
                logger.info(f"Cache hit for query: {query[:50]}...")
                return cached_results
        
        logger.info(f"Searching tender {tender_id} with field={field}, query='{query[:50]}...'")
        
        try:
            con = sqlite3.connect(self.db_path)
            con.row_factory = sqlite3.Row
            
            # Call chunk_tenders.py search function
            hits, plan = search(
                con=con,
                query=query,
                tender=tender_id,
                roles=None,
                k=k,
                field=field,
                auto_expand_short=auto_expand
            )
            
            # Get context chunks if available
            context = []
            if hits and not auto_expand:
                context = expand(con, hits, ctx=1, small_words=1200)
            
            con.close()
            
            # Convert to clean dicts
            results = []
            for hit in hits:
                result = {
                    'chunk_id': hit['chunk_id'],
                    'text': hit['text'],
                    'heading': hit.get('heading', ''),
                    'role': hit['role'],
                    'file': hit.get('file', ''),
                    'location': hit.get('location', ''),
                    'page_start': hit.get('page_start'),
                    'page_end': hit.get('page_end'),
                    'score': hit.get('score', 0),
                    'kind': hit.get('kind', 'match'),
                    'words': hit.get('words', 0)
                }
                results.append(result)
            
            # Add context chunks
            for ctx in context:
                results.append({
                    'chunk_id': ctx['chunk_id'],
                    'text': ctx['text'],
                    'heading': ctx.get('heading', ''),
                    'role': ctx['role'],
                    'file': ctx.get('file', ''),
                    'location': ctx.get('location', ''),
                    'page_start': ctx.get('page_start'),
                    'page_end': ctx.get('page_end'),
                    'score': 0,
                    'kind': 'context',
                    'words': ctx.get('words', 0)
                })
            
            logger.info(f"Retrieved {len(results)} chunks ({len(hits)} matches, {len(context)} context)")
            
            # Cache results
            self._cache[cache_key] = (datetime.now(), results)
            
            return results
            
        except Exception as e:
            logger.error(f"Search failed: {e}")
            raise ChunkRetrieverError(f"Search failed: {e}")
    
    def get_field_chunks(self, tender_id: str, field: str, k: int = 5) -> List[Dict]:
        """
        Retrieve chunks for a specific tender field without a query.
        Uses the field's default concept groups.
        
        Args:
            tender_id: Tender ID
            field: Field name (deadlines, eligibility, evaluation, etc.)
            k: Number of results
            
        Returns:
            List of chunk dictionaries
        """
        logger.info(f"Getting {field} chunks for tender {tender_id}")
        return self.search(query="", tender_id=tender_id, field=field, k=k)
    
    def format_chunks_for_llm(self, chunks: List[Dict], 
                             include_context: bool = True) -> str:
        """
        Format retrieved chunks into prompt-ready text with citations.
        
        Args:
            chunks: List of chunk dictionaries from search()
            include_context: Whether to include context chunks
            
        Returns:
            Formatted string ready for LLM prompt
            
        Example output:
            [From: Part 2 - Instructions, p.5]
            The tender shall close on 31 December 2024 at 2:00 PM.
            
            [From: Part 4 - Evaluation Criteria, section "3.2 Scoring"]
            Technical capability will be weighted at 70%...
        """
        if not chunks:
            return "[No relevant information found in tender documents]"
        
        formatted_parts = []
        
        for i, chunk in enumerate(chunks, 1):
            # Skip context chunks if not requested
            if not include_context and chunk.get('kind') == 'context':
                continue
            
            # Build citation
            role = chunk.get('role', '').title()
            file = chunk.get('file', 'Unknown')
            location = chunk.get('location', '')
            
            # Format citation based on available info
            if location:
                citation = f"[From: {role}, {location}]"
            elif chunk.get('page_start'):
                page = chunk['page_start']
                citation = f"[From: {file}, p.{page}]"
            else:
                citation = f"[From: {file}]"
            
            # Add heading if available
            if chunk.get('heading'):
                citation += f"\nHeading: {chunk['heading']}"
            
            # Add chunk text
            text = chunk['text'].strip()
            
            # Combine
            formatted_parts.append(f"{citation}\n{text}")
        
        result = "\n\n" + "\n\n---\n\n".join(formatted_parts)
        
        logger.info(f"Formatted {len(formatted_parts)} chunks into {len(result)} characters")
        
        return result
    
    def clear_cache(self):
        """Clear the retrieval cache"""
        self._cache.clear()
        logger.info("Retrieval cache cleared")


class ChunkRetrieverError(Exception):
    """Custom exception for retrieval errors"""
    pass


# Example usage
if __name__ == "__main__":
    # Setup logging
    logging.basicConfig(
        level=logging.INFO,
        format='[%(asctime)s] %(levelname)s: %(message)s'
    )
    
    # Initialize retriever
    db_path = "SQLite DB/tenders.db"
    retriever = ChunkRetriever(db_path)
    
    # Test search
    print("🔍 Testing chunk retrieval...\n")
    
    tender_id = "006"
    query = "closing date and time"
    field = "deadlines"
    
    print(f"Query: '{query}'")
    print(f"Tender: {tender_id}")
    print(f"Field: {field}\n")
    
    chunks = retriever.search(query, tender_id, field=field, k=3)
    
    print(f"✅ Retrieved {len(chunks)} chunks\n")
    
    # Format for LLM
    formatted = retriever.format_chunks_for_llm(chunks)
    print("📝 Formatted for LLM:")
    print("=" * 70)
    print(formatted)
    print("=" * 70)
