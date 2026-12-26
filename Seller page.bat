@echo off
cd /d "%~dp0"
if exist venv\Scripts\python.exe (venv\Scripts\python.exe license_admin.py) else (python license_admin.py)
pause
