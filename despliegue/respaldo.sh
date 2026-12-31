#!/usr/bin/env bash
# Guarda la base, los soportes y el .env en un solo archivo. Uso: respaldo.sh [carpeta]
# El .env va incluido porque sin SECRET_KEY no se puede leer el segundo paso de nadie.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."

destino="${1:-/var/backups/tecco-contable}"
dias=30
nombre="contable-$(date -u +%Y%m%d-%H%M%S)"
mkdir -p "$destino"
trabajo="$(mktemp -d "$destino/.en-curso-XXXXXX")"
trap 'rm -rf "$trabajo"' EXIT

# Primero la base y luego los archivos: así ningún soporte registrado queda por fuera.
docker compose exec -T db pg_dump -U contable -Fc contable > "$trabajo/base.dump"
docker compose exec -T app tar -C /datos -cf - soportes > "$trabajo/soportes.tar"
cp .env "$trabajo/env"
docker compose exec -T db pg_restore --list < "$trabajo/base.dump" > /dev/null
(cd "$trabajo" && sha256sum base.dump soportes.tar env > sumas.txt)

tar -C "$trabajo" -czf "$trabajo/listo" base.dump soportes.tar env sumas.txt
mv "$trabajo/listo" "$destino/$nombre.tar.gz"
find "$destino" -maxdepth 1 -name 'contable-*.tar.gz' -mtime "+$dias" -delete
echo "$destino/$nombre.tar.gz"
