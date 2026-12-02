@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Image Gallery
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 gallery.py %*
  goto :end
)
where python >nul 2>nul
if %errorlevel%==0 (
  python gallery.py %*
  goto :end
)
echo Python not found. Please install Python from https://www.python.org/downloads/
echo (tick "Add python.exe to PATH" during install), then run this file again.
pause
exit /b
:end
if errorlevel 1 pause
rem an update may leave a newer copy of this file; it is swapped in on the very last line, so cmd never reads a changed file
if exist "%~dp0Gallery.bat.new" move /y "%~dp0Gallery.bat.new" "%~dp0Gallery.bat" >nul & exit /b
