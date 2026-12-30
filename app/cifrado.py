"""Cifra lo que no debe quedar legible en una copia de la base."""

import base64
import hashlib

from cryptography.fernet import Fernet

from app.config import config


def _cifrador(uso: str) -> Fernet:
    # Cada uso tiene su propia llave, derivada de la clave del sistema.
    material = hashlib.sha256(f"{uso}:{config().secret_key}".encode()).digest()
    return Fernet(base64.urlsafe_b64encode(material))


def cifrar(uso: str, dato: str | bytes) -> str:
    return _cifrador(uso).encrypt(dato.encode() if isinstance(dato, str) else dato).decode()


def descifrar(uso: str, dato: str) -> bytes:
    return _cifrador(uso).decrypt(dato.encode())
