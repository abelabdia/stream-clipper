@echo off
rem Double-click this file to install Stream Clipper. No administrator rights needed.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1"
if errorlevel 1 pause
