# TECCO Contable

Software contable interno de TECCO IA. Esta primera fase controla cuentas de cobro recibidas,
facturas por pagar y por cobrar, y pagos.

**Todavía no emite nada ante la DIAN.** Las facturas y los documentos soporte se hacen en la
solución gratuita de la DIAN y aquí se registran.

## Probarlo en tu computador

Necesitas Docker.

```bash
cp .env.ejemplo .env          # completa CLAVE_BD y SECRET_KEY
docker compose up -d --build
docker compose exec app python -m app.cli   # crea la empresa y tu usuario
```

Abre http://localhost:8000. Para verlo con datos ficticios, usa `python -m app.demo` en vez de
`app.cli`; exige una base vacía.

Primeros pasos: crea los conceptos y el banco en «Conceptos y retenciones», luego los terceros.
Las cuentas contables y las tarifas de retención las define el contador; no viene ninguna cargada.

## Desarrollo

```bash
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:crear_app --factory --reload
uv run pytest                 # usa la base contable_pruebas y la borra en cada corrida
```

Para correrlo sin Docker, define `DATABASE_URL` en `.env`. Las pruebas usan
`DATABASE_URL_PRUEBAS`; el nombre de esa base debe terminar en `_pruebas`.

## Reglas que protege el sistema

- Cada dato pertenece a una empresa, y PostgreSQL rechaza enlaces entre empresas distintas.
- Quien está obligado a facturar no puede entregar cuenta de cobro.
- Una cuenta por pagar necesita aprobación antes de pagarse. Se puede exigir más de una persona.
- Los pagos y el historial no se editan ni se borran. Un error se corrige con un reverso.
- Las retenciones guardan la tarifa del momento; un cambio posterior no altera lo registrado.
- El dinero se guarda como decimal exacto. Las retenciones se redondean al peso.

## Publicarlo en un servidor

1. En `.env`, usa `COOKIE_SEGURA=true` y un `PUERTO` libre, por ejemplo `8100`.
2. `docker compose up -d --build`. La aplicación solo escucha en `127.0.0.1` y la base no publica puertos.
3. Copia `despliegue/nginx.conf` como un sitio nuevo y ejecuta `nginx -t` antes de recargar.
4. Pide el certificado con el comando que está al inicio de ese archivo.

## Dar o recuperar el acceso de un administrador

`docker compose exec app python -m app.administrador --nit NIT --correo CORREO --nombre NOMBRE`
imprime una contraseña temporal. El sistema obliga a cambiarla al entrar.

## Antes de usarlo en producción

- Publicarlo con HTTPS detrás de un proxy y con `COOKIE_SEGURA=true`.
- Programar copias de seguridad de la base y de la carpeta de soportes, y probar restaurarlas.
