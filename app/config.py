from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Config(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    secret_key: str = Field(min_length=32)
    carpeta_soportes: Path = Path("datos/soportes")
    cookie_segura: bool = True
    tamano_maximo_soporte: int = 10 * 1024 * 1024
    # Enviar documentos a la DIAN está apagado hasta que la empresa se habilite.
    dian_envio: bool = False
    # Con esto en falso solo se puede usar el ambiente de pruebas de la DIAN.
    dian_produccion: bool = False


@lru_cache
def config() -> Config:
    return Config()
