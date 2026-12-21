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

from backend.ai_advisor import (
    active_ai_provider,
    chat_with_ai_analyst,
    generate_stock_ai_report,
)
from backend.analytics import (
    compute_dual_model_valuation,
    compute_five_dimension_rating,
    compute_ml_forecast,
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
    extract_mentioned_stocks_db,
    get_cache,
    get_market_stock_count,
    get_stock_basic,
    init_db,
    query_screener_db,
    search_stocks_db,
    set_cache,
)
from backend.market_data import fetch_stock_bundle, refresh_market_snapshot
from backend.news_briefing import (
    build_verification_summary,
    fetch_stock_news,
    get_live_trending_boards,
    get_or_build_briefing,
)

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

    # 週一至週五 台灣時間 08:30 與 09:00-14:00 每整點自動執行情報與行情同步
    scheduler.add_job(
        _scheduled_premarket_job,
        trigger="cron",
        day_of_week="mon-fri",
        hour=8,
        minute=30,
        id="taiwan_premarket_0830",
        replace_existing=True,
    )
    scheduler.add_job(
        _scheduled_premarket_job,
        trigger="cron",
        day_of_week="mon-fri",
        hour="9-14",
        minute=0,
        id="taiwan_hourly_refresh",
        replace_existing=True,
    )
    scheduler.start()
    try:
        yield
    finally:
        scheduler.shutdown(wait=False)


app = FastAPI(
    title="QUANTPULSE // 台股 AI 量化預測終端",
    version="2.0.0",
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
                    "is_quick": not bool(cached_full and "rating" in cached_full),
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


class ChatPayload(BaseModel):
    message: str
    history: list[dict[str, str]] = []


def _get_or_build_stock_analysis(code: str, refresh: bool = False) -> dict[str, Any]:
    clean_code = code.strip().upper().replace(".TW", "").replace(".TWO", "")
    if not clean_code:
        raise ValueError("請輸入有效的股票代碼")

    cache_key = f"stock_analysis:{clean_code}"
    if not refresh:
        cached = get_cache(cache_key, STOCK_ANALYSIS_TTL)
        if cached:
            cached["from_cache"] = True
            return cached

    bundle = fetch_stock_bundle(clean_code)
    hist_df = bundle["history_df"]
    technicals = compute_technicals(hist_df)
    valuation = compute_dual_model_valuation(
        close=bundle["close"],
        code=bundle["code"],
        dividends_5y=bundle["dividends_5y"],
        financials=bundle["financials"],
        pe=bundle["pe"],
        dividend_yield=bundle["dividend_yield"],
        technicals=technicals,
        is_par_changed=bool(bundle.get("is_par_changed")),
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
        "yield_warning": bundle.get("yield_warning"),
        "is_par_changed": bool(bundle.get("is_par_changed")),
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

    # AI 綜合總評（同檔 6 小時內快取共用）
    result["ai_report"] = generate_stock_ai_report(result)
    set_cache(cache_key, result)
    return result


def _to_appraisal_card(analysis: dict[str, Any]) -> dict[str, Any]:
    val = analysis["valuation"]
    rating = analysis["rating"]
    fin = analysis["financials"]
    fc = analysis["forecast"]
    chips = analysis["chips"]
    bt = fc.get("backtest") or {}
    last_pt = fc["forecast"][-1] if (fc.get("available") and fc.get("forecast")) else {}
    return {
        "code": analysis["code"],
        "name": analysis["name"],
        "market": analysis["market"],
        "close": analysis["close"],
        "change": analysis["change"],
        "change_pct": analysis["change_pct"],
        "grade": rating["grade"],
        "badge_color": rating["badge_color"],
        "total_score": rating["total_score"],
        "rank_title": rating["rank_title"],
        "zone_label": val["zone_label"],
        "zone_color": val["zone_color"],
        "cheap_price": val["cheap_price"],
        "fair_price": val["fair_price"],
        "expensive_price": val["expensive_price"],
        "discount_vs_fair_pct": val["discount_vs_fair_pct"],
        "avg_cash_dividend_5y": val["avg_cash_dividend_5y"],
        "avg_eps_5y": fin.get("avg_eps_5y"),
        "roe": fin.get("roe"),
        "dividend_yield": analysis["dividend_yield"],
        "pe": analysis["pe"],
        "pb": analysis["pb"],
        "chips_sum5_total": chips.get("sum5_total") if chips.get("available") else None,
        "forecast_available": bool(fc.get("available")),
        "trend_signal": fc.get("trend_signal"),
        "trend_color": fc.get("trend_color"),
        "expected_10d_price": fc.get("expected_10d_price"),
        "expected_10d_change_pct": fc.get("expected_10d_change_pct"),
        "range_low": last_pt.get("lower"),
        "range_high": last_pt.get("upper"),
        "direction_accuracy_pct": bt.get("direction_accuracy_pct"),
        "from_cache": bool(analysis.get("from_cache")),
    }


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


@app.get("/api/briefing/history")
def api_briefing_history():
    return build_verification_summary()


@app.get("/api/trending")
def api_trending():
    refresh_market_snapshot(force=False)
    return get_live_trending_boards(limit=8)


@app.post("/api/trending/refresh")
def api_trending_refresh():
    """即時重新抓取 TWSE/TPEX 最新報價並重建四大榜單（0 次 LLM API 消耗）。"""
    refresh_market_snapshot(force=True)
    return get_live_trending_boards(limit=8)


@app.get("/api/search")
def api_search(q: str = Query(..., min_length=1), limit: int = Query(12, ge=1, le=30)):
    refresh_market_snapshot(force=False)
    return {"query": q, "results": search_stocks_db(q, limit=limit)}


@app.get("/api/stock/{code}")
def api_stock_appraisal(code: str, refresh: bool = False):
    try:
        return _get_or_build_stock_analysis(code, refresh=refresh)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"資料抓取失敗：{exc}")


@app.post("/api/chat")
def api_ai_chat(payload: ChatPayload):
    """
    AI 智能問答專區（Groq 優先）：
    1. 自動偵測提問中是否有提到台股代碼或名稱（最多 3 檔）
    2. 若有提到，優先產出完整的「鑑定標的卡」放在回覆最上方
    3. 結合該股精算財報、雙模型估價、ML 10 日預測與大盤情報，交由 AI 回答
    """
    user_msg = (payload.message or "").strip()
    if not user_msg:
        raise HTTPException(status_code=400, detail="請輸入想詢問的問題")

    refresh_market_snapshot(force=False)
    trace: list[str] = []

    detected_codes = extract_mentioned_stocks_db(user_msg, max_count=3)
    stock_analyses: list[dict[str, Any]] = []
    targets: list[dict[str, Any]] = []

    if detected_codes:
        trace.append(f"[SYS] 偵測到標的代碼：{', '.join(detected_codes)}")
        for c in detected_codes:
            try:
                analysis = _get_or_build_stock_analysis(c, refresh=False)
                stock_analyses.append(analysis)
                targets.append(_to_appraisal_card(analysis))
                src = "快取命中" if analysis.get("from_cache") else "即時運算"
                trace.append(
                    f"[DAT] {analysis['code']} {analysis['name']} 鑑定完成（{src}・{analysis['rating']['grade']} 級 / {analysis['rating']['total_score']} 分）"
                )
            except Exception as exc:
                trace.append(f"[WARN] {c} 數據載入失敗：{exc}")
    else:
        trace.append("[SYS] 未偵測到特定個股，改採大盤情報與量化知識模式")

    briefing = None
    try:
        briefing = get_or_build_briefing(force=False)
    except Exception:
        briefing = None

    reply = chat_with_ai_analyst(
        user_message=user_msg,
        history=payload.history,
        stock_analyses=stock_analyses,
        market_briefing=briefing,
    )
    trace.append(f"[AI] {reply['provider']} 生成回答完成")

    return {
        "provider": reply["provider"],
        "answer": reply["answer"],
        "targets": targets,
        "trace": trace,
        "disclaimer": "AI 回答係依據本系統精算數據與 ML 模型推估，僅供研究參考，非投資買賣建議。",
    }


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
