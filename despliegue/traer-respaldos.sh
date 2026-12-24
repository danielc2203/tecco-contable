#!/bin/bash
# Corre en un Mac: trae los respaldos del servidor y avisa si el más reciente está atrasado.
# Uso: traer-respaldos.sh usuario@servidor [carpeta local]
set -uo pipefail
umask 077

servidor="$1"
destino="${2:-$HOME/Respaldos/tecco-contable}"
mkdir -p "$destino"

avisar() {
  echo "$(date '+%F %T') $1"
  osascript -e "display notification \"$1\" with title \"Respaldos de TECCO Contable\"" || true
}

if ! rsync -a --ignore-existing -e "ssh -o BatchMode=yes -o ConnectTimeout=20" \
  --include='contable-*.tar.gz' --exclude='*' \
  "$servidor:/var/backups/tecco-contable/" "$destino/"; then
  avisar "No se pudieron traer los respaldos del servidor."
  exit 1
fi

if [ -z "$(find "$destino" -name 'contable-*.tar.gz' -mmin -2160 -print -quit)" ]; then
  avisar "El respaldo más reciente tiene más de 36 horas."
  exit 1
fi
# Solo se borran los viejos si hay uno reciente.
find "$destino" -name 'contable-*.tar.gz' -mtime +90 -delete
echo "$(date '+%F %T') Respaldos al día en $destino"
