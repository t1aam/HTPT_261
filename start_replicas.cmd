@echo off
rem Chay 2 ban sao Travel Agent (active-passive, xem replica.py):
rem   A: cong 8010, uu tien 0 (thuong la leader)   B: cong 8011, uu tien 1 (du phong)
rem Moi ban mot cua so. Tat 1 cua so (leader) -> ban con lai tu len thay sau ~45s.
cd /d %~dp0
set PYTHONIOENCODING=utf-8

where ollama >nul 2>nul || (echo [!] Khong tim thay ollama trong PATH & pause & exit /b 1)
ollama list >nul 2>nul
if errorlevel 1 (
  echo [*] Ollama chua chay, dang mo ollama serve...
  start "ollama" /min ollama serve
  timeout /t 5 >nul
)
if not exist data\replica2 mkdir data\replica2

start "Travel Agent A (8010)" cmd /k "set REPLICA_NAME=A&& set REPLICA_PRIORITY=0&& set PORT=8010&& python travel_agent.py run --register --replica"
timeout /t 3 >nul
start "Travel Agent B (8011)" cmd /k "set REPLICA_NAME=B&& set REPLICA_PRIORITY=1&& set PORT=8011&& set STATE_DIR=%~dp0data\replica2&& python travel_agent.py run --register --replica"

echo [*] Da mo 2 cua so A va B. Xem vai tro: python tools_watch_replicas.py 60
