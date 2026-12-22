from functools import lru_cache
from pathlib import Path
from typing import Literal

from psycopg.conninfo import make_conninfo
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

BACKEND_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Усі налаштування застосунку. Значення беруться зі змінних середовища або .env."""

    model_config = SettingsConfigDict(env_file=BACKEND_DIR.parent / ".env", extra="ignore")

    environment: Literal["local", "production"] = "production"

    postgres_host: str = "127.0.0.1"
    postgres_port: int = 5432
    postgres_db: str
    postgres_user: str
    postgres_password: SecretStr

    @property
    def is_local(self) -> bool:
        return self.environment == "local"

    @property
    def database_url(self) -> URL:
        """Адреса бази для SQLAlchemy."""
        return URL.create(
            "postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )

    def conninfo_for(self, database: str) -> str:
        """Та сама адреса у форматі psycopg, який розуміє черга завдань."""
        return make_conninfo(
            host=self.postgres_host,
            port=self.postgres_port,
            dbname=database,
            user=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
