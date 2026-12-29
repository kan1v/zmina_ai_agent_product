from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from psycopg.conninfo import make_conninfo
from pydantic import Field, PositiveInt, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

BACKEND_DIR = Path(__file__).resolve().parents[2]

type Days = Annotated[int, Field(ge=1, le=365)]


class Settings(BaseSettings):
    """Усі налаштування застосунку. Значення беруться зі змінних середовища або .env."""

    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR.parent / ".env",
        extra="ignore",
        # Інакше помилка в одному полі показала б у логах паролі з інших.
        hide_input_in_errors=True,
    )

    environment: Literal["local", "production"] = "production"

    postgres_host: str = "127.0.0.1"
    postgres_port: int = 5432
    postgres_db: str
    postgres_user: str
    postgres_password: SecretStr

    # Вхід рахуємо за 15 хвилин, реєстрацію та прийняття запрошень за годину.
    login_attempts_per_email: PositiveInt = 10
    login_attempts_per_ip: PositiveInt = 50
    register_attempts_per_ip: PositiveInt = 10
    accept_invite_attempts_per_ip: PositiveInt = 20

    session_days: Days = 14
    invite_days: Days = 3

    # Скільки паролів можуть одночасно рахуватися й чекати. Наступним відмовляємо.
    max_hashes: PositiveInt = 40
    # Скільки завдань кожної черги воркер виконує одночасно.
    replies_concurrency: PositiveInt = 20
    ingestion_concurrency: PositiveInt = 2

    # Скільки разів повторювати завдання, яке не вдалося, і скільки днів зберігати завершені.
    job_retries: PositiveInt = 4
    finished_jobs_days: PositiveInt = 7

    # Захист від зловживань: кожен запис займає воркер і місце в базі.
    max_faq_per_tenant: PositiveInt = 500
    max_documents_per_tenant: PositiveInt = 100
    max_products_per_tenant: PositiveInt = 5000
    # Скільки процесів читають прайси і скільки прайсів можуть читатися й чекати.
    price_list_processes: PositiveInt = 2
    max_price_lists: PositiveInt = 10
    max_file_mb: PositiveInt = 10
    max_document_chars: PositiveInt = 500_000

    # Скільки разів на годину бізнес може додавати сайти, разом із невдалими спробами.
    # Інакше через нас навантажували б чужий сайт.
    sites_per_hour: PositiveInt = 20
    # Скільки сторінок одного сайту читаємо і скільки чекаємо на кожну.
    max_site_pages: PositiveInt = 50
    max_page_mb: PositiveInt = 2
    page_seconds: PositiveInt = 15

    # Межі для розбору одного файлу. Одночасно їх розбирається до ingestion_concurrency.
    extraction_seconds: PositiveInt = 60
    extraction_memory_mb: PositiveInt = 512

    # Скільки ядер процесора займає модель векторів.
    embedding_threads: PositiveInt = 4
    models_dir: Path = BACKEND_DIR.parent / ".models"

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
