import json
import re
import sqlite3
import time
from typing import Any, Optional
from backend.config import DB_PATH

# 避免一般中文對話誤判為股票名稱的常見詞彙（若直接輸入股票代碼仍可精準匹配）
_AMBIGUOUS_NAME_BLOCKLIST = {
    "第一", "世界", "世紀", "幸福", "光明", "正道", "大量", "全國", "系統",
    "太空", "地球", "全球", "冠軍", "大成", "中華", "台灣", "台北", "台南",
    "台中", "高雄", "國際", "科技", "電子", "生技", "能源", "光電", "金融",
    "未來", "時代", "理想", "希望", "成功", "勝利", "前進", "方向", "高興",
    "大同", "長安", "大東", "大華", "大中", "大豐", "大洋", "全新", "全部",
}


def extract_mentioned_stocks_db(text: str, max_count: int = 3) -> list[str]:
    """從使用者自然語言提問中偵測台股代碼或公司名稱（回傳去重後的股票代碼清單，最多 max_count 檔）。"""
    if not text or not text.strip():
        return []
    query_upper = text.upper()
    matched_codes: list[str] = []
    seen: set[str] = set()

    with get_conn() as conn:
        rows = conn.execute("SELECT code, name FROM market_stocks").fetchall()

    valid_codes = {r["code"] for r in rows}

    # 1. 先偵測明確的股票代碼（例如 2330、0050、00878、00679B）
    for m in re.finditer(r"(?<![A-Za-z0-9])(00\d{2,4}[A-Za-z]?|[1-9]\d{3})(?![A-Za-z0-9])", query_upper):
        code = m.group(1)
        if code in valid_codes and code not in seen:
            seen.add(code)
            matched_codes.append(code)
            if len(matched_codes) >= max_count:
                return matched_codes

    # 2. 再比對公司名稱（依名稱長度由長到短匹配，避免「元大台灣50」被短詞搶走）
    # 記錄已被命中的字串區間，防止重複包含匹配
    occupied: list[tuple[int, int]] = []
    name_rows = sorted(
        [(r["code"], r["name"]) for r in rows if r["name"] and len(r["name"]) >= 2],
        key=lambda x: len(x[1]),
        reverse=True,
    )
    for code, name in name_rows:
        if code in seen:
            continue
        if name in _AMBIGUOUS_NAME_BLOCKLIST:
            continue
        # 允許移除常見後綴如「-KY」做比對？先嚴格比對原名以防誤判
        idx = text.find(name)
        if idx == -1:
            continue
        end = idx + len(name)
        if any(not (end <= s or idx >= e) for s, e in occupied):
            continue
        occupied.append((idx, end))
        seen.add(code)
        matched_codes.append(code)
        if len(matched_codes) >= max_count:
            break

    return matched_codes


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS market_stocks (
                code TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                market TEXT NOT NULL,
                close REAL,
                change REAL,
                change_pct REAL,
                volume INTEGER,
                trade_value REAL,
                pe REAL,
                dividend_yield REAL,
                pb REAL,
                updated_at REAL NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_market_stocks_name ON market_stocks(name);
            CREATE INDEX IF NOT EXISTS idx_market_stocks_yield ON market_stocks(dividend_yield);
            CREATE INDEX IF NOT EXISTS idx_market_stocks_pe ON market_stocks(pe);
            CREATE INDEX IF NOT EXISTS idx_market_stocks_vol ON market_stocks(volume);

            CREATE TABLE IF NOT EXISTS kv_cache (
                cache_key TEXT PRIMARY KEY,
                payload TEXT NOT NULL,
                updated_at REAL NOT NULL
            );
            """
        )


def get_cache(key: str, ttl_seconds: int) -> Optional[Any]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT payload, updated_at FROM kv_cache WHERE cache_key = ?", (key,)
        ).fetchone()
    if not row:
        return None
    if ttl_seconds > 0 and (time.time() - row["updated_at"]) > ttl_seconds:
        return None
    try:
        return json.loads(row["payload"])
    except json.JSONDecodeError:
        return None


def get_cache_stale(key: str) -> Optional[Any]:
    """即使過期也取回最後一次成功快取，作為離線／API 故障備援。"""
    return get_cache(key, ttl_seconds=0)


def set_cache(key: str, value: Any) -> None:
    payload = json.dumps(value, ensure_ascii=False)
    now = time.time()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO kv_cache (cache_key, payload, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(cache_key) DO UPDATE SET
                payload = excluded.payload,
                updated_at = excluded.updated_at
            """,
            (key, payload, now),
        )


def save_market_stocks(stocks: list[dict[str, Any]]) -> None:
    if not stocks:
        return
    now = time.time()
    rows = [
        (
            s["code"],
            s["name"],
            s.get("market", "TWSE"),
            s.get("close"),
            s.get("change"),
            s.get("change_pct"),
            s.get("volume", 0),
            s.get("trade_value", 0.0),
            s.get("pe"),
            s.get("dividend_yield"),
            s.get("pb"),
            now,
        )
        for s in stocks
    ]
    with get_conn() as conn:
        conn.executemany(
            """
            INSERT INTO market_stocks (
                code, name, market, close, change, change_pct,
                volume, trade_value, pe, dividend_yield, pb, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(code) DO UPDATE SET
                name = excluded.name,
                market = excluded.market,
                close = excluded.close,
                change = excluded.change,
                change_pct = excluded.change_pct,
                volume = excluded.volume,
                trade_value = excluded.trade_value,
                pe = excluded.pe,
                dividend_yield = excluded.dividend_yield,
                pb = excluded.pb,
                updated_at = excluded.updated_at
            """,
            rows,
        )


def get_market_stock_count() -> tuple[int, float]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS cnt, COALESCE(MAX(updated_at), 0) AS ts FROM market_stocks"
        ).fetchone()
    return int(row["cnt"]), float(row["ts"])


def get_stock_basic(code: str) -> Optional[dict[str, Any]]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM market_stocks WHERE code = ?", (code.strip(),)
        ).fetchone()
    return dict(row) if row else None


def search_stocks_db(query: str, limit: int = 12) -> list[dict[str, Any]]:
    q = query.strip()
    if not q:
        return []
    like_q = f"%{q}%"
    prefix_q = f"{q}%"
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT code, name, market, close, change, change_pct, pe, dividend_yield, pb, volume
            FROM market_stocks
            WHERE code LIKE ? OR name LIKE ?
            ORDER BY
                CASE
                    WHEN code = ? THEN 0
                    WHEN code LIKE ? THEN 1
                    WHEN name = ? THEN 2
                    WHEN name LIKE ? THEN 3
                    ELSE 4
                END,
                COALESCE(trade_value, 0) DESC,
                COALESCE(volume, 0) DESC
            LIMIT ?
            """,
            (like_q, like_q, q, prefix_q, q, prefix_q, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def query_screener_db(
    preset: str = "all",
    market: str = "ALL",
    min_yield: Optional[float] = None,
    max_pe: Optional[float] = None,
    max_pb: Optional[float] = None,
    min_price: Optional[float] = None,
    max_price: Optional[float] = None,
    keyword: str = "",
    sort_by: str = "trade_value",
    sort_dir: str = "desc",
    limit: int = 80,
) -> dict[str, Any]:
    where = ["close IS NOT NULL AND close > 0"]
    params: list[Any] = []

    if market in {"TWSE", "TPEX"}:
        where.append("market = ?")
        params.append(market)

    if keyword.strip():
        kw = f"%{keyword.strip()}%"
        where.append("(code LIKE ? OR name LIKE ?)")
        params.extend([kw, kw])

    # 主題預設淘金篩選（高殖利率榜排除 >20% 異常值與 * 變更面額股，避免假高息霸榜）
    if preset == "high_yield":
        where.append(
            "dividend_yield >= 4.5 AND dividend_yield <= 20.0 "
            "AND name NOT LIKE '%*%' AND pe > 0 AND pe <= 22 AND volume >= 200000"
        )
        sort_by = sort_by or "dividend_yield"
    elif preset == "low_pe":
        where.append("pe > 0 AND pe <= 15 AND dividend_yield >= 2.0 AND volume >= 200000")
        sort_by = sort_by or "pe"
    elif preset == "deep_value":
        where.append("pb > 0 AND pb <= 1.3 AND pe > 0 AND pe <= 18 AND dividend_yield >= 3.0")
        sort_by = sort_by or "pb"
    elif preset == "hot_volume":
        where.append("volume >= 1000000")
        sort_by = sort_by or "trade_value"

    if min_yield is not None:
        where.append("dividend_yield IS NOT NULL AND dividend_yield >= ?")
        params.append(min_yield)
    if max_pe is not None:
        where.append("pe IS NOT NULL AND pe > 0 AND pe <= ?")
        params.append(max_pe)
    if max_pb is not None:
        where.append("pb IS NOT NULL AND pb > 0 AND pb <= ?")
        params.append(max_pb)
    if min_price is not None:
        where.append("close >= ?")
        params.append(min_price)
    if max_price is not None:
        where.append("close <= ?")
        params.append(max_price)

    allowed_sort = {
        "code": "code",
        "close": "close",
        "change_pct": "COALESCE(change_pct, -999)",
        "volume": "COALESCE(volume, 0)",
        "trade_value": "COALESCE(trade_value, 0)",
        "pe": "CASE WHEN pe IS NULL OR pe <= 0 THEN 99999 ELSE pe END",
        "dividend_yield": "COALESCE(dividend_yield, -1)",
        "pb": "CASE WHEN pb IS NULL OR pb <= 0 THEN 99999 ELSE pb END",
    }
    order_col = allowed_sort.get(sort_by, "COALESCE(trade_value, 0)")
    direction = "ASC" if sort_dir.lower() == "asc" else "DESC"

    where_sql = " AND ".join(where)
    with get_conn() as conn:
        total_row = conn.execute(
            f"SELECT COUNT(*) AS cnt FROM market_stocks WHERE {where_sql}", params
        ).fetchone()
        rows = conn.execute(
            f"""
            SELECT code, name, market, close, change, change_pct,
                   volume, trade_value, pe, dividend_yield, pb
            FROM market_stocks
            WHERE {where_sql}
            ORDER BY {order_col} {direction}
            LIMIT ?
            """,
            params + [limit],
        ).fetchall()

    return {
        "total_matched": int(total_row["cnt"]),
        "items": [dict(r) for r in rows],
    }
