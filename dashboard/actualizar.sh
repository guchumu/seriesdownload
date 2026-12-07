#!/usr/bin/env bash
# Actualiza el proyecto y reconstruye el contenedor.
# Uso: ./actualizar.sh   (desde dashboard/)
set -e
cd "$(dirname "$0")"
echo "== git pull =="
git -C .. pull --ff-only
echo "== docker compose up --build =="
docker compose up -d --build
docker compose ps
