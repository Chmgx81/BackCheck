"""Application configuration loaded from environment variables."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Runtime settings for the BackCheck API and orchestrator."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "BackCheck"
    app_env: Literal["development", "test", "production"] = "development"
    app_debug: bool = False
    host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "INFO"

    # local: seeded local folder + local subprocess recovery (development aid).
    # sprite: live Box connector gateway + disposable Fly.io Sprites 2.
    # auto: sprite when a management token is configured, otherwise local.
    backcheck_mode: Literal["auto", "local", "sprite"] = "auto"
    backcheck_auto_seed_local: bool = True
    # Server-only bearer token required for Sprite/production and public-demo APIs.
    backcheck_api_token: SecretStr | None = None
    # Optional server-only key for the constrained natural-language recovery
    # planner. It never decides the verification verdict.
    openrouter_api_key: SecretStr | None = None
    openrouter_agent_model: str = "z-ai/glm-5.3:free"
    # Public synthetic demo: restrict data and runs to the three generated
    # fixtures and apply request/run caps. Allowed with local or Sprite runtime.
    backcheck_public_demo: bool = False
    backcheck_public_demo_requests_per_minute: int = Field(default=120, ge=1, le=1000)
    backcheck_public_demo_runs_per_hour: int = Field(default=5, ge=1, le=100)
    backcheck_public_demo_agent_requests_per_hour: int = Field(default=10, ge=1, le=100)
    backcheck_public_demo_max_agent_requests_per_day: int = Field(default=50, ge=1, le=1000)
    backcheck_public_demo_max_runs_per_day: int = Field(default=50, ge=1, le=1000)
    backcheck_public_demo_max_pending_runs: int = Field(default=2, ge=1, le=10)

    sprites_api_base_url: str = "https://api.sprites.dev/v1"
    sprites_api_version: str = "2026-12-01"
    sprites_management_token: SecretStr | None = None
    sprites_org_id: str | None = None
    sprites_template_name: str = "sprites-2-default"
    sprites_recovery_prefix: str = "bc-recovery-"
    sprites_worker_root: str = "/tmp/backcheck"
    sprites_provision_timeout_seconds: float = 180.0
    sprites_http_timeout_seconds: float = 60.0
    sprites_recovery_max_cpus: int = Field(default=1, ge=1, le=16)
    sprites_recovery_max_ram_gb: float = Field(default=1.0, gt=0, le=32)
    sprites_recovery_max_disk_gb: float = Field(default=20.0, gt=0, le=100)
    sprites_recovery_ephemeral_disk: bool = True

    # Box is reached only through the Sprites connector gateway, never with a
    # Box token stored by BackCheck.
    box_connector_name: str = "box"
    box_gateway_discovery_url: str = "http://sprite.internal/v1/gateway/list"
    box_workspace_folder: str = "BackCheck"
    box_backups_folder: str = "backups"
    box_receipts_folder: str = "receipts"
    box_http_timeout_seconds: float = 60.0
    box_max_list_items: int = Field(default=500, ge=1, le=5000)

    backcheck_state_db: Path = Path("./data/backcheck.db")
    backcheck_receipts_dir: Path = Path("./data/receipts")
    backcheck_staging_dir: Path = Path("./data/staging")
    backcheck_local_box_dir: Path = Path("./data/local_box")
    profiles_dir: Path = Field(default_factory=lambda: BACKEND_ROOT / "profiles")
    worker_dir: Path = Field(default_factory=lambda: BACKEND_ROOT / "app" / "worker")

    # The Sprites fs/write endpoint accepts files up to 16 MiB.
    max_backup_size_mb: int = Field(default=16, ge=1, le=16)
    restore_timeout_seconds: int = Field(default=120, ge=5, le=580)
    health_check_timeout_seconds: int = Field(default=30, ge=1, le=120)

    @field_validator("sprites_api_base_url")
    @classmethod
    def _strip_trailing_slash(cls, value: str) -> str:
        return value.rstrip("/")

    @field_validator("openrouter_agent_model")
    @classmethod
    def _require_free_openrouter_model(cls, value: str) -> str:
        model = value.strip()
        if model != "openrouter/free" and not model.endswith(":free"):
            raise ValueError("openrouter_agent_model must use a free model variant")
        return model

    @field_validator("sprites_recovery_prefix")
    @classmethod
    def _validate_recovery_prefix(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or not cleaned[0].isalnum():
            raise ValueError("sprites_recovery_prefix must start with a letter or digit")
        allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")
        if any(ch not in allowed for ch in cleaned):
            raise ValueError("sprites_recovery_prefix contains unsupported characters")
        if "--" in cleaned:
            raise ValueError("sprites_recovery_prefix must not contain '--'")
        return cleaned

    @field_validator("box_workspace_folder", "box_backups_folder", "box_receipts_folder")
    @classmethod
    def _validate_box_folder(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or "/" in cleaned or "\\" in cleaned or cleaned in {".", ".."}:
            raise ValueError("Box folder names must be a single safe path segment")
        return cleaned

    @property
    def max_backup_bytes(self) -> int:
        return self.max_backup_size_mb * 1024 * 1024

    @property
    def resolved_mode(self) -> Literal["local", "sprite"]:
        if self.backcheck_mode == "auto":
            token = self.sprites_management_token
            return "sprite" if token and token.get_secret_value() else "local"
        return self.backcheck_mode

    def ensure_data_dirs(self) -> None:
        for directory in (
            self.backcheck_state_db.parent,
            self.backcheck_receipts_dir,
            self.backcheck_staging_dir,
            self.backcheck_local_box_dir if self.resolved_mode == "local" else None,
        ):
            if directory is not None:
                directory.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()
