@echo off
chcp 65001 >nul
title ClipViral
cd /d "%~dp0"

rem Agregar a PATH las instalaciones de FFmpeg administradas por WinGet.
for /d %%D in ("%LOCALAPPDATA%\Microsoft\WinGet\Packages\Gyan.FFmpeg_*") do (
  for /d %%B in ("%%D\ffmpeg-*") do (
    if exist "%%B\bin\ffmpeg.exe" set "PATH=%%B\bin;%PATH%"
  )
)

rem Reparar entornos virtuales creados en otro equipo o desde otra ruta.
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" --version >nul 2>&1
  if errorlevel 1 (
    echo Reparando el entorno virtual...
    ren ".venv" "venv-corrupt-%RANDOM%"
  )
)

where ffmpeg >nul 2>nul
if errorlevel 1 (
  echo.
  echo  [!] No se encontro ffmpeg. Instalalo con:  winget install Gyan.FFmpeg
  echo      y vuelve a abrir esta ventana.
  echo.
)

if not exist ".venv\Scripts\python.exe" (
  echo Preparando la app por primera vez ^(puede tardar unos minutos^)...
  where py >nul 2>nul && (py -3 -m venv .venv) || (python -m venv .venv)
  if not exist ".venv\Scripts\python.exe" (
    echo  [!] No se encontro Python. Instalalo desde https://www.python.org/downloads/ ^(marca "Add to PATH"^).
    pause
    exit /b 1
  )
  ".venv\Scripts\python.exe" -m pip install --upgrade pip
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || (echo [!] Fallo la instalacion. & pause & exit /b 1)
  copy /y requirements.txt ".venv\installed.txt" >nul
) else (
  fc /b requirements.txt ".venv\installed.txt" >nul 2>nul || (
    echo Actualizando dependencias...
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt && copy /y requirements.txt ".venv\installed.txt" >nul
  )
)

set PYTHONIOENCODING=utf-8
".venv\Scripts\python.exe" run.py
if errorlevel 1 pause
