@echo off
rem Sinh dataset v2 (model thay qwen2.5:7b qua Ollama). Ket qua model thay duoc cache, chay lai khong mat cong.
cd /d %~dp0
set PYTHONIOENCODING=utf-8
set TEACHER_MODEL=qwen2.5:7b
set TEACHER_WORKERS=3
python build_dataset_v2.py > data_v2\build.log 2>&1
echo EXIT %ERRORLEVEL% >> data_v2\build.log
