"""Carga una empresa ficticia para mostrar la herramienta: python -m app.demo

Solo funciona con la base vacía. Lee la clave de la entrada estándar.
"""

import getpass
import sys
import uuid
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select

from app import servicios as s
from app.db import fabrica
from app.models import BaseRetencion, Empresa, Rol, Tercero, TipoConcepto, TipoDocumento

CORREO = "demo@ejemplo.co"


def cargar(db, clave: str) -> None:
    if db.scalar(select(Empresa.id).limit(1)):
        raise s.ErrorNegocio("La base ya tiene una empresa. No se cargó nada.")
    empresa, usuario = s.crear_empresa(
        db, nombre="Empresa de demostración", nit="900123456-8", correo=CORREO,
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
    nit = "900000001"
    proveedor = tercero(
        "Proveedor de ejemplo SAS", "NIT", f"{nit}-{s.digito_verificacion(nit)}", True
    )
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


def main() -> None:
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
