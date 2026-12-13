import json
import re
from typing import Any, Optional

import httpx

from backend.config import GEMINI_API_KEY, GEMINI_MODEL, GROQ_API_KEY, GROQ_MODEL


def active_ai_provider() -> str:
    if GEMINI_API_KEY:
        return f"Gemini ({GEMINI_MODEL})"
    if GROQ_API_KEY:
        return f"Groq ({GROQ_MODEL})"
    return "Built-in Quant Engine (免 API Key 模式)"


def _extract_json_block(text: str) -> Optional[dict[str, Any]]:
    if not text:
        return None
    text = text.strip()
    # 移除 markdown code fence
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.S)
    candidate = m.group(1) if m else text
    start = candidate.find("{")
    end = candidate.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        return json.loads(candidate[start : end + 1])
    except json.JSONDecodeError:
        return None


def _call_gemini(prompt: str) -> Optional[str]:
    if not GEMINI_API_KEY:
        return None
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.35,
            "maxOutputTokens": 900,
        },
    }
    try:
        with httpx.Client(timeout=25.0) as client:
            r = client.post(url, params={"key": GEMINI_API_KEY}, json=payload)
            if r.status_code == 200:
                data = r.json()
                cands = data.get("candidates") or []
                if cands:
                    parts = cands[0].get("content", {}).get("parts", [])
                    return "".join(p.get("text", "") for p in parts).strip()
    except Exception:
        return None
    return None


def _call_groq(prompt: str) -> Optional[str]:
    if not GROQ_API_KEY:
        return None
    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": GROQ_MODEL,
        "temperature": 0.35,
        "max_tokens": 900,
        "messages": [
            {
                "role": "system",
                "content": "你是深空金融當鋪的資深台股量化鑑定師，只輸出嚴格合法的繁體中文 JSON。",
            },
            {"role": "user", "content": prompt},
        ],
    }
    try:
        with httpx.Client(timeout=25.0) as client:
            r = client.post(url, headers=headers, json=payload)
            if r.status_code == 200:
                data = r.json()
                choices = data.get("choices") or []
                if choices:
                    return choices[0].get("message", {}).get("content", "").strip()
    except Exception:
        return None
    return None


def _call_llm_json(prompt: str) -> tuple[Optional[dict[str, Any]], str]:
    raw = _call_gemini(prompt)
    if raw:
        parsed = _extract_json_block(raw)
        if parsed:
            return parsed, f"Gemini ({GEMINI_MODEL})"

    raw = _call_groq(prompt)
    if raw:
        parsed = _extract_json_block(raw)
        if parsed:
            return parsed, f"Groq ({GROQ_MODEL})"

    return None, "Built-in Quant Engine"


def generate_stock_ai_report(analysis: dict[str, Any]) -> dict[str, Any]:
    """
    產出《深空當鋪》個股鑑定師總評：
    優先 Gemini API → 自動備援 Groq API → 無 Key 時使用內建專業量化總評生成器。
    """
    code = analysis["code"]
    name = analysis["name"]
    val = analysis["valuation"]
    rating = analysis["rating"]
    fin = analysis["financials"]
    chips = analysis["chips"]
    tech = analysis["technicals"]
    fc = analysis["forecast"]
    news_titles = [n["title"] for n in analysis.get("news", [])[:5]]

    compact_facts = {
        "股票": f"{code} {name}",
        "現價": analysis["close"],
        "漲跌幅%": analysis["change_pct"],
        "本益比PE": analysis["pe"],
        "股價淨值比PB": analysis["pb"],
        "現金殖利率%": analysis["dividend_yield"],
        "近5年平均現金股利": val["avg_cash_dividend_5y"],
        "近5年平均EPS": fin["avg_eps_5y"],
        "ROE%": fin["roe"],
        "毛利率%": fin["gross_margin"],
        "當鋪估價": {
            "便宜價": val["cheap_price"],
            "合理價": val["fair_price"],
            "昂貴價": val["expensive_price"],
            "目前位階": val["zone_label"],
            "相對合理價%": val["discount_vs_fair_pct"],
        },
        "五維評級": {
            "等級": rating["grade"],
            "總分": rating["total_score"],
            "各項": {d["label"]: d["score"] for d in rating["dimensions"]},
        },
        "三大法人近5日張數": chips["sum5_total"] if chips["available"] else "無資料",
        "技術面": {
            "站上月線": tech["above_ma20"],
            "站上季線": tech["above_ma60"],
            "RSI14": tech["rsi14"],
        },
        "ML未來10日預測": {
            "方向": fc.get("trend_signal"),
            "預期變化%": fc.get("expected_10d_change_pct"),
            "回測勝率%": (fc.get("backtest") or {}).get("direction_accuracy_pct"),
        },
        "近期相關新聞": news_titles,
    }

    prompt = f"""
請根據以下「完全由系統精算好的台股數據」，以「深空當鋪首席量化鑑定師」的口吻，撰寫一份精簡、專業、不誇張的繁體中文個股鑑定總評。
嚴格規則：
1. 所有引用數字必須 100% 符合下方輸入，不可自行捏造數字。
2. 只輸出合法 JSON，格式如下：
{{
  "headline": "一句話點評（25字以內，帶一點深空當鋪鑑定感）",
  "summary": "80~120字整體分析，涵蓋基本面、估價區間、籌碼與短期預測",
  "highlights": ["亮點1（25字內）", "亮點2（25字內）", "亮點3（25字內）"],
  "risks": ["風險1（25字內）", "風險2（25字內）", "風險3（25字內）"],
  "action_stance": "一句紀律操作觀察建議（非保證獲利，35字內）"
}}

數據如下：
{json.dumps(compact_facts, ensure_ascii=False)}
"""

    parsed, provider = _call_llm_json(prompt)
    if parsed and parsed.get("summary"):
        return {
            "provider": provider,
            "headline": str(parsed.get("headline", f"{code} {name}｜{rating['grade']} 級標的鑑定完成")),
            "summary": str(parsed.get("summary", "")),
            "highlights": [str(x) for x in (parsed.get("highlights") or [])[:3]],
            "risks": [str(x) for x in (parsed.get("risks") or [])[:3]],
            "action_stance": str(parsed.get("action_stance", "嚴守估價紀律與停損區間，分批檢視財報變化。")),
        }

    # === 內建專業量化總評生成器（免 Key 也能輸出高質感報告）===
    highlights: list[str] = []
    risks: list[str] = []

    if val["avg_cash_dividend_5y"] > 0:
        highlights.append(
            f"近 5 年平均現金股利 {val['avg_cash_dividend_5y']:.2f} 元（連配 {val['consecutive_div_years']}/5 年）"
        )
    if fin["roe"] is not None and fin["roe"] >= 12:
        highlights.append(f"股東權益報酬率 ROE 達 {fin['roe']:.1f}%，資本獲利效率優良")
    elif fin["avg_eps_5y"] is not None and fin["avg_eps_5y"] > 0:
        highlights.append(f"近 5 年平均 EPS 為 {fin['avg_eps_5y']:.2f} 元，維持長期獲利能力")

    if val["zone"] in {"CHEAP", "FAIR"}:
        highlights.append(f"現價 {analysis['close']} 落於「{val['zone_label']}」，具估值保護空間")
    if chips["available"] and chips["sum5_total"] > 0:
        highlights.append(f"三大法人近 5 日淨買超 {chips['sum5_total']:+,.0f} 張，籌碼偏多")
    if tech["above_ma20"] and tech["above_ma60"]:
        highlights.append("股價站穩月線與季線之上，中期多頭結構完整")

    if val["zone"] in {"WARM", "EXPENSIVE"}:
        risks.append(f"現價高於合理價 {val['discount_vs_fair_pct']:+.1f}%，須留意追高溢價風險")
    if chips["available"] and chips["sum5_total"] < 0:
        risks.append(f"三大法人近 5 日調節 {chips['sum5_total']:+,.0f} 張，短線籌碼承壓")
    if not tech["above_ma20"]:
        risks.append("股價暫處月線（20MA）下方，短期動能仍待重新築底確認")
    if tech["rsi14"] is not None and tech["rsi14"] >= 72:
        risks.append(f"RSI(14) 達 {tech['rsi14']:.1f} 進入短線過熱區，留意技術性震盪")
    if tech["volatility_ann"] is not None and tech["volatility_ann"] >= 35:
        risks.append(f"近季年化波動率 {tech['volatility_ann']:.1f}% 偏高，部位控管需謹慎")

    if not highlights:
        highlights.append(f"五維體質總分 {rating['total_score']} 分，具備市場基準流動性")
    if not risks:
        risks.append("仍須關注美股科技指數波動、匯率變化與季度營收公告")

    fc_text = (
        f"ML 模型推估未來 10 個交易日偏向「{fc['trend_signal']}」（目標約 {fc['expected_10d_price']}，{fc['expected_10d_change_pct']:+.1f}%）。"
        if fc.get("available")
        else ""
    )

    summary = (
        f"【{code} {name}】經深空當鋪五維掃描評定為 {rating['grade']} 級（{rating['total_score']} 分）。"
        f"目前股價 {analysis['close']} 元位於「{val['zone_label']}」（合理中樞約 {val['fair_price']} 元），"
        f"近 5 年平均現金股利 {val['avg_cash_dividend_5y']:.2f} 元。"
        f"{fc_text}"
    )

    stance_map = {
        "CHEAP": "現價處於便宜折價帶，可列入核心觀察並搭配法人籌碼分批評估。",
        "FAIR": "估值落於合理區間，建議沿月線／季線支撐與財報節奏紀律追蹤。",
        "WARM": "現價已具一定溢價，宜等待拉回測試均線支撐，避免情緒性追價。",
        "EXPENSIVE": "估值偏高警戒，既有部位宜設移動停利，新進場建議耐心等待折價。",
    }

    return {
        "provider": "Built-in Quant Engine",
        "headline": f"{rating['grade']} 級鑑定｜{val['zone_label']}・五維體質 {rating['total_score']} 分",
        "summary": summary,
        "highlights": highlights[:3],
        "risks": risks[:3],
        "action_stance": stance_map.get(val["zone"], "嚴守風險控管與資產配置紀律。"),
    }


def summarize_premarket_briefing(
    global_hud: list[dict[str, Any]],
    news_items: list[dict[str, Any]],
    sentiment_score: int,
) -> dict[str, Any]:
    """產出每日 08:30 盤前國際大事與台股重點摘要（一天只呼叫 1 次 LLM，無 Key 則走內建引擎）。"""
    hud_brief = [
        f"{x['label']}: {x['price']} ({x['change_pct']:+.2f}%)"
        for x in global_hud
        if x.get("price") is not None
    ]
    headlines = [f"[{n['sentiment_label']}] {n['title']} ({n['source']})" for n in news_items[:12]]

    prompt = f"""
你是台灣股市 08:30 盤前情報官（深空當鋪終端）。請根據隔夜國際市場數據與最新財經新聞標題，撰寫精簡繁體中文盤前簡報。
只輸出合法 JSON：
{{
  "headline": "今日盤前主軸一句話（25字內）",
  "overview": "70~100字盤前總覽，說明美股/費半/台積電ADR與國際大事對今日台股開盤的影響",
  "watch_points": ["今日觀察重點1（28字內）", "今日觀察重點2（28字內）", "今日觀察重點3（28字內）"]
}}

隔夜市場：{json.dumps(hud_brief, ensure_ascii=False)}
市場情緒分數(0~100)：{sentiment_score}
盤前新聞：{json.dumps(headlines, ensure_ascii=False)}
"""

    parsed, provider = _call_llm_json(prompt)
    if parsed and parsed.get("overview"):
        return {
            "provider": provider,
            "headline": str(parsed.get("headline", "台股盤前情報掃描完成")),
            "overview": str(parsed.get("overview", "")),
            "watch_points": [str(x) for x in (parsed.get("watch_points") or [])[:3]],
        }

    # 內建規則盤前摘要
    sox = next((x for x in global_hud if x["symbol"] == "^SOX"), None)
    tsm = next((x for x in global_hud if x["symbol"] == "TSM"), None)
    sox_str = f"費半 {sox['change_pct']:+.2f}%" if (sox and sox.get("change_pct") is not None) else "美股科技股震盪"
    tsm_str = f"台積電 ADR {tsm['change_pct']:+.2f}%" if (tsm and tsm.get("change_pct") is not None) else "ADR 表現待觀察"

    bull_cnt = sum(1 for n in news_items if n.get("sentiment") == "bullish")
    bear_cnt = sum(1 for n in news_items if n.get("sentiment") == "bearish")

    if sentiment_score >= 62:
        mood_head = "盤前多頭氣勢偏強｜科技權值聚焦"
    elif sentiment_score <= 42:
        mood_head = "盤前防禦警戒升溫｜留意高檔震盪"
    else:
        mood_head = "盤前多空拉鋸｜聚焦個股基本面輪動"

    overview = (
        f"隔夜國際市場呈現 {sox_str}、{tsm_str}。"
        f"盤前情報掃描共收錄 {len(news_items)} 則焦點電報（利多 {bull_cnt} 則 / 利空 {bear_cnt} 則），"
        f"綜合情緒指數 {sentiment_score}/100。開盤建議優先觀察權值電子量能與高息防禦族群資金流向。"
    )

    watch_points = [
        f"國際風向球：{sox_str}、{tsm_str}，牽動半導體與 AI 供應鏈開盤氣勢",
        f"盤前新聞焦點：{news_items[0]['title'][:26]}..." if news_items else "持續追蹤國內外總經與法說會訊息",
        "操作紀律：開盤前 15 分鐘量能放大易劇烈波動，優先對照合理估價與均線支撐",
    ]

    return {
        "provider": "Built-in Quant Engine",
        "headline": mood_head,
        "overview": overview,
        "watch_points": watch_points,
    }
