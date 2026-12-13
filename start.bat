@echo off
chcp 65001 >nul
title DEEP-SPACE PAWN // 深空當鋪台股鑑定終端
cd /d "%~dp0"

echo ============================================================
echo   DEEP-SPACE PAWN // 深空當鋪台股 AI 鑑定預測終端
echo ============================================================
echo.

if not exist ".env" (
    copy ".env.example" ".env" >nul
    echo [提示] 已自動建立 .env 設定檔（目前無須 API Key 也可直接執行！）
    echo [提示] 若要啟用 Gemini AI 總評，請開啟 .env 填入 GEMINI_API_KEY。
    echo.
)

echo [啟動中] 正在啟動後端伺服器 http://127.0.0.1:8000 ...
echo [提示] 啟動完成後請在瀏覽器開啟：http://127.0.0.1:8000
echo [提示] 按 Ctrl+C 可關閉伺服器（關閉後即可直接上傳 GitHub）
echo.

start "" http://127.0.0.1:8000
python run.py
pause
