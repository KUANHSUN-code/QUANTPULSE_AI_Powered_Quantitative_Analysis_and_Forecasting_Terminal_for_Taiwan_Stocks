import json
import re
from typing import Any, Optional

import httpx

from backend.config import GEMINI_API_KEY, GEMINI_MODEL, GROQ_API_KEY, GROQ_MODEL


def active_ai_provider() -> str:
    if GROQ_API_KEY:
        return f"Groq ({GROQ_MODEL})"
    if GEMINI_API_KEY:
        return f"Gemini ({GEMINI_MODEL})"
    return "Built-in Quant Engine (免 API Key 模式)"


def _extract_json_block(text: str) -> Optional[dict[str, Any]]:
    if not text:
        return None
    text = text.strip()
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


def _call_gemini(prompt: str, system_prompt: str = "", max_tokens: int = 900) -> Optional[str]:
    if not GEMINI_API_KEY:
        return None
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
    full_text = f"{system_prompt}\n\n{prompt}".strip() if system_prompt else prompt
    payload = {
        "contents": [{"parts": [{"text": full_text}]}],
        "generationConfig": {
            "temperature": 0.35,
            "maxOutputTokens": max_tokens,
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


def _call_groq_messages(
    messages: list[dict[str, str]],
    temperature: float = 0.35,
    max_tokens: int = 950,
    json_mode: bool = False,
) -> Optional[str]:
    if not GROQ_API_KEY:
        return None
    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json",
    }
    payload: dict[str, Any] = {
        "model": GROQ_MODEL,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "messages": messages,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    try:
        with httpx.Client(timeout=28.0) as client:
            r = client.post(url, headers=headers, json=payload)
            if r.status_code == 200:
                data = r.json()
                choices = data.get("choices") or []
                if choices:
                    return choices[0].get("message", {}).get("content", "").strip()
            print(f"[AI][Groq] HTTP {r.status_code}: {r.text[:240]}")
            # 若該模型不支援 json_object，自動移除 response_format 再重試一次
            if json_mode and r.status_code == 400:
                payload.pop("response_format", None)
                r2 = client.post(url, headers=headers, json=payload)
                if r2.status_code == 200:
                    data = r2.json()
                    choices = data.get("choices") or []
                    if choices:
                        return choices[0].get("message", {}).get("content", "").strip()
                print(f"[AI][Groq][retry] HTTP {r2.status_code}: {r2.text[:240]}")
    except Exception as exc:
        print(f"[AI][Groq] Exception: {exc}")
        return None
    return None


def _call_groq(prompt: str, system_prompt: str = "", json_mode: bool = False) -> Optional[str]:
    sys_msg = system_prompt or "你是 QUANTPULSE 的資深台股量化分析師，只輸出嚴格合法的繁體中文 JSON。"
    return _call_groq_messages(
        [
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": prompt},
        ],
        json_mode=json_mode,
    )


def _call_llm_json(prompt: str) -> tuple[Optional[dict[str, Any]], str]:
    # 優先使用 Groq（使用者在 Render 上配置的主要金鑰），失敗自動備援 Gemini
    raw = _call_groq(prompt, json_mode=True)
    if raw:
        parsed = _extract_json_block(raw)
        if parsed:
            return parsed, f"Groq ({GROQ_MODEL})"
        print(f"[AI][Groq] JSON parse failed: {raw[:200]}")

    raw = _call_gemini(prompt)
    if raw:
        parsed = _extract_json_block(raw)
        if parsed:
            return parsed, f"Gemini ({GEMINI_MODEL})"
        print(f"[AI][Gemini] JSON parse failed: {raw[:200]}")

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
        },
        "五維評級": {
            "等級": rating["grade"],
            "總分": rating["total_score"],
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


def generate_stock_ai_report(analysis: dict[str, Any]) -> dict[str, Any]:
    """
    產出 QUANTPULSE 個股 AI 量化分析總評：
    優先 Groq API → 自動備援 Gemini API → 無 Key 時使用內建量化總評生成器。
    """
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
請根據以下「完全由系統精算好的台股數據」，以「QUANTPULSE 首席 AI 量化分析師」的口吻，撰寫一份精簡、專業、不誇張的繁體中文個股綜合分析報告。
嚴格規則：
1. 所有引用數字必須 100% 符合下方輸入，不可自行捏造數字。
2. 只輸出合法 JSON，格式如下：
{{
  "headline": "一句話點評（25字以內，簡潔有數據感）",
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
            "headline": str(parsed.get("headline", f"{code} {name}｜{rating['grade']} 級標的量化分析完成")),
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
        f"【{code} {name}】經 QUANTPULSE 五維掃描評定為 {rating['grade']} 級（{rating['total_score']} 分）。"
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
        "headline": f"{rating['grade']} 級評級｜{val['zone_label']}・五維體質 {rating['total_score']} 分",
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
    """產出交易日盤前國際大事與台股重點摘要（無 Key 則走內建引擎）。"""
    hud_brief = [
        f"{x['label']}: {x['price']} ({x['change_pct']:+.2f}%)"
        for x in global_hud
        if x.get("price") is not None
    ]
    headlines = [f"[{n['sentiment_label']}] {n['title']} ({n['source']})" for n in news_items[:14]]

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
    AI 智能問答專區核心（優先使用 Groq API → 備援 Gemini → 內建量化問答引擎）：
    - 若提問中有提到台股代碼或名稱，stock_analyses 會帶入完整數據、五維評級與 ML 預測。
    - 嚴格以精算數據為依據，涵蓋未來走勢預測、估價區間與風險提醒。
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
        "你是 QUANTPULSE 台股 AI 量化預測終端的首席分析助理，一律使用繁體中文回覆，語氣專業、清晰、有條理。\n"
        "核心規則：\n"
        "1. 若系統提供了【偵測到的台股精算數據】，所有引用的股價、EPS、現金股利、本益比、估價區間、法人張數、ML 預測價與回測勝率，必須 100% 依照數據，絕對不可編造數字。\n"
        "2. 我們已在你的回覆上方自動顯示「標的鑑定卡片」，你可以直接切入回答使用者的問題（先給結論，再條列數據重點與風險）。\n"
        "3. 當使用者詢問「預測 / 會不會漲 / 未來走勢 / 目標價 / 買點」等問題時，務必明確引用系統的 ML 10日預測區間（目標價、預期漲跌%、樂觀上界／保守下界、5日樣本外方向勝率）以及雙模型估價（便宜／合理／昂貴價），並說明判斷依據與潛在風險。\n"
        "4. 若未提到特定個股，則結合系統提供的【國際指標與盤前新聞】回答大盤趨勢、選股指標、或量化投資概念問題。\n"
        "5. 結尾簡短提醒：以上為量化模型推估與研究資訊，不構成保證獲利之投資買賣建議。"
    )

    context_blocks = []
    if facts_list:
        context_blocks.append(f"【偵測到的台股精算數據】\n{json.dumps(facts_list, ensure_ascii=False)}")
    if market_ctx:
        context_blocks.append(f"【最新大盤與國際情報】\n{json.dumps(market_ctx, ensure_ascii=False)}")

    context_text = "\n\n".join(context_blocks)
    enriched_user = f"{context_text}\n\n【使用者問題】\n{user_message}" if context_text else user_message

    # 只保留最近 6 則對話紀錄避免 token 過高
    safe_history: list[dict[str, str]] = []
    for h in history[-6:]:
        role = h.get("role")
        content = str(h.get("content") or "").strip()
        if role in {"user", "assistant"} and content:
            safe_history.append({"role": role, "content": content[:800]})

    # 1. 優先 Groq API
    groq_messages = [{"role": "system", "content": system_prompt}] + safe_history + [
        {"role": "user", "content": enriched_user}
    ]
    ans = _call_groq_messages(groq_messages, temperature=0.35, max_tokens=1100)
    if ans:
        return {"answer": ans, "provider": f"Groq ({GROQ_MODEL})"}

    # 2. 備援 Gemini API
    gem_prompt = enriched_user
    if safe_history:
        hist_text = "\n".join(f"{'使用者' if m['role']=='user' else 'AI'}: {m['content']}" for m in safe_history)
        gem_prompt = f"【近期對話紀錄】\n{hist_text}\n\n{enriched_user}"
    ans = _call_gemini(gem_prompt, system_prompt=system_prompt, max_tokens=1100)
    if ans:
        return {"answer": ans, "provider": f"Gemini ({GEMINI_MODEL})"}

    # 3. 內建量化問答引擎（無 API Key 或網路暫時異常時的穩定備援）
    lines: list[str] = []
    if stock_analyses:
        lines.append("已為你在上方先整理完整「鑑定標的卡」，以下為系統量化引擎針對你提問的重點分析：\n")
        for a in stock_analyses:
            v = a["valuation"]
            r = a["rating"]
            f = a["financials"]
            fc = a["forecast"]
            chips = a["chips"]
            lines.append(f"### {a['code']} {a['name']}（{r['grade']} 級｜{r['total_score']} 分）")
            lines.append(
                f"- **現價與估價**：目前 {a['close']} 元，落於「{v['zone_label']}」（便宜 {v['cheap_price']} / 合理 {v['fair_price']} / 昂貴 {v['expensive_price']}，較合理價 {v['discount_vs_fair_pct']:+.1f}%）。"
            )
            lines.append(
                f"- **獲利與配息**：近 5 年平均現金股利 {v['avg_cash_dividend_5y']:.2f} 元、平均 EPS {f['avg_eps_5y'] if f['avg_eps_5y'] is not None else 'N/A'} 元，ROE {f'{f['roe']:.1f}%' if f['roe'] is not None else 'N/A'}。"
            )
            if fc.get("available"):
                bt = fc.get("backtest") or {}
                last_pt = fc["forecast"][-1] if fc.get("forecast") else {}
                lines.append(
                    f"- **ML 未來 10 日走勢預測**：偏向「{fc['trend_signal']}」，目標約 **{fc['expected_10d_price']} 元**（{fc['expected_10d_change_pct']:+.2f}%），"
                    f"80% 信心區間 `{last_pt.get('lower', '--')} ～ {last_pt.get('upper', '--')}` 元；近 25 日樣本外 5 日方向勝率 `{bt.get('direction_accuracy_pct', '--')}%`。"
                )
            if chips.get("available"):
                lines.append(
                    f"- **三大法人籌碼**：近 5 日合計 {chips['sum5_total']:+,.0f} 張（外資 {chips['sum5_foreign']:+,.0f} / 投信 {chips['sum5_trust']:+,.0f}）。"
                )
            lines.append("")
    else:
        lines.append("目前為**免 API Key 量化模式**（待你在 Render 設定 `GROQ_API_KEY` 後，即可解鎖自由自然語言深度對話！）。\n")
        if market_briefing:
            sent = market_briefing.get("sentiment") or {}
            ai_b = market_briefing.get("ai_briefing") or {}
            lines.append(f"- **盤前市場情緒**：{sent.get('score', '--')}/100（{sent.get('label', '--')}）")
            if ai_b.get("overview"):
                lines.append(f"- **大盤總覽**：{ai_b['overview']}")
        lines.append("\n你可以直接在提問中加入**台股代碼或公司名稱**（例如：「`幫我預測 2330 台積電 未來走勢`」或「`比較 2330 和 2317`」），系統會立刻先跳出鑑定標的卡並分析！")

    lines.append("\n> 提醒：以上為量化模型推估與研究參考，非保證獲利之投資建議。")
    return {"answer": "\n".join(lines), "provider": "Built-in Quant Engine"}
