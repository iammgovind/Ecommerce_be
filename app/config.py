from urllib.parse import quote_plus

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    db_host: str = "localhost"
    db_port: int = 3306
    db_user: str = "root"
    db_password: str = ""
    db_name: str = "ecommerce_incident"

    jwt_secret: str
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 1440

    cors_origins: str = "http://localhost:5173"
    llm_provider: str = "mock"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_fallback_models: str = "gemini-3.1-flash-lite,gemini-3-flash-preview"
    llm_call_budget: int = 20
    llm_timeout_seconds: float = 45.0
    llm_min_interval_seconds: float = 0.5
    llm_max_investigation_steps: int = 6
    allow_self_approval: bool = False
    stream_poll_seconds: float = 1.0
    stream_keepalive_seconds: float = 15.0
    stream_idle_timeout_seconds: float = 600.0
    allow_query_token: bool = False

    @property
    def server_url(self) -> str:
        return f"mysql+pymysql://{self.db_user}:{quote_plus(self.db_password)}@{self.db_host}:{self.db_port}"

    @property
    def database_url(self) -> str:
        return f"{self.server_url}/{self.db_name}?charset=utf8mb4"


settings = Settings()
