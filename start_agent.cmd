@echo off
rem Khoi dong Travel Agent cho buoi demo: kiem tra Ollama, nap san model, chay agent + dang ky Registry.
rem Dung: bam dup file nay (hoac chay trong terminal). Tat agent: Ctrl+C (agent tu unregister).
cd /d %~dp0
set PYTHONIOENCODING=utf-8

where ollama >nul 2>nul || (echo [!] Khong tim thay ollama trong PATH & pause & exit /b 1)
ollama list >nul 2>nul
if errorlevel 1 (
  echo [*] Ollama chua chay, dang mo ollama serve...
  start "ollama" /min ollama serve
  timeout /t 5 >nul
)

echo [*] Nap san model travel-qwen-v2 vao GPU (lan dau mat vai giay)...
ollama run travel-qwen-v2 "chao" >nul 2>nul

echo [*] Kiem tra mang toi Registry / Broker / Open-Meteo...
curl -s -m 5 -o nul -w "    Registry  HTTP %%{http_code}\n" https://103-180-134-53.sslip.io/v1/agents
curl -s -m 5 -o nul -w "    Broker    HTTP %%{http_code} (404 = may chu song, 000 = mat ket noi)\n" http://103.81.84.102:8080/
curl -s -m 5 -o nul -w "    OpenMeteo HTTP %%{http_code}\n" "https://api.open-meteo.com/v1/forecast?latitude=21&longitude=105&daily=weather_code&forecast_days=1"

echo [*] Chay agent (Ctrl+C de tat)...
python travel_agent.py run --register
pause
