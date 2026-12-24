from alembic import context
from sqlalchemy import create_engine

from app.config import config
from app.models import Base

with create_engine(config().database_url).connect() as conexion:
    context.configure(connection=conexion, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()
