from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _strip_env_str(v: object) -> object:
    if not isinstance(v, str):
        return v
    s = v.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        s = s[1:-1].strip()
    return s


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    plaid_client_id: str = ""
    plaid_secret: str = ""
    plaid_env: str = "sandbox"

    database_url: str = ""
    app_password: str = "changeme"

    @field_validator(
        "app_password",
        "session_secret",
        "token_fernet_key",
        "plaid_secret",
        "plaid_client_id",
        "database_url",
        mode="before",
    )
    @classmethod
    def strip_strings(cls, v: object) -> object:
        return _strip_env_str(v)
    session_secret: str = "dev-session-secret-change-me"
    token_fernet_key: str = ""
    app_origin: str = "http://127.0.0.1:8000"

    @property
    def plaid_configured(self) -> bool:
        return bool(self.plaid_client_id and self.plaid_secret)

    @property
    def db_configured(self) -> bool:
        return bool(self.database_url)


@lru_cache
def get_settings() -> Settings:
    return Settings()


def app_password_configured() -> bool:
    import os

    return bool(os.environ.get("APP_PASSWORD"))