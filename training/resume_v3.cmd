@echo off
rem Chay (tiep) pipeline v3: sinh du lieu (bo qua phan da co trong cache) -> train SFT+DPO (tiep tu checkpoint).
rem Log: training\data_v3\build_resume.log va training\out_v3\train.log
cd /d %~dp0
set PYTHONIOENCODING=utf-8
if not exist out_v3 mkdir out_v3

echo [1/2] Sinh du lieu (chi phan con thieu)...
set STUDENT_MODEL=qwen2.5:3b
set EXTRA_TRY=1
set CACHE_FILE=gen_cache_resume.jsonl
python build_dataset_v3.py > data_v3\build_resume.log 2>&1
if errorlevel 1 ( echo Loi sinh du lieu, xem data_v3\build_resume.log & pause & exit /b 1 )

echo [2/2] Train SFT + DPO (giai phong VRAM cua Ollama truoc)...
ollama stop qwen2.5:7b 2>nul
ollama stop qwen2.5:3b 2>nul
ollama stop travel-qwen-v2 2>nul
..\.venv-train\Scripts\python.exe finetune_v3.py > out_v3\train.log 2>&1
if errorlevel 1 ( echo Loi train, xem out_v3\train.log & pause & exit /b 1 )
echo XONG. Ket qua: out_v3\merged, out_v3\train_summary.json
pause
