from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import config


@lru_cache
def fabrica() -> sessionmaker[Session]:
    motor = create_engine(config().database_url, pool_pre_ping=True)
    return sessionmaker(motor, expire_on_commit=False)


def sesion_db() -> Iterator[Session]:
    with fabrica()() as db:
        yield db
