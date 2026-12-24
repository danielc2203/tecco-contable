"""Crea un administrador o le restablece la contraseña:

python -m app.administrador --nit 900123456-8 --correo ana@empresa.co --nombre "Ana Pérez"

Imprime una contraseña temporal. El sistema obliga a cambiarla al entrar.
"""

import argparse
import secrets

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import fabrica
from app.models import Auditoria, Empresa, Membresia, Rol, Usuario
from app.segundo_paso import quitar
from app.seguridad import cifrar_clave, normalizar_correo

# Sin caracteres que se confundan al copiarlos: 0/O, 1/l/I.
ALFABETO = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def dar_acceso(
    db: Session, *, nit: str, correo: str, nombre: str, quitar_segundo_paso: bool = False
) -> str:
    empresa = db.scalar(select(Empresa).where(Empresa.nit == nit))
    if empresa is None:
        raise ValueError("No hay una empresa con ese NIT")
    correo = normalizar_correo(correo)
    clave = "".join(secrets.choice(ALFABETO) for _ in range(20))

    usuario = db.scalar(select(Usuario).where(Usuario.correo == correo).with_for_update())
    accion = "crear" if usuario is None else "restablecer"
    if usuario is None:
        if not nombre.strip():
            raise ValueError("Escribe el nombre")
        usuario = Usuario(correo=correo, nombre=nombre.strip(), clave_hash=cifrar_clave(clave))
        db.add(usuario)
        db.flush()
    else:
        usuario.clave_hash = cifrar_clave(clave)
        usuario.debe_cambiar_clave = True
        usuario.version_sesion += 1
        usuario.intentos_fallidos = 0
        usuario.bloqueado_hasta = None
        if quitar_segundo_paso:
            quitar(usuario)

    membresia = db.get(Membresia, (empresa.id, usuario.id))
    if membresia is None:
        db.add(Membresia(empresa_id=empresa.id, usuario_id=usuario.id, rol=Rol.ADMINISTRADOR))
    else:
        membresia.rol, membresia.activa = Rol.ADMINISTRADOR, True
    db.add(
        Auditoria(
            empresa_id=empresa.id, usuario_id=None, accion=accion, entidad="usuario",
            entidad_id=str(usuario.id), detalle={
                "correo": correo, "rol": "administrador", "quita_segundo_paso": quitar_segundo_paso
            },
        )
    )  # fmt: skip
    db.commit()
    return clave


def main() -> None:
    p = argparse.ArgumentParser(description="Crea un administrador o restablece su contraseña")
    p.add_argument("--nit", required=True)
    p.add_argument("--correo", required=True)
    p.add_argument("--nombre", default="")
    p.add_argument(
        "--quitar-segundo-paso", action="store_true", help="si perdió el celular y los códigos"
    )
    datos = p.parse_args()
    with fabrica()() as db:
        try:
            clave = dar_acceso(db, **vars(datos))
        except ValueError as e:
            raise SystemExit(str(e)) from e
    print(f"Contraseña temporal: {clave}")


if __name__ == "__main__":
    main()
