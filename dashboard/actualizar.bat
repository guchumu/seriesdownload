@echo off
REM Actualiza el proyecto y reconstruye el contenedor (Windows).
REM Doble clic o ejecutar desde dashboard\.
cd /d "%~dp0"
echo == git pull ==
git -C .. pull --ff-only || goto :error
echo == docker compose up --build ==
docker compose up -d --build || goto :error
docker compose ps
goto :eof
:error
echo.
echo Fallo al actualizar. Revisa el mensaje de arriba.
pause
