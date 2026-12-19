@echo off
setlocal
cd /d "%~dp0"
echo HAKAI R11.1 - Workshop
if not exist "backend\requirements.txt" (echo Incomplete extraction. See README_R11.md.& goto :stop)
if not exist "frontend\dist\index.html" (echo Compiled frontend missing. Extract the complete R11 ZIP.& goto :stop)
if not exist ".venv\Scripts\python.exe" (
  py -3.12 -m venv .venv
  if errorlevel 1 (echo Python 3.12 was not found or the virtual environment could not be created.& goto :stop)
)
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r backend\requirements.txt
if errorlevel 1 (echo Could not install dependencies. See pip output above.& goto :stop)
".venv\Scripts\python.exe" scripts\serve_r11.py
if errorlevel 1 goto :stop
exit /b 0
:stop
echo R11.1 is not running from this window. See the specific error above and README_R11.md.
pause
exit /b 1
