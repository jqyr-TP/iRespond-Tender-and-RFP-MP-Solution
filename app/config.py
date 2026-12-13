"""
Configuration settings for iRespond Proposal Generation System
"""
import os
from pathlib import Path

# Base directory
BASE_DIR = Path(__file__).resolve().parent.parent

# Ollama Configuration
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.2")
OLLAMA_TEMPERATURE = float(os.getenv("OLLAMA_TEMPERATURE", "0.7"))
OLLAMA_MAX_TOKENS = int(os.getenv("OLLAMA_MAX_TOKENS", "2000"))
OLLAMA_TIMEOUT = int(os.getenv("OLLAMA_TIMEOUT", "60"))  # seconds

# Database Paths
DATABASE_PATH = os.getenv("DATABASE_PATH", str(BASE_DIR / "data" / "tenders.db"))
CHUNKS_DB_PATH = os.getenv("CHUNKS_DB_PATH", str(BASE_DIR / "SQLite DB" / "tenders.db"))

# File Storage
UPLOAD_FOLDER = os.getenv("UPLOAD_FOLDER", str(BASE_DIR / "uploads"))
PREPROCESSED_FOLDER = os.getenv("PREPROCESSED_FOLDER", str(BASE_DIR / "preprocessed"))
OUTPUTS_FOLDER = os.getenv("OUTPUTS_FOLDER", str(BASE_DIR / "outputs"))
TEMPLATES_FOLDER = os.getenv("TEMPLATES_FOLDER", str(BASE_DIR / "templates" / "docx"))

# File Upload Settings
MAX_UPLOAD_SIZE = int(os.getenv("MAX_UPLOAD_SIZE", str(50 * 1024 * 1024)))  # 50MB
ALLOWED_EXTENSIONS = {'pdf', 'docx', 'doc', 'xlsx', 'xls'}

# Retrieval Settings
RETRIEVAL_TOP_K = int(os.getenv("RETRIEVAL_TOP_K", "5"))
RETRIEVAL_AUTO_EXPAND = os.getenv("RETRIEVAL_AUTO_EXPAND", "true").lower() == "true"
RETRIEVAL_CACHE_TTL = int(os.getenv("RETRIEVAL_CACHE_TTL", "3600"))  # 1 hour

# Section Generation Settings
SECTION_MIN_WORDS = int(os.getenv("SECTION_MIN_WORDS", "300"))
SECTION_MAX_WORDS = int(os.getenv("SECTION_MAX_WORDS", "800"))
SECTION_TARGET_WORDS = int(os.getenv("SECTION_TARGET_WORDS", "500"))

# Application Settings
SECRET_KEY = os.getenv("SECRET_KEY", "dev-secret-key-change-in-production")
DEBUG = os.getenv("DEBUG", "true").lower() == "true"
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")

# Logging Configuration
LOGGING_CONFIG = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'default': {
            'format': '[%(asctime)s] %(levelname)s in %(module)s: %(message)s',
        },
        'detailed': {
            'format': '[%(asctime)s] %(levelname)s [%(name)s.%(funcName)s:%(lineno)d] %(message)s',
        }
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'default',
            'level': LOG_LEVEL,
        },
        'file': {
            'class': 'logging.FileHandler',
            'filename': str(BASE_DIR / 'logs' / 'irespond.log'),
            'formatter': 'detailed',
            'level': 'DEBUG',
        }
    },
    'root': {
        'level': 'DEBUG',
        'handlers': ['console', 'file']
    },
    'loggers': {
        'ollama': {
            'level': 'INFO',
            'handlers': ['file'],
            'propagate': False
        }
    }
}

def ensure_directories():
    """Create required directories if they don't exist"""
    directories = [
        UPLOAD_FOLDER,
        PREPROCESSED_FOLDER,
        OUTPUTS_FOLDER,
        TEMPLATES_FOLDER,
        BASE_DIR / "logs",
        BASE_DIR / "data"
    ]
    for directory in directories:
        Path(directory).mkdir(parents=True, exist_ok=True)

# Create directories on import
ensure_directories()
