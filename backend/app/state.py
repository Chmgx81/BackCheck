"""Shared application state wired in the FastAPI lifespan."""

from __future__ import annotations

from dataclasses import dataclass

from app.box import BoxClient
from app.config import Settings
from app.orchestrator import Orchestrator
from app.profiles import ProfileRegistry
from app.runtime import RecoveryRuntime
from app.store import RunStore


@dataclass
class AppState:
    settings: Settings
    registry: ProfileRegistry
    store: RunStore
    box: BoxClient
    runtime: RecoveryRuntime
    orchestrator: Orchestrator
