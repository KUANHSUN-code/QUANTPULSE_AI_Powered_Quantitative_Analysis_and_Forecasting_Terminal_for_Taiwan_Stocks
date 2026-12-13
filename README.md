# DEEP-SPACE PAWN // 深空當鋪台股 AI 鑑定與預測終端

一套以賽博龐克遊戲《深空當鋪》暗黑工業終端為視覺靈感、專為台灣股市打造的 **AI 量化鑑定與預測系統**。

---

## 核心功能亮點

1. **每日 08:30 盤前國際大事電報**
   * 自動彙整隔夜美股（費城半導體、那斯達克、道瓊、台積電 ADR、美元台幣）與最新台灣財經新聞（Google News RSS）。
   * 內建「盤前情緒溫度計」與 AI／量化盤前主軸摘要，支援排程自動更新與手動即時刷新。
2. **台灣熱搜前 8 名股票分析牆**
   * 結合全市場成交金額排行、新聞提及熱度與指標股，首頁點擊卡片即可秒進深度鑑定台。
3. **三層個股鑑定與預測引擎（輸入代碼／中文名直接分析）**
   * **當鋪估價模型**：結合近 5 年平均現金股利殖利率法與本益比區間法，畫出「便宜價／合理價／昂貴價」光譜儀表條。
   * **五維體質評級（S/A/B/C/D 落印印章＋雷達圖）**：從「配息力、獲利力、估值面、三大法人籌碼面、趨勢動能」五大面向綜合打分。
   * **機器學習短期走勢預測**：使用 `Ridge + GradientBoosting` 多步時間序列集成模型預測未來 10 個交易日區間（含 80% 信心上下界），並於近期樣本外回測計算真實 5 日方向勝率與 MAE%。
   * **AI 鑑定師綜合總評**：支援免費 **Gemini API**（自動備援 Groq API；未填 Key 亦可透過內建量化報告引擎 100% 正常運作），當日同股快取零浪費。
4. **獨立「全市場淘金篩選器」排行榜**
   * 透過臺灣證交所（TWSE）與櫃買中心（TPEX）官方 OpenAPI 一次同步全台 2,300+ 檔上市櫃股票，提供「高殖利率便宜榜、低本益比潛力榜、低淨值比撿漏榜、爆量人氣熱度榜」與多條件篩選排序。
5. **釘選專區（分析頁右上角 📌 釘選 → 首頁左側長條展示）**
   * **本機模式**：釘選同時存入瀏覽器與 `data/pinned_default.json`，關閉後直接上傳 GitHub 即可成為網站預設展示名單。
   * **雲端模式**：每位使用者可於自己瀏覽器獨立存檔，並提供一鍵「匯出／匯入 JSON 存檔」。

---

## 本機快速啟動（Windows）

1. 安裝相依套件（首次執行）：
   ```powershell
   python -m pip install -r requirements.txt
   ```
2. （選填）複製 `.env.example` 為 `.env`，若要啟用 Gemini AI 總評填入免費申請的 `GEMINI_API_KEY`（不填也能完整執行網站與數據分析！）。
3. 雙擊 **`start.bat`**，或在終端機執行：
   ```powershell
   python run.py
   ```
4. 打開瀏覽器前往：`http://127.0.0.1:8000`

---

## 免費雲端部署指南（GitHub + Render.com）

1. 將本專案所有檔案上傳到你的 **GitHub Public Repository**（`.gitignore` 會自動排除 `.env` 與暫存檔）。
2. 前往 [Render Dashboard](https://dashboard.render.com/) 用 GitHub 登入（**免費、免綁信用卡**）。
3. 點擊右上角 **`New +` → `Web Service`**，選擇你的 GitHub Repository：
   * **Language / Runtime**：選擇 **`Python 3`**（若預設跳成 Docker 也可直接用，兩者皆已配置完成）
   * **Build Command**（Python 3 模式）：`pip install -r requirements.txt`
   * **Start Command**（Python 3 模式）：`uvicorn backend.main:app --host 0.0.0.0 --port $PORT`
   * **Instance Type**：選擇 **`Free`**
   * **Environment Variables**（環境變數）：
     * `ALLOW_LOCAL_PIN_SYNC` = `false`
     * *(選填)* `GEMINI_API_KEY` = 你的免費 Google AI Studio 金鑰
4. 點擊 **`Create Web Service`**，約 2～3 分鐘即完成上線，取得 `https://你的服務名.onrender.com` 公開網址！
5. 將該網址貼回 GitHub 頁面右側 **About → Website**，任何人點開網址即可直接使用。
6. *(選配每日 08:30 自動更新)* 在 GitHub Repository 的 **Settings → Secrets and variables → Actions** 新增 Secret：`APP_URL`（填入你的 Render 網址），`.github/workflows/premarket_refresh.yml` 即會在每個交易日台灣時間 08:30 自動喚醒更新盤前情報。

---

> 免責聲明：本系統為學術與量化分析專題作品，所有數據與機器學習預測均僅供研究參考，不構成任何投資買賣建議。
