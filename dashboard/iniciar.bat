@echo off
setlocal
cd /d "%~dp0"

if "%SERIEDASH_PORT%"=="" set "SERIEDASH_PORT=8090"
set "URL=http://localhost:%SERIEDASH_PORT%"

where docker >nul 2>&1
if errorlevel 1 (
  echo [ERROR] Docker no esta instalado o no esta en el PATH.
  echo Instala Docker Desktop y arrancalo antes de usar este script.
  pause
  exit /b 1
)

echo Levantando SerieDash en %URL% ...
docker compose up -d --build
if errorlevel 1 (
  echo.
  echo [ERROR] No se pudo arrancar.
  echo Si el puerto %SERIEDASH_PORT% esta ocupado, prueba otro:
  echo     set SERIEDASH_PORT=8095
  echo     iniciar.bat
  pause
  exit /b 1
)

echo.
echo Listo: %URL%
start "" "%URL%"
