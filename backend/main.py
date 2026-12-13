import datetime as dt
import json
from contextlib import asynccontextmanager
from typing import Any, Optional

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backend.ai_advisor import active_ai_provider, generate_stock_ai_report
from backend.analytics import (
    compute_five_dimension_rating,
    compute_ml_forecast,
    compute_pawnshop_valuation,
    compute_technicals,
    quick_grade_from_basic,
)
from backend.config import (
    ALLOW_LOCAL_PIN_SYNC,
    FRONTEND_DIR,
    PINNED_DEFAULT_PATH,
    STOCK_ANALYSIS_TTL,
)
from backend.database import (
    get_cache,
    get_market_stock_count,
    get_stock_basic,
    init_db,
    query_screener_db,
    search_stocks_db,
    set_cache,
)
from backend.market_data import fetch_stock_bundle, refresh_market_snapshot
from backend.news_briefing import fetch_stock_news, get_or_build_briefing

scheduler = BackgroundScheduler(timezone="Asia/Taipei")


def _scheduled_premarket_job() -> None:
    try:
        refresh_market_snapshot(force=True)
        get_or_build_briefing(force=True)
    except Exception:
        pass


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    # 啟動時檢查是否已有全台股底表（無資料則於背景同步一次）
    cnt, _ = get_market_stock_count()
    if cnt < 100:
        try:
            refresh_market_snapshot(force=True)
        except Exception:
            pass

    # 週一至週五 台灣時間 08:30 自動執行盤前情報蒐集
    scheduler.add_job(
        _scheduled_premarket_job,
        trigger="cron",
        day_of_week="mon-fri",
        hour=8,
        minute=30,
        id="taiwan_premarket_0830",
        replace_existing=True,
    )
    scheduler.start()
    try:
        yield
    finally:
        scheduler.shutdown(wait=False)


app = FastAPI(
    title="DEEP-SPACE PAWN // 深空當鋪台股 AI 鑑定預測終端",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


def _load_default_pins() -> list[dict[str, Any]]:
    if not PINNED_DEFAULT_PATH.exists():
        return []
    try:
        data = json.loads(PINNED_DEFAULT_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _enrich_pins(pin_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    enriched = []
    for item in pin_items:
        code = str(item.get("code") or "").strip().upper()
        if not code:
            continue
        basic = get_stock_basic(code)
        cached_full = get_cache(f"stock_analysis:{code}", ttl_seconds=0)
        if basic:
            qg = quick_grade_from_basic(basic)
            grade = (
                cached_full["rating"]["grade"]
                if cached_full and "rating" in cached_full
                else item.get("grade") or qg["grade"]
            )
            badge_color = (
                cached_full["rating"]["badge_color"]
                if cached_full and "rating" in cached_full
                else qg["badge_color"]
            )
            enriched.append(
                {
                    "code": code,
                    "name": basic["name"],
                    "market": basic["market"],
                    "close": basic["close"],
                    "change": basic["change"],
                    "change_pct": basic["change_pct"],
                    "dividend_yield": basic["dividend_yield"],
                    "pe": basic["pe"],
                    "grade": grade,
                    "badge_color": badge_color,
                    "pinned_at": item.get("pinned_at", ""),
                }
            )
        else:
            enriched.append(
                {
                    "code": code,
                    "name": item.get("name") or code,
                    "market": item.get("market") or "TWSE",
                    "close": item.get("close"),
                    "change": item.get("change"),
                    "change_pct": item.get("change_pct"),
                    "dividend_yield": None,
                    "pe": None,
                    "grade": item.get("grade") or "B",
                    "badge_color": "#00f0ff",
                    "pinned_at": item.get("pinned_at", ""),
                }
            )
    return enriched


class PinSyncPayload(BaseModel):
    pins: list[dict[str, Any]]


class PinQuotesPayload(BaseModel):
    pins: list[dict[str, Any]]


@app.get("/")
def serve_home():
    index_path = FRONTEND_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="Frontend not found")
    return FileResponse(str(index_path))


@app.get("/api/status")
def api_status():
    cnt, ts = get_market_stock_count()
    updated_str = (
        dt.datetime.fromtimestamp(ts, tz=dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
        if ts > 0
        else "尚未同步"
    )
    return {
        "status": "ONLINE",
        "market_stocks_count": cnt,
        "market_updated_at": updated_str,
        "ai_provider": active_ai_provider(),
        "allow_local_pin_sync": ALLOW_LOCAL_PIN_SYNC,
    }


@app.post("/api/market/refresh")
def api_refresh_market():
    result = refresh_market_snapshot(force=True)
    return result


@app.get("/api/briefing")
def api_briefing():
    refresh_market_snapshot(force=False)
    return get_or_build_briefing(force=False)


@app.post("/api/briefing/refresh")
def api_briefing_refresh():
    refresh_market_snapshot(force=True)
    return get_or_build_briefing(force=True)


@app.get("/api/search")
def api_search(q: str = Query(..., min_length=1), limit: int = Query(12, ge=1, le=30)):
    refresh_market_snapshot(force=False)
    return {"query": q, "results": search_stocks_db(q, limit=limit)}


@app.get("/api/stock/{code}")
def api_stock_appraisal(code: str, refresh: bool = False):
    clean_code = code.strip().upper().replace(".TW", "").replace(".TWO", "")
    if not clean_code:
        raise HTTPException(status_code=400, detail="請輸入有效的股票代碼")

    cache_key = f"stock_analysis:{clean_code}"
    if not refresh:
        cached = get_cache(cache_key, STOCK_ANALYSIS_TTL)
        if cached:
            cached["from_cache"] = True
            return cached

    try:
        bundle = fetch_stock_bundle(clean_code)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"資料抓取失敗：{exc}")

    hist_df = bundle["history_df"]
    technicals = compute_technicals(hist_df)
    valuation = compute_pawnshop_valuation(
        close=bundle["close"],
        code=bundle["code"],
        dividends_5y=bundle["dividends_5y"],
        financials=bundle["financials"],
        pe=bundle["pe"],
        dividend_yield=bundle["dividend_yield"],
        technicals=technicals,
    )
    rating = compute_five_dimension_rating(
        close=bundle["close"],
        dividend_yield=bundle["dividend_yield"],
        pe=bundle["pe"],
        pb=bundle["pb"],
        dividends_5y=bundle["dividends_5y"],
        financials=bundle["financials"],
        chips=bundle["chips"],
        technicals=technicals,
        valuation=valuation,
    )
    forecast = compute_ml_forecast(hist_df, horizon=10)
    stock_news = fetch_stock_news(bundle["code"], bundle["name"], limit=6)

    tw_now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S (UTC+8)")

    result: dict[str, Any] = {
        "code": bundle["code"],
        "name": bundle["name"],
        "market": bundle["market"],
        "close": bundle["close"],
        "change": bundle["change"],
        "change_pct": bundle["change_pct"],
        "volume": bundle["volume"],
        "pe": bundle["pe"],
        "pb": bundle["pb"],
        "dividend_yield": bundle["dividend_yield"],
        "dividends_5y": bundle["dividends_5y"],
        "financials": bundle["financials"],
        "chips": bundle["chips"],
        "technicals": technicals,
        "valuation": valuation,
        "rating": rating,
        "forecast": forecast,
        "news": stock_news,
        "analyzed_at": tw_now,
        "from_cache": False,
    }

    # AI 鑑定師總評（同檔當日僅呼叫 1 次，隨分析結果一起快取）
    result["ai_report"] = generate_stock_ai_report(result)

    set_cache(cache_key, result)
    return result


@app.get("/api/screener")
def api_screener(
    preset: str = Query("high_yield"),
    market: str = Query("ALL"),
    min_yield: Optional[float] = Query(None),
    max_pe: Optional[float] = Query(None),
    max_pb: Optional[float] = Query(None),
    min_price: Optional[float] = Query(None),
    max_price: Optional[float] = Query(None),
    keyword: str = Query(""),
    sort_by: str = Query(""),
    sort_dir: str = Query("desc"),
    limit: int = Query(80, ge=10, le=200),
):
    refresh_market_snapshot(force=False)
    res = query_screener_db(
        preset=preset,
        market=market,
        min_yield=min_yield,
        max_pe=max_pe,
        max_pb=max_pb,
        min_price=min_price,
        max_price=max_price,
        keyword=keyword,
        sort_by=sort_by,
        sort_dir=sort_dir,
        limit=limit,
    )
    enriched_items = []
    for item in res["items"]:
        qg = quick_grade_from_basic(item)
        enriched_items.append({**item, "grade": qg["grade"], "badge_color": qg["badge_color"]})
    return {
        "preset": preset,
        "total_matched": res["total_matched"],
        "items": enriched_items,
    }


@app.get("/api/pins/default")
def api_get_default_pins():
    pins = _load_default_pins()
    return {
        "allow_local_pin_sync": ALLOW_LOCAL_PIN_SYNC,
        "pins": _enrich_pins(pins),
    }


@app.post("/api/pins/quotes")
def api_pins_quotes(payload: PinQuotesPayload):
    return {"pins": _enrich_pins(payload.pins)}


@app.post("/api/pins/sync")
def api_sync_local_pins(payload: PinSyncPayload):
    if not ALLOW_LOCAL_PIN_SYNC:
        return {"synced": False, "reason": "cloud_mode_browser_only"}

    clean_list = []
    seen = set()
    for p in payload.pins:
        code = str(p.get("code") or "").strip().upper()
        if not code or code in seen:
            continue
        seen.add(code)
        clean_list.append(
            {
                "code": code,
                "name": str(p.get("name") or code),
                "market": str(p.get("market") or "TWSE"),
                "grade": str(p.get("grade") or "B"),
                "pinned_at": str(
                    p.get("pinned_at")
                    or dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(timespec="seconds")
                ),
            }
        )

    PINNED_DEFAULT_PATH.write_text(
        json.dumps(clean_list, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return {"synced": True, "count": len(clean_list)}
