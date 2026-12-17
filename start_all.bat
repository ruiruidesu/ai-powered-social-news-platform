@echo off
rem Starts Social News Desk: one window per process, plus the Edge window used for
rem Dreamina, publishing to X and page captures. Close a window to stop that process.
rem
rem   start_all.bat              everything except the collector (no X API spending)
rem   start_all.bat collector    also start the collector (pulls Trends and posts: costs X API money)
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Python environment not found. Follow README: Installation, steps 3 to 6.
  exit /b 1
)
if not exist ".env" (
  echo .env not found. Follow README: Installation, steps 5 and 6.
  exit /b 1
)
if not exist "frontend\node_modules" (
  echo Frontend dependencies not found. Run: cd frontend, then npm install.
  exit /b 1
)
start "Desk: API" cmd /k .venv\Scripts\python.exe -m ai_power_social_news_platform.api
start "Desk: orchestrator" cmd /k .venv\Scripts\python.exe -m ai_power_social_news_platform.workers orchestrator
start "Desk: writer" cmd /k .venv\Scripts\python.exe -m ai_power_social_news_platform.workers writer
start "Desk: studio" cmd /k .venv\Scripts\python.exe -m ai_power_social_news_platform.workers studio
if /i "%~1"=="collector" start "Desk: collector" cmd /k .venv\Scripts\python.exe -m ai_power_social_news_platform.workers collector
start "Desk: frontend" /d "%~dp0frontend" cmd /k npm run dev
call open_x_browser.bat
echo.
echo Started. Open http://localhost:3000 once the frontend window says Ready.
if /i not "%~1"=="collector" echo The collector is not running: run "start_all.bat collector" to pull new Trends and posts.
