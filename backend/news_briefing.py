import datetime as dt
import email.utils
import re
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any

import httpx
import yfinance as yf

from backend.ai_advisor import summarize_premarket_briefing
from backend.analytics import quick_grade_from_basic
from backend.config import BRIEFING_TTL
from backend.database import get_cache, get_cache_stale, get_conn, set_cache

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
}

GLOBAL_INDICATORS = [
    {"symbol": "^TWII", "label": "加權指數", "short": "TAIEX"},
    {"symbol": "^SOX", "label": "費城半導體", "short": "SOX"},
    {"symbol": "^IXIC", "label": "那斯達克", "short": "NASDAQ"},
    {"symbol": "^DJI", "label": "道瓊工業", "short": "DOW"},
    {"symbol": "TSM", "label": "台積電ADR", "short": "TSM ADR"},
    {"symbol": "TWD=X", "label": "美元/台幣", "short": "USD/TWD"},
]

BULL_KEYWORDS = [
    "利多", "大漲", "創高", "新高", "突破", "營收增", "成長", "擴產", "AI", "輝達",
    "買超", "降息", "強彈", "上修", "爆單", "受惠", "紅盤", "看旺", "反彈", "翻紅",
]
BEAR_KEYWORDS = [
    "利空", "大跌", "重挫", "崩", "下修", "衰退", "關稅", "通膨", "升息", "賣超",
    "裁員", "戰爭", "衝突", "警戒", "破底", "拉回", "震盪", "疲弱", "承壓", "黑盤",
]

# 台灣高關注指標股清單（搭配當日成交值排行混合計算台灣熱搜前幾名）
FLAGSHIP_POPULAR = [
    "2330", "2317", "2454", "2382", "2308", "2603", "2881", "2891",
    "3231", "2303", "0050", "0056", "00878", "00919", "2412", "2357",
]


def _classify_sentiment(title: str) -> tuple[str, str]:
    b = sum(1 for kw in BULL_KEYWORDS if kw in title)
    s = sum(1 for kw in BEAR_KEYWORDS if kw in title)
    if b > s:
        return "bullish", "利多"
    if s > b:
        return "bearish", "利空"
    return "neutral", "中性"


def fetch_google_news_rss(query: str, limit: int = 8) -> list[dict[str, Any]]:
    """透過免費免 Key 的 Google News Taiwan RSS 抓取繁體中文即時財經新聞。"""
    encoded = urllib.parse.quote(query)
    url = f"https://news.google.com/rss/search?q={encoded}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
    items: list[dict[str, Any]] = []
    try:
        with httpx.Client(headers=HEADERS, timeout=12.0, follow_redirects=True) as client:
            r = client.get(url)
            if r.status_code != 200:
                return []
            root = ET.fromstring(r.text)
            for item in root.findall(".//item")[:limit]:
                raw_title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                pub_raw = (item.findtext("pubDate") or "").strip()
                source_el = item.find("source")
                source = (source_el.text or "").strip() if source_el is not None else "財經電報"

                # 移除結尾 " - 媒體名"
                clean_title = re.sub(r"\s*-\s*[^-]+$", "", raw_title).strip() or raw_title

                pub_iso = ""
                try:
                    parsed_dt = email.utils.parsedate_to_datetime(pub_raw)
                    tw_tz = dt.timezone(dt.timedelta(hours=8))
                    pub_iso = parsed_dt.astimezone(tw_tz).strftime("%m/%d %H:%M")
                except Exception:
                    pub_iso = "近期"

                sentiment, sentiment_label = _classify_sentiment(clean_title)
                items.append(
                    {
                        "title": clean_title,
                        "source": source,
                        "link": link,
                        "published": pub_iso,
                        "sentiment": sentiment,
                        "sentiment_label": sentiment_label,
                    }
                )
    except Exception:
        return []
    return items


def fetch_stock_news(code: str, name: str, limit: int = 6) -> list[dict[str, Any]]:
    """抓單一股票的即時新聞（免費 Google News RSS）。"""
    q = f"{code} {name} 股價 OR 財報 OR 法說" if name and name != code else f"{code} 台股"
    return fetch_google_news_rss(q, limit=limit)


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


def build_taiwan_trending_stocks(news_items: list[dict[str, Any]], limit: int = 8) -> list[dict[str, Any]]:
    """
    綜合「當日成交金額排行 ＋ 盤前新聞熱度提及 ＋ 台灣高關注指標股」產出台灣熱搜前 8 名股票牆。
    """
    news_blob = " ".join(n["title"] for n in news_items)

    with get_conn() as conn:
        top_value_rows = conn.execute(
            """
            SELECT code, name, market, close, change, change_pct, volume, trade_value, pe, dividend_yield, pb
            FROM market_stocks
            WHERE close IS NOT NULL AND close > 0
            ORDER BY COALESCE(trade_value, 0) DESC, COALESCE(volume, 0) DESC
            LIMIT 35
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

    pool: dict[str, dict[str, Any]] = {}
    for idx, r in enumerate(top_value_rows):
        d = dict(r)
        # 成交金額排名前列給高熱度分
        heat = max(45, 92 - idx * 2)
        pool[d["code"]] = {**d, "heat_score": heat, "hot_reason": "成交熱度領先"}

    for r in flagship_rows:
        d = dict(r)
        if d["code"] not in pool:
            pool[d["code"]] = {**d, "heat_score": 68, "hot_reason": "台股熱門關注"}
        else:
            pool[d["code"]]["heat_score"] += 8

    # 新聞提及加權
    for code, item in pool.items():
        name = item["name"]
        mentions = news_blob.count(name) + news_blob.count(code)
        if mentions > 0:
            item["heat_score"] += min(25, mentions * 12)
            item["hot_reason"] = f"新聞熱議 ({mentions}則)"
        elif item.get("change_pct") is not None and abs(item["change_pct"]) >= 3.5:
            item["heat_score"] += 10
            item["hot_reason"] = "盤面強勢波動"

    ranked = sorted(
        pool.values(),
        key=lambda x: (x["heat_score"], x.get("trade_value") or 0),
        reverse=True,
    )[:limit]

    result = []
    for rank_idx, item in enumerate(ranked, start=1):
        qg = quick_grade_from_basic(item)
        result.append(
            {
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
                "heat_score": min(99, int(item["heat_score"])),
                "hot_reason": item["hot_reason"],
                "grade": qg["grade"],
                "badge_color": qg["badge_color"],
            }
        )
    return result


def get_or_build_briefing(force: bool = False) -> dict[str, Any]:
    """取得或更新 08:30 盤前情報電報（含隔夜國際市場、新聞、情緒溫度計、AI 摘要、台灣熱搜牆）。"""
    cache_key = "daily_premarket_briefing"
    if not force:
        cached = get_cache(cache_key, BRIEFING_TTL)
        if cached:
            return cached

    try:
        global_hud = fetch_global_market_hud()

        # 抓取盤前國際與台股新聞並去重
        queries = [
            "台股 盤前 OR 國際股市 OR 美股",
            "台積電 OR 費半 OR 聯準會 股市",
            "台股 熱門股 OR 法人 買超",
        ]
        seen_titles: set[str] = set()
        news_items: list[dict[str, Any]] = []
        for q in queries:
            for item in fetch_google_news_rss(q, limit=6):
                key = item["title"][:18]
                if key not in seen_titles:
                    seen_titles.add(key)
                    news_items.append(item)
        news_items = news_items[:12]

        # 計算市場情緒溫度計 (0 ~ 100)
        sentiment_score = 52
        for g in global_hud:
            if g["symbol"] in {"^SOX", "^IXIC", "TSM"} and g.get("change_pct") is not None:
                sentiment_score += int(max(-12, min(12, g["change_pct"] * 4.5)))
        bulls = sum(1 for n in news_items if n["sentiment"] == "bullish")
        bears = sum(1 for n in news_items if n["sentiment"] == "bearish")
        sentiment_score += (bulls - bears) * 3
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
        trending_stocks = build_taiwan_trending_stocks(news_items, limit=8)

        tw_now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
        payload = {
            "updated_at": tw_now.strftime("%Y-%m-%d %H:%M:%S (UTC+8)"),
            "schedule_note": "每日交易日 08:30 自動掃描｜亦支援手動即時刷新",
            "sentiment": {
                "score": sentiment_score,
                "label": mood_label,
                "color": mood_color,
            },
            "ai_briefing": ai_summary,
            "global_hud": global_hud,
            "news": news_items,
            "trending_stocks": trending_stocks,
        }
        set_cache(cache_key, payload)
        return payload
    except Exception:
        stale = get_cache_stale(cache_key)
        if stale:
            return stale
        raise
