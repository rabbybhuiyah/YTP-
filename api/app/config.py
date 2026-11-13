import os


class Settings:
    database_url: str = os.environ.get(
        "DATABASE_URL", "postgresql+psycopg://rv:rv@localhost:5432/retail_vision"
    )
    # Used to encrypt camera stream URLs at rest. Must be set in production.
    secret_key: str = os.environ.get("SECRET_KEY", "dev-only-secret-change-me")
    cookie_secure: bool = os.environ.get("COOKIE_SECURE", "0") == "1"
    session_days: int = 30
    # Google Cloud Vision scene description (optional). Without a key the feature is off.
    google_vision_api_key: str = os.environ.get("GOOGLE_VISION_API_KEY", "")
    vision_interval_minutes: float = float(os.environ.get("VISION_INTERVAL_MINUTES", "15"))


settings = Settings()
