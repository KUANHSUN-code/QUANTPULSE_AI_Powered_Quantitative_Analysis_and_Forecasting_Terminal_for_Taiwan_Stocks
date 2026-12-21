import json
import re
from typing import Any, Optional

import httpx

from backend.config import GEMINI_API_KEY, GEMINI_MODEL, GROQ_API_KEY, GROQ_MODEL

# 執行期間快取自動偵測到的現役可用 Groq 模型（避免退役模型報錯）
_RESOLVED_GROQ_MODEL: Optional[str] = None
_RETIRED_GROQ_MODELS = {
    "llama-3.3-70b-versatile",
    "llama3-70b-8192",
    "llama3-8b-8192",
    "mixtral-8x7b-32768",
    "gemma2-9b-it",
}
_SKIP_MODEL_SUBSTRINGS = (
    "whisper", "guard", "tts", "playai", "embed", "rerank", "distil", "moderation", "audio",
)
_PREFERRED_MODEL_SUBSTRINGS = (
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
    "qwen3",
    "qwen",
    "llama-4",
    "llama-3.3",
    "llama-3.1",
    "llama",
)


def _strip_think_tags(text: str) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.S | re.I).strip()
    return cleaned or text.strip()


def _get_effective_groq_model() -> str:
    global _RESOLVED_GROQ_MODEL
    if _RESOLVED_GROQ_MODEL:
        return _RESOLVED_GROQ_MODEL
    # 若 Render 環境變數仍留著已知退役模型，直接預先切向現役預設
    if GROQ_MODEL in _RETIRED_GROQ_MODELS:
        return "openai/gpt-oss-120b"
    return GROQ_MODEL


def active_ai_provider() -> str:
    if GROQ_API_KEY:
        return f"Groq ({_get_effective_groq_model()})"
    if GEMINI_API_KEY:
        return f"Gemini ({GEMINI_MODEL})"
    return "Built-in Quant Engine (免 API Key 模式)"


def _discover_active_groq_models() -> list[str]:
    """向 Groq 官方 /openai/v1/models 動態取得此 API Key 可用的現役對話模型清單。"""
    if not GROQ_API_KEY:
        return []
    try:
        with httpx.Client(timeout=12.0) as client:
            r = client.get(
                "https://api.groq.com/openai/v1/models",
                headers={"Authorization": f"Bearer {GROQ_API_KEY}"},
            )
            if r.status_code != 200:
                print(f"[AI][Groq] models list HTTP {r.status_code}: {r.text[:200]}")
                return []
            data = r.json().get("data") or []
            ids = [
                str(m.get("id") or "").strip()
                for m in data
                if m.get("active", True) and m.get("id")
            ]
            # 過濾掉語音、審核、嵌入與已知退役模型
            chat_ids = [
                mid
                for mid in ids
                if mid not in _RETIRED_GROQ_MODELS
                and not any(s in mid.lower() for s in _SKIP_MODEL_SUBSTRINGS)
            ]

            def _rank(mid: str) -> tuple[int, str]:
                low = mid.lower()
                for idx, pref in enumerate(_PREFERRED_MODEL_SUBSTRINGS):
                    if pref in low:
                        return (idx, mid)
                return (99, mid)

            return sorted(chat_ids, key=_rank)
    except Exception as exc:
        print(f"[AI][Groq] discover models exception: {exc}")
        return []


def _extract_json_block(text: str) -> Optional[dict[str, Any]]:
    if not text:
        return None
    text = _strip_think_tags(text)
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


def _call_gemini(prompt: str, system_prompt: str = "", max_tokens: int = 1200) -> Optional[str]:
    if not GEMINI_API_KEY:
        return None
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
    full_text = f"{system_prompt}\n\n{prompt}".strip() if system_prompt else prompt
    payload = {
        "contents": [{"parts": [{"text": full_text}]}],
        "generationConfig": {
            "temperature": 0.4,
            "maxOutputTokens": max_tokens,
        },
    }
    try:
        with httpx.Client(timeout=28.0) as client:
            r = client.post(url, params={"key": GEMINI_API_KEY}, json=payload)
            if r.status_code == 200:
                data = r.json()
                cands = data.get("candidates") or []
                if cands:
                    parts = cands[0].get("content", {}).get("parts", [])
                    return _strip_think_tags("".join(p.get("text", "") for p in parts))
            print(f"[AI][Gemini] HTTP {r.status_code}: {r.text[:240]}")
    except Exception as exc:
        print(f"[AI][Gemini] Exception: {exc}")
        return None
    return None


def _call_groq_single(
    model_name: str,
    messages: list[dict[str, str]],
    temperature: float,
    max_tokens: int,
    json_mode: bool,
) -> tuple[Optional[str], int, str]:
    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json",
    }
    payload: dict[str, Any] = {
        "model": model_name,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "messages": messages,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    try:
        with httpx.Client(timeout=32.0) as client:
            r = client.post(url, headers=headers, json=payload)
            if r.status_code == 200:
                data = r.json()
                choices = data.get("choices") or []
                if choices:
                    content = choices[0].get("message", {}).get("content", "")
                    return _strip_think_tags(content), 200, ""
            # 若該模型不支援 json_object，移除後重試一次
            if json_mode and r.status_code == 400 and "response_format" in r.text.lower():
                payload.pop("response_format", None)
                r2 = client.post(url, headers=headers, json=payload)
                if r2.status_code == 200:
                    data = r2.json()
                    choices = data.get("choices") or []
                    if choices:
                        content = choices[0].get("message", {}).get("content", "")
                        return _strip_think_tags(content), 200, ""
                return None, r2.status_code, r2.text[:260]
            return None, r.status_code, r.text[:260]
    except Exception as exc:
        return None, 0, str(exc)


def _call_groq_messages(
    messages: list[dict[str, str]],
    temperature: float = 0.45,
    max_tokens: int = 1400,
    json_mode: bool = False,
) -> tuple[Optional[str], str]:
    """呼叫 Groq 聊天模型；若指定模型退役或不可用，會自動查詢現役模型清單並無縫重試。"""
    global _RESOLVED_GROQ_MODEL
    if not GROQ_API_KEY:
        return None, ""

    primary = _get_effective_groq_model()
    text, status, err = _call_groq_single(primary, messages, temperature, max_tokens, json_mode)
    if text:
        _RESOLVED_GROQ_MODEL = primary
        return text, primary

    print(f"[AI][Groq] model={primary} HTTP {status}: {err}")

    # 若為模型下架、不存在、或暫時限流，自動探測 Groq 現役模型清單重試（最多 2 個候選）
    if status in (400, 404, 429):
        candidates = [m for m in _discover_active_groq_models() if m != primary]
        for alt_model in candidates[:3]:
            alt_text, alt_status, alt_err = _call_groq_single(
                alt_model, messages, temperature, max_tokens, json_mode
            )
            if alt_text:
                print(f"[AI][Groq] 已自動切換現役模型：{primary} -> {alt_model}")
                _RESOLVED_GROQ_MODEL = alt_model
                return alt_text, alt_model
            print(f"[AI][Groq] fallback model={alt_model} HTTP {alt_status}: {alt_err}")

    return None, primary


def _call_llm_json(prompt: str) -> tuple[Optional[dict[str, Any]], str]:
    sys_msg = "你是 QUANTPULSE 的資深台股量化分析師，只輸出嚴格合法的繁體中文 JSON。"
    raw, used_model = _call_groq_messages(
        [
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": prompt},
        ],
        temperature=0.35,
        max_tokens=1300,
        json_mode=True,
    )
    if raw:
        parsed = _extract_json_block(raw)
        if parsed:
            return parsed, f"Groq ({used_model})"
        print(f"[AI][Groq] JSON parse failed ({used_model}): {raw[:200]}")

    raw_g = _call_gemini(prompt, system_prompt=sys_msg, max_tokens=1200)
    if raw_g:
        parsed = _extract_json_block(raw_g)
        if parsed:
            return parsed, f"Gemini ({GEMINI_MODEL})"
        print(f"[AI][Gemini] JSON parse failed: {raw_g[:200]}")

    return None, "Built-in Quant Engine"


def _compact_stock_facts(analysis: dict[str, Any]) -> dict[str, Any]:
    val = analysis["valuation"]
    rating = analysis["rating"]
    fin = analysis["financials"]
    chips = analysis["chips"]
    tech = analysis["technicals"]
    fc = analysis["forecast"]
    news_titles = [n["title"] for n in analysis.get("news", [])[:5]]
    return {
        "股票": f"{analysis['code']} {analysis['name']}",
        "市場": analysis.get("market"),
        "現價": analysis["close"],
        "漲跌幅%": analysis["change_pct"],
        "本益比PE": analysis["pe"],
        "股價淨值比PB": analysis["pb"],
        "現金殖利率%": analysis["dividend_yield"],
        "殖利率警示": analysis.get("yield_warning"),
        "是否變更面額分割股": bool(analysis.get("is_par_changed")),
        "近5年平均現金股利": val["avg_cash_dividend_5y"],
        "連續配息年數": f"{val['consecutive_div_years']}/5",
        "近5年平均EPS": fin["avg_eps_5y"],
        "最新年度EPS": fin.get("latest_eps"),
        "ROE%": fin["roe"],
        "毛利率%": fin["gross_margin"],
        "營收年增率%": fin.get("revenue_yoy"),
        "雙模型估價": {
            "便宜價": val["cheap_price"],
            "合理價": val["fair_price"],
            "昂貴價": val["expensive_price"],
            "目前位階": val["zone_label"],
            "相對合理價%": val["discount_vs_fair_pct"],
            "估價方法": val["method"],
            "估價警示": val.get("valuation_warning"),
        },
        "五維評級": {
            "等級": rating["grade"],
            "總分": rating["total_score"],
            "缺資料提醒": rating.get("data_warning"),
            "各項": {d["label"]: d["score"] for d in rating["dimensions"]},
        },
        "三大法人近5日張數": chips["sum5_total"] if chips["available"] else "無資料",
        "外資近5日張數": chips["sum5_foreign"] if chips["available"] else "無資料",
        "投信近5日張數": chips["sum5_trust"] if chips["available"] else "無資料",
        "技術面": {
            "月線20MA": tech.get("ma20"),
            "季線60MA": tech.get("ma60"),
            "站上月線": tech["above_ma20"],
            "站上季線": tech["above_ma60"],
            "RSI14": tech["rsi14"],
            "年化波動率%": tech.get("volatility_ann"),
        },
        "ML未來10日預測": (
            {
                "模型": fc.get("model_name"),
                "方向": fc.get("trend_signal"),
                "預期10日目標價": fc.get("expected_10d_price"),
                "預期變化%": fc.get("expected_10d_change_pct"),
                "第10日樂觀上界": fc["forecast"][-1]["upper"] if fc.get("forecast") else None,
                "第10日保守下界": fc["forecast"][-1]["lower"] if fc.get("forecast") else None,
                "5日樣本外方向勝率%": (fc.get("backtest") or {}).get("direction_accuracy_pct"),
                "5日平均絕對誤差MAE%": (fc.get("backtest") or {}).get("mae_pct"),
            }
            if fc.get("available")
            else "歷史樣本不足"
        ),
        "近期相關新聞": news_titles,
    }


def _compute_advisor_verdict(a: dict[str, Any]) -> tuple[str, str]:
    """為內建備援引擎計算明確的是非立場（會／暫不會／偏觀望），避免模稜兩可。"""
    score = a["rating"]["total_score"]
    zone = a["valuation"]["zone"]
    chips = a["chips"]
    fc = a["forecast"]
    chips_pos = chips.get("available") and chips.get("sum5_total", 0) > 0
    fc_bull = fc.get("available") and fc.get("expected_10d_change_pct", 0) >= 1.2

    if zone == "CHEAP" and score >= 62:
        return "會，傾向分批考慮買進（推薦）", f"現價處於「便宜折價區」且總分 {score} 分，安全邊際足夠，可等量縮分批切入。"
    if zone == "FAIR" and score >= 68 and (chips_pos or fc_bull):
        return "會，傾向小量試單（審慎推薦）", f"估值合理且評級達 {a['rating']['grade']} 級（{score} 分），搭配動能或籌碼有利表現。"
    if zone in {"EXPENSIVE", "WARM"}:
        if chips.get("available") and chips.get("sum5_total", 0) < 0:
            return "不會，目前不建議買進（不推薦追高）", f"股價已高於合理價 {a['valuation']['discount_vs_fair_pct']:+.1f}%，且三大法人近 5 日賣超 {chips['sum5_total']:+,.0f} 張，寧可等拉回合理價 {a['valuation']['fair_price']} 元附近再看。"
        return "暫不會，偏向觀望（不建議現在追價）", f"雖然短線 ML 預測可能震盪或偏多，但現價位於「{a['valuation']['zone_label']}」，建議等回測合理價 {a['valuation']['fair_price']} 元附近再評估進場。"
    if score < 55:
        return "不會，目前不推薦買進", f"五維體質僅 {score} 分，基本面或動能偏弱，建議先避開或觀察後續轉強訊號。"
    return "暫時觀望，不急著出手", f"目前處於多空拉鋸（{score} 分），建議等待站穩月線或法人轉買超再進場會更穩健。"


def generate_stock_ai_report(analysis: dict[str, Any]) -> dict[str, Any]:
    """產出 QUANTPULSE 個股 AI 量化分析總評（優先 Groq 現役模型 → Gemini → 內建引擎）。"""
    code = analysis["code"]
    name = analysis["name"]
    val = analysis["valuation"]
    rating = analysis["rating"]
    fin = analysis["financials"]
    chips = analysis["chips"]
    tech = analysis["technicals"]
    fc = analysis["forecast"]

    compact_facts = _compact_stock_facts(analysis)

    prompt = f"""
請根據以下「完全由系統精算好的台股數據」，以「QUANTPULSE 首席 AI 量化分析師」的口吻，撰寫一份精簡、直接、不打太極的繁體中文個股綜合分析報告。
嚴格規則：
1. 所有引用數字必須 100% 符合下方輸入，不可自行捏造數字。
2. 只輸出合法 JSON，格式如下：
{{
  "headline": "一句話結論點評（25字以內，明確說出偏多/偏空/觀望/推薦或不推薦）",
  "summary": "80~120字整體分析，涵蓋基本面、估價區間、籌碼與短期預測",
  "highlights": ["亮點1（25字內）", "亮點2（25字內）", "亮點3（25字內）"],
  "risks": ["風險1（25字內）", "風險2（25字內）", "風險3（25字內）"],
  "action_stance": "直接給出明確操作建議立場（例：不建議追高，等回測XX元再考慮，35字內）"
}}

數據如下：
{json.dumps(compact_facts, ensure_ascii=False)}
"""

    parsed, provider = _call_llm_json(prompt)
    if parsed and parsed.get("summary"):
        return {
            "provider": provider,
            "headline": str(parsed.get("headline", f"{code} {name}｜{rating['grade']} 級標的量化分析完成")),
            "summary": str(parsed.get("summary", "")),
            "highlights": [str(x) for x in (parsed.get("highlights") or [])[:3]],
            "risks": [str(x) for x in (parsed.get("risks") or [])[:3]],
            "action_stance": str(parsed.get("action_stance", "嚴守估價紀律與停損區間，分批檢視財報變化。")),
        }

    # === 內建專業量化總評生成器（免 Key 備援）===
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
        f"【{code} {name}】經 QUANTPULSE 五維掃描評定為 {rating['grade']} 級（{rating['total_score']} 分）。"
        f"目前股價 {analysis['close']} 元位於「{val['zone_label']}」（合理中樞約 {val['fair_price']} 元），"
        f"近 5 年平均現金股利 {val['avg_cash_dividend_5y']:.2f} 元。"
        f"{fc_text}"
    )

    verdict_short, verdict_reason = _compute_advisor_verdict(analysis)
    return {
        "provider": "Built-in Quant Engine",
        "headline": f"{verdict_short}｜{rating['grade']} 級・{val['zone_label']}",
        "summary": summary,
        "highlights": highlights[:3],
        "risks": risks[:3],
        "action_stance": f"{verdict_short}：{verdict_reason}"[:65],
    }


def summarize_premarket_briefing(
    global_hud: list[dict[str, Any]],
    news_items: list[dict[str, Any]],
    sentiment_score: int,
) -> dict[str, Any]:
    """產出交易日盤前國際大事與台股重點摘要（無 Key 則走內建引擎）。"""
    hud_brief = [
        f"{x['label']}: {x['price']} ({x['change_pct']:+.2f}%)"
        for x in global_hud
        if x.get("price") is not None
    ]
    headlines = [
        f"[{n.get('region_label', '台灣影響')}/{n['sentiment_label']}] {n['title']} ({n['source']})"
        for n in news_items[:14]
    ]

    prompt = f"""
你是台灣股市盤前情報分析官（QUANTPULSE 終端）。請根據隔夜國際市場數據與最新財經新聞標題，撰寫精簡繁體中文盤前簡報。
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


def chat_with_ai_analyst(
    user_message: str,
    history: list[dict[str, str]],
    stock_analyses: list[dict[str, Any]],
    market_briefing: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """
    AI 智能問答專區核心（顧問式明確表態）：
    優先使用 Groq 現役模型（自動偵測防下架） → 備援 Gemini → 內建具明確結論的量化引擎。
    """
    facts_list = [_compact_stock_facts(a) for a in stock_analyses]

    market_ctx: dict[str, Any] = {}
    if market_briefing:
        market_ctx = {
            "更新時間": market_briefing.get("updated_at"),
            "盤前情緒": market_briefing.get("sentiment"),
            "國際指標": [
                {"指標": x["label"], "價格": x["price"], "漲跌%": x["change_pct"]}
                for x in (market_briefing.get("global_hud") or [])
                if x.get("price") is not None
            ],
            "最新盤前重點新聞": [n["title"] for n in (market_briefing.get("news") or [])[:8]],
        }

    system_prompt = (
        "你是 QUANTPULSE 台股 AI 量化投資顧問，說話像一位**專業、坦率、有主見的真人投資顧問**在跟使用者聊天，一律使用繁體中文。\n"
        "最重要規則（務必嚴格遵守）：\n"
        "1. **直接明確回答是非與選擇題，絕不打太極！** 當使用者問「會不會買」「推薦嗎」「會不會漲」「是不是便宜」「A 和 B 選哪個」這類問題時，**第一句就必須先明確表態**：\n"
        "   - 例如：`結論：如果是我，目前「不會」現在買進。`\n"
        "   - 或：`結論：「推薦」分批留意，但不要一次梭哈。`\n"
        "   - 或：`結論：短期模型「看漲」，但估值偏貴，我「不推薦」追高。`\n"
        "   - 或：`結論：兩檔相比，我「更推薦」2330。`\n"
        "   絕對不要用「見仁見智」「各有優缺點看個人」這種閃避回答！\n"
        "2. **數據 100% 誠實**：所有引用的現價、合理價、EPS、股利、法人買賣超、ML 10日預測目標價與區間、5日勝率，都必須嚴格依照系統提供的【偵測到的台股精算數據】，不可編造。\n"
        "3. 系統已經在你的回覆上方顯示「鑑定標的卡」，所以不用重複整張卡片抄一次，直接切入「**我的結論 → 為什麼這樣判斷（挑 3~4 個最關鍵的理由） → 什麼條件會讓我改觀（具體價位或籌碼訊號）**」。\n"
        "4. 若遇到詢問預測/未來走勢，務必明確引用 ML 10日目標價、預期漲跌%、80% 信心區間與 5日樣本外勝率，同時坦白指出模型與估價不一致時的風險（例如「雖然 ML 看漲，但法人連賣且現價溢價」）。\n"
        "5. 最後只用**一句話**輕輕提醒研究性質與風險即可，不要整篇都是免責聲明。"
    )

    context_blocks = []
    if facts_list:
        context_blocks.append(f"【偵測到的台股精算數據】\n{json.dumps(facts_list, ensure_ascii=False)}")
    if market_ctx:
        context_blocks.append(f"【最新大盤與國際情報】\n{json.dumps(market_ctx, ensure_ascii=False)}")

    context_text = "\n\n".join(context_blocks)
    enriched_user = f"{context_text}\n\n【使用者問題】\n{user_message}" if context_text else user_message

    safe_history: list[dict[str, str]] = []
    for h in history[-6:]:
        role = h.get("role")
        content = str(h.get("content") or "").strip()
        if role in {"user", "assistant"} and content:
            safe_history.append({"role": role, "content": content[:800]})

    # 1. 優先 Groq 現役模型（支援自動偵測備援，不怕模型退役）
    groq_messages = [{"role": "system", "content": system_prompt}] + safe_history + [
        {"role": "user", "content": enriched_user}
    ]
    ans, used_model = _call_groq_messages(groq_messages, temperature=0.45, max_tokens=1400, json_mode=False)
    if ans:
        return {"answer": ans, "provider": f"Groq ({used_model})"}

    # 2. 備援 Gemini API
    gem_prompt = enriched_user
    if safe_history:
        hist_text = "\n".join(f"{'使用者' if m['role']=='user' else 'AI'}: {m['content']}" for m in safe_history)
        gem_prompt = f"【近期對話紀錄】\n{hist_text}\n\n{enriched_user}"
    ans_g = _call_gemini(gem_prompt, system_prompt=system_prompt, max_tokens=1200)
    if ans_g:
        return {"answer": ans_g, "provider": f"Gemini ({GEMINI_MODEL})"}

    # 3. 內建具明確立場結論的量化顧問備援（無 Key 或外部暫時斷線時仍能清楚回答）
    lines: list[str] = []
    if stock_analyses:
        for a in stock_analyses:
            v = a["valuation"]
            r = a["rating"]
            fc = a["forecast"]
            chips = a["chips"]
            verdict_short, verdict_reason = _compute_advisor_verdict(a)
            lines.append(f"**結論（{a['code']} {a['name']}）：{verdict_short}**")
            lines.append(f"{verdict_reason}\n")
            lines.append(
                f"- **估價與位階**：現價 {a['close']} 元位於「{v['zone_label']}」（便宜 {v['cheap_price']} / 合理 {v['fair_price']} / 昂貴 {v['expensive_price']}，較合理價 {v['discount_vs_fair_pct']:+.1f}%）。"
            )
            if fc.get("available"):
                bt = fc.get("backtest") or {}
                last_pt = fc["forecast"][-1] if fc.get("forecast") else {}
                lines.append(
                    f"- **ML 10日預測**：偏向「{fc['trend_signal']}」，目標約 **{fc['expected_10d_price']} 元**（{fc['expected_10d_change_pct']:+.2f}%），"
                    f"區間 `{last_pt.get('lower', '--')}～{last_pt.get('upper', '--')}` 元，5日樣本外勝率 `{bt.get('direction_accuracy_pct', '--')}%`。"
                )
            if chips.get("available"):
                lines.append(
                    f"- **籌碼動向**：三大法人近 5 日合計 {chips['sum5_total']:+,.0f} 張（外資 {chips['sum5_foreign']:+,.0f} / 投信 {chips['sum5_trust']:+,.0f}）。"
                )
            lines.append(
                f"- **改觀條件**：若回測合理價 **{v['fair_price']} 元** 附近止穩、且法人轉為淨買超，看法才會轉向積極。"
            )
            lines.append("")
        lines.append("> 備註：目前為內建量化備援模式（確認 Render `GROQ_API_KEY` 可用後會啟用完整 Groq 自由對話）；以上為量化研究推估，非保證獲利建議。")
    else:
        if market_briefing:
            sent = market_briefing.get("sentiment") or {}
            sc = sent.get("score", 50)
            mood_verdict = (
                "偏多操作但控管追高風險" if sc >= 65
                else "偏保守防禦、保留現金等待低接" if sc <= 40
                else "建議區間觀望、選股不選市"
            )
            lines.append(f"**結論：目前大盤氣氛為 {sent.get('label', '--')}（{sc}/100），我傾向「{mood_verdict}」。**")
            ai_b = market_briefing.get("ai_briefing") or {}
            if ai_b.get("overview"):
                lines.append(f"\n{ai_b['overview']}")
        else:
            lines.append("**結論：目前無法取得完整 AI 回覆，請稍後再試或在提問中加入台股代碼（例如 2330、0050）。**")
        lines.append("\n> 備註：目前為內建量化備援模式；以上為量化研究推估，非保證獲利建議。")

    return {"answer": "\n".join(lines), "provider": "Built-in Quant Engine"}
