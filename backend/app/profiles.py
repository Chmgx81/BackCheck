"""Versioned, non-executable verification profiles."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models import ProfileSummary

IDENTIFIER_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
PROFILE_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
APP_PATH_RE = re.compile(r"^/[A-Za-z0-9_/-]*$")
READ_START_RE = re.compile(r"^(SELECT|WITH)\b", re.IGNORECASE)
FORBIDDEN_SQL_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|REPLACE|DROP|ALTER|CREATE|ATTACH|DETACH|PRAGMA|VACUUM|"
    r"REINDEX|ANALYZE|TRIGGER|BEGIN|COMMIT|ROLLBACK|SAVEPOINT|RELEASE|GRANT|REVOKE)\b",
    re.IGNORECASE,
)

MAX_SQL_LENGTH = 2000


def validate_readonly_sql(value: str, *, field_name: str) -> str:
    """Allow one read-only SQLite query and reject everything else."""
    sql = value.strip()
    if not sql:
        raise ValueError(f"{field_name} must not be empty")
    if len(sql) > MAX_SQL_LENGTH:
        raise ValueError(f"{field_name} is longer than {MAX_SQL_LENGTH} characters")
    if ";" in sql:
        raise ValueError(f"{field_name} must be a single statement without semicolons")
    if "--" in sql or "/*" in sql or "*/" in sql:
        raise ValueError(f"{field_name} must not contain SQL comments")
    if not READ_START_RE.match(sql):
        raise ValueError(f"{field_name} must start with SELECT or WITH")
    forbidden = FORBIDDEN_SQL_RE.search(sql)
    if forbidden:
        raise ValueError(f"{field_name} contains forbidden SQL keyword: {forbidden.group(1)}")
    return sql


def _validate_identifier(value: str, *, field_name: str) -> str:
    if not IDENTIFIER_RE.match(value):
        raise ValueError(f"{field_name} must be a safe lowercase SQL identifier")
    return value


class DataInvariant(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=300)
    sql: str
    expected_equals: int

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        return _validate_identifier(value, field_name="invariant id")

    @field_validator("sql")
    @classmethod
    def _sql(cls, value: str) -> str:
        return validate_readonly_sql(value, field_name="invariant sql")


class ProfileQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str = Field(min_length=1, max_length=120)
    sql: str

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        return _validate_identifier(value, field_name="query id")

    @field_validator("sql")
    @classmethod
    def _sql(cls, value: str) -> str:
        return validate_readonly_sql(value, field_name="query sql")


class DatabaseProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    required_tables: list[str] = Field(min_length=1)
    required_columns: dict[str, list[str]] = Field(min_length=1)
    min_row_counts: dict[str, int] = Field(default_factory=dict)
    invariants: list[DataInvariant] = Field(min_length=1)
    queries: list[ProfileQuery] = Field(min_length=1)

    @field_validator("required_tables")
    @classmethod
    def _tables(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for name in value:
            _validate_identifier(name, field_name="required table")
            if name in cleaned:
                raise ValueError(f"duplicate required table: {name}")
            cleaned.append(name)
        return cleaned

    @field_validator("required_columns")
    @classmethod
    def _columns(cls, value: dict[str, list[str]]) -> dict[str, list[str]]:
        cleaned: dict[str, list[str]] = {}
        for table, columns in value.items():
            _validate_identifier(table, field_name="required column table")
            if not columns:
                raise ValueError(f"required columns for {table} must not be empty")
            seen: list[str] = []
            for column in columns:
                _validate_identifier(column, field_name="required column")
                if column in seen:
                    raise ValueError(f"duplicate column {column} for table {table}")
                seen.append(column)
            cleaned[table] = seen
        return cleaned

    @field_validator("min_row_counts")
    @classmethod
    def _row_counts(cls, value: dict[str, int]) -> dict[str, int]:
        cleaned: dict[str, int] = {}
        for table, minimum in value.items():
            _validate_identifier(table, field_name="min row count table")
            if minimum < 0:
                raise ValueError(f"minimum row count for {table} must be >= 0")
            cleaned[table] = minimum
        return cleaned

    @model_validator(mode="after")
    def _consistent_tables(self) -> DatabaseProfile:
        tables = set(self.required_tables)
        if set(self.required_columns) != tables:
            raise ValueError("required_columns must define exactly the required_tables")
        extra_counts = set(self.min_row_counts) - tables
        if extra_counts:
            raise ValueError(f"min_row_counts references unknown tables: {sorted(extra_counts)}")
        invariant_ids = [item.id for item in self.invariants]
        if len(set(invariant_ids)) != len(invariant_ids):
            raise ValueError("invariant ids must be unique")
        query_ids = [item.id for item in self.queries]
        if len(set(query_ids)) != len(query_ids):
            raise ValueError("query ids must be unique")
        return self


class AppCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str = Field(min_length=1, max_length=160)
    path: str
    expected_status: int = Field(default=200, ge=100, le=599)
    expected_json: dict[str, str | int | bool] = Field(min_length=1)

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        return _validate_identifier(value, field_name="app check id")

    @field_validator("path")
    @classmethod
    def _path(cls, value: str) -> str:
        if not APP_PATH_RE.match(value) or ".." in value:
            raise ValueError("app check path must be a safe absolute path on the demo app")
        return value


class ApplicationProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    app_id: Literal["demo_orders_app"]
    launch_command_id: Literal["demo_orders_app.v1"]
    health_path: Literal["/healthz"] = "/healthz"
    startup_timeout_seconds: int = Field(default=15, ge=1, le=60)
    request_timeout_seconds: int = Field(default=5, ge=1, le=30)
    checks: list[AppCheck] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_checks(self) -> ApplicationProfile:
        ids = [item.id for item in self.checks]
        if len(set(ids)) != len(ids):
            raise ValueError("app check ids must be unique")
        return self


class VerificationProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    version: str
    title: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=400)
    database: DatabaseProfile
    application: ApplicationProfile

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        if not PROFILE_ID_RE.match(value):
            raise ValueError("profile id must match ^[a-z][a-z0-9_]*$")
        return value

    @field_validator("version")
    @classmethod
    def _version(cls, value: str) -> str:
        if not VERSION_RE.match(value):
            raise ValueError("profile version must be semantic version x.y.z")
        return value

    def summary(self) -> ProfileSummary:
        return ProfileSummary(
            id=self.id,
            version=self.version,
            title=self.title,
            description=self.description,
            required_tables=list(self.database.required_tables),
            app_id=self.application.app_id,
            launch_command_id=self.application.launch_command_id,
        )


class ProfileConfigError(RuntimeError):
    """Raised when a repository-owned profile file is invalid."""


class ProfileRegistry:
    """Loads and validates the repository-owned verification profiles."""

    def __init__(self, profiles_dir: Path) -> None:
        self._profiles_dir = profiles_dir
        self._profiles: dict[str, VerificationProfile] = {}
        self._load()

    def _load(self) -> None:
        if not self._profiles_dir.is_dir():
            raise ProfileConfigError(f"Profiles directory not found: {self._profiles_dir}")
        loaded: dict[str, VerificationProfile] = {}
        for path in sorted(self._profiles_dir.glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                profile = VerificationProfile.model_validate(raw)
            except Exception as exc:  # pragma: no cover - message asserted in tests
                raise ProfileConfigError(f"Invalid profile {path.name}: {exc}") from exc
            if profile.id in loaded:
                raise ProfileConfigError(f"Duplicate profile id: {profile.id}")
            loaded[profile.id] = profile
        if not loaded:
            raise ProfileConfigError(f"No verification profiles found in {self._profiles_dir}")
        self._profiles = loaded

    def get(self, profile_id: str) -> VerificationProfile | None:
        return self._profiles.get(profile_id)

    def all(self) -> list[VerificationProfile]:
        return list(self._profiles.values())

    def summaries(self) -> list[ProfileSummary]:
        return [profile.summary() for profile in self._profiles.values()]
