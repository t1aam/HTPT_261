@echo off
rem Tam dung pipeline v3 (sinh du lieu / train) de giai phong GPU, vd. khi muon choi game.
rem Khong mat gi: du lieu da sinh nam trong cache, train da luu checkpoint. Chay tiep: resume_v3.cmd
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { $_.CommandLine -match 'build_dataset_v3|finetune_v3|eval_v3' } | ForEach-Object { Write-Host ('Dung PID ' + $_.ProcessId); Stop-Process -Id $_.ProcessId -Force }"
ollama stop qwen2.5:7b 2>nul
ollama stop qwen2.5:3b 2>nul
echo.
echo Da tam dung va giai phong GPU. Chay tiep bang resume_v3.cmd
nvidia-smi --query-gpu=memory.used,memory.total --format=csv
pause
