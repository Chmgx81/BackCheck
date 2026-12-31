from __future__ import annotations

import httpx
import pytest
import respx
from pydantic import ValidationError

from app.agent import AgentModelError, plan_recovery
from app.config import Settings

ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
FIXTURES = [
    "demo_orders_healthy.sqlite",
    "demo_orders_corrupted.sqlite",
    "demo_orders_incomplete.sqlite",
]


@pytest.mark.asyncio
@respx.mock
async def test_plan_recovery_uses_free_router_and_limits_output_to_demo_fixtures() -> None:
    route = respx.post(ENDPOINT).mock(
        return_value=httpx.Response(
            200,
            json={
                "model": "z-ai/glm-5.3:free",
                "choices": [
                    {
                        "message": {
                            "content": (
                                '{"target":"incomplete","summary":"Test missing order data.",'
                                '"rationale":"The request matches the incomplete fixture."}'
                            )
                        }
                    }
                ],
            },
        )
    )

    plan = await plan_recovery(
        "Test the missing order backup.",
        FIXTURES,
        api_key="test-key",
        model="z-ai/glm-5.3:free",
    )

    assert plan.target == "incomplete"
    assert plan.model == "z-ai/glm-5.3:free"
    assert route.called
    body = route.calls[0].request.content
    assert body is not None
    assert b'"model":"z-ai/glm-5.3:free"' in body
    assert b'"data_collection":"deny"' in body
    assert b"demo_orders_incomplete.sqlite" not in body
    assert b"test-key" not in body


@pytest.mark.asyncio
@respx.mock
async def test_plan_recovery_rejects_model_target_outside_allowed_fixtures() -> None:
    respx.post(ENDPOINT).mock(
        return_value=httpx.Response(
            200,
            json={
                "model": "some-free-model",
                "choices": [
                    {
                        "message": {
                            "content": (
                                '```json\n{"target":"healthy","summary":"Use healthy sample.",'
                                '"rationale":"The requested target is listed."}\n```'
                            )
                        }
                    }
                ],
            },
        )
    )

    with pytest.raises(AgentModelError, match="unsupported target"):
        await plan_recovery(
            "Test healthy.",
            ["demo_orders_incomplete.sqlite"],
            api_key="test-key",
            model="z-ai/glm-5.3:free",
        )


def test_settings_reject_paid_openrouter_model() -> None:
    with pytest.raises(ValidationError, match="must use a free model variant"):
        Settings.model_validate({"openrouter_agent_model": "z-ai/glm-5.3"})
