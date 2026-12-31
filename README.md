# TECCO Contable

Software contable interno de TECCO IA: ventas, compras, cuentas de cobro, bancos, facturación
electrónica, nómina, libros y estados financieros.

**Está en prueba con datos ficticios.** La facturación electrónica firma con un certificado de
prueba y el envío a la DIAN viene apagado: nunca se ha probado contra su servicio.

## Probarlo en tu computador

Necesitas Docker.

```bash
cp .env.ejemplo .env          # completa CLAVE_BD y SECRET_KEY
docker compose up -d --build
docker compose exec app python -m app.cli   # crea la empresa y tu usuario
```

Abre http://localhost:8000. Para verlo con datos ficticios, usa `python -m app.demo` en vez de
`app.cli`; exige una base vacía.

Primeros pasos: carga el plan de cuentas, crea lo que se vende y se compra en «Productos y
servicios» y el banco en «Bancos y retenciones», luego los terceros.
El contador define las cuentas y las tarifas de retención. En «Plan de cuentas» puede cargar un Excel
o un plan básico, y en «Contabilidad» confirma las cuentas que usan los comprobantes automáticos.

`python -m app.demo --mes` agrega a la empresa ficticia un mes completo de movimientos.
`python -m app.demo --dian` firma la nómina electrónica de los meses que ya tenía cargados.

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
- El ingreso pide contraseña y un código del celular, sin excepción.
- Los pagos y el historial no se editan ni se borran. Un error se corrige con un reverso.
- Las retenciones guardan la tarifa del momento; un cambio posterior no altera lo registrado.
- Una factura leída del XML solo se registra con el tercero, el número, la fecha y el total que trae.
- Lo que registra una tarea queda marcado y las compras esperan aprobación.
- Una cuenta programada no se aprueba hasta tener el número del documento real.
- Cada línea del extracto respalda un solo pago. Lo dudoso lo decide una persona.
- La reserva se calcula sobre la venta sin IVA, en proporción a lo cobrado, y su libro no se edita.
- Todo comprobante cuadra y no se edita ni se borra: lo exige la base de datos, no solo la pantalla.
- Un periodo cerrado no recibe comprobantes. Lo que llega tarde entra el primer día abierto.
- Una nómina aprobada no cambia. Se anula, si no tiene pagos, y se hace de nuevo.
- El dinero se guarda como decimal exacto. Las retenciones se redondean al peso.

## Lo que hace solo

- **Facturas electrónicas:** lee XML y ZIP de la DIAN (anexo técnico 1.9). Si el tercero tiene una
  factura anterior, repite el producto y las retenciones vigentes. Leer el XML no prueba que sea
  auténtico: cada documento enlaza la consulta del CUFE en la DIAN.
- **Banco:** lee extractos en CSV o Excel y concilia lo que solo tiene una opción posible.
- **Plan de cuentas:** se carga desde el Excel de Siigo o uno con Código y Nombre. Si el NIT del
  archivo es de otra empresa, pide confirmar que ya se quitaron sus datos. Solo reciben movimientos
  los auxiliares de 8 números o sus subauxiliares de 10. Al crear el primer auxiliar de una
  subcuenta, lo que usaba la subcuenta pasa a él. Se descarga en Excel, se corrige y se vuelve a
  cargar.
- **Productos y servicios:** cada uno está atado a su cuenta contable y, si se vende, a la de
  devoluciones que usa la nota crédito. Una factura puede llevar varios y cada uno entra a su
  cuenta. La pantalla del documento muestra el comprobante. Son servicios: no hay cuentas de
  inventario ni de costo de ventas.
- **Cuentas programadas:** el servicio `tareas` las registra cada mes (`python -m app.tareas`).
- **Avisos:** vencimientos, documento soporte, recibo de compras a crédito, contratos y calendario.

- **Contabilidad:** cada documento, pago, entrada, salida y nómina produce su comprobante. Si falta
  una cuenta, la operación sigue y queda en la lista de pendientes. Hay diario, mayor, balance de
  prueba, estado de resultados, situación financiera, Excel, cierre de periodo y cierre anual.
- **Nómina:** novedades, seguridad social, retención, prestaciones, prima, cesantías, liquidación
  final, desprendible en PDF y pagos. Los valores legales de 2026 y 2027 están en `app/legales.py`
  con sus fuentes: el contador debe confirmarlos antes de una nómina real.
- **Nómina electrónica:** un documento firmado por contrato y mes, según el
  esquema `NominaIndividual` 1.0.6, con notas para reemplazar o eliminar cuando la nómina cambia.
- **PILA:** Excel con los datos de cada empleado, con el número de campo de la norma, para
  digitarlos en la página del operador.
- **Impuestos:** borradores de IVA (formulario 300), retención en la fuente (350) e ICA, con el
  documento del que sale cada valor. Exógena en Excel: 1001, 1003, 1005, 1006, 1007, 1008, 1009 y
  2276, con lo que falta por completar.
- **Documentos electrónicos:** factura de venta y documento soporte, con sus notas de anulación, en
  XML firmado y PDF con código QR.

## Lo que falta

- Probar el envío con la DIAN: habilitación, numeración y certificado digital de la empresa.
- Archivo plano de la planilla de aportes, para subirla sin digitar.
- Confirmar el CUNE de la nómina electrónica en la habilitación: el ejemplo del anexo no se puede
  reproducir con los datos que publica.
- Notas débito, notas parciales y lectura de notas crédito recibidas.
- Reglas de la reforma pensional, aportes durante licencias no remuneradas y cálculo de la
  indemnización por despido.
- Formato 1010 de socios, archivos XML de la exógena, declaraciones del régimen SIMPLE y activos
  fijos con depreciación automática.

## Publicarlo en un servidor

1. En `.env`, usa `COOKIE_SEGURA=true` y un `PUERTO` libre, por ejemplo `8100`.
2. `docker compose up -d --build`. La aplicación solo escucha en `127.0.0.1` y la base no publica puertos.
3. Copia `despliegue/nginx.conf` como un sitio nuevo y ejecuta `nginx -t` antes de recargar.
4. Pide el certificado con el comando que está al inicio de ese archivo.

## Dar o recuperar el acceso de un administrador

`docker compose exec app python -m app.administrador --nit NIT --correo CORREO --nombre NOMBRE`
imprime una contraseña temporal. El sistema obliga a cambiarla al entrar. Si la persona perdió el
celular y sus códigos de recuperación, agrega `--quitar-segundo-paso`.

## Copias de seguridad

`despliegue/respaldo.sh` guarda la base, los soportes y el `.env` en `/var/backups/tecco-contable`
y conserva 30 días. Para programarlo cada día, copia `tecco-contable-respaldo.service` y `.timer` a
`/etc/systemd/system` y ejecuta `systemctl enable --now tecco-contable-respaldo.timer`.

- `despliegue/probar-respaldo.sh ARCHIVO` lo restaura en una base temporal y cuenta lo que hay.
- `despliegue/traer-respaldos.sh usuario@servidor` lo copia a un Mac, que conserva 90 días.

El archivo contiene las claves del sistema: trátalo como una contraseña. Para restaurar en un
servidor nuevo, con el código ya clonado:

```bash
tar -xzf contable-FECHA.tar.gz && mv env .env
docker compose up -d --wait db
docker compose exec -T db pg_restore -U contable -d contable --exit-on-error < base.dump
docker compose up -d --build
docker compose exec -T app tar -C /datos -xf - < soportes.tar
```

`SECRET_KEY` cifra el segundo paso. Si la cambias, hay que restablecer a cada persona con
`--quitar-segundo-paso`.

## Antes de usarlo en producción

- Publicarlo con HTTPS detrás de un proxy y con `COOKIE_SEGURA=true`.
- Programar las copias de seguridad y probar que se restauran.
