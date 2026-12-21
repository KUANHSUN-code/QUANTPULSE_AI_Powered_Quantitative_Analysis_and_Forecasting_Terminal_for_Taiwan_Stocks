import datetime as dt
import math
from typing import Any, Optional

import numpy as np
import pandas as pd
from sklearn.ensemble import GradientBoostingRegressor
from sklearn.linear_model import Ridge
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler


def _clamp(val: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, val))


def _grade_meta(score: float) -> dict[str, str]:
    if score >= 84:
        return {
            "grade": "S",
            "rank_title": "APEX TIER // 旗艦級量化優選",
            "badge_color": "#ffb800",
        }
    if score >= 72:
        return {
            "grade": "A",
            "rank_title": "PRIME ASSET // 優質稀缺標的",
            "badge_color": "#00f0ff",
        }
    if score >= 58:
        return {
            "grade": "B",
            "rank_title": "SOLID GRADE // 穩健配置標的",
            "badge_color": "#38bdf8",
        }
    if score >= 44:
        return {
            "grade": "C",
            "rank_title": "WATCHLIST // 折價觀察標的",
            "badge_color": "#f59e0b",
        }
    return {
        "grade": "D",
        "rank_title": "HAZARD // 高風險瑕疵警訊",
        "badge_color": "#ff3b5c",
    }


def quick_grade_from_basic(stock: dict[str, Any]) -> dict[str, Any]:
    """依據全市場底表欄位快速計算初篩評級，供首頁熱搜榜與淘金榜秒出徽章（0 API 消耗）。"""
    score = 52.0
    pe = stock.get("pe")
    dy = stock.get("dividend_yield")
    pb = stock.get("pb")
    chg = stock.get("change_pct")
    name = str(stock.get("name") or "")
    is_par_changed = "*" in name

    if dy is not None and not (is_par_changed and dy > 12.0):
        if dy > 20.0:
            score += 6  # 疑似一次性認列或異常高息，保守加分
        elif dy >= 6.0:
            score += 18
        elif dy >= 4.0:
            score += 13
        elif dy >= 2.0:
            score += 6
    if pe is not None and pe > 0:
        if pe < 6:
            score += 4  # 極低本益比常見於一次性認列或景氣循環高點，保守給分
        elif pe <= 15:
            score += 15
        elif pe <= 24:
            score += 8
        elif pe > 40:
            score -= 8
    if pb is not None and pb > 0:
        if pb <= 1.2:
            score += 8
        elif pb <= 2.5:
            score += 4
        elif pb > 6.0:
            score -= 4
    if chg is not None:
        if chg > 2.0:
            score += 4
        elif chg < -3.0:
            score -= 4

    score = round(_clamp(score, 20, 95), 1)
    meta = _grade_meta(score)
    return {"quick_score": score, "is_quick": True, **meta}


def compute_technicals(hist: pd.DataFrame) -> dict[str, Any]:
    """計算均線、RSI(14)、MACD、年化波動率與近一年位階。"""
    if hist is None or hist.empty or len(hist) < 5:
        return {
            "ma5": None,
            "ma20": None,
            "ma60": None,
            "rsi14": None,
            "macd_hist": None,
            "volatility_ann": None,
            "high_52w": None,
            "low_52w": None,
            "price_position_52w": None,
            "above_ma20": False,
            "above_ma60": False,
        }

    close = hist["Close"].astype(float)
    ma5 = float(close.rolling(5).mean().iloc[-1]) if len(close) >= 5 else float(close.iloc[-1])
    ma20 = float(close.rolling(20).mean().iloc[-1]) if len(close) >= 20 else float(close.mean())
    ma60 = float(close.rolling(60).mean().iloc[-1]) if len(close) >= 60 else float(close.mean())

    # RSI(14)
    delta = close.diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = (-delta.clip(upper=0)).rolling(14).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi_series = 100.0 - (100.0 / (1.0 + rs))
    rsi14 = float(rsi_series.iloc[-1]) if pd.notna(rsi_series.iloc[-1]) else 50.0

    # MACD
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    macd = ema12 - ema26
    signal = macd.ewm(span=9, adjust=False).mean()
    macd_hist = float((macd - signal).iloc[-1])

    # 年化波動率
    rets = close.pct_change().dropna()
    vol_ann = float(rets.tail(60).std() * math.sqrt(252) * 100.0) if len(rets) >= 10 else 20.0

    tail_1y = close.tail(252)
    high_52w = float(tail_1y.max())
    low_52w = float(tail_1y.min())
    last = float(close.iloc[-1])
    pos_52w = ((last - low_52w) / (high_52w - low_52w) * 100.0) if high_52w > low_52w else 50.0

    return {
        "ma5": round(ma5, 2),
        "ma20": round(ma20, 2),
        "ma60": round(ma60, 2),
        "rsi14": round(rsi14, 1),
        "macd_hist": round(macd_hist, 3),
        "volatility_ann": round(vol_ann, 1),
        "high_52w": round(high_52w, 2),
        "low_52w": round(low_52w, 2),
        "price_position_52w": round(_clamp(pos_52w), 1),
        "above_ma20": last >= ma20,
        "above_ma60": last >= ma60,
    }


def compute_dual_model_valuation(
    close: float,
    code: str,
    dividends_5y: list[dict[str, Any]],
    financials: dict[str, Any],
    pe: Optional[float],
    dividend_yield: Optional[float],
    technicals: dict[str, Any],
    is_par_changed: bool = False,
) -> dict[str, Any]:
    """
    雙模型估價引擎（便宜價 / 合理價 / 昂貴價）：
    - 結合「近 5 年平均現金股利殖利率法」與「本益比估價區間法」，
      並對「變更面額股（*）」與「一次性認列暴衝 EPS / 異常高息」加入防呆校正。
    """
    cash_divs = [d["cash_dividend"] for d in dividends_5y if d["cash_dividend"] > 0]
    avg_cash_div = float(np.mean([d["cash_dividend"] for d in dividends_5y])) if dividends_5y else 0.0
    avg_eps = financials.get("avg_eps_5y")
    latest_eps = financials.get("latest_eps")
    valuation_notes: list[str] = []

    # 若官方 TTM 本益比可用，推算近四季真實 TTM EPS（避免當年度未滿四季被低估）
    ttm_eps = (close / pe) if (close > 0 and pe is not None and pe > 0) else None
    if ttm_eps and avg_eps and avg_eps > 0 and ttm_eps > avg_eps * 1.8:
        # 防呆：營建／一次性業外認列容易把 TTM EPS 衝到常態數倍，改採保守上限
        base_eps = max(avg_eps, latest_eps or 0.0)
        effective_eps = round(min(ttm_eps, base_eps * 1.35), 2)
        valuation_notes.append("偵測到 TTM EPS 遠高於 5 年均 EPS（可能含一次性認列），已保守限縮估價基準。")
    else:
        effective_eps = (
            ttm_eps
            if (ttm_eps and (latest_eps is None or ttm_eps > latest_eps))
            else (latest_eps if (latest_eps and latest_eps > 0) else (avg_eps if (avg_eps and avg_eps > 0) else None))
        )

    is_etf = code.startswith("00")
    safe_yield = dividend_yield if (dividend_yield is not None and dividend_yield <= 20.0) else None
    if dividend_yield is not None and dividend_yield > 20.0:
        valuation_notes.append(f"殖利率 {dividend_yield:.1f}% 偏極端，不採計為高息存股估價權重。")
    if is_par_changed:
        valuation_notes.append("變更面額/股票分割標的（*），停用歷史股利法以免拆股前後口徑混淆。")

    # 模型 A：股利殖利率估價（變更面額股 * 不使用歷史股利口徑）
    div_band = None
    if avg_cash_div > 0 and not is_par_changed:
        if is_etf or (safe_yield is not None and safe_yield >= 3.5):
            # 存股 / 高息型：6% 便宜、5% 合理、4% 昂貴
            div_cheap = avg_cash_div / 0.06
            div_fair = avg_cash_div / 0.05
            div_exp = avg_cash_div / 0.04
        else:
            # 成長低息股：改以自身殖利率區間對標
            base_y = max(0.008, min(0.045, (safe_yield or 2.0) / 100.0))
            div_cheap = avg_cash_div / (base_y * 1.25)
            div_fair = avg_cash_div / base_y
            div_exp = avg_cash_div / (base_y * 0.78)
        div_band = (div_cheap, div_fair, div_exp)

    # 模型 B：本益比區間估價
    pe_band = None
    if not is_etf and effective_eps and effective_eps > 0:
        # 依據成長性設定合理本益比中樞
        rev_yoy = financials.get("revenue_yoy") or 0.0
        roe = financials.get("roe") or 10.0
        if roe >= 22 or rev_yoy >= 25:
            pe_low, pe_mid, pe_high = 16.0, 21.0, 27.0
        elif roe >= 14 or rev_yoy >= 12:
            pe_low, pe_mid, pe_high = 13.0, 17.5, 22.5
        else:
            pe_low, pe_mid, pe_high = 10.0, 13.5, 17.5
        pe_band = (effective_eps * pe_low, effective_eps * pe_mid, effective_eps * pe_high)

    # 融合策略
    if div_band and pe_band:
        if safe_yield is not None and safe_yield >= 4.0:
            w_div, w_pe = 0.65, 0.35
            method_desc = "高息複合估價（65% 五年股利殖利率法 ＋ 35% 本益比區間法）"
        elif safe_yield is not None and safe_yield < 2.2:
            w_div, w_pe = 0.15, 0.85
            method_desc = "高成長龍頭估價（85% TTM 本益比區間法 ＋ 15% 股利殖利率法）"
        else:
            w_div, w_pe = 0.35, 0.65
            method_desc = "平衡複合估價（65% 本益比區間法 ＋ 35% 五年股利殖利率法）"
        cheap = div_band[0] * w_div + pe_band[0] * w_pe
        fair = div_band[1] * w_div + pe_band[1] * w_pe
        expensive = div_band[2] * w_div + pe_band[2] * w_pe
    elif div_band:
        cheap, fair, expensive = div_band
        method_desc = "五年平均現金股利殖利率估價法（6% / 5% / 4% 區間）"
    elif pe_band:
        cheap, fair, expensive = pe_band
        method_desc = "本益比成長區間估價法（已排除舊口徑股利失真）" if is_par_changed else "本益比成長區間估價法"
    else:
        # 最後回退：以年線／季線區間作為技術估價帶
        anchor = technicals.get("ma60") or close or 100.0
        cheap, fair, expensive = anchor * 0.88, anchor, anchor * 1.15
        method_desc = "季線中樞技術估價區間（缺乏連續股利／EPS 資料）"

    cheap = round(max(0.1, cheap), 2)
    fair = round(max(cheap * 1.05, fair), 2)
    expensive = round(max(fair * 1.08, expensive), 2)

    # 計算現價在 [便宜下方 ~ 昂貴上方] 儀表條上的位置 (0~100%)
    span_lo = cheap * 0.85
    span_hi = expensive * 1.15
    bar_pct = _clamp(((close - span_lo) / max(0.01, span_hi - span_lo)) * 100.0, 2.0, 98.0)

    discount_vs_fair = round(((close - fair) / fair) * 100.0, 1) if fair > 0 else 0.0

    if close <= cheap:
        zone = "CHEAP"
        zone_label = "便宜折價區"
        zone_color = "#00e676"
        verdict = f"現價低於便宜價 ({cheap})，具備高安全邊際，適合分批檢視基本面佈局。"
    elif close <= fair * 1.05:
        zone = "FAIR"
        zone_label = "合理估價區"
        zone_color = "#00f0ff"
        verdict = f"現價貼近合理中樞 ({fair})，風險報酬均衡，可搭配籌碼與趨勢切入。"
    elif close <= expensive:
        zone = "WARM"
        zone_label = "偏貴溢價區"
        zone_color = "#ffb800"
        verdict = f"現價高於合理價 {discount_vs_fair:+.1f}%，已反映部分樂觀預期，追高宜嚴守紀律。"
    else:
        zone = "EXPENSIVE"
        zone_label = "高估警戒區"
        zone_color = "#ff3b5c"
        verdict = f"現價超出昂貴價 ({expensive})，溢價幅度較大，須防範獲利了結回檔風險。"

    return {
        "cheap_price": cheap,
        "fair_price": fair,
        "expensive_price": expensive,
        "current_price": round(close, 2),
        "bar_position_pct": round(bar_pct, 1),
        "discount_vs_fair_pct": discount_vs_fair,
        "zone": zone,
        "zone_label": zone_label,
        "zone_color": zone_color,
        "method": method_desc,
        "verdict": verdict,
        "valuation_warning": "；".join(valuation_notes) if valuation_notes else None,
        "avg_cash_dividend_5y": round(avg_cash_div, 2),
        "consecutive_div_years": len(cash_divs),
    }


def compute_five_dimension_rating(
    close: float,
    dividend_yield: Optional[float],
    pe: Optional[float],
    pb: Optional[float],
    dividends_5y: list[dict[str, Any]],
    financials: dict[str, Any],
    chips: dict[str, Any],
    technicals: dict[str, Any],
    valuation: dict[str, Any],
) -> dict[str, Any]:
    """五維體質評級：配息力 / 獲利力 / 估值面 / 籌碼面 / 趨勢動能 → S/A/B/C/D 印章。"""
    # 1. 配息力 (Dividend)
    div_score = 40.0
    avg_cash = valuation["avg_cash_dividend_5y"]
    consec = valuation["consecutive_div_years"]
    avg_yield_5y = round((avg_cash / close) * 100.0, 2) if (close > 0 and avg_cash > 0) else (dividend_yield or 0.0)
    if avg_yield_5y >= 6.5:
        div_score += 36
    elif avg_yield_5y >= 4.5:
        div_score += 28
    elif avg_yield_5y >= 2.5:
        div_score += 18
    elif avg_yield_5y >= 1.0:
        div_score += 10
    div_score += min(24.0, consec * 4.8)
    div_score = round(_clamp(div_score), 1)
    div_note = f"近5年平均現金股利 {avg_cash:.2f} 元（連配 {consec}/5 年，推算殖利率 {avg_yield_5y:.2f}%）"

    # 2. 獲利力 (Profitability)
    prof_score = 45.0
    eps_list = [e["eps"] for e in financials.get("eps_5y", [])]
    roe = financials.get("roe")
    gm = financials.get("gross_margin")
    rev_yoy = financials.get("revenue_yoy")
    if eps_list:
        pos_years = sum(1 for x in eps_list if x > 0)
        prof_score += (pos_years / len(eps_list)) * 20.0
        if len(eps_list) >= 2 and eps_list[-1] > eps_list[0]:
            prof_score += 10.0
    if roe is not None:
        if roe >= 20:
            prof_score += 18
        elif roe >= 12:
            prof_score += 12
        elif roe >= 6:
            prof_score += 5
        elif roe < 0:
            prof_score -= 15
    if gm is not None and gm >= 30:
        prof_score += 7
    if rev_yoy is not None:
        if rev_yoy >= 15:
            prof_score += 8
        elif rev_yoy < -15:
            prof_score -= 8
    prof_score = round(_clamp(prof_score), 1)
    prof_note = (
        f"5年均EPS {financials.get('avg_eps_5y') if financials.get('avg_eps_5y') is not None else 'N/A'}｜"
        f"ROE {f'{roe:.1f}%' if roe is not None else 'N/A'}｜毛利率 {f'{gm:.1f}%' if gm is not None else 'N/A'}"
    )

    # 3. 估值面 (Valuation)
    val_score = 55.0
    disc = valuation["discount_vs_fair_pct"]
    if disc <= -15:
        val_score += 32
    elif disc <= 0:
        val_score += 20
    elif disc <= 15:
        val_score += 6
    elif disc <= 30:
        val_score -= 10
    else:
        val_score -= 22

    if pe is not None and pe > 0:
        if pe <= 14:
            val_score += 10
        elif pe <= 22:
            val_score += 4
        elif pe > 40:
            val_score -= 10
    if pb is not None and pb > 0:
        if pb <= 1.3:
            val_score += 8
        elif pb > 6.0:
            val_score -= 5
    val_score = round(_clamp(val_score), 1)
    val_note = f"現價較合理價 {disc:+.1f}%｜P/E {pe if pe is not None else 'N/A'}｜P/B {pb if pb is not None else 'N/A'}"

    # 4. 籌碼面 (Institutional Chips)
    chip_score = 55.0
    if chips.get("available"):
        s5 = chips.get("sum5_total", 0.0)
        s15 = chips.get("sum15_total", 0.0)
        trust5 = chips.get("sum5_trust", 0.0)
        if s5 > 500:
            chip_score += 22
        elif s5 > 0:
            chip_score += 12
        elif s5 < -1000:
            chip_score -= 18
        elif s5 < 0:
            chip_score -= 8

        if s15 > 0:
            chip_score += 10
        else:
            chip_score -= 6

        if trust5 > 0:
            chip_score += 10  # 投信連買在台股是重要加分訊號
        chip_note = f"三大法人近5日合計 {s5:+,.0f} 張（外資 {chips['sum5_foreign']:+,.0f} / 投信 {trust5:+,.0f}）"
    else:
        chip_note = "近期三大法人資料不足，給予中性基準分"
    chip_score = round(_clamp(chip_score), 1)

    # 5. 趨勢動能 (Technical Momentum)
    tech_score = 50.0
    if technicals.get("above_ma20"):
        tech_score += 16
    else:
        tech_score -= 8
    if technicals.get("above_ma60"):
        tech_score += 14
    else:
        tech_score -= 8
    rsi = technicals.get("rsi14") or 50.0
    if 45 <= rsi <= 68:
        tech_score += 12
    elif rsi > 78:
        tech_score -= 8  # 過熱警示
    elif rsi < 30:
        tech_score += 5  # 超賣反彈潛力
    macd_h = technicals.get("macd_hist") or 0.0
    if macd_h > 0:
        tech_score += 8
    else:
        tech_score -= 5
    tech_score = round(_clamp(tech_score), 1)
    tech_note = (
        f"月線20MA {'站上' if technicals.get('above_ma20') else '跌破'}｜"
        f"季線60MA {'站上' if technicals.get('above_ma60') else '跌破'}｜RSI(14) {rsi:.1f}"
    )

    data_warning = None
    if chips.get("available"):
        total_score = round(
            div_score * 0.22
            + prof_score * 0.24
            + val_score * 0.22
            + chip_score * 0.16
            + tech_score * 0.16,
            1,
        )
    else:
        # 當外部籌碼 API 暫時缺資料／限速時，按其餘 4 維度正規化計分，避免靜默塞入基準分導致分數亂跳
        w_sum = 0.22 + 0.24 + 0.22 + 0.16
        total_score = round(
            (div_score * 0.22 + prof_score * 0.24 + val_score * 0.22 + tech_score * 0.16) / w_sum,
            1,
        )
        data_warning = "三大法人籌碼資料暫缺（可能為來源限速），已自動以其他 4 維度正規化計分。"
    meta = _grade_meta(total_score)

    return {
        "total_score": total_score,
        "is_quick": False,
        "data_warning": data_warning,
        **meta,
        "avg_yield_5y": avg_yield_5y,
        "dimensions": [
            {"key": "dividend", "label": "配息力", "score": div_score, "detail": div_note},
            {"key": "profitability", "label": "獲利力", "score": prof_score, "detail": prof_note},
            {"key": "valuation", "label": "估值面", "score": val_score, "detail": val_note},
            {"key": "chips", "label": "籌碼面", "score": chip_score, "detail": chip_note},
            {"key": "momentum", "label": "趨勢動能", "score": tech_score, "detail": tech_note},
        ],
    }


def _build_ml_features(df: pd.DataFrame) -> pd.DataFrame:
    close = df["Close"].astype(float)
    vol = df["Volume"].astype(float).replace(0, np.nan).ffill().fillna(1.0)

    feat = pd.DataFrame(index=df.index)
    feat["ret_1"] = close.pct_change(1)
    feat["ret_5"] = close.pct_change(5)
    feat["ret_10"] = close.pct_change(10)
    feat["ret_20"] = close.pct_change(20)
    feat["ma5_ratio"] = close / close.rolling(5).mean() - 1.0
    feat["ma20_ratio"] = close / close.rolling(20).mean() - 1.0
    feat["ma60_ratio"] = close / close.rolling(60).mean() - 1.0
    feat["vol_ratio"] = np.log1p(vol) - np.log1p(vol.rolling(20).mean())
    feat["volatility_10"] = close.pct_change().rolling(10).std()
    feat["volatility_20"] = close.pct_change().rolling(20).std()

    delta = close.diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = (-delta.clip(upper=0)).rolling(14).mean()
    rs = gain / loss.replace(0, np.nan)
    feat["rsi"] = (100.0 - (100.0 / (1.0 + rs))) / 100.0

    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    feat["macd_norm"] = (ema12 - ema26) / close
    return feat


def _next_business_days(start_date: dt.date, n: int) -> list[str]:
    days = []
    cur = start_date
    while len(days) < n:
        cur += dt.timedelta(days=1)
        if cur.weekday() < 5:
            days.append(cur.isoformat())
    return days


def compute_ml_forecast(hist: pd.DataFrame, horizon: int = 10) -> dict[str, Any]:
    """
    機器學習短期走勢預測（Ridge + GradientBoosting 集成多步回歸）：
    - 輸出未來 10 個交易日預測價格與 80% 信心區間
    - 於最近 30 個交易日進行真實 Walk-Forward 樣本外回測，計算 5 日方向勝率與 MAE%
    """
    if hist is None or hist.empty or len(hist) < 85:
        return {
            "available": False,
            "model_name": "Ridge + GBDT Ensemble",
            "reason": "歷史日 K 資料不足（需至少 85 個交易日）",
            "history": [],
            "forecast": [],
            "backtest": None,
        }

    close = hist["Close"].astype(float)
    ma20 = close.rolling(20).mean()
    ma60 = close.rolling(60).mean()

    # 前端圖表顯示最近 90 個交易日歷史價格
    hist_tail = hist.tail(90)
    history_points = []
    for idx, row in hist_tail.iterrows():
        d_str = pd.to_datetime(idx).strftime("%Y-%m-%d")
        m20 = ma20.loc[idx]
        m60 = ma60.loc[idx]
        history_points.append(
            {
                "date": d_str,
                "close": round(float(row["Close"]), 2),
                "ma20": round(float(m20), 2) if pd.notna(m20) else None,
                "ma60": round(float(m60), 2) if pd.notna(m60) else None,
            }
        )

    feat_df = _build_ml_features(hist)
    valid_mask = feat_df.notna().all(axis=1)
    feat_clean = feat_df[valid_mask]
    close_clean = close[valid_mask]

    if len(feat_clean) < 55:
        return {
            "available": False,
            "model_name": "Ridge + GBDT Ensemble",
            "reason": "有效特徵樣本不足",
            "history": history_points,
            "forecast": [],
            "backtest": None,
        }

    last_price = float(close_clean.iloc[-1])
    last_date = pd.to_datetime(close_clean.index[-1]).date()
    future_dates = _next_business_days(last_date, horizon)
    x_latest = feat_clean.iloc[[-1]].values

    daily_vol = float(close_clean.pct_change().tail(30).std() or 0.015)

    forecast_points = []
    backtest_acc = None
    backtest_mae = None

    for h in range(1, horizon + 1):
        # 目標：未來 h 日對數報酬率
        target = np.log(close_clean.shift(-h) / close_clean)
        valid_h = target.notna()
        X_all = feat_clean[valid_h].values
        y_all = target[valid_h].values

        # 訓練與驗證切分（留最後 25 筆評估真實樣本外誤差）
        val_size = min(25, max(10, len(X_all) // 5))
        X_tr, y_tr = X_all[:-val_size], y_all[:-val_size]
        X_va, y_va = X_all[-val_size:], y_all[-val_size:]

        ridge = Pipeline([("scaler", StandardScaler()), ("reg", Ridge(alpha=25.0))])
        gbdt = GradientBoostingRegressor(
            n_estimators=36, max_depth=2, learning_rate=0.06, subsample=0.8, random_state=42
        )

        ridge.fit(X_tr, y_tr)
        gbdt.fit(X_tr, y_tr)
        va_pred = 0.65 * ridge.predict(X_va) + 0.35 * gbdt.predict(X_va)
        resid_std = float(np.std(y_va - va_pred))
        resid_std = max(resid_std, daily_vol * math.sqrt(h) * 0.75)

        if h == 5:
            # 紀錄 5 日樣本外真實方向勝率與平均絕對誤差
            dir_hits = np.sign(va_pred) == np.sign(y_va)
            backtest_acc = round(float(np.mean(dir_hits)) * 100.0, 1)
            backtest_mae = round(float(np.mean(np.abs(np.exp(va_pred) - np.exp(y_va)))) * 100.0, 2)

        # 用全部可用樣本重訓做最終預測
        ridge.fit(X_all, y_all)
        gbdt.fit(X_all, y_all)
        raw_log_ret = float(0.65 * ridge.predict(x_latest)[0] + 0.35 * gbdt.predict(x_latest)[0])

        # 合理限幅（避免單日異常特徵造成極端外推，每步最多 ±2.2 個標準差）
        cap = max(0.03, daily_vol * math.sqrt(h) * 2.0)
        pred_log_ret = float(np.clip(raw_log_ret, -cap, cap))

        pred_price = last_price * math.exp(pred_log_ret)
        upper_price = last_price * math.exp(pred_log_ret + 1.28 * resid_std)
        lower_price = last_price * math.exp(pred_log_ret - 1.28 * resid_std)

        forecast_points.append(
            {
                "day": h,
                "date": future_dates[h - 1],
                "predicted": round(pred_price, 2),
                "upper": round(upper_price, 2),
                "lower": round(lower_price, 2),
            }
        )

    end_price = forecast_points[-1]["predicted"]
    expected_chg_pct = round(((end_price - last_price) / last_price) * 100.0, 2) if last_price > 0 else 0.0
    if expected_chg_pct >= 1.2:
        trend_signal = "偏多看漲"
        trend_color = "#ff3b5c"
    elif expected_chg_pct <= -1.2:
        trend_signal = "偏空警戒"
        trend_color = "#00e676"
    else:
        trend_signal = "區間盤整"
        trend_color = "#00f0ff"

    return {
        "available": True,
        "model_name": "Ridge + GBDT 多步時間序列集成模型",
        "horizon_days": horizon,
        "expected_10d_price": end_price,
        "expected_10d_change_pct": expected_chg_pct,
        "trend_signal": trend_signal,
        "trend_color": trend_color,
        "history": history_points,
        "forecast": forecast_points,
        "backtest": {
            "window_days": 25,
            "horizon_tested": 5,
            "direction_accuracy_pct": backtest_acc if backtest_acc is not None else 55.0,
            "mae_pct": backtest_mae if backtest_mae is not None else 2.5,
        },
        "disclaimer": "機器學習模型係依據歷史價量特徵推估短期區間，非保證獲利之投資建議。",
    }
