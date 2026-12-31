"""Tarea de cada hora: python -m app.tareas

Registra las cuentas programadas que ya tocan y arma los comprobantes que falten.
Repetirla no duplica nada.
"""

import logging
import sys
import time

from sqlalchemy import func, select

from app import programados
from app import servicios as s
from app.db import fabrica
from app.models import Empresa, Membresia, Programado, Rol, Usuario

registro = logging.getLogger("tareas")


def ejecutar() -> int:
    nuevas = 0
    with fabrica()() as db:
        pendientes = db.execute(
            select(Programado.id, Programado.empresa_id).where(Programado.activo)
        ).all()
    for id_, empresa_id in pendientes:
        # Cada una con su sesión: el fallo de una empresa no detiene a las demás.
        with fabrica()() as db:
            try:
                programado = db.get(Programado, id_)
                ctx = s.Contexto(
                    db, db.get(Empresa, empresa_id), db.get(Usuario, programado.creado_por),
                    Rol.OPERADOR, automatico=True,
                )  # fmt: skip
                nuevas += programados.generar(ctx, programado)
            except Exception:
                registro.exception("No se pudo procesar la cuenta programada %s", id_)
    return nuevas


def contabilizar() -> None:
    """Recoge lo que haya quedado sin comprobante, por ejemplo tras definir una cuenta."""
    with fabrica()() as db:
        duenos = db.execute(
            select(Membresia.empresa_id, func.min(Membresia.usuario_id))
            .where(Membresia.rol == Rol.ADMINISTRADOR, Membresia.activa)
            .group_by(Membresia.empresa_id)
        ).all()
    for empresa_id, usuario_id in duenos:
        with fabrica()() as db:
            try:
                s.contabilizar(
                    s.Contexto(
                        db, db.get(Empresa, empresa_id), db.get(Usuario, usuario_id),
                        Rol.ADMINISTRADOR, automatico=True,
                    )
                )  # fmt: skip
            except Exception:
                registro.exception("No se pudo contabilizar la empresa %s", empresa_id)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    while True:
        try:
            if nuevas := ejecutar():
                registro.info("Cuentas programadas registradas: %s", nuevas)
            contabilizar()
        except Exception:
            registro.exception("La tarea falló. Se repite en una hora")
        if "--una-vez" in sys.argv:
            return
        time.sleep(3600)


if __name__ == "__main__":
    main()
