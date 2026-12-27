from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://postgres:1234@localhost:5432/scas-accounts-app"
    test_database_url: str = (
        "postgresql+psycopg://postgres:1234@localhost:5432/scas-accounts-app-test"
    )
    # Per worker process. Keep (pool_size + max_overflow) x workers under
    # Postgres max_connections, or a busy moment exhausts the server.
    db_pool_size: int = 5
    db_max_overflow: int = 5
    db_pool_recycle_seconds: int = 1800

    jwt_secret: str = "change-me-in-production"
    jwt_algorithm: str = "HS256"
    jwt_expire_hours: int = 12

    cors_origins: str = "http://localhost:3000"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


settings = Settings()
