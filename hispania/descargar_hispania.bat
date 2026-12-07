@echo off
setlocal EnableDelayedExpansion
chcp 65001 >nul
MODE 120,30 >nul 2>&1
title Hispania, la leyenda - Descargador

rem ============================================================
rem  Hispania, la leyenda  -  descarga por lotes (HLS)
rem
rem  Junto a este .bat deben estar:
rem     descargar_hispania.bat
rem     hispania_lista.tsv        (numero|temporada|nombre|url)
rem     yt-dlp.exe
rem     ffmpeg.exe
rem     mkvtoolnix\mkvmerge.exe   (opcional, para remux a MKV)
rem
rem  La lista apunta a los manifiestos HLS del CDN de Atresmedia:
rem  son URLs publicas, no piden cuenta, cookies ni token.
rem ============================================================

set "LISTA=%~dp0hispania_lista.tsv"
set "SALIDA=%~dp0Descargas"
set "YTDLP=%~dp0yt-dlp.exe"
set "FFMPEG=%~dp0ffmpeg.exe"
set "MKV=%~dp0mkvtoolnix\mkvmerge.exe"
set "TOTAL=20"
set "CALIDAD=720"
set "PARALELO=1"
set "MAXPAR=3"
set "DESDE="
set "HASTA="
set "WORKER=0"
set "SEGUIR=0"

:parse
if "%~1"=="" goto fin_parse
if /i "%~1"=="--desde"    (set "DESDE=%~2"    & shift & shift & goto parse)
if /i "%~1"=="--hasta"    (set "HASTA=%~2"    & shift & shift & goto parse)
if /i "%~1"=="--calidad"  (set "CALIDAD=%~2"  & shift & shift & goto parse)
if /i "%~1"=="--paralelo" (set "PARALELO=%~2" & shift & shift & goto parse)
if /i "%~1"=="--worker"   (set "WORKER=%~2"   & shift & shift & goto parse)
if /i "%~1"=="--seguir"   (set "SEGUIR=1"     & shift & goto parse)
echo Opciones: --desde N --hasta N --calidad 480^|720^|1080 --paralelo 1-3 --seguir
exit /b 1

:fin_parse
cls & color 08
echo.
echo   ############################################################
echo   #      HISPANIA, LA LEYENDA  -  DESCARGA MASIVA  (HLS)      #
echo   ############################################################
echo.

if not exist "%YTDLP%" (
  echo   [ERROR] Falta yt-dlp.exe junto a este .bat
  echo. & pause & exit /b 1
)
if not exist "%LISTA%" (
  echo   [ERROR] Falta hispania_lista.tsv junto a este .bat
  echo. & pause & exit /b 1
)
set "TOTAL=0"
for /f "usebackq tokens=1 delims=|" %%C in ("%LISTA%") do (
  if %%C GTR !TOTAL! set "TOTAL=%%C"
)
if %TOTAL% LSS 1 (
  echo   [ERROR] La lista esta vacia o mal formada.
  echo. & pause & exit /b 1
)
set "FFLOC="
if exist "%FFMPEG%" set FFLOC=--ffmpeg-location "%FFMPEG%"
if not defined FFLOC (
  where ffmpeg >nul 2>&1
  if errorlevel 1 (
    echo   [ERROR] Falta ffmpeg.exe ^(necesario para unir video y audio^).
    echo. & pause & exit /b 1
  )
)
if not exist "%SALIDA%" mkdir "%SALIDA%"

rem ============================================================
rem  MENU  (solo en la ventana principal)
rem ============================================================
if not "%WORKER%"=="0" goto bucle

echo   Numero de la lista por el que empezar  ^(1 - %TOTAL%^):
set /p "DESDE=    > "
if not defined DESDE set "DESDE=1"
if %DESDE% LSS 1 set "DESDE=1"
if %DESDE% GTR %TOTAL% set "DESDE=%TOTAL%"

echo.
echo   Cantidad de capitulos  ^(Enter = hasta el final^):
set /p "CANT=    > "
if defined CANT set /a HASTA=DESDE+CANT-1
if not defined HASTA set /a HASTA=%TOTAL%
if %HASTA% GTR %TOTAL% set /a HASTA=%TOTAL%
if %HASTA% LSS %DESDE% set /a HASTA=%DESDE%

echo.
echo   Descargas simultaneas  [1-%MAXPAR%]  ^(1 = una sola ventana^):
set /p "PAR=    > "
if defined PAR set "PARALELO=%PAR%"
if "%PARALELO%"=="" set "PARALELO=1"
if %PARALELO% GTR %MAXPAR% set "PARALELO=%MAXPAR%"
if %PARALELO% LSS 1 set "PARALELO=1"

set /a FIN=%HASTA%
set /a TOTALG=FIN-DESDE+1

echo.
echo   ------------------------------------------------------------
echo     Desde        : %DESDE%      Hasta : %HASTA%
echo     Capitulos    : %TOTALG% de %TOTAL%
echo     Calidad      : %CALIDAD%p
echo     Simultaneas  : %PARALELO%
echo     Salida       : %SALIDA%
echo   ------------------------------------------------------------
echo.

rem ============================================================
rem  PRUEBA RAPIDA DEL CDN  (manifiesto del primer episodio)
rem ============================================================
set "URLTEST="
for /f "usebackq tokens=1,3,4 delims=|" %%A in ("%LISTA%") do (
  if not defined URLTEST if %%A GEQ %DESDE% set "URLTEST=%%C"
)
echo   Comprobando acceso al CDN...
set "PRE=%SALIDA%\_preflight.txt"
"%YTDLP%" --no-color --no-warnings --simulate -F "%URLTEST%" > "%PRE%" 2>&1
if errorlevel 1 (
  echo   [AVISO] No se pudo leer el manifiesto de prueba:
  echo.
  type "%PRE%"
  echo.
  set /p "CONT=    Continuar de todos modos? [s/N]: "
  if /i not "!CONT!"=="s" goto salir
) else (
  echo   CDN OK
)
del /f /q "%PRE%" >nul 2>&1

if exist "%SALIDA%\_w*.run" del /f /q "%SALIDA%\_w*.run" >nul 2>&1
if exist "%SALIDA%\_w*.stat" del /f /q "%SALIDA%\_w*.stat" >nul 2>&1

if "%PARALELO%"=="1" (
  set "WORKER=1"
  set "MIO=0"
  set "MODO=solo"
  goto bucle
)

set "MODO=multi"
echo   Abriendo %PARALELO% ventanas de descarga...
for /l %%R in (1,1,%PARALELO%) do (
  start "Hispania #%%R" cmd /k ""%~f0" --worker %%R --paralelo %PARALELO% --desde %DESDE% --hasta %HASTA% --calidad %CALIDAD%"
)

echo.
echo   Esta ventana muestra el progreso global. No la cierres.
ping -n 3 127.0.0.1 >nul

set "ANTH=-1"
set /a CICLOS=0

:espera
set /a QUEDAN=0
set /a GHECHOS=0
set /a GTOTAL=0
for /l %%R in (1,1,%PARALELO%) do (
  if exist "%SALIDA%\_w%%R.run" set /a QUEDAN+=1
  if exist "%SALIDA%\_w%%R.stat" (
    for /f "usebackq tokens=1,2" %%X in ("%SALIDA%\_w%%R.stat") do (
      if not "%%X"=="" set /a GHECHOS+=%%X
      if not "%%Y"=="" set /a GTOTAL+=%%Y
    )
  )
)
if %GTOTAL% LSS 1 set /a GTOTAL=%TOTALG%

if !GHECHOS! NEQ !ANTH! (
  set "ANTH=!GHECHOS!"
  set /a CICLOS=0
) else (
  set /a CICLOS+=1
)

set /a RESTAN=GTOTAL-GHECHOS
if !RESTAN! LSS 0 set /a RESTAN=0
call :PintarBarra !GHECHOS! %GTOTAL%

cls
echo.
echo   ############################################################
echo   #      HISPANIA, LA LEYENDA  -  DESCARGA MASIVA  (HLS)      #
echo   ############################################################
echo.
echo     Rango %DESDE% - %FIN%      Calidad %CALIDAD%p      Ventanas %PARALELO%
echo.
echo     GLOBAL   [ !BARRA! ]  !GHECHOS! / %GTOTAL%   quedan !RESTAN!
echo.
echo     Ventanas activas : !QUEDAN!
echo.

if !CICLOS! GTR 150 (
  echo   [AVISO] 10 min sin avances. Revisa las ventanas hijas.
  goto fin_espera
)
if !QUEDAN! GTR 0 ping -n 3 127.0.0.1 >nul
if !QUEDAN! GTR 0 goto espera

:fin_espera
color 0A
echo.
echo   ############################################################
echo   #                     TODO TERMINADO                       #
echo   ############################################################
echo.
echo     Capitulos del rango : %TOTALG%
echo     Completados         : !GHECHOS!
echo.
echo     Logs: descarga_w1.log ... descarga_w%PARALELO%.log
echo.
if "%SEGUIR%"=="1" exit /b 0
pause
exit /b 0

:salir
echo.
echo   Cancelado.
if "%SEGUIR%"=="1" exit /b 0
pause
exit /b 0

rem ============================================================
rem  BUCLE (worker / ventana unica)
rem ============================================================
:bucle
type nul > "%SALIDA%\_w%WORKER%.run"
set "LOGW=%~dp0descarga_w%WORKER%.log"

if not defined MIO set /a MIO=WORKER-1
if "%PARALELO%"=="" set "PARALELO=1"
if not defined FIN set "FIN=%TOTAL%"
if defined HASTA set "FIN=%HASTA%"

set /a TOTALW=0
for /l %%C in (%DESDE%,1,%FIN%) do (
  set /a R=%%C %% %PARALELO%
  if !R! EQU !MIO! set /a TOTALW+=1
)

set /a OK=0
set /a SALTADOS=0
set /a FALLOS=0
set /a HECHOSW=0
title Hispania #%WORKER% - 0/%TOTALW%
call :GuardarStat

for /f "usebackq tokens=1,2,3,* delims=|" %%A in ("%LISTA%") do (
  call :Procesar "%%A" "%%B" "%%C" "%%D"
)

color 0A
title Hispania #%WORKER% - TERMINADO
echo.
echo   ############################################################
if "%MODO%"=="solo" (
  echo   #                  TODO TERMINADO                          #
) else (
  echo   #          WORKER %WORKER%  TERMINADO                      #
)
echo   ############################################################
echo.
echo     Descargados : %OK%     Ya existian : %SALTADOS%     Fallos : %FALLOS%
echo.
echo     Log: %LOGW%
echo.
>>"%LOGW%" echo WORKER %WORKER% ok=%OK% saltados=%SALTADOS% fallos=%FALLOS%
if %FALLOS% GTR 0 (
  echo     Fallos:
  findstr /c:"FALLO " "%LOGW%"
)
if exist "%SALIDA%\_w%WORKER%.run" del /f /q "%SALIDA%\_w%WORKER%.run" >nul 2>&1
if "%SEGUIR%"=="0" pause
exit /b 0

rem ============================================================
rem  :Procesar <num> <temporada> <nombre> <url>
rem ============================================================
:Procesar
set "CAPNUM=%~1"
set "TEMPORADA=%~2"
set "NOMBRE=%~3"
set "URL=%~4"

if not defined CAPNUM exit /b 0
if %CAPNUM% LSS %DESDE% exit /b 0
if defined HASTA if %CAPNUM% GTR %HASTA% exit /b 0

set /a RESTO=CAPNUM %% %PARALELO%
if %RESTO% NEQ %MIO% exit /b 0

for %%N in ("%NOMBRE%") do set "BASE=%%~nN"
set "MKVOUT=%SALIDA%\%BASE%.mkv"
set "MP4OUT=%SALIDA%\%BASE%.mp4"
set "SUBVTT=%SALIDA%\%BASE%.es.vtt"

set "EXISTE=0"
if exist "%MKVOUT%" set "EXISTE=1"
if exist "%MP4OUT%" set "EXISTE=1"

if "%EXISTE%"=="1" (
  set /a SALTADOS+=1
  set /a HECHOSW+=1
  call :GuardarStat
  echo   [%WORKER%] ya existe  %BASE%
  exit /b 0
)

set /a RESTANW=TOTALW-HECHOSW
set /a NUMW=HECHOSW+1
call :PintarBarra !HECHOSW! %TOTALW%
title Hispania #%WORKER% - !NUMW!/!TOTALW! - T%TEMPORADA% #%CAPNUM%
echo.
echo   ============================================================
echo    VENTANA %WORKER%   capitulo !NUMW! de !TOTALW!   quedan !RESTANW!
echo    GLOBAL  [ !BARRA! ]  !HECHOSW! / !TOTALW!
echo    PROCESANDO:  T%TEMPORADA% #%CAPNUM%   %BASE%
echo   ============================================================
echo    DESCARGA:
echo.

call :Bajar
if not exist "%MP4OUT%" if exist "%SALIDA%\%BASE%.mkv"  set "MP4OUT=%SALIDA%\%BASE%.mkv"
if not exist "%MP4OUT%" if exist "%SALIDA%\%BASE%.webm" set "MP4OUT=%SALIDA%\%BASE%.webm"
if not exist "%MP4OUT%" (
  echo    [REINTENTO] segunda pasada...
  ping -n 5 127.0.0.1 >nul
  call :Bajar
  if not exist "%MP4OUT%" if exist "%SALIDA%\%BASE%.mkv"  set "MP4OUT=%SALIDA%\%BASE%.mkv"
  if not exist "%MP4OUT%" if exist "%SALIDA%\%BASE%.webm" set "MP4OUT=%SALIDA%\%BASE%.webm"
)

if not exist "%MP4OUT%" (
  color 0C
  echo    [FALLO] no se genero el video
  color 08
  >>"%LOGW%" echo FALLO %CAPNUM% %BASE%
  set /a FALLOS+=1
  exit /b 0
)

set "PROBE=%SALIDA%\_p_%WORKER%.txt"
set "TIENE_AUDIO=0"
if exist "%FFMPEG%" (
  "%FFMPEG%" -hide_banner -i "%MP4OUT%" > "%PROBE%" 2>&1 < nul
) else (
  ffmpeg -hide_banner -i "%MP4OUT%" > "%PROBE%" 2>&1 < nul
)
findstr /c:"Audio:" "%PROBE%" >nul 2>&1
if not errorlevel 1 set "TIENE_AUDIO=1"
if exist "%PROBE%" del /f /q "%PROBE%" >nul 2>&1
if "%TIENE_AUDIO%"=="0" (
  echo    [AVISO] sin pista de audio
  >>"%LOGW%" echo SIN_AUDIO %CAPNUM% %BASE%
)

if not exist "%MKV%" (
  set /a OK+=1
  set /a HECHOSW+=1
  call :GuardarStat
  color 0A
  echo.
  echo    OK ^(MP4^)  %BASE%
  color 08
  >>"%LOGW%" echo OK %CAPNUM% %BASE%
  exit /b 0
)

echo.
echo    Remux a MKV...

if exist "%SUBVTT%" (
  "%MKV%" --ui-language es -o "%MKVOUT%" ^
    --language 0:spa --default-track-flag 0:yes "%MP4OUT%" ^
    --language 0:spa --default-track-flag 0:no --track-name 0:"Espanol" "%SUBVTT%" >nul 2>&1 < nul
  if not exist "%MKVOUT%" "%MKV%" --ui-language es -o "%MKVOUT%" --language 0:spa "%MP4OUT%" >nul 2>&1 < nul
) else (
  "%MKV%" --ui-language es -o "%MKVOUT%" --language 0:spa "%MP4OUT%" >nul 2>&1 < nul
)

if not exist "%MKVOUT%" (
  set /a OK+=1
  set /a HECHOSW+=1
  call :GuardarStat
  color 0E
  echo    [AVISO] fallo remux, se conserva MP4
  color 08
  >>"%LOGW%" echo OK %CAPNUM% %BASE%
  exit /b 0
)

if /i not "%MP4OUT%"=="%MKVOUT%" del /f /q "%MP4OUT%" >nul 2>&1
del /f /q "%SUBVTT%" >nul 2>&1

set /a OK+=1
set /a HECHOSW+=1
call :GuardarStat
color 0A
echo.
title Hispania #%WORKER% - !HECHOSW!/!TOTALW! - OK T%TEMPORADA% #%CAPNUM%
echo    OK  %BASE%
color 08
>>"%LOGW%" echo OK %CAPNUM% %BASE%
exit /b 0

rem ============================================================
rem  :Bajar   (llamada a yt-dlp con los parametros fijos)
rem ============================================================
:Bajar
"%YTDLP%" --no-color --no-warnings ^
  -f "bv*[height<=%CALIDAD%]+ba*/b[height<=%CALIDAD%]/bv*+ba*" ^
  --merge-output-format mp4 ^
  --write-subs --sub-langs "es" --sub-format vtt ^
  --retries 10 --fragment-retries 20 --concurrent-fragments 8 ^
  %FFLOC% -o "%SALIDA%\%BASE%.%%(ext)s" ^
  "%URL%" < nul
exit /b 0

rem ============================================================
rem  :GuardarStat   (progreso de este worker para la ventana madre)
rem ============================================================
:GuardarStat
if "%TOTALW%"=="" exit /b 0
> "%SALIDA%\_w%WORKER%.stat" echo !HECHOSW! !TOTALW!
exit /b 0

rem ============================================================
rem  :PintarBarra <hechos> <total>   -> deja el resultado en BARRA
rem ============================================================
:PintarBarra
set /a _H=%~1
set /a _T=%~2
if %_T% LSS 1 set /a _T=1
set /a _B=_H*20/_T
if %_B% GTR 20 set /a _B=20
if %_B% LSS 0 set /a _B=0
set "BARRA="
for /l %%i in (1,1,20) do (
  if %%i LEQ %_B% (set "BARRA=!BARRA!#") else (set "BARRA=!BARRA!-")
)
exit /b 0
