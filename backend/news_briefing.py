import datetime as dt
import email.utils
import json
import re
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any, Optional

import httpx
import yfinance as yf

from backend.ai_advisor import summarize_premarket_briefing
from backend.analytics import quick_grade_from_basic
from backend.config import BRIEFING_TTL, DATA_DIR
from backend.database import get_cache, get_cache_stale, get_conn, set_cache

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
}

TW_TZ = dt.timezone(dt.timedelta(hours=8))
BRIEFING_HISTORY_PATH = DATA_DIR / "briefing_history.json"
BRIEFING_HISTORY_CACHE_KEY = "briefing_verification_history"

GLOBAL_INDICATORS = [
    {"symbol": "^TWII", "label": "加權指數", "short": "TAIEX"},
    {"symbol": "^SOX", "label": "費城半導體", "short": "SOX"},
    {"symbol": "^IXIC", "label": "那斯達克", "short": "NASDAQ"},
    {"symbol": "^DJI", "label": "道瓊工業", "short": "DOW"},
    {"symbol": "TSM", "label": "台積電ADR", "short": "TSM ADR"},
    {"symbol": "TWD=X", "label": "美元/台幣", "short": "USD/TWD"},
]

BULL_KEYWORDS = [
    "利多", "大漲", "狂飆", "暴漲", "飆漲", "創高", "新高", "突破", "營收增", "成長",
    "擴產", "AI", "輝達", "買超", "連買", "大買", "降息", "強彈", "上修", "調升",
    "爆單", "受惠", "紅盤", "看旺", "反彈", "翻紅", "收復", "站回", "點火", "強勢",
    "優於預期", "樂觀", "旺季", "滿載", "護盤", "回溫",
]
BEAR_KEYWORDS = [
    "利空", "大跌", "急殺", "暴跌", "跳水", "重挫", "崩", "崩跌", "下修", "衰退",
    "關稅", "通膨", "升息", "賣超", "連賣", "大賣", "裁員", "戰爭", "衝突", "警戒",
    "破底", "跌破", "拉回", "疲弱", "承壓", "黑盤", "黑天鵝", "熊市", "舉債", "遭竊",
    "罰款", "低於預期", "砍單", "停工", "恐慌",
]

US_REGION_KEYWORDS = [
    "美股", "美國", "道瓊", "那斯達克", "那指", "S&P", "標普", "費半", "聯準會", "Fed",
    "PCE", "CPI", "非農", "華爾街", "輝達", "NVIDIA", "AMD", "博通", "微軟", "蘋果",
    "特斯拉", "亞馬遜", "Google", "Meta", "ORCL", "MU", "美光", "川普", "關稅", "ADR",
    "Anthropic", "OpenAI", "德州", "鳳凰城", "美元", "美債", "四巫日", "美日",
]
TW_REGION_KEYWORDS = [
    "台股", "台灣", "台指期", "加權", "櫃買", "金管會", "央行", "台幣", "新台幣", "外資",
    "投信", "三大法人", "台積電", "鴻海", "聯發科", "廣達", "緯穎", "華碩", "長榮", "欣興",
    "南亞", "竹科", "除權息", "法說會", "高股息", "金控", "八大公股", "上市櫃", "夜盤",
]

# 六大盤前國際大事搜尋主題（排除社群雜訊）
NEWS_CATEGORIES = [
    {
        "key": "market",
        "label": "大盤",
        "query": "(台股 盤前 OR 台指期 夜盤 OR 美股 收盤 OR 道瓊 OR 那斯達克 OR S&P500) -同學會 -Dcard -PTT",
    },
    {
        "key": "semi_ai",
        "label": "半導體AI",
        "query": "(台積電 OR 輝達 OR NVIDIA OR 費半 OR AMD OR 博通 OR AI伺服器 OR CoWoS) -同學會 -Dcard -PTT",
    },
    {
        "key": "macro",
        "label": "總經利率",
        "query": "(聯準會 OR Fed OR 降息 OR 升息 OR 通膨 OR CPI OR 非農 OR 央行 OR 台幣匯率) -同學會 -Dcard -PTT",
    },
    {
        "key": "policy",
        "label": "政策地緣",
        "query": "(關稅 OR 川普 OR 貿易戰 OR 中美 OR 地緣政治 OR 油價 OR 黃金) -同學會 -Dcard -PTT",
    },
    {
        "key": "chips",
        "label": "籌碼財報",
        "query": "(外資 買超 OR 投信 買超 OR 三大法人 OR 台股 法說會 OR 營收 創新高 OR 除權息) -同學會 -Dcard -PTT",
    },
    {
        "key": "sectors",
        "label": "傳產題材",
        "query": "(航運 OR 貨櫃 OR 金控 OR 高股息 ETF OR 重電 OR 軍工 OR 記憶體) -同學會 -Dcard -PTT",
    },
]

FLAGSHIP_POPULAR = [
    "2330", "2317", "2454", "2382", "2308", "2603", "2881", "2891",
    "3231", "2303", "0050", "0056", "00878", "00919", "2412", "2357",
]

TRENDING_CACHE_KEY = "taiwan_trending_boards"


def _tw_now() -> dt.datetime:
    return dt.datetime.now(TW_TZ)


def _tw_now_str() -> str:
    return _tw_now().strftime("%Y-%m-%d %H:%M:%S (UTC+8)")


def compute_news_time_window(now_tw: Optional[dt.datetime] = None) -> dict[str, Any]:
    """
    依台灣交易日規則計算盤前新聞抓取區間：
    - 週一：從「上週五 13:30 收盤後」至「當下」（涵蓋六日國際大事）
    - 週二～週五：從「前一日 13:30 收盤後」至「當下」
    - 週六、週日：從「本週五 13:30 收盤後」至「當下」
    """
    now = now_tw or _tw_now()
    wd = now.weekday()  # 0=Mon, ..., 4=Fri, 5=Sat, 6=Sun
    if wd == 0:
        anchor_date = (now - dt.timedelta(days=3)).date()
        when_param = "4d"
        rule_label = "週五收盤後 (13:30) ～ 當下（含週末）"
    elif wd in (5, 6):
        days_back = wd - 4
        anchor_date = (now - dt.timedelta(days=days_back)).date()
        when_param = "4d"
        rule_label = "週五收盤後 (13:30) ～ 當下（週末追蹤）"
    else:
        anchor_date = (now - dt.timedelta(days=1)).date()
        when_param = "2d"
        rule_label = "前一交易日收盤後 (13:30) ～ 當下"

    start_dt = dt.datetime.combine(anchor_date, dt.time(13, 30), tzinfo=TW_TZ)
    return {
        "start_dt": start_dt,
        "end_dt": now,
        "start_str": start_dt.strftime("%m/%d %H:%M"),
        "end_str": now.strftime("%m/%d %H:%M"),
        "when_param": when_param,
        "label": rule_label,
    }


def _classify_sentiment(title: str) -> tuple[str, str]:
    b = sum(1 for kw in BULL_KEYWORDS if kw in title)
    s = sum(1 for kw in BEAR_KEYWORDS if kw in title)
    if b > s:
        return "bullish", "利多"
    if s > b:
        return "bearish", "利空"
    return "neutral", "中性"


def _classify_region(title: str, category: str = "") -> tuple[str, str]:
    has_us = any(kw.lower() in title.lower() for kw in US_REGION_KEYWORDS)
    has_tw = any(kw.lower() in title.lower() for kw in TW_REGION_KEYWORDS)
    if has_us and has_tw:
        return "both", "美台連動"
    if has_us:
        return "us", "美國影響"
    if has_tw:
        return "tw", "台灣影響"
    if category in {"policy", "macro"}:
        return "us", "美國影響"
    return "tw", "台灣影響"


def fetch_google_news_rss(
    query: str,
    limit: int = 8,
    category: str = "general",
    category_label: str = "焦點",
    min_pub_dt: Optional[dt.datetime] = None,
    max_pub_dt: Optional[dt.datetime] = None,
) -> list[dict[str, Any]]:
    """透過免費免 Key 的 Google News Taiwan RSS 抓取繁體中文即時財經新聞，並支援精準時間區間過濾。"""
    encoded = urllib.parse.quote(query)
    url = f"https://news.google.com/rss/search?q={encoded}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
    items: list[dict[str, Any]] = []
    try:
        with httpx.Client(headers=HEADERS, timeout=12.0, follow_redirects=True) as client:
            r = client.get(url)
            if r.status_code != 200:
                return []
            root = ET.fromstring(r.text)
            for item in root.findall(".//item"):
                raw_title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                pub_raw = (item.findtext("pubDate") or "").strip()
                source_el = item.find("source")
                source = (source_el.text or "").strip() if source_el is not None else "財經電報"

                clean_title = re.sub(r"\s*-\s*[^-]+$", "", raw_title).strip() or raw_title
                if any(noise in clean_title or noise in source for noise in ("股市爆料同學會", "Dcard", "PTT")):
                    continue

                pub_dt: Optional[dt.datetime] = None
                pub_iso = "近期"
                try:
                    pub_dt = email.utils.parsedate_to_datetime(pub_raw).astimezone(TW_TZ)
                    pub_iso = pub_dt.strftime("%m/%d %H:%M")
                except Exception:
                    pub_dt = None

                # 嚴格過濾時間窗
                if min_pub_dt is not None and pub_dt is not None and pub_dt < min_pub_dt:
                    continue
                if max_pub_dt is not None and pub_dt is not None and pub_dt > (max_pub_dt + dt.timedelta(minutes=5)):
                    continue

                sentiment, sentiment_label = _classify_sentiment(clean_title)
                region, region_label = _classify_region(clean_title, category)
                items.append(
                    {
                        "title": clean_title,
                        "source": source,
                        "link": link,
                        "published": pub_iso,
                        "pub_ts": pub_dt.timestamp() if pub_dt else 0.0,
                        "sentiment": sentiment,
                        "sentiment_label": sentiment_label,
                        "region": region,
                        "region_label": region_label,
                        "category": category,
                        "category_label": category_label,
                    }
                )
                if len(items) >= limit:
                    break
    except Exception:
        return []
    return items


def fetch_stock_news(code: str, name: str, limit: int = 6) -> list[dict[str, Any]]:
    """抓單一股票的即時新聞（免費 Google News RSS）。"""
    q = f"({code} {name} 股價 OR 財報 OR 法說) -同學會 -Dcard -PTT" if name and name != code else f"{code} 台股"
    return fetch_google_news_rss(q, limit=limit, category="stock", category_label="個股")


def fetch_global_market_hud() -> list[dict[str, Any]]:
    """抓取加權指數、費半、那斯達克、道瓊、台積電 ADR、美元台幣隔夜表現。"""
    results: list[dict[str, Any]] = []
    for item in GLOBAL_INDICATORS:
        price = None
        change = None
        change_pct = None
        try:
            hist = yf.Ticker(item["symbol"]).history(period="5d")
            if hist is not None and not hist.empty:
                closes = hist["Close"].dropna()
                if len(closes) >= 1:
                    price = round(float(closes.iloc[-1]), 2)
                if len(closes) >= 2:
                    prev = float(closes.iloc[-2])
                    change = round(price - prev, 2)
                    change_pct = round((change / prev) * 100.0, 2) if prev > 0 else 0.0
        except Exception:
            pass
        results.append(
            {
                "symbol": item["symbol"],
                "label": item["label"],
                "short": item["short"],
                "price": price,
                "change": change,
                "change_pct": change_pct,
            }
        )
    return results


# ==================== 盤前情緒預測 vs. 加權指數收盤驗證紀錄 ====================

def _load_briefing_history() -> list[dict[str, Any]]:
    cached = get_cache_stale(BRIEFING_HISTORY_CACHE_KEY)
    if isinstance(cached, list) and cached:
        return cached
    if BRIEFING_HISTORY_PATH.exists():
        try:
            data = json.loads(BRIEFING_HISTORY_PATH.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except Exception:
            pass
    return []


def _save_briefing_history(records: list[dict[str, Any]]) -> None:
    records_sorted = sorted(records, key=lambda x: x.get("date", ""), reverse=True)[:30]
    set_cache(BRIEFING_HISTORY_CACHE_KEY, records_sorted)
    try:
        BRIEFING_HISTORY_PATH.write_text(
            json.dumps(records_sorted, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass


def _target_trading_date_str(now_tw: dt.datetime) -> str:
    """若為週末，歸類到下一個交易日（週一）的盤前預測；交易日則為當日。"""
    wd = now_tw.weekday()
    if wd == 5:
        return (now_tw.date() + dt.timedelta(days=2)).isoformat()
    if wd == 6:
        return (now_tw.date() + dt.timedelta(days=1)).isoformat()
    return now_tw.date().isoformat()


def _fetch_twii_daily_map() -> dict[str, dict[str, float]]:
    """取得近期加權指數 (^TWII) 每日開盤、收盤與漲跌幅。"""
    result: dict[str, dict[str, float]] = {}
    try:
        hist = yf.Ticker("^TWII").history(period="2mo")
        if hist is None or hist.empty:
            return result
        hist = hist.dropna(subset=["Close"]).copy()
        prev_close: Optional[float] = None
        for idx, row in hist.iterrows():
            d_str = idx.strftime("%Y-%m-%d")
            o_val = round(float(row["Open"]), 2)
            c_val = round(float(row["Close"]), 2)
            chg_pct = round(((c_val - prev_close) / prev_close) * 100.0, 2) if (prev_close and prev_close > 0) else 0.0
            chg_pts = round(c_val - prev_close, 2) if prev_close is not None else 0.0
            result[d_str] = {
                "open": o_val,
                "close": c_val,
                "change_pts": chg_pts,
                "change_pct": chg_pct,
            }
            prev_close = c_val
    except Exception:
        pass
    return result


def record_and_verify_briefing_prediction(
    sentiment_score: int,
    mood_label: str,
    provider: str,
) -> dict[str, Any]:
    """記錄當日盤前情緒預測（若當日尚未建立紀錄則寫入），並用 ^TWII 收盤資料驗證歷史準確率。"""
    now = _tw_now()
    target_date = _target_trading_date_str(now)
    if sentiment_score >= 65:
        pred_dir = "bullish"
        pred_short = "偏多"
    elif sentiment_score <= 40:
        pred_dir = "bearish"
        pred_short = "偏空"
    else:
        pred_dir = "neutral"
        pred_short = "震盪"

    records = _load_briefing_history()
    existing = next((r for r in records if r.get("date") == target_date), None)

    # 僅在當日尚未建立、或盤前 09:00 前時更新當日預測，避免收盤後的資訊覆蓋掉早上盤前預測！
    is_premarket_or_weekend = now.weekday() >= 5 or now.time() < dt.time(9, 10)
    if existing is None:
        records.append(
            {
                "date": target_date,
                "sentiment_score": sentiment_score,
                "predicted_dir": pred_dir,
                "predicted_label": pred_short,
                "mood_label": mood_label,
                "recorded_at": now.strftime("%m/%d %H:%M"),
                "provider": provider,
                "actual_open": None,
                "actual_close": None,
                "actual_change_pts": None,
                "actual_change_pct": None,
                "result": "PENDING",
            }
        )
    elif is_premarket_or_weekend and existing.get("result") == "PENDING":
        existing["sentiment_score"] = sentiment_score
        existing["predicted_dir"] = pred_dir
        existing["predicted_label"] = pred_short
        existing["mood_label"] = mood_label
        existing["recorded_at"] = now.strftime("%m/%d %H:%M")
        existing["provider"] = provider

    # 與加權指數實際收盤對帳
    twii_map = _fetch_twii_daily_map()
    today_iso = now.date().isoformat()
    market_closed_today = now.time() >= dt.time(13, 40)

    for rec in records:
        d = rec.get("date", "")
        bar = twii_map.get(d)
        if not bar:
            continue
        # 若為今天且尚未 13:40 收盤，標示為 PENDING（盤中暫不結算）
        if d > today_iso or (d == today_iso and not market_closed_today):
            rec["result"] = "PENDING"
            continue
        rec["actual_open"] = bar["open"]
        rec["actual_close"] = bar["close"]
        rec["actual_change_pts"] = bar["change_pts"]
        rec["actual_change_pct"] = bar["change_pct"]
        chg_pct = bar["change_pct"]
        p_dir = rec.get("predicted_dir")
        if p_dir == "bullish":
            rec["result"] = "HIT" if chg_pct > 0 else "MISS"
        elif p_dir == "bearish":
            rec["result"] = "HIT" if chg_pct < 0 else "MISS"
        else:
            rec["result"] = "HIT" if abs(chg_pct) <= 1.0 else "MISS"

    _save_briefing_history(records)
    return build_verification_summary(records)


def build_verification_summary(records: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
    rows = records if records is not None else _load_briefing_history()
    rows_sorted = sorted(rows, key=lambda x: x.get("date", ""), reverse=True)[:15]
    hits = sum(1 for r in rows_sorted if r.get("result") == "HIT")
    misses = sum(1 for r in rows_sorted if r.get("result") == "MISS")
    pending = sum(1 for r in rows_sorted if r.get("result") == "PENDING")
    verified = hits + misses
    win_rate = round((hits / verified) * 100.0, 1) if verified > 0 else None
    return {
        "total_records": len(rows_sorted),
        "verified_count": verified,
        "hit_count": hits,
        "miss_count": misses,
        "pending_count": pending,
        "win_rate_pct": win_rate,
        "rule_note": "偏多(≥65)：收盤漲算命中｜偏空(≤40)：收盤跌算命中｜震盪(41–64)：|漲跌幅|≤1.0% 算命中",
        "records": rows_sorted,
    }


def _format_trending_item(rank_idx: int, item: dict[str, Any], heat_score: int, hot_reason: str) -> dict[str, Any]:
    qg = quick_grade_from_basic(item)
    return {
        "rank": rank_idx,
        "code": item["code"],
        "name": item["name"],
        "market": item["market"],
        "close": item["close"],
        "change": item["change"],
        "change_pct": item["change_pct"],
        "pe": item["pe"],
        "dividend_yield": item["dividend_yield"],
        "pb": item["pb"],
        "volume": item["volume"],
        "heat_score": min(99, max(40, int(heat_score))),
        "hot_reason": hot_reason,
        "grade": qg["grade"],
        "is_quick": True,
        "badge_color": qg["badge_color"],
    }


def build_trending_boards(news_items: list[dict[str, Any]], limit: int = 8) -> dict[str, list[dict[str, Any]]]:
    """
    產生 4 大多榜單切換資料：
    - hot: 綜合熱搜（成交金額＋六大主題新聞聲量＋指標股）
    - surge: 強勢爆量（當日上漲＋成交量夠大的盤面焦點）
    - volatile: 震盪警戒（當日跌幅較深＋爆量的市場焦點）
    - dividend: 高息焦點（高現金殖利率，排除 >20% 異常值與 * 變更面額股）
    """
    news_blob = " ".join(n["title"] for n in news_items)

    with get_conn() as conn:
        top_value_rows = conn.execute(
            """
            SELECT code, name, market, close, change, change_pct, volume, trade_value, pe, dividend_yield, pb
            FROM market_stocks
            WHERE close IS NOT NULL AND close > 0
            ORDER BY COALESCE(trade_value, 0) DESC, COALESCE(volume, 0) DESC
            LIMIT 45
            """
        ).fetchall()

        placeholders = ",".join("?" for _ in FLAGSHIP_POPULAR)
        flagship_rows = conn.execute(
            f"""
            SELECT code, name, market, close, change, change_pct, volume, trade_value, pe, dividend_yield, pb
            FROM market_stocks
            WHERE code IN ({placeholders})
            """,
            FLAGSHIP_POPULAR,
        ).fetchall()

        surge_rows = conn.execute(
            """
            SELECT code, name, market, close, change, change_pct, volume, trade_value, pe, dividend_yield, pb
            FROM market_stocks
            WHERE close IS NOT NULL AND close > 0
              AND change_pct IS NOT NULL AND change_pct > 0
              AND volume >= 1000000
            ORDER BY change_pct DESC, COALESCE(trade_value, 0) DESC
            LIMIT 25
            """
        ).fetchall()

        volatile_rows = conn.execute(
            """
            SELECT code, name, market, close, change, change_pct, volume, trade_value, pe, dividend_yield, pb
            FROM market_stocks
            WHERE close IS NOT NULL AND close > 0
              AND change_pct IS NOT NULL AND change_pct < -1.0
              AND volume >= 1000000
            ORDER BY change_pct ASC, COALESCE(trade_value, 0) DESC
            LIMIT 25
            """
        ).fetchall()

        dividend_rows = conn.execute(
            """
            SELECT code, name, market, close, change, change_pct, volume, trade_value, pe, dividend_yield, pb
            FROM market_stocks
            WHERE close IS NOT NULL AND close > 0
              AND dividend_yield IS NOT NULL AND dividend_yield >= 4.0 AND dividend_yield <= 20.0
              AND name NOT LIKE '%*%'
              AND (pe IS NULL OR (pe > 0 AND pe <= 25))
              AND volume >= 500000
            ORDER BY dividend_yield DESC, COALESCE(trade_value, 0) DESC
            LIMIT 25
            """
        ).fetchall()

    pool: dict[str, dict[str, Any]] = {}
    for idx, r in enumerate(top_value_rows):
        d = dict(r)
        heat = max(45, 92 - idx * 1.5)
        pool[d["code"]] = {**d, "heat_score": heat, "hot_reason": "成交熱度領先"}

    for r in flagship_rows:
        d = dict(r)
        if d["code"] not in pool:
            pool[d["code"]] = {**d, "heat_score": 68, "hot_reason": "台股熱門關注"}
        else:
            pool[d["code"]]["heat_score"] += 8

    for code, item in pool.items():
        name = item["name"]
        mentions = news_blob.count(name) + news_blob.count(code)
        if mentions > 0:
            item["heat_score"] += min(28, mentions * 12)
            item["hot_reason"] = f"新聞熱議 ({mentions}則)"
        elif item.get("change_pct") is not None and abs(item["change_pct"]) >= 3.5:
            item["heat_score"] += 10
            item["hot_reason"] = "盤面強勢波動"

    hot_ranked = sorted(
        pool.values(),
        key=lambda x: (x["heat_score"], x.get("trade_value") or 0),
        reverse=True,
    )[:limit]
    hot_board = [
        _format_trending_item(idx, it, int(it["heat_score"]), it["hot_reason"])
        for idx, it in enumerate(hot_ranked, start=1)
    ]

    surge_board = []
    for idx, r in enumerate(surge_rows[:limit], start=1):
        d = dict(r)
        lots = int((d.get("volume") or 0) / 1000)
        heat = min(99, 68 + int((d.get("change_pct") or 0) * 3.2))
        surge_board.append(_format_trending_item(idx, d, heat, f"爆量 {lots:,} 張・強漲"))

    volatile_board = []
    for idx, r in enumerate(volatile_rows[:limit], start=1):
        d = dict(r)
        lots = int((d.get("volume") or 0) / 1000)
        heat = min(99, 65 + int(abs(d.get("change_pct") or 0) * 3.5))
        volatile_board.append(_format_trending_item(idx, d, heat, f"爆量 {lots:,} 張・拉回"))

    dividend_board = []
    for idx, r in enumerate(dividend_rows[:limit], start=1):
        d = dict(r)
        dy = d.get("dividend_yield") or 0
        heat = min(99, 60 + int(dy * 4))
        dividend_board.append(_format_trending_item(idx, d, heat, f"高殖利率 {dy:.1f}%"))

    return {
        "hot": hot_board,
        "surge": surge_board,
        "volatile": volatile_board,
        "dividend": dividend_board,
    }


def get_live_trending_boards(limit: int = 8) -> dict[str, Any]:
    """重新依據最新 SQLite 台股底表與快取新聞重建四大榜單（0 次 LLM API 消耗）。"""
    briefing_cached = get_cache_stale("daily_premarket_briefing") or {}
    news_items = briefing_cached.get("news") or []
    boards = build_trending_boards(news_items, limit=limit)
    payload = {
        "updated_at": _tw_now_str(),
        "trending_boards": boards,
        "trending_stocks": boards["hot"],
    }
    set_cache(TRENDING_CACHE_KEY, payload)
    return payload


def get_or_build_briefing(force: bool = False) -> dict[str, Any]:
    """取得或更新盤前情報電報（含交易日時間窗新聞、美台影響標籤、收盤驗證紀錄、多榜單熱搜）。"""
    cache_key = "daily_premarket_briefing"
    if not force:
        cached = get_cache(cache_key, BRIEFING_TTL)
        if cached and "news_window" in cached and "verification" in cached:
            if "trending_boards" not in cached:
                live = get_live_trending_boards(limit=8)
                cached["trending_boards"] = live["trending_boards"]
                cached["trending_updated_at"] = live["updated_at"]
            return cached

    try:
        global_hud = fetch_global_market_hud()
        win = compute_news_time_window()

        # 依六大主題抓取「嚴格時間窗」內的新聞
        seen_titles: set[str] = set()
        news_items: list[dict[str, Any]] = []
        for cat in NEWS_CATEGORIES:
            q_with_time = f"{cat['query']} when:{win['when_param']}"
            fetched = fetch_google_news_rss(
                q_with_time,
                limit=8,
                category=cat["key"],
                category_label=cat["label"],
                min_pub_dt=win["start_dt"],
                max_pub_dt=win["end_dt"],
            )
            cat_count = 0
            for item in fetched:
                key = item["title"][:18]
                if key not in seen_titles:
                    seen_titles.add(key)
                    news_items.append(item)
                    cat_count += 1
                    if cat_count >= 4:
                        break

        window_relaxed = False
        # 若遇連續假期導致時間窗內少於 6 則，自動補入最新新聞並明確標示
        if len(news_items) < 6:
            window_relaxed = True
            for cat in NEWS_CATEGORIES:
                fetched = fetch_google_news_rss(
                    cat["query"],
                    limit=4,
                    category=cat["key"],
                    category_label=cat["label"],
                )
                for item in fetched:
                    key = item["title"][:18]
                    if key not in seen_titles:
                        seen_titles.add(key)
                        news_items.append(item)
                        if len(news_items) >= 18:
                            break
                if len(news_items) >= 18:
                    break

        news_items = sorted(news_items, key=lambda x: x.get("pub_ts", 0.0), reverse=True)[:24]

        # 計算市場情緒溫度計 (12 ~ 92)
        sentiment_score = 52
        for g in global_hud:
            if g["symbol"] in {"^SOX", "^IXIC", "TSM"} and g.get("change_pct") is not None:
                sentiment_score += int(max(-12, min(12, g["change_pct"] * 4.5)))
        bulls = sum(1 for n in news_items if n["sentiment"] == "bullish")
        bears = sum(1 for n in news_items if n["sentiment"] == "bearish")
        sentiment_score += (bulls - bears) * 2
        sentiment_score = max(12, min(92, sentiment_score))

        if sentiment_score >= 65:
            mood_label = "BULLISH // 偏多樂觀"
            mood_color = "#ff3b5c"
        elif sentiment_score <= 40:
            mood_label = "CAUTIOUS // 警戒防禦"
            mood_color = "#00e676"
        else:
            mood_label = "NEUTRAL // 多空震盪"
            mood_color = "#00f0ff"

        ai_summary = summarize_premarket_briefing(global_hud, news_items, sentiment_score)
        verification = record_and_verify_briefing_prediction(
            sentiment_score=sentiment_score,
            mood_label=mood_label,
            provider=ai_summary.get("provider", "Built-in Quant Engine"),
        )
        trending_boards = build_trending_boards(news_items, limit=8)
        now_str = _tw_now_str()

        set_cache(
            TRENDING_CACHE_KEY,
            {
                "updated_at": now_str,
                "trending_boards": trending_boards,
                "trending_stocks": trending_boards["hot"],
            },
        )

        payload = {
            "updated_at": now_str,
            "trending_updated_at": now_str,
            "schedule_note": "交易日 08:30–14:00 每整點自動掃描｜亦支援即時手動刷新",
            "news_window": {
                "label": win["label"],
                "start_str": win["start_str"],
                "end_str": win["end_str"],
                "relaxed": window_relaxed,
            },
            "sentiment": {
                "score": sentiment_score,
                "label": mood_label,
                "color": mood_color,
            },
            "ai_briefing": ai_summary,
            "verification": verification,
            "global_hud": global_hud,
            "news": news_items,
            "news_categories": [{"key": c["key"], "label": c["label"]} for c in NEWS_CATEGORIES],
            "trending_stocks": trending_boards["hot"],
            "trending_boards": trending_boards,
        }
        set_cache(cache_key, payload)
        return payload
    except Exception:
        stale = get_cache_stale(cache_key)
        if stale:
            return stale
        raise
