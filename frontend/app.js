/* =========================================================================
   QUANTPULSE // 台股 AI 量化分析與預測終端 - Frontend Controller
   純原生 JavaScript + Chart.js
   ========================================================================= */

const PIN_STORAGE_KEY = "qp_pinned_stocks_v1";
const LEGACY_PIN_STORAGE_KEY = "dsp_pinned_stocks_v1";

const state = {
  allowLocalPinSync: false,
  pins: [],
  currentStock: null,
  briefingNews: [],
  activeNewsCategory: "all",
  activeNewsRegion: "all",
  trendingBoards: { hot: [], surge: [], volatile: [], dividend: [] },
  activeTrendingBoard: "hot",
  screenerPreset: "high_yield",
  screenerSortBy: "",
  screenerSortDir: "desc",
  chatHistory: [],
  chatSending: false,
  charts: {
    forecast: null,
    radar: null,
    divEps: null,
    chips: null,
  },
};

const $ = (id) => document.getElementById(id);

function showToast(msg) {
  const box = $("toastContainer");
  const el = document.createElement("div");
  el.className = "toast";
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(() => el.remove(), 3000);
}

function fmtNum(val, digits = 2, suffix = "") {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "--";
  return Number(val).toFixed(digits) + suffix;
}

function fmtLots(volumeShares) {
  if (!volumeShares) return "--";
  const lots = Math.round(Number(volumeShares) / 1000);
  return lots.toLocaleString("zh-TW") + " 張";
}

function chgClass(val) {
  if (val === null || val === undefined) return "";
  if (Number(val) > 0) return "text-up";
  if (Number(val) < 0) return "text-down";
  return "";
}

function fmtChg(change, changePct) {
  if (changePct === null || changePct === undefined) return "--";
  const sign = Number(changePct) > 0 ? "+" : "";
  const arrow = Number(changePct) > 0 ? "▲" : Number(changePct) < 0 ? "▼" : "—";
  if (change !== null && change !== undefined) {
    const cSign = Number(change) > 0 ? "+" : "";
    return `${arrow} ${cSign}${Number(change).toFixed(2)} (${sign}${Number(changePct).toFixed(2)}%)`;
  }
  return `${arrow} ${sign}${Number(changePct).toFixed(2)}%`;
}

/* ==================== 視圖切換 ==================== */
function switchView(viewName) {
  document.querySelectorAll(".view-section").forEach((s) => s.classList.remove("active"));
  const target = $(`view-${viewName}`);
  if (target) target.classList.add("active");

  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === viewName);
  });

  if (viewName === "screener") {
    loadScreener();
  }
  if (viewName === "home") {
    refreshPinnedQuotes();
  }
  window.scrollTo({ top: 0, behavior: "smooth" });
}

/* ==================== 釘選系統（瀏覽器存檔 ＋ 本機專案同步） ==================== */
async function initPins() {
  const rawLocal = localStorage.getItem(PIN_STORAGE_KEY) || localStorage.getItem(LEGACY_PIN_STORAGE_KEY);
  let loaded = null;
  if (rawLocal) {
    try {
      const parsed = JSON.parse(rawLocal);
      if (Array.isArray(parsed)) loaded = parsed;
    } catch {
      loaded = null;
    }
  }

  try {
    const res = await fetch("/api/pins/default");
    const data = await res.json();
    state.allowLocalPinSync = Boolean(data.allow_local_pin_sync);
    $("pinSyncModeNote").textContent = state.allowLocalPinSync
      ? "本機模式：釘選同步存入瀏覽器與 data/pinned_default.json（可直接打包上傳 GitHub）。"
      : "雲端個人存檔模式：釘選自動保存在你的瀏覽器中，亦可匯出 JSON 備份。";

    if (loaded === null) {
      state.pins = data.pins || [];
      localStorage.setItem(PIN_STORAGE_KEY, JSON.stringify(state.pins));
      renderPinnedList();
    } else {
      state.pins = loaded;
      renderPinnedList();
      await refreshPinnedQuotes();
    }
  } catch {
    state.pins = loaded || [];
    renderPinnedList();
  }
}

async function refreshPinnedQuotes() {
  if (!state.pins.length) {
    renderPinnedList();
    return;
  }
  try {
    const res = await fetch("/api/pins/quotes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pins: state.pins }),
    });
    if (res.ok) {
      const data = await res.json();
      if (Array.isArray(data.pins)) {
        state.pins = data.pins;
        localStorage.setItem(PIN_STORAGE_KEY, JSON.stringify(state.pins));
      }
    }
  } catch {
    // 離線時保留本地紀錄
  }
  renderPinnedList();
}

async function persistPins() {
  localStorage.setItem(PIN_STORAGE_KEY, JSON.stringify(state.pins));
  renderPinnedList();
  updatePinButtonState();

  // 資料異常／權重校正提示條
  const warnings = [];
  if (d.yield_warning) warnings.push(`⚠️ ${d.yield_warning}`);
  if (d.valuation && d.valuation.valuation_warning) warnings.push(`⚠️ ${d.valuation.valuation_warning}`);
  if (d.rating && d.rating.data_warning) warnings.push(`ℹ️ ${d.rating.data_warning}`);
  const warnBar = $("appraisalWarningBar");
  if (warnBar) {
    if (warnings.length) {
      warnBar.innerHTML = warnings.map((w) => `<div>${escapeHtml(w)}</div>`).join("");
      warnBar.classList.remove("hidden");
    } else {
      warnBar.classList.add("hidden");
    }
  }

  if (state.allowLocalPinSync) {
    try {
      await fetch("/api/pins/sync", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pins: state.pins }),
      });
    } catch {
      // 忽略背景同步錯誤
    }
  }
}

function isPinned(code) {
  return state.pins.some((p) => p.code === code);
}

async function togglePinStock(stockObj) {
  if (!stockObj || !stockObj.code) return;
  const code = stockObj.code.toUpperCase();
  const idx = state.pins.findIndex((p) => p.code === code);

  if (idx >= 0) {
    state.pins.splice(idx, 1);
    showToast(`已取消釘選 ${code} ${stockObj.name || ""}`);
  } else {
    state.pins.unshift({
      code,
      name: stockObj.name || code,
      market: stockObj.market || "TWSE",
      close: stockObj.close ?? null,
      change: stockObj.change ?? null,
      change_pct: stockObj.change_pct ?? null,
      grade: (stockObj.rating && stockObj.rating.grade) || stockObj.grade || "B",
      is_quick: stockObj.rating ? false : Boolean(stockObj.is_quick ?? true),
      badge_color: (stockObj.rating && stockObj.rating.badge_color) || stockObj.badge_color || "#00f0ff",
      pinned_at: new Date().toISOString(),
    });
    showToast(`📌 已將 ${code} ${stockObj.name || ""} 釘選至首頁左側專區！`);
  }
  await persistPins();
}

function updatePinButtonState() {
  const btn = $("pinStockBtn");
  if (!btn || !state.currentStock) return;
  const pinned = isPinned(state.currentStock.code);
  btn.classList.toggle("pinned", pinned);
  btn.textContent = pinned ? "📌 已釘選（點擊取消）" : "📌 釘選至首頁";
}

function renderPinnedList() {
  const container = $("pinnedList");
  $("pinnedCountBadge").textContent = String(state.pins.length);

  if (!state.pins.length) {
    container.innerHTML = `
      <div class="empty-state">
        尚未釘選任何標的。<br/>
        查詢股票進入分析頁後，點擊右上角 <strong>📌 釘選至首頁</strong> 即可收錄於此！
      </div>
    `;
    return;
  }

  container.innerHTML = state.pins
    .map((p) => {
      const cls = chgClass(p.change_pct);
      const pctStr =
        p.change_pct !== null && p.change_pct !== undefined
          ? `${Number(p.change_pct) > 0 ? "+" : ""}${Number(p.change_pct).toFixed(2)}%`
          : "--";
      const color = p.badge_color || "#00f0ff";
      return `
        <div class="pin-card" data-code="${p.code}">
          <div class="pin-card-top">
            <div class="pin-card-title">
              <span class="pin-code">${p.code}</span>
              <span class="pin-name">${p.name || p.code}</span>
            </div>
            <button class="pin-remove-btn" data-remove="${p.code}" title="取消釘選">×</button>
          </div>
          <div class="pin-card-bottom">
            <div class="pin-price-group">
              <span class="pin-price ${cls}">${fmtNum(p.close)}</span>
              <span class="pin-chg ${cls}">${pctStr}</span>
            </div>
            <span class="grade-badge-wrap">
              <span class="grade-mini" style="color:${color}; border-color:${color};">${p.grade || "B"}</span>
              <span class="grade-kind-label">${p.is_quick === false ? "完整" : "初篩"}</span>
            </span>
          </div>
        </div>
      `;
    })
    .join("");

  container.querySelectorAll(".pin-card").forEach((card) => {
    card.addEventListener("click", (e) => {
      if (e.target.closest(".pin-remove-btn")) return;
      openAppraisal(card.dataset.code);
    });
  });

  container.querySelectorAll(".pin-remove-btn").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const code = btn.dataset.remove;
      const item = state.pins.find((p) => p.code === code);
      if (item) await togglePinStock(item);
    });
  });
}

/* ==================== 系統狀態 & 盤前情報電報 ==================== */
async function loadSystemStatus() {
  try {
    const res = await fetch("/api/status");
    const data = await res.json();
    $("hudSystemStatus").textContent = `TERMINAL ${data.status}`;
    $("hudDbCount").textContent = `TW-DB: ${data.market_stocks_count} 檔`;
    $("hudAiEngine").textContent = `ENGINE: ${data.ai_provider}`;
    if ($("chatProviderBadge")) {
      $("chatProviderBadge").textContent = `ENGINE: ${data.ai_provider}`;
    }
  } catch {
    $("hudSystemStatus").textContent = "OFFLINE";
  }
}

async function loadBriefing(force = false) {
  const btn = $("refreshBriefingBtn");
  if (force && btn) {
    btn.disabled = true;
    btn.textContent = "⟳ 掃描盤前情報中...";
  }
  try {
    const res = await fetch(force ? "/api/briefing/refresh" : "/api/briefing", {
      method: force ? "POST" : "GET",
    });
    const data = await res.json();
    renderGlobalHud(data.global_hud || []);
    renderBriefing(data);
    state.trendingBoards = data.trending_boards || {
      hot: data.trending_stocks || [],
      surge: [],
      volatile: [],
      dividend: [],
    };
    $("trendingUpdated").textContent = `榜單更新：${data.trending_updated_at || data.updated_at || "--"}`;
    renderTrendingWall(state.trendingBoards[state.activeTrendingBoard] || []);
    if (force) showToast("📡 已完成最新盤前國際大事與台股多榜單掃描！");
  } catch (err) {
    $("briefingOverview").textContent = "暫時無法取得盤前電報，請確認網路連線後點擊立即更新。";
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "⟳ 立即更新情報";
    }
  }
}

function renderGlobalHud(items) {
  const track = $("globalHudTrack");
  if (!items.length) {
    track.innerHTML = `<span class="hud-loading">無國際行情資料</span>`;
    return;
  }
  track.innerHTML = items
    .map((x) => {
      const cls = chgClass(x.change_pct);
      const pct =
        x.change_pct !== null && x.change_pct !== undefined
          ? `${x.change_pct > 0 ? "+" : ""}${x.change_pct.toFixed(2)}%`
          : "--";
      return `
        <div class="hud-item">
          <span class="hud-name">${x.label}</span>
          <span class="hud-val">${x.price !== null ? Number(x.price).toLocaleString("en-US") : "--"}</span>
          <span class="${cls}">${pct}</span>
        </div>
      `;
    })
    .join("");
}

function renderBriefing(data) {
  $("briefingUpdated").textContent = `更新：${data.updated_at || "--"}`;
  $("briefingScheduleNote").textContent = data.schedule_note || "";

  const sent = data.sentiment || { score: 50, label: "NEUTRAL", color: "#00f0ff" };
  $("sentimentScore").textContent = `${sent.score}`;
  $("sentimentScore").style.color = sent.color;
  $("sentimentBarFill").style.width = `${sent.score}%`;
  $("sentimentLabel").textContent = sent.label;
  $("sentimentLabel").style.color = sent.color;

  const ai = data.ai_briefing || {};
  $("briefingHeadline").textContent = ai.headline || "盤前情報電報";
  $("briefingProvider").textContent = ai.provider || "Quant Engine";
  $("briefingOverview").textContent = ai.overview || "";
  $("briefingWatchPoints").innerHTML = (ai.watch_points || [])
    .map((pt) => `<li>${pt}</li>`)
    .join("");

  const win = data.news_window;
  if ($("newsWindowBadge") && win) {
    const relaxedTxt = win.relaxed ? "（假期區間內較少，已自動補入近期）" : "";
    $("newsWindowBadge").textContent = `區間：${win.label} [${win.start_str} ～ ${win.end_str}]${relaxedTxt}`;
  }

  state.briefingNews = data.news || [];
  renderFilteredBriefingNews();
  renderBriefingVerification(data.verification);
}

function renderFilteredBriefingNews() {
  const cat = state.activeNewsCategory || "all";
  const reg = state.activeNewsRegion || "all";
  const filtered = state.briefingNews.filter((n) => {
    const okCat = cat === "all" || n.category === cat;
    const okReg = reg === "all" || n.region === reg;
    return okCat && okReg;
  });
  renderNewsCards($("briefingNewsList"), filtered);
}

function renderBriefingVerification(v) {
  const tbody = $("verifyTableBody");
  if (!tbody) return;
  if (!v) {
    tbody.innerHTML = `<tr><td colspan="7" class="empty-state">尚無驗證紀錄。</td></tr>`;
    return;
  }
  $("verifyWinRate").textContent =
    v.win_rate_pct !== null && v.win_rate_pct !== undefined
      ? `方向命中率：${v.win_rate_pct}%`
      : "命中率：待累積收盤";
  $("verifyCounts").textContent = `已驗證 ${v.verified_count || 0} 筆（命中 ${v.hit_count || 0} / 失準 ${v.miss_count || 0}）｜待收盤 ${v.pending_count || 0} 筆`;
  if ($("verifyRuleNote") && v.rule_note) {
    $("verifyRuleNote").textContent = v.rule_note;
  }

  const rows = v.records || [];
  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="7" class="empty-state">尚無歷史紀錄，系統將自今日起自動累積每日驗證結果。</td></tr>`;
    return;
  }

  tbody.innerHTML = rows
    .map((r) => {
      const pCls = r.predicted_dir === "bullish" ? "text-up" : r.predicted_dir === "bearish" ? "text-down" : "text-cyan";
      const chgCls = chgClass(r.actual_change_pct);
      const actualCloseStr = r.actual_close !== null && r.actual_close !== undefined ? Number(r.actual_close).toLocaleString("en-US") : "--";
      const actualChgStr =
        r.actual_change_pct !== null && r.actual_change_pct !== undefined
          ? `${r.actual_change_pct > 0 ? "+" : ""}${r.actual_change_pct.toFixed(2)}%`
          : "待收盤";
      let badgeHtml = `<span class="verify-badge verify-pending">⏳ 待收盤</span>`;
      if (r.result === "HIT") badgeHtml = `<span class="verify-badge verify-hit">✅ 命中</span>`;
      else if (r.result === "MISS") badgeHtml = `<span class="verify-badge verify-miss">❌ 失準</span>`;

      return `
        <tr>
          <td class="mono-dim">${escapeHtml(r.date)}</td>
          <td class="center" style="font-family:var(--font-mono);font-weight:700;">${r.sentiment_score}</td>
          <td class="center ${pCls}" style="font-weight:700;">${escapeHtml(r.predicted_label)}</td>
          <td class="num">${actualCloseStr}</td>
          <td class="num ${chgCls}">${actualChgStr}</td>
          <td class="center">${badgeHtml}</td>
          <td class="center mono-dim">${escapeHtml(r.recorded_at || "--")}</td>
        </tr>
      `;
    })
    .join("");
}

async function refreshTrendingLive() {
  const btn = $("refreshTrendingBtn");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "⟳ 即時更新報價中...";
  }
  try {
    const res = await fetch("/api/trending/refresh", { method: "POST" });
    if (!res.ok) throw new Error("更新失敗");
    const data = await res.json();
    state.trendingBoards = data.trending_boards || state.trendingBoards;
    $("trendingUpdated").textContent = `榜單更新：${data.updated_at || "--"}`;
    renderTrendingWall(state.trendingBoards[state.activeTrendingBoard] || []);
    showToast("⚡ 已即時刷新全市場報價與四大榜單（0 API 消耗）！");
  } catch {
    showToast("⚠️ 榜單即時刷新失敗，請稍後再試。");
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "⟳ 即時刷新榜單";
    }
  }
}

function renderNewsCards(container, newsList) {
  if (!newsList.length) {
    container.innerHTML = `<div class="empty-state">目前此分類暫無新聞線索。</div>`;
    return;
  }
  container.innerHTML = newsList
    .map(
      (n) => `
      <a class="news-item" href="${n.link || "#"}" target="_blank" rel="noopener noreferrer">
        <div class="news-title">${n.category_label ? `<span class="cat-tag">${n.category_label}</span>` : ""}${n.title}</div>
        <div class="news-meta">
          <span>${n.source || "財經電報"} · ${n.published || ""}</span>
          <span class="news-tags-right">
            ${n.region_label ? `<span class="region-tag region-${n.region || "tw"}">${n.region === "us" ? "🇺🇸" : n.region === "both" ? "🌐" : "🇹🇼"} ${n.region_label}</span>` : ""}
            <span class="sent-tag sent-${n.sentiment || "neutral"}">${n.sentiment_label || "中性"}</span>
          </span>
        </div>
      </a>
    `
    )
    .join("");
}

function renderTrendingWall(stocks) {
  const grid = $("trendingGrid");
  if (!stocks.length) {
    grid.innerHTML = `<div class="empty-state">尚未同步台股行情底表，請點擊上方更新情報。</div>`;
    return;
  }
  grid.innerHTML = stocks
    .map((s) => {
      const cls = chgClass(s.change_pct);
      const pct =
        s.change_pct !== null && s.change_pct !== undefined
          ? `${s.change_pct > 0 ? "+" : ""}${s.change_pct.toFixed(2)}%`
          : "--";
      const color = s.badge_color || "#00f0ff";
      return `
        <div class="trend-card" data-code="${s.code}">
          <div class="trend-top">
            <div>
              <div class="trend-rank">HOT #0${s.rank} · 熱度 ${s.heat_score}</div>
              <div class="trend-code-name"><span>${s.code}</span>${s.name}</div>
            </div>
            <span class="grade-badge-wrap">
              <span class="grade-mini" style="color:${color}; border-color:${color};">${s.grade}</span>
              <span class="grade-kind-label">初篩</span>
            </span>
          </div>
          <div class="trend-price-line">
            <span class="trend-price ${cls}">${fmtNum(s.close)}</span>
            <span class="${cls}">${pct}</span>
          </div>
          <div class="trend-metrics">
            <span>殖利率 ${fmtNum(s.dividend_yield, 1, "%")}</span>
            <span>P/E ${fmtNum(s.pe, 1)}</span>
          </div>
          <div class="trend-reason">
            <span>▸ ${s.hot_reason}</span>
            <span>點擊鑑定 →</span>
          </div>
        </div>
      `;
    })
    .join("");

  grid.querySelectorAll(".trend-card").forEach((card) => {
    card.addEventListener("click", () => openAppraisal(card.dataset.code));
  });
}

/* ==================== 標的掃描輸入框（自動補全） ==================== */
let searchDebounce = null;

function setupScannerSearch() {
  const input = $("stockSearchInput");
  const dropdown = $("searchDropdown");
  const submitBtn = $("scanSubmitBtn");

  const runSubmit = async () => {
    const raw = input.value.trim();
    if (!raw) {
      showToast("請輸入台股代碼或公司名稱（例如 2330 或 台積電）");
      return;
    }
    dropdown.classList.add("hidden");
    // 若使用者輸入的是純代碼直接鑑定；若輸入中文則先查第一筆最符合的代碼
    if (/^(00\d{2,4}[A-Za-z]?|[1-9]\d{3})$/.test(raw)) {
      openAppraisal(raw.toUpperCase());
      return;
    }
    try {
      const res = await fetch(`/api/search?q=${encodeURIComponent(raw)}&limit=5`);
      const data = await res.json();
      if (data.results && data.results.length > 0) {
        openAppraisal(data.results[0].code);
      } else {
        openAppraisal(raw.toUpperCase());
      }
    } catch {
      openAppraisal(raw.toUpperCase());
    }
  };

  submitBtn.addEventListener("click", runSubmit);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      runSubmit();
    }
  });

  input.addEventListener("input", () => {
    const q = input.value.trim();
    clearTimeout(searchDebounce);
    if (!q) {
      dropdown.classList.add("hidden");
      return;
    }
    searchDebounce = setTimeout(async () => {
      try {
        const res = await fetch(`/api/search?q=${encodeURIComponent(q)}&limit=8`);
        const data = await res.json();
        const list = data.results || [];
        if (!list.length) {
          dropdown.classList.add("hidden");
          return;
        }
        dropdown.innerHTML = list
          .map((item) => {
            const cls = chgClass(item.change_pct);
            return `
              <div class="search-option" data-code="${item.code}">
                <div class="search-option-left">
                  <span class="search-code">${item.code}</span>
                  <span class="search-name">${item.name}</span>
                  <span class="mono-dim">${item.market}</span>
                </div>
                <span class="search-price ${cls}">${fmtNum(item.close)}</span>
              </div>
            `;
          })
          .join("");
        dropdown.classList.remove("hidden");

        dropdown.querySelectorAll(".search-option").forEach((opt) => {
          opt.addEventListener("click", () => {
            input.value = opt.dataset.code;
            dropdown.classList.add("hidden");
            openAppraisal(opt.dataset.code);
          });
        });
      } catch {
        dropdown.classList.add("hidden");
      }
    }, 180);
  });

  document.addEventListener("click", (e) => {
    if (!e.target.closest(".scanner-box")) {
      dropdown.classList.add("hidden");
    }
  });
}

/* ==================== VIEW 2: 個股深度鑑定頁 ==================== */
async function openAppraisal(code, forceRefresh = false) {
  const cleanCode = String(code || "").trim().toUpperCase();
  if (!cleanCode) return;

  switchView("appraisal");
  $("appraisalLoader").classList.remove("hidden");
  $("appraisalContent").classList.add("hidden");
  $("loaderTitle").textContent = `正在啟動量化光譜鑑定：${cleanCode} ...`;

  try {
    const url = `/api/stock/${encodeURIComponent(cleanCode)}${forceRefresh ? "?refresh=true" : ""}`;
    const res = await fetch(url);
    if (!res.ok) {
      const errBody = await res.json().catch(() => ({}));
      throw new Error(errBody.detail || `找不到股票 ${cleanCode}`);
    }
    const data = await res.json();
    state.currentStock = data;
    renderAppraisalPage(data);

    // 若這支股票已被釘選，同步更新其最新等級與報價
    const pinnedIdx = state.pins.findIndex((p) => p.code === data.code);
    if (pinnedIdx >= 0) {
      state.pins[pinnedIdx].grade = data.rating.grade;
      state.pins[pinnedIdx].is_quick = false;
      state.pins[pinnedIdx].badge_color = data.rating.badge_color;
      state.pins[pinnedIdx].close = data.close;
      state.pins[pinnedIdx].change = data.change;
      state.pins[pinnedIdx].change_pct = data.change_pct;
      await persistPins();
    }
  } catch (err) {
    showToast(`⚠️ ${err.message}`);
    switchView("home");
  } finally {
    $("appraisalLoader").classList.add("hidden");
  }
}

function renderAppraisalPage(d) {
  $("appraisalContent").classList.remove("hidden");
  $("appraisalCacheTag").textContent = d.from_cache
    ? "● 命中本地快取（0 API 消耗）"
    : "● 即時深度光譜鑑定完成";

  updatePinButtonState();

  // 資料異常／權重校正提示條
  const warnings = [];
  if (d.yield_warning) warnings.push(`⚠️ ${d.yield_warning}`);
  if (d.valuation && d.valuation.valuation_warning) warnings.push(`⚠️ ${d.valuation.valuation_warning}`);
  if (d.rating && d.rating.data_warning) warnings.push(`ℹ️ ${d.rating.data_warning}`);
  const warnBar = $("appraisalWarningBar");
  if (warnBar) {
    if (warnings.length) {
      warnBar.innerHTML = warnings.map((w) => `<div>${escapeHtml(w)}</div>`).join("");
      warnBar.classList.remove("hidden");
    } else {
      warnBar.classList.add("hidden");
    }
  }

  // HERO 左側
  $("apCode").textContent = d.code;
  $("apMarket").textContent = d.market;
  $("apSector").textContent = d.financials.sector || "台灣證券";
  $("apName").textContent = d.name;

  const cls = chgClass(d.change_pct);
  $("apPrice").textContent = fmtNum(d.close);
  $("apPrice").className = `hero-price ${cls}`;
  $("apChange").textContent = fmtChg(d.change, d.change_pct);
  $("apChange").className = `hero-change ${cls}`;
  $("apVolume").textContent = `成交量：${fmtLots(d.volume)}`;
  $("apTime").textContent = `鑑定時間：${d.analyzed_at}`;

  // 雙模型估價光條
  const v = d.valuation;
  $("apValZoneBadge").textContent = v.zone_label;
  $("apValZoneBadge").style.color = v.zone_color;
  $("apValPointer").style.left = `${v.bar_position_pct}%`;
  $("apCheap").textContent = fmtNum(v.cheap_price);
  $("apFair").textContent = fmtNum(v.fair_price);
  $("apExp").textContent = fmtNum(v.expensive_price);
  $("apDiscount").textContent = `${v.discount_vs_fair_pct > 0 ? "+" : ""}${v.discount_vs_fair_pct}%`;
  $("apDiscount").className = v.discount_vs_fair_pct <= 0 ? "text-down" : "text-up";
  $("apValMethod").textContent = `估價公式：${v.method}`;
  $("apValVerdict").textContent = v.verdict;

  // 大印章
  const r = d.rating;
  $("apGradeLetter").textContent = r.grade;
  $("apGradeLetter").style.color = r.badge_color;
  $("apTotalScore").textContent = `${r.total_score} / 100`;
  $("apGradeStamp").style.borderColor = r.badge_color;
  $("apRankTitle").textContent = r.rank_title;

  // 6 格 KPI
  $("kpiAvgDiv").textContent = `${fmtNum(v.avg_cash_dividend_5y)} 元`;
  $("kpiDivYears").textContent = `近 5 年連續配息 ${v.consecutive_div_years} 年`;

  $("kpiAvgEps").textContent = d.financials.avg_eps_5y !== null ? `${fmtNum(d.financials.avg_eps_5y)} 元` : "N/A";
  $("kpiLatestEps").textContent =
    d.financials.latest_eps !== null ? `最近年度 EPS：${fmtNum(d.financials.latest_eps)} 元` : "ETF 或無財報資料";

  $("kpiYield").textContent = d.dividend_yield !== null ? `${fmtNum(d.dividend_yield)}%` : "N/A";
  $("kpiYield5y").textContent = `5年均息推算：${fmtNum(r.avg_yield_5y)}%`;

  $("kpiPePb").textContent = `${fmtNum(d.pe, 1)} / ${fmtNum(d.pb, 2)}`;

  $("kpiRoe").textContent = d.financials.roe !== null ? `${fmtNum(d.financials.roe, 1)}%` : "N/A";
  const gmTxt = d.financials.gross_margin !== null ? `毛利率 ${fmtNum(d.financials.gross_margin, 1)}%` : "毛利率 N/A";
  const yoyTxt = d.financials.revenue_yoy !== null ? `｜營收YoY ${d.financials.revenue_yoy > 0 ? "+" : ""}${d.financials.revenue_yoy}%` : "";
  $("kpiGrossMargin").textContent = gmTxt + yoyTxt;

  const t = d.technicals;
  $("kpiRsi").textContent = t.rsi14 !== null ? `RSI ${fmtNum(t.rsi14, 1)}` : "N/A";
  $("kpiMaStatus").textContent = `月線 ${t.above_ma20 ? "站上 ✓" : "下方 ✕"} ｜ 季線 ${t.above_ma60 ? "站上 ✓" : "下方 ✕"}`;

  // AI 總評
  const ai = d.ai_report || {};
  $("aiHeadline").textContent = ai.headline || "AI 量化分析師綜合評語";
  $("aiProviderBadge").textContent = ai.provider || "Quant Engine";
  $("aiSummary").textContent = ai.summary || "";
  $("aiHighlights").innerHTML = (ai.highlights || []).map((x) => `<li>▸ ${x}</li>`).join("");
  $("aiRisks").innerHTML = (ai.risks || []).map((x) => `<li>▸ ${x}</li>`).join("");
  $("aiStance").textContent = ai.action_stance || "";

  // 五維拆解條
  $("dimensionBreakdown").innerHTML = r.dimensions
    .map(
      (dim) => `
      <div class="dim-row">
        <span>${dim.label}</span>
        <div class="dim-bar-bg"><div class="dim-bar-fill" style="width:${dim.score}%"></div></div>
        <strong class="text-cyan" style="text-align:right;font-family:var(--font-mono)">${dim.score}</strong>
        <div class="dim-detail-tip">${dim.detail}</div>
      </div>
    `
    )
    .join("");

  // 繪製四張 Chart.js 圖表
  renderForecastChart(d.forecast);
  renderRadarChart(r.dimensions);
  renderDivEpsChart(d.dividends_5y, d.financials.eps_5y || []);
  renderChipsChart(d.chips);

  // 個股新聞
  renderNewsCards($("stockNewsList"), d.news || []);
}

/* ==================== Chart.js 圖表繪製 ==================== */
function destroyChart(key) {
  if (state.charts[key]) {
    state.charts[key].destroy();
    state.charts[key] = null;
  }
}

function renderForecastChart(fc) {
  destroyChart("forecast");
  const ctx = $("forecastChart").getContext("2d");

  if (!fc || !fc.available) {
    $("mlTrendBadge").textContent = "歷史樣本不足";
    $("mlAccBadge").textContent = "回測：--";
    $("mlTargetText").textContent = fc?.reason || "無法計算 ML 預測";
    $("mlDisclaimer").textContent = "";
    return;
  }

  $("mlTrendBadge").textContent = `${fc.trend_signal} (${fc.expected_10d_change_pct > 0 ? "+" : ""}${fc.expected_10d_change_pct}%)`;
  $("mlTrendBadge").style.color = fc.trend_color;
  $("mlTrendBadge").style.borderColor = fc.trend_color;

  const bt = fc.backtest || {};
  $("mlAccBadge").textContent = `5日樣本外方向勝率：${bt.direction_accuracy_pct ?? "--"}%（MAE ${bt.mae_pct ?? "--"}%）`;
  $("mlTargetText").textContent = `${fc.model_name}｜未來 ${fc.horizon_days} 個交易日預期目標價：${fc.expected_10d_price} 元`;
  $("mlDisclaimer").textContent = fc.disclaimer || "";

  const hist = fc.history || [];
  const fut = fc.forecast || [];

  const labels = [...hist.map((x) => x.date.slice(5)), ...fut.map((x) => x.date.slice(5))];
  const histClose = [...hist.map((x) => x.close), ...fut.map(() => null)];
  const histMa20 = [...hist.map((x) => x.ma20), ...fut.map(() => null)];

  const lastHistVal = hist.length ? hist[hist.length - 1].close : null;
  const padNulls = hist.slice(0, -1).map(() => null);

  const predLine = [...padNulls, lastHistVal, ...fut.map((x) => x.predicted)];
  const upperLine = [...padNulls, lastHistVal, ...fut.map((x) => x.upper)];
  const lowerLine = [...padNulls, lastHistVal, ...fut.map((x) => x.lower)];

  state.charts.forecast = new Chart(ctx, {
    type: "line",
    data: {
      labels,
      datasets: [
        {
          label: "歷史收盤價",
          data: histClose,
          borderColor: "#e6f1ff",
          borderWidth: 2,
          pointRadius: 0,
          tension: 0.15,
        },
        {
          label: "月線 20MA",
          data: histMa20,
          borderColor: "rgba(255, 184, 0, 0.7)",
          borderWidth: 1.4,
          borderDash: [4, 4],
          pointRadius: 0,
          tension: 0.2,
        },
        {
          label: "ML 預測區間上限",
          data: upperLine,
          borderColor: "rgba(0, 240, 255, 0.35)",
          backgroundColor: "rgba(0, 240, 255, 0.12)",
          borderWidth: 1,
          pointRadius: 0,
          fill: "+1",
          tension: 0.25,
        },
        {
          label: "ML 預測區間下限",
          data: lowerLine,
          borderColor: "rgba(0, 240, 255, 0.35)",
          borderWidth: 1,
          pointRadius: 0,
          fill: false,
          tension: 0.25,
        },
        {
          label: "ML 10日預測走勢",
          data: predLine,
          borderColor: "#00f0ff",
          borderWidth: 2.6,
          borderDash: [6, 3],
          pointRadius: 2.5,
          pointBackgroundColor: "#00f0ff",
          tension: 0.25,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: {
          labels: { color: "#9bb0cc", font: { family: "JetBrains Mono", size: 11 } },
        },
      },
      scales: {
        x: {
          ticks: { color: "#6f84a3", maxTicksLimit: 12, font: { family: "JetBrains Mono", size: 10 } },
          grid: { color: "rgba(0, 240, 255, 0.06)" },
        },
        y: {
          ticks: { color: "#8ba1bf", font: { family: "JetBrains Mono", size: 11 } },
          grid: { color: "rgba(0, 240, 255, 0.08)" },
        },
      },
    },
  });
}

function renderRadarChart(dimensions) {
  destroyChart("radar");
  const ctx = $("radarChart").getContext("2d");

  state.charts.radar = new Chart(ctx, {
    type: "radar",
    data: {
      labels: dimensions.map((d) => d.label),
      datasets: [
        {
          label: "五維體質評分",
          data: dimensions.map((d) => d.score),
          backgroundColor: "rgba(0, 240, 255, 0.2)",
          borderColor: "#00f0ff",
          borderWidth: 2,
          pointBackgroundColor: "#ffb800",
          pointBorderColor: "#060911",
          pointRadius: 4,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { display: false } },
      scales: {
        r: {
          min: 0,
          max: 100,
          ticks: { stepSize: 25, color: "#6f84a3", backdropColor: "transparent", font: { size: 10 } },
          grid: { color: "rgba(0, 240, 255, 0.16)" },
          angleLines: { color: "rgba(0, 240, 255, 0.16)" },
          pointLabels: { color: "#e6f1ff", font: { family: "Noto Sans TC", size: 12, weight: "700" } },
        },
      },
    },
  });
}

function renderDivEpsChart(dividends5y, eps5y) {
  destroyChart("divEps");
  const ctx = $("divEpsChart").getContext("2d");

  const yearSet = new Set([
    ...dividends5y.map((x) => x.year),
    ...eps5y.map((x) => x.year),
  ]);
  const years = Array.from(yearSet).sort((a, b) => a - b).slice(-5);

  const divMap = Object.fromEntries(dividends5y.map((x) => [x.year, x.cash_dividend]));
  const epsMap = Object.fromEntries(eps5y.map((x) => [x.year, x.eps]));

  state.charts.divEps = new Chart(ctx, {
    type: "bar",
    data: {
      labels: years.map(String),
      datasets: [
        {
          type: "bar",
          label: "現金股利 (元)",
          data: years.map((y) => divMap[y] ?? 0),
          backgroundColor: "rgba(255, 184, 0, 0.72)",
          borderColor: "#ffb800",
          borderWidth: 1,
          yAxisID: "y",
        },
        {
          type: "line",
          label: "年度 EPS (元)",
          data: years.map((y) => (epsMap[y] !== undefined ? epsMap[y] : null)),
          borderColor: "#00f0ff",
          backgroundColor: "#00f0ff",
          borderWidth: 2.5,
          pointRadius: 4,
          tension: 0.2,
          yAxisID: "y1",
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { labels: { color: "#9bb0cc", font: { size: 11 } } },
      },
      scales: {
        x: {
          ticks: { color: "#8ba1bf", font: { family: "JetBrains Mono" } },
          grid: { color: "rgba(0, 240, 255, 0.06)" },
        },
        y: {
          position: "left",
          title: { display: true, text: "股利 (元)", color: "#ffb800" },
          ticks: { color: "#ffb800", font: { family: "JetBrains Mono" } },
          grid: { color: "rgba(0, 240, 255, 0.07)" },
        },
        y1: {
          position: "right",
          title: { display: true, text: "EPS (元)", color: "#00f0ff" },
          ticks: { color: "#00f0ff", font: { family: "JetBrains Mono" } },
          grid: { drawOnChartArea: false },
        },
      },
    },
  });
}

function renderChipsChart(chips) {
  destroyChart("chips");
  const ctx = $("chipsChart").getContext("2d");

  if (!chips || !chips.available || !chips.series.length) {
    $("chipsSummaryBadge").textContent = "近期無三大法人買賣超資料";
    return;
  }

  $("chipsSummaryBadge").textContent = `近5日合計 ${chips.sum5_total > 0 ? "+" : ""}${chips.sum5_total.toLocaleString("zh-TW")} 張`;
  $("chipsSummaryBadge").style.color = chips.sum5_total >= 0 ? "#ff3b5c" : "#00e676";

  const labels = chips.series.map((x) => x.date.slice(5));
  state.charts.chips = new Chart(ctx, {
    type: "bar",
    data: {
      labels,
      datasets: [
        {
          label: "外資",
          data: chips.series.map((x) => x.foreign),
          backgroundColor: "rgba(0, 240, 255, 0.72)",
        },
        {
          label: "投信",
          data: chips.series.map((x) => x.trust),
          backgroundColor: "rgba(255, 184, 0, 0.8)",
        },
        {
          label: "自營商",
          data: chips.series.map((x) => x.dealer),
          backgroundColor: "rgba(255, 59, 92, 0.72)",
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { labels: { color: "#9bb0cc", font: { size: 11 } } },
      },
      scales: {
        x: {
          stacked: true,
          ticks: { color: "#8ba1bf", font: { family: "JetBrains Mono", size: 10 } },
          grid: { color: "rgba(0, 240, 255, 0.06)" },
        },
        y: {
          stacked: true,
          ticks: { color: "#8ba1bf", font: { family: "JetBrains Mono", size: 11 } },
          grid: { color: "rgba(0, 240, 255, 0.08)" },
        },
      },
    },
  });
}

/* ==================== VIEW 3: 全市場淘金篩選器排行榜 ==================== */
async function loadScreener() {
  const tbody = $("screenerTableBody");
  tbody.innerHTML = `<tr><td colspan="11" class="empty-state">正在掃描全市場 1,800+ 檔股票...</td></tr>`;

  const params = new URLSearchParams();
  params.set("preset", state.screenerPreset);
  params.set("market", $("fltMarket").value);
  if ($("fltMinYield").value) params.set("min_yield", $("fltMinYield").value);
  if ($("fltMaxPe").value) params.set("max_pe", $("fltMaxPe").value);
  if ($("fltMaxPb").value) params.set("max_pb", $("fltMaxPb").value);
  if ($("fltMaxPrice").value) params.set("max_price", $("fltMaxPrice").value);
  if ($("fltKeyword").value.trim()) params.set("keyword", $("fltKeyword").value.trim());
  if (state.screenerSortBy) params.set("sort_by", state.screenerSortBy);
  params.set("sort_dir", state.screenerSortDir);
  params.set("limit", "100");

  try {
    const res = await fetch(`/api/screener?${params.toString()}`);
    const data = await res.json();
    $("screenerMatchedCount").textContent = `符合：${data.total_matched} 檔（顯示前 ${data.items.length} 筆）`;

    if (!data.items.length) {
      tbody.innerHTML = `<tr><td colspan="11" class="empty-state">沒有符合目前篩選條件的股票，請放寬條件再試。</td></tr>`;
      return;
    }

    tbody.innerHTML = data.items
      .map((s, idx) => {
        const cls = chgClass(s.change_pct);
        const pct =
          s.change_pct !== null && s.change_pct !== undefined
            ? `${s.change_pct > 0 ? "+" : ""}${s.change_pct.toFixed(2)}%`
            : "--";
        const pinned = isPinned(s.code);
        const color = s.badge_color || "#00f0ff";
        return `
          <tr>
            <td class="mono-dim">${idx + 1}</td>
            <td>
              <span class="table-stock-link" data-open="${s.code}">
                <strong>${s.code}</strong>
                <span>${s.name}</span>
              </span>
            </td>
            <td class="mono-dim">${s.market}</td>
            <td class="num ${cls}">${fmtNum(s.close)}</td>
            <td class="num ${cls}">${pct}</td>
            <td class="num text-amber">${fmtNum(s.dividend_yield, 2, "%")}</td>
            <td class="num">${fmtNum(s.pe, 1)}</td>
            <td class="num">${fmtNum(s.pb, 2)}</td>
            <td class="num">${fmtLots(s.volume)}</td>
            <td class="center">
              <span class="grade-badge-wrap">
                <span class="grade-mini" style="display:inline-grid;color:${color};border-color:${color};">${s.grade}</span>
                <span class="grade-kind-label">初篩</span>
              </span>
            </td>
            <td class="center">
              <button class="btn-mini" data-open="${s.code}">鑑定</button>
              <button class="btn-mini ${pinned ? "text-amber" : ""}" data-pin='${JSON.stringify({
                code: s.code,
                name: s.name,
                market: s.market,
                close: s.close,
                change: s.change,
                change_pct: s.change_pct,
                grade: s.grade,
                badge_color: s.badge_color,
              }).replace(/'/g, "&apos;")}'>${pinned ? "📌" : "＋釘選"}</button>
            </td>
          </tr>
        `;
      })
      .join("");

    tbody.querySelectorAll("[data-open]").forEach((el) => {
      el.addEventListener("click", () => openAppraisal(el.dataset.open));
    });
    tbody.querySelectorAll("[data-pin]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const obj = JSON.parse(btn.dataset.pin);
        await togglePinStock(obj);
        const nowPinned = isPinned(obj.code);
        btn.textContent = nowPinned ? "📌" : "＋釘選";
        btn.classList.toggle("text-amber", nowPinned);
      });
    });
  } catch {
    tbody.innerHTML = `<tr><td colspan="11" class="empty-state">全市場資料讀取失敗，請稍後重試。</td></tr>`;
  }
}

/* ==================== VIEW 4: AI 智能問答專區（Groq + 先顯示鑑定標的卡） ==================== */
function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function renderSafeMarkdown(md) {
  const lines = escapeHtml(md || "").split("\n");
  const out = [];
  let inList = false;

  const fmtInline = (s) =>
    s
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/`([^`]+)`/g, "<code>$1</code>");

  for (const raw of lines) {
    const line = raw.trimEnd();
    if (!line.trim()) {
      if (inList) {
        out.push("</ul>");
        inList = false;
      }
      continue;
    }
    if (line.startsWith("### ")) {
      if (inList) { out.push("</ul>"); inList = false; }
      out.push(`<h3>${fmtInline(line.slice(4))}</h3>`);
    } else if (line.startsWith("#### ") || line.startsWith("## ")) {
      if (inList) { out.push("</ul>"); inList = false; }
      out.push(`<h4>${fmtInline(line.replace(/^#{2,4}\s+/, ""))}</h4>`);
    } else if (line.startsWith("&gt; ")) {
      if (inList) { out.push("</ul>"); inList = false; }
      out.push(`<blockquote>${fmtInline(line.slice(5))}</blockquote>`);
    } else if (/^[-*•]\s+/.test(line.trim())) {
      if (!inList) { out.push("<ul>"); inList = true; }
      out.push(`<li>${fmtInline(line.trim().replace(/^[-*•]\s+/, ""))}</li>`);
    } else {
      if (inList) { out.push("</ul>"); inList = false; }
      out.push(`<p>${fmtInline(line)}</p>`);
    }
  }
  if (inList) out.push("</ul>");
  return out.join("");
}

function buildChatTargetCardHtml(t) {
  const cls = chgClass(t.change_pct);
  const pct =
    t.change_pct !== null && t.change_pct !== undefined
      ? `${Number(t.change_pct) > 0 ? "+" : ""}${Number(t.change_pct).toFixed(2)}%`
      : "--";
  const pinned = isPinned(t.code);
  const fcHtml = t.forecast_available
    ? `<strong style="color:${t.trend_color || "#00f0ff"}">${escapeHtml(t.trend_signal)}</strong> ・ 10日目標 <strong>${fmtNum(t.expected_10d_price)}</strong> (${t.expected_10d_change_pct > 0 ? "+" : ""}${t.expected_10d_change_pct}%) ｜ 區間 ${fmtNum(t.range_low)}～${fmtNum(t.range_high)} ｜ 勝率 ${fmtNum(t.direction_accuracy_pct, 1, "%")}`
    : "歷史樣本不足，暫無 10 日 ML 預測";

  const pinPayload = JSON.stringify({
    code: t.code,
    name: t.name,
    market: t.market,
    close: t.close,
    change: t.change,
    change_pct: t.change_pct,
    grade: t.grade,
    badge_color: t.badge_color,
  }).replace(/'/g, "&apos;");

  return `
    <div class="chat-target-card">
      <div class="ctc-head">
        <div>
          <div class="ctc-code-line">
            <span class="ctc-code">${escapeHtml(t.code)}</span>
            <span class="ctc-name">${escapeHtml(t.name)}</span>
            <span class="market-badge">${escapeHtml(t.market)}</span>
            <span class="val-zone-badge" style="color:${t.zone_color};font-size:11px;padding:1px 6px;">${escapeHtml(t.zone_label)}</span>
          </div>
          <div class="ctc-price-line">
            <span class="ctc-price ${cls}">${fmtNum(t.close)}</span>
            <span class="${cls}">${pct}</span>
          </div>
        </div>
        <span class="grade-mini" style="width:36px;height:36px;font-size:16px;color:${t.badge_color};border-color:${t.badge_color};">${escapeHtml(t.grade)}</span>
      </div>
      <div class="ctc-grid">
        <div><span>評級總分</span><strong>${fmtNum(t.total_score, 1)} / 100</strong></div>
        <div><span>便宜 / 合理價</span><strong>${fmtNum(t.cheap_price)} / ${fmtNum(t.fair_price)}</strong></div>
        <div><span>昂貴價 / 較合理</span><strong>${fmtNum(t.expensive_price)} (${t.discount_vs_fair_pct > 0 ? "+" : ""}${t.discount_vs_fair_pct}%)</strong></div>
        <div><span>5年均股利</span><strong class="text-amber">${fmtNum(t.avg_cash_dividend_5y)} 元</strong></div>
        <div><span>5年均 EPS</span><strong class="text-cyan">${t.avg_eps_5y !== null ? fmtNum(t.avg_eps_5y) + " 元" : "N/A"}</strong></div>
        <div><span>殖利率 / P/E</span><strong>${fmtNum(t.dividend_yield, 1, "%")} / ${fmtNum(t.pe, 1)}</strong></div>
      </div>
      <div class="ctc-forecast-line">
        🤖 ML 預測：${fcHtml}
      </div>
      <div class="ctc-actions">
        <button class="btn-mini ${pinned ? "text-amber" : ""}" data-chat-pin='${pinPayload}'>${pinned ? "📌 已釘選" : "＋釘選"}</button>
        <button class="btn-cyber btn-cyan" style="padding:4px 10px;font-size:12px;" data-chat-open="${escapeHtml(t.code)}">📊 查看完整鑑定頁 →</button>
      </div>
    </div>
  `;
}

function appendChatMessage(role, content, options = {}) {
  const box = $("chatMessages");
  const msg = document.createElement("div");
  msg.className = `chat-msg ${role}`;

  if (role === "user") {
    msg.innerHTML = `
      <div class="chat-msg-meta">
        <span class="chat-role">YOU</span>
        <span class="mono-dim">${new Date().toLocaleTimeString("zh-TW", { hour12: false })}</span>
      </div>
      <div class="chat-bubble">${escapeHtml(content).replace(/\n/g, "<br/>")}</div>
    `;
  } else {
    const traceHtml =
      options.trace && options.trace.length
        ? `<div class="chat-trace">${options.trace.map((l) => `<div>${escapeHtml(l)}</div>`).join("")}</div>`
        : "";
    const targetsHtml =
      options.targets && options.targets.length
        ? `<div class="chat-target-cards">${options.targets.map(buildChatTargetCardHtml).join("")}</div>`
        : "";

    msg.innerHTML = `
      <div class="chat-msg-meta">
        <span class="chat-role">QUANTPULSE AI</span>
        <span class="provider-pill">${escapeHtml(options.provider || "Quant Engine")}</span>
      </div>
      ${traceHtml}
      ${targetsHtml}
      <div class="chat-bubble">${renderSafeMarkdown(content)}</div>
    `;

    msg.querySelectorAll("[data-chat-open]").forEach((btn) => {
      btn.addEventListener("click", () => openAppraisal(btn.dataset.chatOpen));
    });
    msg.querySelectorAll("[data-chat-pin]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const obj = JSON.parse(btn.dataset.chatPin);
        await togglePinStock(obj);
        const nowPinned = isPinned(obj.code);
        btn.textContent = nowPinned ? "📌 已釘選" : "＋釘選";
        btn.classList.toggle("text-amber", nowPinned);
      });
    });
  }

  box.appendChild(msg);
  box.scrollTop = box.scrollHeight;
  return msg;
}

async function sendChatMessage(presetText = "") {
  if (state.chatSending) return;
  const input = $("chatInput");
  const text = (presetText || input.value).trim();
  if (!text) {
    showToast("請輸入想詢問的問題！");
    return;
  }

  if (!presetText) input.value = "";
  appendChatMessage("user", text);

  const historySnapshot = [...state.chatHistory];
  state.chatHistory.push({ role: "user", content: text });

  state.chatSending = true;
  const sendBtn = $("chatSendBtn");
  sendBtn.disabled = true;
  sendBtn.textContent = "⏳ 分析中...";

  const pendingEl = document.createElement("div");
  pendingEl.className = "chat-msg assistant";
  pendingEl.innerHTML = `
    <div class="chat-msg-meta"><span class="chat-role">QUANTPULSE AI</span></div>
    <div class="chat-trace"><div>[SYS] 正在解析提問中的股票標的、載入鑑定數據與 ML 預測模型...</div></div>
  `;
  $("chatMessages").appendChild(pendingEl);
  $("chatMessages").scrollTop = $("chatMessages").scrollHeight;

  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text, history: historySnapshot.slice(-6) }),
    });
    const data = await res.json();
    pendingEl.remove();

    if (!res.ok) {
      throw new Error(data.detail || "AI 問答服務暫時無法回應");
    }

    appendChatMessage("assistant", data.answer, {
      provider: data.provider,
      targets: data.targets || [],
      trace: data.trace || [],
    });
    state.chatHistory.push({ role: "assistant", content: data.answer });
    if ($("chatProviderBadge") && data.provider) {
      $("chatProviderBadge").textContent = `ENGINE: ${data.provider}`;
    }
  } catch (err) {
    pendingEl.remove();
    appendChatMessage("assistant", `⚠️ 發生錯誤：${err.message}`, {
      provider: "ERROR",
    });
  } finally {
    state.chatSending = false;
    sendBtn.disabled = false;
    sendBtn.textContent = "⚡ 送出分析";
  }
}

function setupChatConsole() {
  $("chatSendBtn").addEventListener("click", () => sendChatMessage());
  $("chatInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendChatMessage();
    }
  });

  document.querySelectorAll("#chatSuggestions .suggest-chip").forEach((chip) => {
    chip.addEventListener("click", () => sendChatMessage(chip.dataset.q));
  });

  $("clearChatBtn").addEventListener("click", () => {
    state.chatHistory = [];
    $("chatMessages").innerHTML = `
      <div class="chat-msg assistant">
        <div class="chat-msg-meta"><span class="chat-role">QUANTPULSE AI</span><span class="mono-dim">已清空對話</span></div>
        <div class="chat-bubble">對話紀錄已重置。輸入任何問題或股票代碼／名稱，我會先顯示鑑定標的卡再為你分析！</div>
      </div>
    `;
    showToast("🗑 已清空 AI 對話紀錄");
  });
}

/* ==================== 匯出 / 匯入釘選存檔 ==================== */
function setupPinImportExport() {
  $("exportPinsBtn").addEventListener("click", () => {
    const blob = new Blob([JSON.stringify(state.pins, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `quantpulse-pins-${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    URL.revokeObjectURL(url);
    showToast("⬇ 已下載釘選存檔 JSON！");
  });

  $("importPinsInput").addEventListener("change", async (e) => {
    const file = e.target.files && e.target.files[0];
    if (!file) return;
    try {
      const text = await file.text();
      const parsed = JSON.parse(text);
      if (!Array.isArray(parsed)) throw new Error("格式錯誤");
      state.pins = parsed.filter((x) => x && x.code);
      await persistPins();
      await refreshPinnedQuotes();
      showToast(`⬆ 已匯入 ${state.pins.length} 筆釘選標的！`);
    } catch {
      showToast("⚠️ 匯入失敗：請確認選擇的是本系統匯出的 JSON 存檔檔。");
    } finally {
      e.target.value = "";
    }
  });
}

/* ==================== 綁定事件與初始化 ==================== */
document.addEventListener("DOMContentLoaded", async () => {
  $("brandHomeBtn").addEventListener("click", () => switchView("home"));
  $("backHomeBtn").addEventListener("click", () => switchView("home"));

  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });

  $("refreshBriefingBtn").addEventListener("click", () => loadBriefing(true));
  $("refreshTrendingBtn").addEventListener("click", () => refreshTrendingLive());

  // 新聞影響地區篩選標籤
  document.querySelectorAll("#newsRegionTabs .mini-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#newsRegionTabs .mini-tab").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.activeNewsRegion = btn.dataset.region;
      renderFilteredBriefingNews();
    });
  });

  // 新聞分類篩選標籤
  document.querySelectorAll("#newsCategoryTabs .mini-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#newsCategoryTabs .mini-tab").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.activeNewsCategory = btn.dataset.cat;
      renderFilteredBriefingNews();
    });
  });

  // 多榜單切換分頁
  document.querySelectorAll("#trendingBoardTabs .board-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#trendingBoardTabs .board-tab").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.activeTrendingBoard = btn.dataset.board;
      renderTrendingWall(state.trendingBoards[state.activeTrendingBoard] || []);
    });
  });

  $("pinStockBtn").addEventListener("click", async () => {
    if (state.currentStock) {
      await togglePinStock(state.currentStock);
    }
  });

  $("reanalyzeBtn").addEventListener("click", () => {
    if (state.currentStock) {
      openAppraisal(state.currentStock.code, true);
    }
  });

  // 淘金榜按鈕
  document.querySelectorAll(".preset-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".preset-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.screenerPreset = btn.dataset.preset;
      state.screenerSortBy = "";
      state.screenerSortDir = btn.dataset.preset === "low_pe" || btn.dataset.preset === "deep_value" ? "asc" : "desc";
      loadScreener();
    });
  });

  $("applyFilterBtn").addEventListener("click", () => loadScreener());
  $("resetFilterBtn").addEventListener("click", () => {
    $("fltMarket").value = "ALL";
    $("fltMinYield").value = "";
    $("fltMaxPe").value = "";
    $("fltMaxPb").value = "";
    $("fltMaxPrice").value = "";
    $("fltKeyword").value = "";
    loadScreener();
  });

  document.querySelectorAll(".cyber-table th.sortable").forEach((th) => {
    th.addEventListener("click", () => {
      const col = th.dataset.sort;
      if (state.screenerSortBy === col) {
        state.screenerSortDir = state.screenerSortDir === "desc" ? "asc" : "desc";
      } else {
        state.screenerSortBy = col;
        state.screenerSortDir = col === "pe" || col === "pb" || col === "code" ? "asc" : "desc";
      }
      loadScreener();
    });
  });

  setupScannerSearch();
  setupPinImportExport();
  setupChatConsole();

  await Promise.all([loadSystemStatus(), initPins(), loadBriefing(false)]);
});
