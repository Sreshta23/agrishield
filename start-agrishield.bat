@echo off
rem Starts AgriShield AI on this laptop: API (port 5000), worker, and website (port 5173).
rem Each part opens in its own window. Close those windows to stop the app.
rem The database is Supabase Mumbai (settings in backend\.env.supabase); it is always online.

set ROOT=%~dp0

start "AgriShield API" cmd /k "cd /d "%ROOT%backend" && uv run python scripts/supabase_env.py run uv run flask --app agrishield run --port 5000"
start "AgriShield worker" cmd /k "cd /d "%ROOT%backend" && uv run python scripts/supabase_env.py run uv run flask --app agrishield worker run"
start "AgriShield website" cmd /k "cd /d "%ROOT%frontend" && npm run dev"

echo Starting... open http://localhost:5173 in about 15 seconds.
timeout /t 15 >nul
start "" http://localhost:5173
