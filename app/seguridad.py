import re
from datetime import UTC, datetime, timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Rol, Usuario

_hasher = PasswordHasher()
# Se verifica cuando el correo no existe, para que ambos casos tarden lo mismo.
_HASH_FALSO = _hasher.hash("clave-que-nadie-usa")

MAX_INTENTOS = 5
BLOQUEO = timedelta(minutes=15)
CLAVE_MINIMA = 12

PERMISOS: dict[str, set[Rol]] = {
    "registrar": {Rol.ADMINISTRADOR, Rol.OPERADOR},
    "aprobar": {Rol.ADMINISTRADOR, Rol.APROBADOR},
    "pagar": {Rol.ADMINISTRADOR, Rol.OPERADOR},
    "parametrizar": {Rol.ADMINISTRADOR, Rol.CONTADOR},
    "nomina": {Rol.ADMINISTRADOR, Rol.CONTADOR},
    # Los demás no ven los cálculos. Quien lleva el banco sí ve cada pago que salió.
    "ver_nomina": {Rol.ADMINISTRADOR, Rol.CONTADOR, Rol.APROBADOR},
    "libros": {Rol.ADMINISTRADOR, Rol.CONTADOR, Rol.APROBADOR},
    "contabilizar": {Rol.ADMINISTRADOR, Rol.CONTADOR},
    "exportar": {Rol.ADMINISTRADOR, Rol.CONTADOR},
    "administrar": {Rol.ADMINISTRADOR},
}


def puede(rol: Rol, permiso: str) -> bool:
    return rol in PERMISOS[permiso]


def cifrar_clave(clave: str) -> str:
    if len(clave) < CLAVE_MINIMA:
        raise ValueError(f"La contraseña debe tener al menos {CLAVE_MINIMA} caracteres")
    return _hasher.hash(clave)


def verificar_clave(hash_guardado: str, clave: str) -> bool:
    try:
        return _hasher.verify(hash_guardado, clave)
    except (VerificationError, InvalidHashError):
        return False


def normalizar_correo(correo: str) -> str:
    correo = correo.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", correo) or len(correo) > 254:
        raise ValueError("El correo no es válido")
    return correo


def bloqueado(usuario: Usuario) -> bool:
    return usuario.bloqueado_hasta is not None and usuario.bloqueado_hasta > datetime.now(UTC)


def registrar_fallo(usuario: Usuario) -> None:
    usuario.intentos_fallidos += 1
    if usuario.intentos_fallidos >= MAX_INTENTOS:
        usuario.bloqueado_hasta = datetime.now(UTC) + BLOQUEO
        usuario.intentos_fallidos = 0


def registrar_ingreso(usuario: Usuario) -> None:
    usuario.intentos_fallidos = 0
    usuario.bloqueado_hasta = None


def autenticar(db: Session, correo: str, clave: str) -> Usuario | None:
    """Devuelve el usuario o None. Tras varios fallos bloquea la cuenta un rato."""
    usuario = db.scalar(
        select(Usuario).where(Usuario.correo == correo.strip().lower()).with_for_update()
    )
    if usuario is None:
        verificar_clave(_HASH_FALSO, clave)
        return None
    if bloqueado(usuario):
        verificar_clave(_HASH_FALSO, clave)
        return None
    if not verificar_clave(usuario.clave_hash, clave):
        registrar_fallo(usuario)
        db.commit()
        return None
    # Con segundo paso, los fallos solo se borran al completarlo. Si no, quien tenga la
    # contraseña podría repetirla para probar códigos sin límite.
    if not usuario.totp_activo:
        registrar_ingreso(usuario)
    db.commit()
    return usuario
