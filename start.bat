@echo off
echo === Small Cap Flow PRO ===
echo Stocks under $30 only
echo Backend: http://localhost:9181
echo Frontend: http://localhost:9559
echo API Docs: http://localhost:9181/docs
echo.

cd /d "%~dp0"

:: Install dependencies
cd backend
pip install -r requirements.txt -q

:: Start backend
start "SmallCap Backend" cmd /k "uvicorn app:app --host 0.0.0.0 --port 9181"

:: Wait for backend
timeout /t 3 /nobreak >nul

:: Start frontend
cd ..\frontend
start "SmallCap Frontend" cmd /k "python -m http.server 9559 --bind 0.0.0.0"

:: Open browser
timeout /t 2 /nobreak >nul
start http://localhost:9559

echo.
echo Small Cap Flow PRO is running!
echo Close this window to stop.
pause
