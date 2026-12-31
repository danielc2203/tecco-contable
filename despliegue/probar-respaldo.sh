#!/usr/bin/env bash
# Restaura un respaldo en una base temporal, aislada y sin red, y cuenta lo que hay.
# No toca la base en uso. Uso: probar-respaldo.sh archivo.tar.gz
set -euo pipefail
umask 077

archivo="$(realpath "$1")"
trabajo="$(mktemp -d)"
prueba="contable-prueba-respaldo-$$"
trap 'docker rm -f "$prueba" > /dev/null 2>&1 || true; rm -rf "$trabajo"' EXIT

tar -C "$trabajo" -xzf "$archivo"
(cd "$trabajo" && sha256sum --check --quiet sumas.txt)
soportes="$(tar -tf "$trabajo/soportes.tar" | grep -vc '/$' || true)"

docker run -d --name "$prueba" --network none --memory 512m \
  -e POSTGRES_USER=contable -e POSTGRES_PASSWORD=temporal -e POSTGRES_DB=contable \
  postgres:16 > /dev/null
# Por TCP, porque el arranque inicial de la imagen solo atiende por el socket local.
for _ in $(seq 60); do
  docker exec "$prueba" pg_isready -q -h 127.0.0.1 -U contable && break
  sleep 1
done
docker exec -i "$prueba" pg_restore -U contable -d contable --exit-on-error < "$trabajo/base.dump"

contar() { docker exec "$prueba" psql -U contable -d contable -Atc "SELECT count(*) FROM $1"; }
registrados="$(contar soportes)"
echo "Respaldo correcto: $(contar empresas) empresa(s), $(contar documentos) documento(s)," \
  "$(contar pagos) pago(s), $registrados soporte(s) registrado(s) y $soportes archivo(s)."
if [ "$soportes" -lt "$registrados" ]; then
  echo "Faltan archivos de soporte" >&2
  exit 1
fi
