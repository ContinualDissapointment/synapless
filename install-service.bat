@echo off
:: Installs synapless as a Windows Service (auto-starts on boot)
:: Must be run as Administrator
cd /d "%~dp0"
python -m service.daemon install
python -m service.daemon start
:: The service runs in session 0 and can't type into your desktop, so macros
:: are played by a small agent that starts when you log in.
python run.py agent install
schtasks /Run /TN "Synapless Macro Agent" >nul
echo.
echo Service installed and started, macro agent registered for logon.
echo Open http://127.0.0.1:8083/ in your browser.
pause
