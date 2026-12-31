"""Authentication and abuse limits for public API boundaries."""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import time
from collections import deque

from fastapi import HTTPException, Request
from pydantic import SecretStr

from app.config import Settings


def require_api_access(request: Request) -> None:
    """Require the service token for live or public-demo API access."""
    state = request.app.state.backcheck
    if (
        state.settings.backcheck_public_demo
        or state.runtime.mode == "sprite"
        or state.settings.app_env == "production"
    ):
        expected = state.settings.backcheck_api_token
    else:
        return

    if expected is None or not expected.get_secret_value():
        raise HTTPException(status_code=503, detail="API access is not configured.")

    if not _has_valid_bearer(request, expected):
        raise HTTPException(
            status_code=401,
            detail="Authentication is required.",
            headers={"WWW-Authenticate": "Bearer"},
        )


class PublicDemoRateLimiter:
    """Single-process rate limiter for the isolated synthetic public demo."""

    _MAX_TRACKED_IPS = 4096

    def __init__(
        self,
        *,
        requests_per_minute: int,
        runs_per_hour: int,
        agent_requests_per_hour: int = 10,
        max_agent_requests_per_day: int = 50,
    ) -> None:
        self._requests_per_minute = requests_per_minute
        self._runs_per_hour = runs_per_hour
        self._agent_requests_per_hour = agent_requests_per_hour
        self._max_agent_requests_per_day = max_agent_requests_per_day
        self._request_events: dict[str, deque[float]] = {}
        self._run_events: dict[str, deque[float]] = {}
        self._agent_events: dict[str, deque[float]] = {}
        self._global_agent_events: deque[float] = deque()
        self._last_prune = 0.0
        self._lock = asyncio.Lock()

    async def check(
        self,
        request: Request,
        *,
        run_submission: bool = False,
        agent_submission: bool = False,
        count_request: bool = True,
    ) -> int | None:
        """Record one request, or return retry seconds when the caller is limited."""
        key = self._client_key(request)
        now = time.monotonic()
        async with self._lock:
            if now - self._last_prune >= 60:
                self._prune(now)
                self._last_prune = now

            request_events = self._request_events.get(key)
            if request_events is not None:
                self._discard_before(request_events, now - 60)
            run_events = self._run_events.get(key)
            if run_events is not None:
                self._discard_before(run_events, now - 3600)
            agent_events = self._agent_events.get(key)
            if agent_events is not None:
                self._discard_before(agent_events, now - 3600)
            self._discard_before(self._global_agent_events, now - 86400)

            if (
                count_request
                and request_events
                and len(request_events) >= self._requests_per_minute
            ):
                return self._retry_after(request_events[0], now, 60)
            if run_submission and run_events and len(run_events) >= self._runs_per_hour:
                return self._retry_after(run_events[0], now, 3600)
            if (
                agent_submission
                and agent_events
                and len(agent_events) >= self._agent_requests_per_hour
            ):
                return self._retry_after(agent_events[0], now, 3600)
            if (
                agent_submission
                and len(self._global_agent_events) >= self._max_agent_requests_per_day
            ):
                return self._retry_after(self._global_agent_events[0], now, 86400)
            if (
                count_request
                and request_events is None
                and len(self._request_events) >= self._MAX_TRACKED_IPS
            ):
                return 60

            if count_request:
                self._request_events.setdefault(key, deque()).append(now)
            if run_submission:
                self._run_events.setdefault(key, deque()).append(now)
            if agent_submission:
                self._agent_events.setdefault(key, deque()).append(now)
                self._global_agent_events.append(now)
            return None

    @staticmethod
    def _client_key(request: Request) -> str:
        state = getattr(request.app.state, "backcheck", None)
        expected = state.settings.backcheck_api_token if state is not None else None
        if state is not None and _has_valid_bearer(request, expected):
            candidate = request.headers.get("x-backcheck-client-ip")
        else:
            candidate = None
        if not candidate and request.client is not None:
            candidate = request.client.host
        try:
            return str(ipaddress.ip_address(candidate or "unknown"))
        except ValueError:
            return "unknown"

    @staticmethod
    def _discard_before(events: deque[float], cutoff: float) -> None:
        while events and events[0] <= cutoff:
            events.popleft()

    @staticmethod
    def _retry_after(first_event: float, now: float, window: int) -> int:
        return max(1, int(window - (now - first_event) + 0.999))

    def _prune(self, now: float) -> None:
        for events in self._request_events.values():
            self._discard_before(events, now - 60)
        self._request_events = {
            key: events for key, events in self._request_events.items() if events
        }
        for events in self._run_events.values():
            self._discard_before(events, now - 3600)
        self._run_events = {key: events for key, events in self._run_events.items() if events}
        for events in self._agent_events.values():
            self._discard_before(events, now - 3600)
        self._agent_events = {key: events for key, events in self._agent_events.items() if events}
        self._discard_before(self._global_agent_events, now - 86400)


def _has_valid_bearer(request: Request, expected: SecretStr | None) -> bool:
    """Only trust the Next server's client-IP hint when its token is valid."""
    if expected is None or not expected.get_secret_value():
        return False
    authorization = request.headers.get("authorization", "")
    scheme, separator, supplied = authorization.partition(" ")
    return bool(
        separator
        and scheme.lower() == "bearer"
        and hmac.compare_digest(
            supplied.encode("utf-8"), expected.get_secret_value().encode("utf-8")
        )
    )


def demo_limiter(settings: Settings) -> PublicDemoRateLimiter:
    """Build the limiter from a deployment's explicit public-demo bounds."""
    return PublicDemoRateLimiter(
        requests_per_minute=settings.backcheck_public_demo_requests_per_minute,
        runs_per_hour=settings.backcheck_public_demo_runs_per_hour,
        agent_requests_per_hour=settings.backcheck_public_demo_agent_requests_per_hour,
        max_agent_requests_per_day=settings.backcheck_public_demo_max_agent_requests_per_day,
    )
