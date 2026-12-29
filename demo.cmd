@echo off
setlocal
cd /d "%~dp0"
if not defined OPS_PYTHON set "OPS_PYTHON=%~dp0..\AgentHarbor\.venv\Scripts\python.exe"
if not exist "%OPS_PYTHON%" set "OPS_PYTHON=python"
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "DATA=data"
if /i "%~1"=="rebuild" (
   call mvn --offline -q -f lab/pom.xml test
   if errorlevel 1 exit /b 1
   set "DATA=lab\target\evidence"
)
"%OPS_PYTHON%" -m unittest discover -s tests
if errorlevel 1 exit /b 1
"%OPS_PYTHON%" -m ops benchmark --data "%DATA%" --out runs\demo
if errorlevel 1 exit /b 1
echo Report: "%CD%\runs\demo\index.html"
