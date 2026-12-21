import datetime as dt
import re
import time
from typing import Any, Optional

import httpx
import numpy as np
import pandas as pd
import yfinance as yf

from backend.config import FINMIND_TOKEN, MARKET_SNAPSHOT_TTL
from backend.database import (
    get_conn,
    get_market_stock_count,
    get_stock_basic,
    save_market_stocks,
)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
}

# 證交所/櫃買中心暫時無法連線時的重點台股基礎備援名單
FALLBACK_STOCKS = [
    {"code": "2330", "name": "台積電", "market": "TWSE"},
    {"code": "2317", "name": "鴻海", "market": "TWSE"},
    {"code": "2454", "name": "聯發科", "market": "TWSE"},
    {"code": "2382", "name": "廣達", "market": "TWSE"},
    {"code": "2308", "name": "台達電", "market": "TWSE"},
    {"code": "2881", "name": "富邦金", "market": "TWSE"},
    {"code": "2882", "name": "國泰金", "market": "TWSE"},
    {"code": "2891", "name": "中信金", "market": "TWSE"},
    {"code": "2603", "name": "長榮", "market": "TWSE"},
    {"code": "2303", "name": "聯電", "market": "TWSE"},
    {"code": "3231", "name": "緯創", "market": "TWSE"},
    {"code": "2357", "name": "華碩", "market": "TWSE"},
    {"code": "2412", "name": "中華電", "market": "TWSE"},
    {"code": "2002", "name": "中鋼", "market": "TWSE"},
    {"code": "0050", "name": "元大台灣50", "market": "TWSE"},
    {"code": "0056", "name": "元大高股息", "market": "TWSE"},
    {"code": "00878", "name": "國泰永續高股息", "market": "TWSE"},
    {"code": "00919", "name": "群益台灣精選高息", "market": "TWSE"},
    {"code": "00929", "name": "復華台灣科技優息", "market": "TWSE"},
    {"code": "6488", "name": "環球晶", "market": "TPEX"},
    {"code": "8069", "name": "元太", "market": "TPEX"},
]

VALID_CODE_RE = re.compile(r"^(00\d{2,4}[A-Z]?|[1-9]\d{3})$")


def _to_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    s = str(val).strip().replace(",", "").replace("+", "").replace("X", "")
    if not s or s in {"--", "-", "N/A", "NaN", "除息", "除權"}:
        return None
    try:
        num = float(s)
        if np.isnan(num) or np.isinf(num):
            return None
        return num
    except ValueError:
        return None


def _to_int(val: Any) -> int:
    f = _to_float(val)
    return int(round(f)) if f is not None else 0


def _pick(row: dict[str, Any], *keys: str) -> Any:
    for k in keys:
        if k in row and row[k] not in (None, ""):
            return row[k]
    return None


def refresh_market_snapshot(force: bool = False) -> dict[str, Any]:
    """透過證交所 (TWSE) + 櫃買中心 (TPEX) 官方 OpenAPI 一次同步全台 ~1,800 檔股票底表。"""
    count, last_ts = get_market_stock_count()
    if not force and count >= 500 and (time.time() - last_ts) < MARKET_SNAPSHOT_TTL:
        return {"count": count, "refreshed": False, "source": "sqlite_cache"}

    merged: dict[str, dict[str, Any]] = {}
    errors: list[str] = []

    with httpx.Client(headers=HEADERS, timeout=22.0, verify=False, follow_redirects=True) as client:
        # 1. TWSE 上市每日收盤
        try:
            r = client.get("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL")
            if r.status_code == 200:
                for row in r.json():
                    code = str(_pick(row, "Code", "證券代號") or "").strip()
                    name = str(_pick(row, "Name", "證券名稱") or "").strip()
                    if not code or not name or not VALID_CODE_RE.match(code):
                        continue
                    close = _to_float(_pick(row, "ClosingPrice", "收盤價"))
                    change = _to_float(_pick(row, "Change", "漲跌價差"))
                    vol = _to_int(_pick(row, "TradeVolume", "成交股數"))
                    val = _to_float(_pick(row, "TradeValue", "成交金額")) or 0.0
                    change_pct = None
                    if close is not None and change is not None:
                        prev = close - change
                        if prev > 0:
                            change_pct = round((change / prev) * 100.0, 2)
                    merged[code] = {
                        "code": code,
                        "name": name,
                        "market": "TWSE",
                        "close": close,
                        "change": round(change, 2) if change is not None else None,
                        "change_pct": change_pct,
                        "volume": vol,
                        "trade_value": val,
                        "pe": None,
                        "dividend_yield": None,
                        "pb": None,
                    }
        except Exception as exc:
            errors.append(f"TWSE_DAY:{exc}")

        # 2. TWSE 上市本益比 / 殖利率 / 股價淨值比
        try:
            r = client.get("https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL")
            if r.status_code == 200:
                for row in r.json():
                    code = str(_pick(row, "Code", "證券代號") or "").strip()
                    if code not in merged:
                        continue
                    merged[code]["pe"] = _to_float(_pick(row, "PEratio", "本益比"))
                    merged[code]["dividend_yield"] = _to_float(_pick(row, "DividendYield", "殖利率(%)"))
                    merged[code]["pb"] = _to_float(_pick(row, "PBratio", "股價淨值比"))
        except Exception as exc:
            errors.append(f"TWSE_BWIBBU:{exc}")

        # 3. TPEX 上櫃每日收盤
        try:
            r = client.get("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes")
            if r.status_code == 200:
                for row in r.json():
                    code = str(_pick(row, "SecuritiesCompanyCode", "代號", "Code") or "").strip()
                    name = str(_pick(row, "CompanyName", "名稱", "Name") or "").strip()
                    if not code or not name or not VALID_CODE_RE.match(code):
                        continue
                    close = _to_float(_pick(row, "Close", "收盤"))
                    change = _to_float(_pick(row, "Change", "漲跌"))
                    vol = _to_int(_pick(row, "TradingShares", "成交股數"))
                    val = _to_float(_pick(row, "TransactionAmount", "成交金額")) or 0.0
                    change_pct = None
                    if close is not None and change is not None:
                        prev = close - change
                        if prev > 0:
                            change_pct = round((change / prev) * 100.0, 2)
                    merged[code] = {
                        "code": code,
                        "name": name,
                        "market": "TPEX",
                        "close": close,
                        "change": round(change, 2) if change is not None else None,
                        "change_pct": change_pct,
                        "volume": vol,
                        "trade_value": val,
                        "pe": None,
                        "dividend_yield": None,
                        "pb": None,
                    }
        except Exception as exc:
            errors.append(f"TPEX_DAY:{exc}")

        # 4. TPEX 上櫃本益比 / 殖利率 / 股價淨值比
        try:
            r = client.get("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis")
            if r.status_code == 200:
                for row in r.json():
                    code = str(_pick(row, "SecuritiesCompanyCode", "股票代號", "Code") or "").strip()
                    if code not in merged:
                        continue
                    merged[code]["pe"] = _to_float(_pick(row, "PriceEarningRatio", "本益比"))
                    merged[code]["dividend_yield"] = _to_float(_pick(row, "YieldRatio", "殖利率(%)"))
                    merged[code]["pb"] = _to_float(_pick(row, "PriceBookRatio", "股價淨值比"))
        except Exception as exc:
            errors.append(f"TPEX_PE:{exc}")

    if merged:
        # 底表入庫前清洗官方異常殖利率（變更面額股 * 或 >25% 的失真口徑值，避免總覽與各榜單出現 154.99%）
        for row_item in merged.values():
            raw_dy = row_item.get("dividend_yield")
            is_star = "*" in str(row_item.get("name") or "")
            if raw_dy is not None and (raw_dy > 25.0 or (is_star and raw_dy > 12.0)):
                row_item["dividend_yield"] = None
        save_market_stocks(list(merged.values()))
        return {
            "count": len(merged),
            "refreshed": True,
            "source": "TWSE+TPEX_OpenAPI",
            "errors": errors,
        }

    # 若官方 API 暫時斷線且資料庫完全是空的，塞入備援名單以免搜尋器完全沒資料
    if count == 0:
        save_market_stocks(FALLBACK_STOCKS)
        return {
            "count": len(FALLBACK_STOCKS),
            "refreshed": True,
            "source": "fallback_seed",
            "errors": errors,
        }

    return {"count": count, "refreshed": False, "source": "stale_cache", "errors": errors}


def _finmind_get(dataset: str, data_id: str, start_date: str) -> list[dict[str, Any]]:
    params = {
        "dataset": dataset,
        "data_id": data_id,
        "start_date": start_date,
    }
    if FINMIND_TOKEN:
        params["token"] = FINMIND_TOKEN
    try:
        with httpx.Client(headers=HEADERS, timeout=12.0) as client:
            r = client.get("https://api.finmindtrade.com/api/v4/data", params=params)
            if r.status_code == 200:
                body = r.json()
                if body.get("status") == 200 and isinstance(body.get("data"), list):
                    return body["data"]
    except Exception:
        pass
    return []


def fetch_stock_history_yf(code: str, market_hint: Optional[str] = None) -> tuple[pd.DataFrame, dict[str, Any], str]:
    """用 yfinance 取得近 15 個月歷史日 K 與公司基本資訊，自動嘗試 .TW / .TWO。"""
    suffixes = [".TWO", ".TW"] if market_hint == "TPEX" else [".TW", ".TWO"]
    for suffix in suffixes:
        symbol = f"{code}{suffix}"
        try:
            ticker = yf.Ticker(symbol)
            hist = ticker.history(period="15mo", auto_adjust=False)
            if hist is not None and not hist.empty and len(hist) >= 15:
                hist = hist.dropna(subset=["Close"]).copy()
                hist.index = pd.to_datetime(hist.index).tz_localize(None)
                info: dict[str, Any] = {}
                try:
                    raw_info = ticker.info or {}
                    if isinstance(raw_info, dict):
                        info = raw_info
                except Exception:
                    info = {}
                actual_market = "TPEX" if suffix == ".TWO" else "TWSE"
                return hist, info, actual_market
        except Exception:
            continue
    return pd.DataFrame(), {}, market_hint or "TWSE"


def fetch_dividends_5y(code: str, market_hint: str) -> list[dict[str, Any]]:
    """取得近 5 年現金與股票股利（優先 FinMind，無資料時回退 yfinance）。"""
    today = dt.date.today()
    start_year = today.year - 6
    start_date = f"{start_year}-01-01"

    by_year: dict[int, dict[str, float]] = {}

    fm_rows = _finmind_get("TaiwanStockDividend", code, start_date)
    for row in fm_rows:
        date_str = str(row.get("date") or row.get("CashExDividendTradingDate") or "")
        if len(date_str) < 4:
            continue
        try:
            year = int(date_str[:4])
        except ValueError:
            continue
        cash = (
            (_to_float(row.get("CashEarningsDistribution")) or 0.0)
            + (_to_float(row.get("CashStatutorySurplus")) or 0.0)
        )
        stock = (
            (_to_float(row.get("StockEarningsDistribution")) or 0.0)
            + (_to_float(row.get("StockStatutorySurplus")) or 0.0)
        )
        if year not in by_year:
            by_year[year] = {"cash": 0.0, "stock": 0.0}
        by_year[year]["cash"] += cash
        by_year[year]["stock"] += stock

    # Fallback: yfinance dividends（含 ETF 配息非常準！）
    if not by_year or sum(v["cash"] for v in by_year.values()) == 0:
        suffix = ".TWO" if market_hint == "TPEX" else ".TW"
        try:
            divs = yf.Ticker(f"{code}{suffix}").dividends
            if divs is not None and not divs.empty:
                divs.index = pd.to_datetime(divs.index).tz_localize(None)
                for idx, val in divs.items():
                    yr = idx.year
                    if yr >= start_year:
                        if yr not in by_year:
                            by_year[yr] = {"cash": 0.0, "stock": 0.0}
                        by_year[yr]["cash"] += float(val)
        except Exception:
            pass

    # 取最近 5 個有完整紀錄或連續年度
    target_years = sorted([y for y in by_year.keys() if y <= today.year])[-5:]
    if not target_years:
        target_years = list(range(today.year - 4, today.year + 1))

    result = []
    for y in target_years:
        entry = by_year.get(y, {"cash": 0.0, "stock": 0.0})
        cash_r = round(entry["cash"], 2)
        stock_r = round(entry["stock"], 2)
        result.append(
            {
                "year": y,
                "cash_dividend": cash_r,
                "stock_dividend": stock_r,
                "total_dividend": round(cash_r + stock_r, 2),
            }
        )
    return result


def fetch_financials_5y(code: str, market_hint: str, yf_info: dict[str, Any]) -> dict[str, Any]:
    """取得近 5 年 EPS、毛利率、ROE、營收成長率（FinMind 優先，yfinance 備援）。"""
    today = dt.date.today()
    start_date = f"{today.year - 6}-01-01"

    eps_by_year: dict[int, float] = {}
    revenue_by_year: dict[int, float] = {}
    gross_by_year: dict[int, float] = {}
    net_income_by_year: dict[int, float] = {}
    equity_by_year: dict[int, float] = {}

    fm_rows = _finmind_get("TaiwanStockFinancialStatements", code, start_date)
    for row in fm_rows:
        date_str = str(row.get("date") or "")
        if len(date_str) < 4:
            continue
        try:
            year = int(date_str[:4])
        except ValueError:
            continue
        item_type = str(row.get("type") or "")
        val = _to_float(row.get("value"))
        if val is None:
            continue
        if item_type == "EPS":
            eps_by_year[year] = eps_by_year.get(year, 0.0) + val
        elif item_type == "Revenue":
            revenue_by_year[year] = revenue_by_year.get(year, 0.0) + val
        elif item_type == "GrossProfit":
            gross_by_year[year] = gross_by_year.get(year, 0.0) + val
        elif item_type in {"IncomeAfterTaxes", "EquityAttributableToOwnersOfParent"}:
            if item_type == "IncomeAfterTaxes":
                net_income_by_year[year] = net_income_by_year.get(year, 0.0) + val

    # 資產負債表取權益算 ROE
    if net_income_by_year:
        bs_rows = _finmind_get("TaiwanStockBalanceSheet", code, f"{today.year - 3}-01-01")
        for row in bs_rows:
            if str(row.get("type") or "") in {"Equity", "EquityAttributableToOwnersOfParent"}:
                date_str = str(row.get("date") or "")
                val = _to_float(row.get("value"))
                if len(date_str) >= 4 and val and val > 0:
                    yr = int(date_str[:4])
                    equity_by_year[yr] = val

    # 若 FinMind 無 EPS（例如冷門股或達頻率限制），回退 yfinance income_stmt
    if not eps_by_year:
        suffix = ".TWO" if market_hint == "TPEX" else ".TW"
        try:
            inc = yf.Ticker(f"{code}{suffix}").income_stmt
            if inc is not None and not inc.empty:
                for col in inc.columns:
                    yr = pd.to_datetime(col).year
                    for key in ("Diluted EPS", "Basic EPS"):
                        if key in inc.index and pd.notna(inc.loc[key, col]):
                            eps_by_year[yr] = float(inc.loc[key, col])
                            break
                    if "Total Revenue" in inc.index and pd.notna(inc.loc["Total Revenue", col]):
                        revenue_by_year[yr] = float(inc.loc["Total Revenue", col])
                    if "Gross Profit" in inc.index and pd.notna(inc.loc["Gross Profit", col]):
                        gross_by_year[yr] = float(inc.loc["Gross Profit", col])
        except Exception:
            pass

    years = sorted(eps_by_year.keys())[-5:]
    eps_series = [{"year": y, "eps": round(eps_by_year[y], 2)} for y in years]

    # 毛利率
    gross_margin = None
    for y in sorted(revenue_by_year.keys(), reverse=True):
        rev = revenue_by_year.get(y, 0)
        gp = gross_by_year.get(y, 0)
        if rev > 0 and gp != 0:
            gross_margin = round((gp / rev) * 100.0, 2)
            break
    if gross_margin is None and yf_info.get("grossMargins") is not None:
        gross_margin = round(float(yf_info["grossMargins"]) * 100.0, 2)

    # ROE
    roe = None
    for y in sorted(net_income_by_year.keys(), reverse=True):
        ni = net_income_by_year.get(y)
        eq = equity_by_year.get(y)
        if ni is not None and eq and eq > 0:
            roe = round((ni / eq) * 100.0, 2)
            break
    if roe is None and yf_info.get("returnOnEquity") is not None:
        roe = round(float(yf_info["returnOnEquity"]) * 100.0, 2)

    # 營收年增率 (最近兩年完整資料比較)
    rev_yoy = None
    rev_years = sorted([y for y in revenue_by_year.keys() if revenue_by_year[y] > 0])
    if len(rev_years) >= 2:
        # 避免當年度未滿 4 季失真，若最新年數值小於前一年 60% 則改比前兩年
        y_last, y_prev = rev_years[-1], rev_years[-2]
        if y_last == today.year and len(rev_years) >= 3 and revenue_by_year[y_last] < revenue_by_year[y_prev] * 0.65:
            y_last, y_prev = rev_years[-2], rev_years[-3]
        if revenue_by_year[y_prev] > 0:
            rev_yoy = round(((revenue_by_year[y_last] - revenue_by_year[y_prev]) / revenue_by_year[y_prev]) * 100.0, 2)
    if rev_yoy is None and yf_info.get("revenueGrowth") is not None:
        rev_yoy = round(float(yf_info["revenueGrowth"]) * 100.0, 2)

    # 負債比
    debt_to_equity = None
    if yf_info.get("debtToEquity") is not None:
        debt_to_equity = round(float(yf_info["debtToEquity"]), 1)

    return {
        "eps_5y": eps_series,
        "avg_eps_5y": round(float(np.mean([e["eps"] for e in eps_series])), 2) if eps_series else None,
        "latest_eps": eps_series[-1]["eps"] if eps_series else (_to_float(yf_info.get("trailingEps"))),
        "gross_margin": gross_margin,
        "roe": roe,
        "revenue_yoy": rev_yoy,
        "debt_to_equity": debt_to_equity,
        "sector": yf_info.get("sector") or yf_info.get("industry") or "台灣證券市場",
    }


def fetch_institutional_chips(code: str) -> dict[str, Any]:
    """取得近 20 日三大法人（外資、投信、自營商）買賣超（單位：張）。"""
    start_date = (dt.date.today() - dt.timedelta(days=45)).isoformat()
    rows = _finmind_get("TaiwanStockInstitutionalInvestorsBuySell", code, start_date)

    daily: dict[str, dict[str, float]] = {}
    for row in rows:
        d = str(row.get("date") or "")
        if not d:
            continue
        buy = _to_float(row.get("buy")) or 0.0
        sell = _to_float(row.get("sell")) or 0.0
        net_lots = (buy - sell) / 1000.0  # 轉張數
        inv_name = str(row.get("name") or "")

        if d not in daily:
            daily[d] = {"foreign": 0.0, "trust": 0.0, "dealer": 0.0}
        if "Foreign" in inv_name:
            daily[d]["foreign"] += net_lots
        elif "Investment_Trust" in inv_name:
            daily[d]["trust"] += net_lots
        elif "Dealer" in inv_name:
            daily[d]["dealer"] += net_lots

    dates = sorted(daily.keys())[-15:]
    series = []
    for d in dates:
        f_val = round(daily[d]["foreign"], 1)
        t_val = round(daily[d]["trust"], 1)
        dl_val = round(daily[d]["dealer"], 1)
        series.append(
            {
                "date": d,
                "foreign": f_val,
                "trust": t_val,
                "dealer": dl_val,
                "total": round(f_val + t_val + dl_val, 1),
            }
        )

    last5 = series[-5:]
    sum5_foreign = round(sum(x["foreign"] for x in last5), 1)
    sum5_trust = round(sum(x["trust"] for x in last5), 1)
    sum5_dealer = round(sum(x["dealer"] for x in last5), 1)
    sum5_total = round(sum(x["total"] for x in last5), 1)
    sum15_total = round(sum(x["total"] for x in series), 1)

    return {
        "series": series[-10:],
        "sum5_foreign": sum5_foreign,
        "sum5_trust": sum5_trust,
        "sum5_dealer": sum5_dealer,
        "sum5_total": sum5_total,
        "sum15_total": sum15_total,
        "available": len(series) > 0,
    }


def fetch_stock_bundle(code: str) -> dict[str, Any]:
    """整合單一股票的完整原始數據包（官方總表 + yfinance 日K + FinMind 財報/股利/籌碼）。"""
    clean_code = code.strip().upper().replace(".TW", "").replace(".TWO", "")
    basic = get_stock_basic(clean_code)
    market_hint = basic["market"] if basic else "TWSE"

    hist, yf_info, actual_market = fetch_stock_history_yf(clean_code, market_hint)

    if hist.empty and not basic:
        raise ValueError(f"找不到股票代碼 {clean_code}，請確認是否為有效的台股上市／上櫃代碼（例如 2330、2317、0050）。")

    name = (
        (basic["name"] if basic else None)
        or yf_info.get("shortName")
        or yf_info.get("longName")
        or clean_code
    )

    # 現價與漲跌優先取日 K 最新收盤或官方總表
    close_price = basic["close"] if (basic and basic.get("close")) else None
    change = basic["change"] if basic else None
    change_pct = basic["change_pct"] if basic else None
    volume = basic["volume"] if basic else 0

    if not hist.empty:
        latest_close = round(float(hist["Close"].iloc[-1]), 2)
        if close_price is None:
            close_price = latest_close
        if len(hist) >= 2 and (change is None or change_pct is None):
            prev_close = float(hist["Close"].iloc[-2])
            change = round(latest_close - prev_close, 2)
            change_pct = round((change / prev_close) * 100.0, 2) if prev_close > 0 else 0.0
        if not volume and "Volume" in hist.columns:
            volume = int(hist["Volume"].iloc[-1])

    dividends_5y = fetch_dividends_5y(clean_code, actual_market)
    financials = fetch_financials_5y(clean_code, actual_market, yf_info)
    chips = fetch_institutional_chips(clean_code)

    pe = basic.get("pe") if basic else None
    if pe is None and yf_info.get("trailingPE"):
        pe = round(float(yf_info["trailingPE"]), 2)

    pb = basic.get("pb") if basic else None
    if pb is None and yf_info.get("priceToBook"):
        pb = round(float(yf_info["priceToBook"]), 2)

    div_yield_raw = basic.get("dividend_yield") if basic else None
    div_yield = div_yield_raw
    yield_warning: Optional[str] = None
    is_par_changed = "*" in str(name)

    # 防呆校正：變更面額股（名稱含 *）或官方 API 誤吐 > 25% 異常高殖利率（如 5314 世紀* 的 154.99%）
    latest_cash = dividends_5y[-1]["cash_dividend"] if dividends_5y else 0.0
    if div_yield is not None and (div_yield > 25.0 or (is_par_changed and div_yield > 12.0)):
        if close_price and close_price > 0 and latest_cash > 0:
            recalc = round((latest_cash / close_price) * 100.0, 2)
            if recalc <= 20.0:
                div_yield = recalc
                yield_warning = f"官方原始殖利率 {div_yield_raw:.2f}% 異常（變更面額/分割或一次性認列），已改用最新現金股利 {latest_cash:.2f} 元重算。"
                # 同步回寫校正後的合理殖利率至底表，讓總覽與淘金榜顯示一致
                try:
                    with get_conn() as conn:
                        conn.execute(
                            "UPDATE market_stocks SET dividend_yield = ? WHERE code = ?",
                            (recalc, clean_code),
                        )
                except Exception:
                    pass
            else:
                div_yield = None
                yield_warning = f"官方原始殖利率 {div_yield_raw:.2f}% 異常，暫不採計。"
        else:
            div_yield = None
            yield_warning = f"官方原始殖利率 {div_yield_raw:.2f}% 異常，暫不採計。"
    elif div_yield is None and close_price and close_price > 0 and latest_cash > 0:
        recalc = round((latest_cash / close_price) * 100.0, 2)
        if recalc <= 25.0:
            div_yield = recalc
    elif div_yield is not None and div_yield > 20.0:
        yield_warning = f"目前殖利率達 {div_yield:.2f}%（偏高，可能含一次性處分或建案認列配息，請留意持續性）。"

    return {
        "code": clean_code,
        "name": name,
        "market": actual_market,
        "close": round(float(close_price), 2) if close_price is not None else 0.0,
        "change": round(float(change), 2) if change is not None else 0.0,
        "change_pct": round(float(change_pct), 2) if change_pct is not None else 0.0,
        "volume": int(volume or 0),
        "pe": round(float(pe), 2) if pe is not None else None,
        "pb": round(float(pb), 2) if pb is not None else None,
        "dividend_yield": round(float(div_yield), 2) if div_yield is not None else None,
        "yield_warning": yield_warning,
        "is_par_changed": is_par_changed,
        "dividends_5y": dividends_5y,
        "financials": financials,
        "chips": chips,
        "history_df": hist,
    }
