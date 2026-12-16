@echo off
setlocal
cd /d "%~dp0"

set "PYTHON=python"
where py >nul 2>nul
if %errorlevel%==0 set "PYTHON=py -3"

if not exist ".venv\Scripts\python.exe" (
  echo Creating the local Python environment...
  %PYTHON% -m venv .venv
  if errorlevel 1 goto :error
)

if not exist ".env" if exist ".env.example" copy ".env.example" ".env" >nul

echo Installing or updating dependencies. This can take a few minutes the first time...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements-dev.txt
if errorlevel 1 goto :error

echo.
echo Checking OCR and model setup...
".venv\Scripts\python.exe" scripts\check_setup.py
echo.
echo Starting DocuSheet at http://127.0.0.1:5000
start "" powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 3; Start-Process 'http://127.0.0.1:5000'"
".venv\Scripts\python.exe" app.py
goto :eof

:error
echo.
echo Setup failed. Read the message above, then run start.bat again.
pause
exit /b 1
