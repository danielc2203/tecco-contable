"""Carga una empresa ficticia para mostrar la herramienta: python -m app.demo

Solo funciona con la base vacía. Lee la clave de la entrada estándar.
Con --funciones agrega contrato, cuenta programada, calendario y extracto a la empresa
ficticia que ya existe.
"""

import getpass
import sys
import uuid
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select

from app import banco, contratos, programados
from app import servicios as s
from app.db import fabrica
from app.models import (
    BaseRetencion,
    Concepto,
    Contrato,
    Empresa,
    Membresia,
    Rol,
    Tercero,
    TipoConcepto,
    TipoDocumento,
)

CORREO = "demo@ejemplo.co"
NIT = "900123456-8"
NIT_PROVEEDOR = f"900000001-{s.digito_verificacion('900000001')}"


def cargar(db, clave: str) -> None:
    if db.scalar(select(Empresa.id).limit(1)):
        raise s.ErrorNegocio("La base ya tiene una empresa. No se cargó nada.")
    empresa, usuario = s.crear_empresa(
        db, nombre="Empresa de demostración", nit=NIT, correo=CORREO,
        nombre_usuario="Persona Demo", clave=clave,
    )  # fmt: skip
    ctx = s.Contexto(db, empresa, usuario, Rol.ADMINISTRADOR)
    hoy = s.hoy()

    def tercero(nombre: str, tipo: str, numero: str, obligado: bool) -> Tercero:
        return s.guardar_tercero(
            ctx, id_=None, tipo_identificacion=tipo, identificacion=numero, nombre=nombre,
            correo="", obligado_a_facturar=obligado, datos_pago="Banco Ejemplo, 000-000",
        )  # fmt: skip

    def concepto(tipo: TipoConcepto, nombre: str):
        return s.guardar_concepto(ctx, id_=None, tipo=tipo, nombre=nombre, cuenta="", activo=True)

    def documento(tipo, quien, que, numero, subtotal, iva="0", vence=0, tarifas=()):
        datos = s.DatosDocumento(
            ficha=uuid.uuid4(), tipo=tipo, tercero_id=quien.id, concepto_id=que.id, numero=numero,
            descripcion="Servicio ficticio de demostración", fecha=hoy - timedelta(days=12),
            vence=hoy + timedelta(days=vence), subtotal=Decimal(subtotal), iva=Decimal(iva),
            tarifas=list(tarifas),
        )  # fmt: skip
        return s.guardar_documento(ctx, datos)

    contratista = tercero("Contratista de ejemplo", "CC", "1000001", False)
    proveedor = tercero("Proveedor de ejemplo SAS", "NIT", NIT_PROVEEDOR, True)
    gasto = concepto(TipoConcepto.GASTO, "Honorarios")
    ingreso = concepto(TipoConcepto.INGRESO, "Desarrollo de software")
    banco = concepto(TipoConcepto.BANCO, "Cuenta corriente")
    retencion = s.crear_tarifa(
        ctx, nombre="Retención ficticia", base=BaseRetencion.SUBTOTAL, porcentaje=Decimal(10),
        base_minima=Decimal(0), cuenta="", desde=hoy - timedelta(days=60),
    )  # fmt: skip

    tipo = TipoDocumento
    cuenta = documento(
        tipo.CUENTA_COBRO, contratista, gasto, "001", "2500000", vence=-3, tarifas=[retencion.id]
    )
    s.aprobar(ctx, cuenta.id)
    s.registrar_pago(
        ctx, cuenta.id, ficha=uuid.uuid4(), banco_id=banco.id, fecha=hoy,
        valor=Decimal(1000000), referencia="TRX-001",
    )  # fmt: skip
    documento(tipo.CUENTA_COBRO, contratista, gasto, "002", "1800000", vence=10)
    factura = documento(
        tipo.FACTURA_RECIBIDA, proveedor, gasto, "FV-88", "3000000", iva="570000", vence=15
    )
    s.aprobar(ctx, factura.id)
    documento(tipo.FACTURA_EMITIDA, proveedor, ingreso, "FE-1", "8000000", iva="1520000", vence=20)
    completar(ctx)


def completar(ctx: s.Contexto) -> None:
    """Ejemplos de contratos, cuentas programadas, calendario y banco."""
    if ctx.empresa.nit != NIT or ctx.db.scalar(ctx.listar(Contrato).limit(1)):
        raise s.ErrorNegocio("No es la empresa ficticia o ya tiene contratos. No se cargó nada.")
    hoy = s.hoy()

    def primero(modelo, *filtros):
        return ctx.db.scalars(ctx.listar(modelo, *filtros).order_by(modelo.id)).first()

    proveedor = primero(Tercero, Tercero.identificacion == NIT_PROVEEDOR)
    gasto = primero(Concepto, Concepto.tipo == TipoConcepto.GASTO)
    cuenta = primero(Concepto, Concepto.tipo == TipoConcepto.BANCO)
    contratos.guardar(
        ctx, id_=None, tercero_id=proveedor.id, numero="CTO-001", objeto="Desarrollo ficticio",
        valor=Decimal(40000000), inicio=hoy - timedelta(days=20), fin=hoy + timedelta(days=100),
        reserva_porcentaje=None, activo=True,
    )  # fmt: skip
    programados.crear(
        ctx, tipo=TipoDocumento.FACTURA_RECIBIDA, tercero_id=proveedor.id, concepto_id=gasto.id,
        descripcion="Servidores en la nube", subtotal=Decimal(300000), iva=Decimal(57000),
        dia=2 if hoy.day == 1 else 1, plazo=10, hasta=None,
    )  # fmt: skip
    programados.agregar_obligacion(ctx, "Fecha tributaria ficticia", hoy + timedelta(days=12))
    s.guardar_concepto(
        ctx, id_=cuenta.id, tipo=cuenta.tipo, nombre=cuenta.nombre, cuenta=cuenta.cuenta,
        activo=True, saldo_inicial=Decimal(6000000),
    )  # fmt: skip
    banco.importar(
        ctx, cuenta.id, "extracto-ficticio.csv",
        f"Fecha;Descripcion;Referencia;Valor\n{hoy};PAGO CONTRATISTA;TRX-001;-1.000.000\n"
        f"{hoy};PROVEEDOR DE EJEMPLO SAS;ABONO FV-88;-3.570.000\n{hoy};GMF 4X1000;;-4.000\n"
        .encode(),
    )  # fmt: skip


def main() -> None:
    if "--funciones" in sys.argv:
        with fabrica()() as db:
            miembro = db.scalar(
                select(Membresia)
                .join(Empresa)
                .where(Empresa.nit == NIT, Membresia.activa, Membresia.rol == Rol.ADMINISTRADOR)
            )
            if miembro is None:
                raise SystemExit("No existe la empresa ficticia")
            try:
                completar(s.Contexto(db, miembro.empresa, miembro.usuario, miembro.rol, True))
            except s.ErrorNegocio as e:
                raise SystemExit(str(e)) from e
        print("Listo. Se agregaron los ejemplos.")
        return
    if sys.stdin.isatty():
        clave = getpass.getpass("Clave (mínimo 12 caracteres): ")
    else:
        clave = sys.stdin.readline().rstrip("\n")
    with fabrica()() as db:
        try:
            cargar(db, clave)
        except (s.ErrorNegocio, ValueError) as e:
            raise SystemExit(str(e)) from e
    print(f"Listo. Entra con {CORREO}.")


if __name__ == "__main__":
    main()
