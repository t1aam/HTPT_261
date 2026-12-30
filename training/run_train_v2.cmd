@echo off
rem Train travel-qwen v2 (SFT -> DPO) roi danh gia base/v1/v2. Log: out_v2\train.log, out_v2\eval.log
cd /d %~dp0
if not exist out_v2 mkdir out_v2
set PYTHONIOENCODING=utf-8
set STAGE=all
..\.venv-train\Scripts\python.exe finetune_v2.py > out_v2\train.log 2>&1
echo TRAIN_EXIT %ERRORLEVEL% >> out_v2\train.log
..\.venv-train\Scripts\python.exe eval_v2.py > out_v2\eval.log 2>&1
echo EVAL_EXIT %ERRORLEVEL% >> out_v2\eval.log
