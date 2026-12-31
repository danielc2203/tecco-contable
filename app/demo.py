"""Carga una empresa ficticia para mostrar la herramienta: python -m app.demo

Solo funciona con la base vacía. Lee la clave de la entrada estándar.
Con --funciones agrega contrato, cuenta programada, calendario y extracto a la empresa
ficticia que ya existe. Con --mes agrega un mes completo: ventas, compras, bancos, nómina,
comprobantes y un documento electrónico de prueba. Con --dian separa los nombres de las personas
y firma la nómina electrónica de los meses ya cargados.
"""

import getpass
import sys
import uuid
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select

from app import (
    banco,
    caja,
    contabilidad,
    contratos,
    emision,
    nomina,
    nomina_electronica,
    plan,
    programados,
    ubl,
)
from app import servicios as s
from app.db import fabrica
from app.legales import parametros
from app.models import (
    Asiento,
    BaseRetencion,
    Concepto,
    Contrato,
    Empresa,
    EstadoNomina,
    Membresia,
    MovimientoBanco,
    Nomina,
    Rol,
    Tercero,
    TipoCaja,
    TipoConcepto,
    TipoDocumento,
    TipoEmitido,
    TipoNomina,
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
        tipo.FACTURA_RECIBIDA, proveedor, gasto, "FV-88", "3000000", iva="57000001", vence=15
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


def mes_completo(ctx: s.Contexto) -> str:
    """Un mes de una empresa inventada, para ver todos los libros con datos.

    Usa el mes en curso si ya va terminando y, si no, el anterior.
    """
    db = ctx.db
    if ctx.empresa.nit != NIT or db.scalar(ctx.listar(Nomina).limit(1)):
        raise s.ErrorNegocio("No es la empresa ficticia o ya tiene el mes cargado")
    if db.scalar(ctx.listar(Asiento, Asiento.ficha.is_not(None)).limit(1)):
        raise s.ErrorNegocio("La empresa ficticia ya tiene comprobantes propios. No se cargó nada")
    hoy, un_dia = s.hoy(), timedelta(days=1)
    inicio = hoy.replace(day=1) if hoy.day >= 28 else (hoy.replace(day=1) - un_dia).replace(day=1)
    fin = min(hoy, nomina.periodo(TipoNomina.MENSUAL, inicio.year, inicio.month)[1])
    antes = (inicio - un_dia).replace(day=1)
    apertura = antes - un_dia

    def dia(n: int) -> date:
        return inicio.replace(day=n)

    # ---------- Cuentas ----------
    plan.cargar_basico(ctx)

    def concepto(tipo: TipoConcepto, nombre: str, cuenta: str, id_=None, **kw) -> Concepto:
        return s.guardar_concepto(
            ctx, id_=id_, tipo=tipo, nombre=nombre, cuenta=cuenta, activo=True, **kw
        )

    usuales = {
        TipoConcepto.GASTO: "51103501", TipoConcepto.INGRESO: "41554001",
        TipoConcepto.BANCO: "11100501",
    }  # fmt: skip
    for c in db.scalars(ctx.listar(Concepto, Concepto.cuenta == "")).all():
        concepto(c.tipo, c.nombre, usuales[c.tipo], c.id)
    contabilidad.guardar_papeles(ctx, contabilidad.propuestas(ctx))
    corriente = db.scalar(
        ctx.listar(Concepto, Concepto.tipo == TipoConcepto.BANCO).order_by(Concepto.id)
    )
    concepto(
        corriente.tipo, corriente.nombre, corriente.cuenta, corriente.id,
        saldo_inicial=Decimal(60000000),
    )  # fmt: skip
    for m in db.scalars(ctx.listar(MovimientoBanco, MovimientoBanco.motivo != "")).all():
        motivo = m.motivo
        banco.deshacer(ctx, m.id)
        banco.explicar(ctx, m.id, motivo, "51151001")
    ahorros = concepto(TipoConcepto.BANCO, "Cuenta de ahorros", "11200501")
    plan.agregar(ctx, "41554002", "Soporte y mantenimiento")
    ventas = concepto(
        TipoConcepto.INGRESO, "Proyectos de software", "41554001",
        producto=s.DatosProducto(codigo="PRO", cuenta_devoluciones="41750501"),
    )  # fmt: skip
    soporte = concepto(
        TipoConcepto.INGRESO, "Hora de soporte", "41554002",
        producto=s.DatosProducto(
            codigo="SOP", unidad="HUR", precio=Decimal(120000), cuenta_devoluciones="41750501"
        ),
    )  # fmt: skip
    nube = concepto(TipoConcepto.GASTO, "Nube e internet", "51355501")
    arriendo = concepto(TipoConcepto.GASTO, "Arriendo de oficina", "51201001")
    papeleria = concepto(TipoConcepto.GASTO, "Papelería", "51953001")
    contable = concepto(TipoConcepto.GASTO, "Asesoría contable", "51103001")

    def tarifa(nombre: str, porcentaje: str, cuenta: str) -> int:
        return s.crear_tarifa(
            ctx, nombre=nombre, base=BaseRetencion.SUBTOTAL, porcentaje=Decimal(porcentaje),
            base_minima=Decimal(0), cuenta=cuenta, cuenta_a_favor="13551501", desde=antes,
        ).id  # fmt: skip

    honorarios = tarifa("Honorarios (ejemplo)", "10", "23651501")
    servicios = tarifa("Software (ejemplo)", "3.5", "23652501")
    arrendamientos = tarifa("Arrendamientos (ejemplo)", "3.5", "23653001")

    # ---------- Personas ----------
    lugar = dict(direccion="Calle 1 # 2-3", municipio="11001", codigo_postal="110111")

    def tercero(nombre: str, numero: str, natural: bool) -> Tercero:
        if not natural:
            numero = f"{numero}-{s.digito_verificacion(numero)}"
        return s.guardar_tercero(
            ctx, id_=None, tipo_identificacion="CC" if natural else "NIT", identificacion=numero,
            nombre=nombre, correo="nadie@ejemplo.co", obligado_a_facturar=not natural,
            datos_pago="Banco Ejemplo, 000-000",
            dian=dict(
                **lugar, telefono="", persona_natural=natural, responsabilidades=[],
                responsable_iva=not natural,
            ),
        )  # fmt: skip

    cliente = tercero("Cliente de ejemplo SAS", "900000002", False)
    proveedor = tercero("Nube de ejemplo SAS", "900000003", False)
    inmobiliaria = tercero("Inmobiliaria de ejemplo SAS", "900000004", False)
    contador = tercero("Contador de ejemplo", "1000011", True)
    laura, pedro = (
        tercero(n, c, True) for n, c in (("Laura Ejemplo", "1000012"), ("Pedro Ejemplo", "1000013"))
    )
    minimo = parametros(fin).minimo
    for quien, cargo, salario, dependientes in (
        (laura, "Desarrolladora", 4 * minimo, True),
        (pedro, "Auxiliar administrativo", minimo, False),
    ):
        nomina.guardar_empleado(
            ctx, id_=None, tercero_id=quien.id, cargo=cargo, tipo_contrato="indefinido",
            inicio=antes, fin=None, salario=salario, integral=False, riesgo=1, auxilio=True,
            pensionado=False, dependientes=dependientes, vivienda=Decimal(0),
            prepagada=Decimal(0), eps="EPS de ejemplo", fondo_pension="Fondo de ejemplo",
            fondo_cesantias="Fondo de ejemplo",
        )  # fmt: skip

    def manual(cuando: date, que: str, *renglones: tuple[str, int, int]) -> None:
        contabilidad.registrar_manual(
            ctx, ficha=uuid.uuid4(), fecha=cuando, descripcion=que,
            renglones=[
                contabilidad.Renglon(c, None, Decimal(d), Decimal(h)) for c, d, h in renglones
            ],
        )  # fmt: skip

    manual(
        apertura, "Saldos iniciales de la empresa ficticia", ("11100501", 60000000, 0),
        ("15280501", 12000000, 0), ("31051001", 128000000, 0), ("31050501", 0, 200000000),
    )  # fmt: skip

    # ---------- Entradas, salidas, ventas y compras ----------
    extracto: list[tuple[date, str, str, Decimal]] = []

    def mover(cuando: date, tipo: TipoCaja, valor: int, que: str, cuenta="", destino=None) -> None:
        referencia = f"M{len(extracto) + 1:03}"
        caja.registrar(
            ctx, ficha=uuid.uuid4(), tipo=tipo, fecha=cuando, banco_id=corriente.id,
            valor=Decimal(valor), descripcion=que, cuenta=cuenta, referencia=referencia,
            destino_id=destino,
        )  # fmt: skip
        signo = 1 if tipo == TipoCaja.ENTRADA else -1
        extracto.append((cuando, que, referencia, Decimal(signo * valor)))

    def documento(tipo, quien, que, numero, cuando, detalle, subtotal, tarifas, pago=None):
        tasa = Decimal("0.19") if tipo != TipoDocumento.CUENTA_COBRO else Decimal(0)
        d = s.guardar_documento(
            ctx,
            s.DatosDocumento(
                ficha=uuid.uuid4(), tipo=tipo, tercero_id=quien.id, concepto_id=que.id,
                numero=numero, descripcion=detalle, fecha=cuando,
                vence=max(cuando + timedelta(days=30), hoy), subtotal=Decimal(subtotal),
                iva=Decimal(subtotal) * tasa, tarifas=tarifas,
            ),
        )  # fmt: skip
        if d.estado == s.Estado.RADICADA:
            s.aprobar(ctx, d.id)
        if pago:
            referencia = f"D{d.id:03}"
            s.registrar_pago(
                ctx, d.id, ficha=uuid.uuid4(), banco_id=corriente.id, fecha=pago, valor=d.neto,
                referencia=referencia,
            )  # fmt: skip
            signo = 1 if tipo == TipoDocumento.FACTURA_EMITIDA else -1
            extracto.append((pago, quien.nombre, referencia, signo * d.neto))
        return d

    compra, venta = TipoDocumento.FACTURA_RECIBIDA, TipoDocumento.FACTURA_EMITIDA
    mover(dia(2), TipoCaja.ENTRADA, 15000000, "Aporte de capital de los socios", "31051001")
    mover(dia(3), TipoCaja.TRASLADO, 10000000, "Traslado a ahorros", destino=ahorros.id)
    documento(venta, cliente, ventas, "EJ-101", dia(4), "Portal web, primera entrega", 35000000,
              [servicios], dia(15))  # fmt: skip
    documento(venta, cliente, ventas, "EJ-102", dia(22), "Portal web, segunda entrega", 18000000,
              [servicios])  # fmt: skip
    documento(compra, inmobiliaria, arriendo, "ARR-12", dia(5), "Arriendo del mes", 2500000,
              [arrendamientos], dia(5))  # fmt: skip
    documento(compra, proveedor, nube, "NUB-77", dia(8), "Servidores y dominios", 1200000, [],
              dia(12))  # fmt: skip
    documento(compra, proveedor, papeleria, "NUB-81", dia(18), "Papelería y tóner", 280000, [])
    cobro = documento(
        TipoDocumento.CUENTA_COBRO, contador, contable, "7", dia(20), "Asesoría contable del mes",
        1800000, [honorarios], dia(23),
    )  # fmt: skip
    mover(dia(16), TipoCaja.SALIDA, 214000, "Energía y teléfono", "51353001")

    # ---------- Nómina ----------
    def liquidar(tipo: TipoNomina, mes: date, pago: date, planilla: date | None) -> None:
        n = nomina.crear(ctx, tipo, mes.year, mes.month)
        if mes == inicio and tipo == TipoNomina.MENSUAL:
            uno, otro = n.volantes
            nomina.guardar_novedades(ctx, uno.id, {"valores": {"bonificacion": Decimal(300000)}})
            nomina.guardar_novedades(
                ctx, otro.id,
                {"dias": {"incapacidad_comun": Decimal(2)}, "horas": {"extra_diurna": Decimal(6)}},
            )  # fmt: skip
        nomina.aprobar(ctx, n.id)
        datos = dict(banco_id=corriente.id, referencia=f"N{n.id:03}")
        nomina.pagar(ctx, n.id, fecha=pago, **datos)
        if planilla:
            nomina.pagar_planilla(ctx, n.id, fecha=planilla, **datos)
        for m in nomina.pagos_vigentes(ctx, n).values():
            if m.fecha >= inicio:
                quien = m.tercero.nombre if m.tercero_id else "PLANILLA DE APORTES"
                extracto.append((m.fecha, quien, m.referencia, -m.valor))

    liquidar(TipoNomina.MENSUAL, antes, inicio - un_dia, dia(10))
    if inicio.month in (6, 12):
        liquidar(TipoNomina.PRIMA, inicio, dia(18), None)
    liquidar(TipoNomina.MENSUAL, inicio, fin, None)
    manual(
        fin, "Depreciación de los computadores", ("51602001", 333333, 0), ("15922001", 0, 333333)
    )

    # ---------- Banco: todo cruza solo y quedan dos líneas para practicar ----------
    extracto += [(fin, "GMF 4X1000", "", Decimal(-186400)), (fin, "CUOTA DE MANEJO", "",
                                                           Decimal(-23800))]  # fmt: skip
    lineas = "\n".join(f"{f};{d};{r};{v}" for f, d, r, v in sorted(extracto))
    banco.importar(
        ctx, corriente.id, "extracto-del-mes-ficticio.csv",
        f"Fecha;Descripcion;Referencia;Valor\n{lineas}\n".encode(),
    )  # fmt: skip

    # ---------- Documentos electrónicos de prueba ----------
    emision.guardar_fiscales(
        ctx, **lugar, telefono="6010000000", correo="facturas@ejemplo.co", responsabilidades=[],
        responsable_iva=True,
    )  # fmt: skip
    emision.preparar_pruebas(ctx)
    emision.emitir(
        ctx,
        emision.DatosEmision(
            ficha=uuid.uuid4(), tipo=TipoEmitido.FACTURA, tercero_id=cliente.id,
            vence=hoy + timedelta(days=30), medio_pago="47", concepto_id=soporte.id,
            lineas=[
                ubl.Linea("Soporte técnico del portal", soporte.codigo, Decimal(10),
                          soporte.unidad, soporte.precio, Decimal(19))
            ],
        ),
    )  # fmt: skip
    emision.emitir(
        ctx,
        emision.DatosEmision(
            ficha=uuid.uuid4(), tipo=TipoEmitido.SOPORTE, tercero_id=contador.id, vence=hoy,
            medio_pago="47", documento_id=cobro.id,
            lineas=[ubl.Linea(cobro.descripcion, "", Decimal(1), "94", cobro.subtotal, None)],
        ),
    )  # fmt: skip
    quedan = contabilidad.contabilizar(ctx)
    return (
        f"Mes {inicio:%Y-%m} cargado. Registros sin contabilizar: {len(quedan)}. {para_dian(ctx)}"
    )


def para_dian(ctx: s.Contexto) -> str:
    """Lo que piden la nómina electrónica y la exógena. Repetirlo no duplica nada."""
    if ctx.empresa.nit != NIT:
        raise s.ErrorNegocio("No es la empresa ficticia. No se cargó nada")
    for t in ctx.db.scalars(ctx.listar(Tercero)):
        if t.tipo_identificacion == "CC" and not t.primer_nombre:
            t.primer_nombre, t.primer_apellido = t.nombre.split()[0].upper(), "EJEMPLO"
            t.persona_natural = True
        if not t.municipio:
            t.direccion, t.municipio = "Calle 1 # 2-3", "11001"
    ctx.db.commit()
    emision.preparar_pruebas(ctx)
    firmados, faltas = 0, []
    meses = ctx.db.scalars(
        ctx.listar(Nomina, Nomina.estado == EstadoNomina.APROBADA).order_by(Nomina.hasta)
    )
    for ano, mes in dict.fromkeys((n.hasta.year, n.hasta.month) for n in meses):
        nuevos, faltan = nomina_electronica.generar(ctx, ano, mes)
        firmados, faltas = firmados + nuevos, faltas + faltan
    return " ".join([f"Documentos de nómina electrónica firmados: {firmados}.", *faltas])


def main() -> None:
    opciones = {"--funciones": completar, "--mes": mes_completo, "--dian": para_dian}
    if pedida := next((o for o in opciones if o in sys.argv), None):
        with fabrica()() as db:
            miembro = db.scalar(
                select(Membresia)
                .join(Empresa)
                .where(Empresa.nit == NIT, Membresia.activa, Membresia.rol == Rol.ADMINISTRADOR)
            )
            if miembro is None:
                raise SystemExit("No existe la empresa ficticia")
            try:
                hecho = opciones[pedida](
                    s.Contexto(db, miembro.empresa, miembro.usuario, miembro.rol, True)
                )
            except s.ErrorNegocio as e:
                raise SystemExit(str(e)) from e
        print(hecho or "Listo. Se agregaron los ejemplos.")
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
