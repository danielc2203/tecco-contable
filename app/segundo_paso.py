"""Segundo paso del ingreso: código de seis dígitos (TOTP) y códigos de recuperación."""

import base64
import hashlib
import re
import secrets
import time

import pyotp
import segno
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import config
from app.models import Auditoria, Membresia, Usuario
from app.seguridad import bloqueado, registrar_fallo, registrar_ingreso

EMISOR = "TECCO Contable"
PERIODO = 30
CANTIDAD_RECUPERACION = 8
# Sin caracteres que se confundan al copiarlos: 0/o, 1/l/i.
_ALFABETO = "abcdefghjkmnpqrstuvwxyz23456789"


def _cifrador() -> Fernet:
    # El secreto va cifrado para que una copia de la base no baste para generar códigos.
    material = hashlib.sha256(b"segundo-paso:" + config().secret_key.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(material))


def _secreto(usuario: Usuario) -> str:
    return _cifrador().decrypt(usuario.totp_secreto.encode()).decode()


def _resumen(codigo: str) -> str:
    return hashlib.sha256(codigo.encode()).hexdigest()


def _paso_valido(usuario: Usuario, codigo: str) -> int | None:
    """Acepta un paso de diferencia de reloj y nunca un código ya usado."""
    if not re.fullmatch(r"[0-9]{6}", codigo):
        return None
    totp = pyotp.TOTP(_secreto(usuario))
    actual = int(time.time()) // PERIODO
    for paso in (actual, actual - 1, actual + 1):
        reciente = usuario.totp_ultimo is None or paso > usuario.totp_ultimo
        if reciente and secrets.compare_digest(totp.at(paso * PERIODO), codigo):
            return paso
    return None


def _auditar(db: Session, usuario: Usuario, accion: str) -> None:
    empresas = db.scalars(select(Membresia.empresa_id).where(Membresia.usuario_id == usuario.id))
    db.add_all(
        Auditoria(
            empresa_id=empresa_id, usuario_id=usuario.id, accion=accion, entidad="segundo paso",
            entidad_id=str(usuario.id), detalle={"correo": usuario.correo},
        )
        for empresa_id in empresas.all()
    )  # fmt: skip


def _bloquear_fila(db: Session, usuario: Usuario) -> None:
    db.refresh(usuario, with_for_update=True)


def preparar(db: Session, usuario: Usuario) -> tuple[str, str]:
    """Devuelve el código QR en SVG y el secreto para escribirlo a mano."""
    _bloquear_fila(db, usuario)
    if usuario.totp_secreto is None:
        secreto = pyotp.random_base32()
        usuario.totp_secreto = _cifrador().encrypt(secreto.encode()).decode()
    else:
        secreto = _secreto(usuario)
    db.commit()
    uri = pyotp.TOTP(secreto).provisioning_uri(usuario.correo, issuer_name=EMISOR)
    # Sin omitsize, el SVG no trae viewBox y el CSS recorta el código en vez de escalarlo.
    qr = segno.make(uri, error="m").svg_inline(
        border=4, light="#fff", dark="#13214f", omitsize=True
    )
    return qr, " ".join(re.findall(".{1,4}", secreto))


def activar(db: Session, usuario: Usuario, codigo: str) -> list[str] | None:
    """Confirma el primer código. Devuelve los códigos de recuperación, que no se repiten."""
    _bloquear_fila(db, usuario)
    if usuario.totp_activo or usuario.totp_secreto is None:
        return None
    paso = _paso_valido(usuario, re.sub(r"\s", "", codigo))
    if paso is None:
        db.commit()
        return None
    crudos = [
        "".join(secrets.choice(_ALFABETO) for _ in range(10)) for _ in range(CANTIDAD_RECUPERACION)
    ]
    usuario.totp_activo = True
    usuario.totp_ultimo = paso
    usuario.codigos_recuperacion = [_resumen(c) for c in crudos]
    usuario.version_sesion += 1
    _auditar(db, usuario, "activar")
    db.commit()
    return [f"{c[:5]}-{c[5:]}" for c in crudos]


def verificar(db: Session, usuario: Usuario, codigo: str) -> bool:
    """Valida el código al ingresar. Los fallos cuentan para el bloqueo de la cuenta."""
    _bloquear_fila(db, usuario)
    if not usuario.totp_activo or bloqueado(usuario):
        db.commit()
        return False
    limpio = re.sub(r"[\s-]", "", codigo).lower()
    paso = _paso_valido(usuario, limpio)
    resumen = _resumen(limpio)
    if paso is not None:
        usuario.totp_ultimo = paso
    elif resumen in usuario.codigos_recuperacion:
        usuario.codigos_recuperacion = [c for c in usuario.codigos_recuperacion if c != resumen]
        _auditar(db, usuario, "usar_codigo_de_recuperacion")
    else:
        registrar_fallo(usuario)
        db.commit()
        return False
    registrar_ingreso(usuario)
    db.commit()
    return True


def quitar(usuario: Usuario) -> None:
    """La persona deberá activarlo de nuevo en su siguiente ingreso."""
    usuario.totp_secreto = None
    usuario.totp_activo = False
    usuario.totp_ultimo = None
    usuario.codigos_recuperacion = []
    usuario.version_sesion += 1


def cambiar_celular(db: Session, usuario: Usuario, codigo: str) -> bool:
    if not verificar(db, usuario, codigo):
        return False
    quitar(usuario)
    _auditar(db, usuario, "quitar")
    db.commit()
    return True
