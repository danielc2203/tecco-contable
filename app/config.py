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


@lru_cache
def config() -> Config:
    return Config()
