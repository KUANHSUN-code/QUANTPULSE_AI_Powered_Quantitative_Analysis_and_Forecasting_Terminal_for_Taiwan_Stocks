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

# 台灣高關注指標股清單
FLAGSHIP_POPULAR = [
    "2330", "2317", "2454", "2382", "2308", "2603", "2881", "2891",
    "3231", "2303", "0050", "0056", "00878", "00919", "2412", "2357",
]

TRENDING_CACHE_KEY = "taiwan_trending_boards"


def _tw_now_str() -> str:
    tw_now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    return tw_now.strftime("%Y-%m-%d %H:%M:%S (UTC+8)")


def _classify_sentiment(title: str) -> tuple[str, str]:
    b = sum(1 for kw in BULL_KEYWORDS if kw in title)
    s = sum(1 for kw in BEAR_KEYWORDS if kw in title)
    if b > s:
        return "bullish", "利多"
    if s > b:
        return "bearish", "利空"
    return "neutral", "中性"


def fetch_google_news_rss(
    query: str,
    limit: int = 8,
    category: str = "general",
    category_label: str = "焦點",
) -> list[dict[str, Any]]:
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

                # 移除結尾 " - 媒體名" 與少數社群討論串雜訊
                clean_title = re.sub(r"\s*-\s*[^-]+$", "", raw_title).strip() or raw_title
                if any(noise in clean_title or noise in source for noise in ("股市爆料同學會", "Dcard", "PTT")):
                    continue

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
                        "category": category,
                        "category_label": category_label,
                    }
                )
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
        "badge_color": qg["badge_color"],
    }


def build_trending_boards(news_items: list[dict[str, Any]], limit: int = 8) -> dict[str, list[dict[str, Any]]]:
    """
    產生 4 大多榜單切換資料：
    - hot: 綜合熱搜（成交金額＋六大主題新聞聲量＋指標股）
    - surge: 強勢爆量（當日上漲＋成交量夠大的盤面焦點）
    - volatile: 震盪警戒（當日跌幅較深＋爆量的市場焦點）
    - dividend: 高息焦點（高現金殖利率＋具流動性的存股焦點）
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

        # 強勢爆量榜：漲幅 > 0 且成交量 >= 1,000 張（排除低流動性冷門股）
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

        # 震盪警戒榜：跌幅較深且成交量 >= 1,000 張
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

        # 高息焦點榜：殖利率 >= 4.0%、本益比合理、成交量 >= 500 張
        dividend_rows = conn.execute(
            """
            SELECT code, name, market, close, change, change_pct, volume, trade_value, pe, dividend_yield, pb
            FROM market_stocks
            WHERE close IS NOT NULL AND close > 0
              AND dividend_yield IS NOT NULL AND dividend_yield >= 4.0
              AND (pe IS NULL OR (pe > 0 AND pe <= 25))
              AND volume >= 500000
            ORDER BY dividend_yield DESC, COALESCE(trade_value, 0) DESC
            LIMIT 25
            """
        ).fetchall()

    # 1. 綜合熱搜榜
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

    # 2. 強勢爆量榜
    surge_board = []
    for idx, r in enumerate(surge_rows[:limit], start=1):
        d = dict(r)
        lots = int((d.get("volume") or 0) / 1000)
        heat = min(99, 68 + int((d.get("change_pct") or 0) * 3.2))
        surge_board.append(_format_trending_item(idx, d, heat, f"爆量 {lots:,} 張・強漲"))

    # 3. 震盪警戒榜
    volatile_board = []
    for idx, r in enumerate(volatile_rows[:limit], start=1):
        d = dict(r)
        lots = int((d.get("volume") or 0) / 1000)
        heat = min(99, 65 + int(abs(d.get("change_pct") or 0) * 3.5))
        volatile_board.append(_format_trending_item(idx, d, heat, f"爆量 {lots:,} 張・拉回"))

    # 4. 高息焦點榜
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
    """取得或更新盤前情報電報（含隔夜國際市場、六大主題新聞、情緒溫度計、AI 摘要、多榜單熱搜）。"""
    cache_key = "daily_premarket_briefing"
    if not force:
        cached = get_cache(cache_key, BRIEFING_TTL)
        if cached:
            # 確保舊快取也帶有 trending_boards
            if "trending_boards" not in cached:
                live = get_live_trending_boards(limit=8)
                cached["trending_boards"] = live["trending_boards"]
                cached["trending_updated_at"] = live["updated_at"]
            return cached

    try:
        global_hud = fetch_global_market_hud()

        # 依六大主題抓取並去重，保留最多 24 則（每個主題約 4 則）
        seen_titles: set[str] = set()
        news_items: list[dict[str, Any]] = []
        for cat in NEWS_CATEGORIES:
            fetched = fetch_google_news_rss(
                cat["query"],
                limit=5,
                category=cat["key"],
                category_label=cat["label"],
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
        news_items = news_items[:24]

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
            "sentiment": {
                "score": sentiment_score,
                "label": mood_label,
                "color": mood_color,
            },
            "ai_briefing": ai_summary,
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
