"""Crea la empresa y su primer administrador: python -m app.cli"""

import getpass

from app.db import fabrica
from app.servicios import ErrorNegocio, crear_empresa


def main() -> None:
    nombre = input("Nombre de la empresa: ")
    nit = input("NIT con dígito de verificación: ")
    usuario = input("Tu nombre: ")
    correo = input("Tu correo: ")
    clave = getpass.getpass("Clave (mínimo 12 caracteres): ")
    if clave != getpass.getpass("Repite la clave: "):
        raise SystemExit("Las claves no coinciden")
    with fabrica()() as db:
        try:
            crear_empresa(
                db, nombre=nombre, nit=nit, correo=correo, nombre_usuario=usuario, clave=clave
            )
        except (ErrorNegocio, ValueError) as e:
            raise SystemExit(str(e)) from e
    print("Listo. Ya puedes entrar con ese correo.")


if __name__ == "__main__":
    main()
