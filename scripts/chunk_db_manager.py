#!/usr/bin/env python3
"""
Tender Database Manager - CRUD operations for chunks database

Handles adding, updating, retrieving, and deleting tenders in the chunks database
without rebuilding the entire database each time.

Usage:
    # Add a new tender to existing database
    python chunk_db_manager.py add tenders.db "preprocessed/TDR001" --tender-id TDR001
    
    # Update an existing tender (replaces chunks)
    python chunk_db_manager.py update tenders.db "preprocessed/TDR001" --tender-id TDR001
    
    # Delete a tender and all its chunks
    python chunk_db_manager.py delete tenders.db --tender-id TDR001
    
    # List all tenders in database
    python chunk_db_manager.py list tenders.db
    
    # Get tender statistics
    python chunk_db_manager.py stats tenders.db --tender-id TDR001
    
    # Initialize empty database (first time only)
    python chunk_db_manager.py init tenders.db
"""

import argparse
import glob
import os
import re
import sqlite3
import sys
from collections import defaultdict

# Import functions from chunk_tenders.py
# Note: This assumes chunk_tenders.py is in the same directory
try:
    from chunk_tenders import (
        parse_master, chunk_document, merge_tiny, norm_hash, 
        make_location, strip_placeholders, toc_like,
        load_furniture, load_placeholders, CLEAN_STATS
    )
except ImportError:
    print("Error: Cannot import from chunk_tenders.py")
    print("Ensure chunk_tenders.py is in the same directory")
    sys.exit(1)


class TenderDatabaseManager:
    """Manages CRUD operations for tender chunks database"""
    
    def __init__(self, db_path: str):
        self.db_path = db_path
        self.con = None
    
    def connect(self):
        """Connect to database"""
        self.con = sqlite3.connect(self.db_path)
        self.con.row_factory = sqlite3.Row
        return self.con
    
    def close(self):
        """Close database connection"""
        if self.con:
            self.con.close()
    
    def __enter__(self):
        self.connect()
        return self
    
    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
    
    # ============= INITIALIZATION =============
    
    def initialize_database(self):
        """Create empty database with schema (first time only)"""
        if os.path.exists(self.db_path):
            response = input(f"Database {self.db_path} already exists. Overwrite? (yes/no): ")
            if response.lower() != 'yes':
                print("Initialization cancelled.")
                return False
            os.remove(self.db_path)
        
        con = self.connect()
        con.executescript("""
            CREATE TABLE documents(
                tender_id TEXT, 
                doc_id TEXT, 
                role TEXT, 
                file TEXT, 
                words INT,
                PRIMARY KEY (tender_id, doc_id)
            );
            
            CREATE TABLE chunks(
                chunk_id TEXT PRIMARY KEY, 
                tender_id TEXT, 
                doc_id TEXT, 
                role TEXT, 
                file TEXT,
                page_start INT, 
                page_end INT, 
                heading TEXT, 
                text TEXT, 
                words INT,
                text_hash TEXT, 
                dup_tenders INT DEFAULT 1, 
                location TEXT, 
                flags TEXT DEFAULT '',
                content_words INT, 
                search_text TEXT,
                created_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            
            CREATE TABLE meta(
                key TEXT PRIMARY KEY, 
                value TEXT
            );
            
            INSERT INTO meta VALUES ('schema', '4');
            INSERT INTO meta VALUES ('created', datetime('now'));
            
            CREATE INDEX idx_hash ON chunks(text_hash);
            CREATE INDEX idx_tender_role ON chunks(tender_id, role);
            CREATE INDEX idx_tender_id ON chunks(tender_id);
            CREATE INDEX idx_doc_id ON documents(tender_id, doc_id);
        """)
        
        try:
            con.execute("""
                CREATE VIRTUAL TABLE chunks_fts USING fts5(
                    heading, 
                    text, 
                    file, 
                    chunk_id UNINDEXED, 
                    tokenize='porter unicode61'
                )
            """)
        except sqlite3.OperationalError:
            print("Error: This SQLite installation does not support FTS5.")
            print("Install a newer Python from python.org")
            sys.exit(1)
        
        con.commit()
        print(f"✅ Database initialized: {self.db_path}")
        return True
    
    # ============= CREATE (ADD) =============
    
    def add_tender(self, preprocessed_folder: str, tender_id: str = None, 
                   furniture_path: str = None, placeholders_path: str = None):
        """
        Add a new tender to the database.
        
        Args:
            preprocessed_folder: Path to folder containing master.md
            tender_id: Tender ID (optional, extracted from folder name if not provided)
            furniture_path: Optional path to furniture.txt
            placeholders_path: Optional path to placeholders.txt
        
        Returns:
            Dict with statistics about added tender
        """
        # Extract tender_id from folder name if not provided
        if not tender_id:
            folder_name = os.path.basename(preprocessed_folder.rstrip('/\\'))
            tender_id = folder_name.split("_")[0]
        
        # Check if tender already exists
        if self.tender_exists(tender_id):
            print(f"❌ Error: Tender {tender_id} already exists in database.")
            print(f"   Use 'update' command to replace it, or 'delete' first.")
            return None
        
        # Load furniture and placeholder patterns
        here = os.path.dirname(os.path.abspath(self.db_path))
        furniture_path = furniture_path or os.path.join(here, "furniture.txt")
        placeholders_path = placeholders_path or os.path.join(here, "placeholders.txt")
        
        n_custom = load_furniture(furniture_path)
        if n_custom:
            print(f"Loaded {n_custom} furniture patterns from {furniture_path}")
        
        n_ph = load_placeholders(placeholders_path)
        if n_ph:
            print(f"Loaded {n_ph} extra placeholder patterns from {placeholders_path}")
        
        CLEAN_STATS.clear()
        
        # Find master.md
        master_path = os.path.join(preprocessed_folder, "master.md")
        if not os.path.exists(master_path):
            print(f"❌ Error: master.md not found in {preprocessed_folder}")
            return None
        
        print(f"Processing tender {tender_id} from {master_path}...")
        
        con = self.connect()
        
        # Parse and chunk the tender
        docs = parse_master(master_path)
        total_chunks = 0
        total_dropped = 0
        total_merged = 0
        
        for doc_id, d in docs.items():
            total_dropped += d["dropped"]
            wc = sum(len(t.split()) for _, t, _r in d["lines"])
            
            # Insert document record
            con.execute(
                "INSERT INTO documents VALUES (?,?,?,?,?)",
                (tender_id, d["doc_id"], d["role"], d["file"], wc)
            )
            
            # Chunk the document
            chunks, merged = merge_tiny(list(chunk_document(d["lines"])))
            total_merged += merged
            
            # Insert each chunk
            for i, c in enumerate(chunks, 1):
                chunk_id = f"{tender_id}:{d['doc_id']}:{i:03d}"
                search_text = strip_placeholders(c["text"])
                content_words = len(search_text.split())
                
                # Determine flags
                flags = []
                if toc_like(c["text"], c["heading"]):
                    flags.append("toc")
                if content_words < c["words"] and content_words < 15:
                    flags.append("placeholder")
                
                # Insert into chunks table
                con.execute(
                    """INSERT INTO chunks(
                        chunk_id, tender_id, doc_id, role, file, 
                        page_start, page_end, heading, text, words, 
                        text_hash, dup_tenders, location, flags, 
                        content_words, search_text
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,1,?,?,?,?)""",
                    (
                        chunk_id, tender_id, d["doc_id"], d["role"], d["file"],
                        c["page_start"], c["page_end"], c["heading"], c["text"], c["words"],
                        norm_hash(c["text"], c["words"]),
                        make_location(c, d["file"], i, len(chunks)),
                        " ".join(flags), content_words, search_text
                    )
                )
                
                # Insert into FTS table
                con.execute(
                    "INSERT INTO chunks_fts(heading, text, file, chunk_id) VALUES (?,?,?,?)",
                    (strip_placeholders(c["heading"]), search_text, d["file"], chunk_id)
                )
                
                total_chunks += 1
        
        # Update duplicate tender counts
        self._update_duplicate_counts(con)
        
        con.commit()
        
        stats = {
            "tender_id": tender_id,
            "documents": len(docs),
            "chunks": total_chunks,
            "dropped_lines": total_dropped,
            "merged_chunks": total_merged,
            "cleaning_stats": dict(CLEAN_STATS) if CLEAN_STATS else {}
        }
        
        print(f"✅ Added tender {tender_id}:")
        print(f"   - {stats['documents']} documents")
        print(f"   - {stats['chunks']} chunks")
        print(f"   - {stats['dropped_lines']} header/footer lines removed")
        print(f"   - {stats['merged_chunks']} tiny chunks merged")
        
        return stats
    
    # ============= READ (RETRIEVE) =============
    
    def tender_exists(self, tender_id: str) -> bool:
        """Check if tender exists in database"""
        con = self.connect()
        result = con.execute(
            "SELECT COUNT(*) FROM documents WHERE tender_id = ?", 
            (tender_id,)
        ).fetchone()
        return result[0] > 0
    
    def list_tenders(self) -> list:
        """List all tenders in database with statistics"""
        con = self.connect()
        
        query = """
            SELECT 
                d.tender_id,
                COUNT(DISTINCT d.doc_id) as doc_count,
                COUNT(c.chunk_id) as chunk_count,
                SUM(c.words) as total_words,
                MIN(c.created_date) as first_added
            FROM documents d
            LEFT JOIN chunks c ON d.tender_id = c.tender_id
            GROUP BY d.tender_id
            ORDER BY d.tender_id
        """
        
        tenders = []
        for row in con.execute(query):
            tenders.append(dict(row))
        
        return tenders
    
    def get_tender_stats(self, tender_id: str) -> dict:
        """Get detailed statistics for a specific tender"""
        if not self.tender_exists(tender_id):
            return None
        
        con = self.connect()
        
        # Document statistics
        docs = con.execute("""
            SELECT doc_id, role, file, words
            FROM documents
            WHERE tender_id = ?
            ORDER BY doc_id
        """, (tender_id,)).fetchall()
        
        # Chunk statistics by role
        role_stats = con.execute("""
            SELECT role, COUNT(*) as count, SUM(words) as total_words
            FROM chunks
            WHERE tender_id = ?
            GROUP BY role
            ORDER BY count DESC
        """, (tender_id,)).fetchall()
        
        # Overall stats
        overall = con.execute("""
            SELECT 
                COUNT(*) as total_chunks,
                SUM(words) as total_words,
                AVG(words) as avg_words,
                MIN(words) as min_words,
                MAX(words) as max_words
            FROM chunks
            WHERE tender_id = ?
        """, (tender_id,)).fetchone()
        
        return {
            "tender_id": tender_id,
            "documents": [dict(d) for d in docs],
            "total_documents": len(docs),
            "total_chunks": overall["total_chunks"],
            "total_words": overall["total_words"],
            "avg_words_per_chunk": round(overall["avg_words"], 1),
            "min_words": overall["min_words"],
            "max_words": overall["max_words"],
            "chunks_by_role": [dict(r) for r in role_stats]
        }
    
    # ============= UPDATE (REPLACE) =============
    
    def update_tender(self, preprocessed_folder: str, tender_id: str = None,
                     furniture_path: str = None, placeholders_path: str = None):
        """
        Update an existing tender (delete old chunks, add new ones).
        
        Args:
            preprocessed_folder: Path to folder containing master.md
            tender_id: Tender ID
            furniture_path: Optional path to furniture.txt
            placeholders_path: Optional path to placeholders.txt
        
        Returns:
            Dict with statistics about updated tender
        """
        if not tender_id:
            folder_name = os.path.basename(preprocessed_folder.rstrip('/\\'))
            tender_id = folder_name.split("_")[0]
        
        if not self.tender_exists(tender_id):
            print(f"⚠️  Tender {tender_id} does not exist. Adding as new tender...")
            return self.add_tender(preprocessed_folder, tender_id, furniture_path, placeholders_path)
        
        print(f"Updating tender {tender_id}...")
        
        # Delete existing tender
        self.delete_tender(tender_id, confirm=False)
        
        # Add new version
        stats = self.add_tender(preprocessed_folder, tender_id, furniture_path, placeholders_path)
        
        if stats:
            print(f"✅ Updated tender {tender_id}")
        
        return stats
    
    # ============= DELETE =============
    
    def delete_tender(self, tender_id: str, confirm: bool = True) -> bool:
        """
        Delete a tender and all its chunks from database.
        
        Args:
            tender_id: Tender ID to delete
            confirm: If True, ask for confirmation
        
        Returns:
            True if deleted, False if cancelled or not found
        """
        if not self.tender_exists(tender_id):
            print(f"❌ Error: Tender {tender_id} not found in database.")
            return False
        
        # Get stats before deletion for confirmation
        stats = self.get_tender_stats(tender_id)
        
        if confirm:
            print(f"\n⚠️  About to delete tender {tender_id}:")
            print(f"   - {stats['total_documents']} documents")
            print(f"   - {stats['total_chunks']} chunks")
            response = input("Are you sure? (yes/no): ")
            if response.lower() != 'yes':
                print("Deletion cancelled.")
                return False
        
        con = self.connect()
        
        # Delete from documents
        con.execute("DELETE FROM documents WHERE tender_id = ?", (tender_id,))
        
        # Delete from chunks (get chunk IDs first for FTS deletion)
        chunk_ids = [
            row[0] for row in 
            con.execute("SELECT chunk_id FROM chunks WHERE tender_id = ?", (tender_id,))
        ]
        
        con.execute("DELETE FROM chunks WHERE tender_id = ?", (tender_id,))
        
        # Delete from FTS
        for chunk_id in chunk_ids:
            con.execute("DELETE FROM chunks_fts WHERE chunk_id = ?", (chunk_id,))
        
        # Update duplicate counts
        self._update_duplicate_counts(con)
        
        con.commit()
        
        print(f"✅ Deleted tender {tender_id} ({stats['total_chunks']} chunks removed)")
        return True
    
    # ============= UTILITY =============
    
    def _update_duplicate_counts(self, con):
        """Update dup_tenders count for all chunks (for boilerplate detection)"""
        con.execute("""
            UPDATE chunks 
            SET dup_tenders = (
                SELECT COUNT(DISTINCT c2.tender_id) 
                FROM chunks c2 
                WHERE c2.text_hash = chunks.text_hash
            ) 
            WHERE text_hash IS NOT NULL
        """)
    
    def vacuum(self):
        """Optimize database (reclaim space after deletions)"""
        print("Optimizing database...")
        con = self.connect()
        con.execute("VACUUM")
        con.commit()
        print("✅ Database optimized")


# ============= CLI =============

def main():
    parser = argparse.ArgumentParser(
        description="Tender Database Manager - CRUD operations for chunks database",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Initialize new database
  python chunk_db_manager.py init tenders.db
  
  # Add a new tender
  python chunk_db_manager.py add tenders.db preprocessed/TDR001 --tender-id TDR001
  
  # Update existing tender
  python chunk_db_manager.py update tenders.db preprocessed/TDR001 --tender-id TDR001
  
  # Delete a tender
  python chunk_db_manager.py delete tenders.db --tender-id TDR001
  
  # List all tenders
  python chunk_db_manager.py list tenders.db
  
  # Get tender statistics
  python chunk_db_manager.py stats tenders.db --tender-id TDR001
        """
    )
    
    parser.add_argument("command", choices=["init", "add", "update", "delete", "list", "stats", "vacuum"],
                       help="Command to execute")
    parser.add_argument("db_path", help="Path to SQLite database")
    parser.add_argument("preprocessed_folder", nargs="?", 
                       help="Path to preprocessed folder (for add/update)")
    parser.add_argument("--tender-id", help="Tender ID (optional, extracted from folder if not provided)")
    parser.add_argument("--furniture", help="Path to furniture.txt")
    parser.add_argument("--placeholders", help="Path to placeholders.txt")
    
    args = parser.parse_args()
    
    manager = TenderDatabaseManager(args.db_path)
    
    try:
        if args.command == "init":
            manager.initialize_database()
        
        elif args.command == "add":
            if not args.preprocessed_folder:
                print("Error: preprocessed_folder required for 'add' command")
                sys.exit(1)
            manager.add_tender(
                args.preprocessed_folder, 
                args.tender_id,
                args.furniture,
                args.placeholders
            )
        
        elif args.command == "update":
            if not args.preprocessed_folder:
                print("Error: preprocessed_folder required for 'update' command")
                sys.exit(1)
            manager.update_tender(
                args.preprocessed_folder,
                args.tender_id,
                args.furniture,
                args.placeholders
            )
        
        elif args.command == "delete":
            if not args.tender_id:
                print("Error: --tender-id required for 'delete' command")
                sys.exit(1)
            manager.delete_tender(args.tender_id)
        
        elif args.command == "list":
            tenders = manager.list_tenders()
            if not tenders:
                print("No tenders found in database.")
            else:
                print(f"\nTotal tenders: {len(tenders)}\n")
                print(f"{'Tender ID':<15} {'Documents':<12} {'Chunks':<10} {'Words':<12} {'Added'}")
                print("-" * 70)
                for t in tenders:
                    print(f"{t['tender_id']:<15} {t['doc_count']:<12} {t['chunk_count']:<10} "
                          f"{t['total_words']:<12} {t['first_added'] or 'N/A'}")
        
        elif args.command == "stats":
            if not args.tender_id:
                print("Error: --tender-id required for 'stats' command")
                sys.exit(1)
            
            stats = manager.get_tender_stats(args.tender_id)
            if not stats:
                print(f"Tender {args.tender_id} not found.")
            else:
                print(f"\n=== Tender Statistics: {stats['tender_id']} ===\n")
                print(f"Documents: {stats['total_documents']}")
                print(f"Total chunks: {stats['total_chunks']}")
                print(f"Total words: {stats['total_words']}")
                print(f"Avg words per chunk: {stats['avg_words_per_chunk']}")
                print(f"Min/Max words: {stats['min_words']} / {stats['max_words']}")
                print(f"\nChunks by role:")
                for role in stats['chunks_by_role']:
                    print(f"  {role['role']:<15} {role['count']:>5} chunks  ({role['total_words']:>7} words)")
                print(f"\nDocuments:")
                for doc in stats['documents']:
                    print(f"  {doc['doc_id']:<8} {doc['role']:<15} {doc['words']:>6}w  {doc['file'][:50]}")
        
        elif args.command == "vacuum":
            manager.vacuum()
    
    finally:
        manager.close()


if __name__ == "__main__":
    main()
