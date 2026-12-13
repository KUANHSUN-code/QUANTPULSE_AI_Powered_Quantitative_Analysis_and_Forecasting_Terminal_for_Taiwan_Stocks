import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
FRONTEND_DIR = BASE_DIR / "frontend"

DATA_DIR.mkdir(parents=True, exist_ok=True)
load_dotenv(BASE_DIR / ".env")

DB_PATH = DATA_DIR / "market_cache.db"
PINNED_DEFAULT_PATH = DATA_DIR / "pinned_default.json"

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile").strip() or "llama-3.3-70b-versatile"

FINMIND_TOKEN = os.getenv("FINMIND_TOKEN", "").strip()

ALLOW_LOCAL_PIN_SYNC = os.getenv("ALLOW_LOCAL_PIN_SYNC", "true").lower() in {"1", "true", "yes", "on"}

# 快取有效時間（秒）
MARKET_SNAPSHOT_TTL = 4 * 3600       # 全台 1,800 檔底表：4 小時
STOCK_ANALYSIS_TTL = 6 * 3600        # 單一股票深度分析：6 小時
BRIEFING_TTL = 4 * 3600              # 盤前情報電報：4 小時
AI_SUMMARY_TTL = 18 * 3600           # 同支股票 AI 總評當日快取：18 小時
