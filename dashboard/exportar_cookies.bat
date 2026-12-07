@echo off
setlocal EnableDelayedExpansion
chcp 65001 >nul
title Exportar cookies -> SerieDash

set "BASE=%~dp0"
set "DEST=%BASE%data\cookies"
set "YTDLP=%BASE%tools\yt-dlp.exe"

echo.
echo   ############################################################
echo   #        EXPORTAR COOKIES DEL NAVEGADOR A SERIEDASH         #
echo   ############################################################
echo.
echo   Se leen las cookies del perfil por defecto del navegador y se
echo   guardan en:  data\cookies\atresplayer.txt
echo.
echo   Si el navegador esta abierto puede fallar: cierralo y repite.
echo   Chrome/Edge 127+ a veces bloquean la lectura; en ese caso usa
echo   Firefox o la extension "Get cookies.txt LOCALLY".
echo.

if not exist "%YTDLP%" (
  echo   Descargando yt-dlp.exe la primera vez...
  if not exist "%BASE%tools" mkdir "%BASE%tools"
  where curl >nul 2>&1
  if errorlevel 1 (
    powershell -NoProfile -ExecutionPolicy Bypass -Command "Invoke-WebRequest -Uri 'https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe' -OutFile '%YTDLP%'"
  ) else (
    curl -L --fail --silent --show-error -o "%YTDLP%" "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe"
  )
  if not exist "%YTDLP%" (
    echo   [ERROR] No se pudo descargar yt-dlp.exe
    echo   Descargalo a mano en: %BASE%tools\
    echo. & pause & exit /b 1
  )
)

echo   Navegador:
echo     1. Chrome
echo     2. Edge
echo     3. Firefox
echo     4. Brave
echo     5. Opera
echo     6. Vivaldi
echo.
set /p "OP=   Elige [1-6, Enter = Chrome]: "
if not defined OP set "OP=1"

if "%OP%"=="1" set "NAV=chrome"
if "%OP%"=="2" set "NAV=edge"
if "%OP%"=="3" set "NAV=firefox"
if "%OP%"=="4" set "NAV=brave"
if "%OP%"=="5" set "NAV=opera"
if "%OP%"=="6" set "NAV=vivaldi"
if not defined NAV (
  echo   [ERROR] Opcion no valida.
  echo. & pause & exit /b 1
)

if not exist "%DEST%" mkdir "%DEST%"

set "TMPJAR=%TEMP%\seriedash_cookies.txt"
set "LOG=%TEMP%\seriedash_ytdlp.log"
if exist "%TMPJAR%" del /f /q "%TMPJAR%" >nul 2>&1

echo.
echo   Leyendo cookies de %NAV% ...
"%YTDLP%" --cookies-from-browser %NAV% --cookies "%TMPJAR%" --simulate --no-warnings "https://www.atresplayer.com/" > "%LOG%" 2>&1

set "TAM=0"
if exist "%TMPJAR%" for %%A in ("%TMPJAR%") do set "TAM=%%~zA"
if %TAM% LSS 100 (
  echo   [ERROR] No se pudieron leer las cookies.
  echo.
  echo   Detalle de yt-dlp:
  type "%LOG%"
  echo.
  echo   Prueba a cerrar el navegador y repetir. Si sigue igual:
  echo     - usa Firefox, o
  echo     - instala la extension "Get cookies.txt LOCALLY", exporta
  echo       atresplayer.com y sube el .txt en Ajustes ^> Plataformas.
  echo.
  if exist "%TMPJAR%" del /f /q "%TMPJAR%" >nul 2>&1
  if exist "%LOG%" del /f /q "%LOG%" >nul 2>&1
  pause
  exit /b 1
)

findstr /i "atresplayer" "%TMPJAR%" > "%DEST%\atresplayer.txt"

set "N=0"
for /f %%C in ('findstr /i /c:"atresplayer" "%DEST%\atresplayer.txt" ^| find /c /v ""') do set "N=%%C"

if "%N%"=="0" (
  echo   [AVISO] Se leyeron cookies, pero ninguna de atresplayer.com.
  echo   Abre atresplayer.com en %NAV%, inicia sesion y repite.
  echo.
  if exist "%TMPJAR%" del /f /q "%TMPJAR%" >nul 2>&1
  if exist "%LOG%" del /f /q "%LOG%" >nul 2>&1
  pause
  exit /b 1
)

if exist "%TMPJAR%" del /f /q "%TMPJAR%" >nul 2>&1
if exist "%LOG%" del /f /q "%LOG%" >nul 2>&1

echo.
echo   ############################################################
echo   #  LISTO: %N% cookies de Atresplayer guardadas              #
echo   ############################################################
echo.
echo   Archivo: %DEST%\atresplayer.txt
echo.
echo   SerieDash lo detecta solo; no hace falta reiniciar nada.
echo   Prueba: ficha de una serie ^> Descargar un capitulo.
echo.
pause
exit /b 0
