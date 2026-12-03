@echo off
rem Start the LipSync bridge. Arguments are passed to bridge.py.
rem   example: start-lipsync-bridge.bat --device 1 --source audio
rem   list input devices: start-lipsync-bridge.bat --list-devices
cd /d "%~dp0lipsync-bridge"
python -B bridge.py %*
pause
