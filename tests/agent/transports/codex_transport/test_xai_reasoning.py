"""xAI Responses reasoning-effort projection for Grok model ceilings."""

import pytest


class TestCodexTransportXaiReasoningEffort:
    @pytest.fixture
    def transport(self):
        from agent.transports.codex import ResponsesApiTransport
        return ResponsesApiTransport()

    def test_grok_46_preserves_xhigh(self, transport):
        kw = transport.build_kwargs(
            model="grok-4.6",
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            is_xai_responses=True,
            reasoning_config={"effort": "xhigh"},
        )

        assert kw["reasoning"]["effort"] == "xhigh"

    @pytest.mark.parametrize("effort", ["max", "ultra"])
    def test_grok_46_clamps_hermes_aliases_to_model_ceiling(self, transport, effort):
        """Hermes ladder aliases mean "this model's ceiling" — on grok-4.6
        that is xhigh, not one rung below it (#87279)."""
        kw = transport.build_kwargs(
            model="x-ai/grok-4.6-latest",
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            is_xai_responses=True,
            reasoning_config={"effort": effort},
        )

        assert kw["reasoning"]["effort"] == "xhigh"

    @pytest.mark.parametrize("effort", ["max", "ultra"])
    def test_older_grok_clamps_aliases_to_high(self, transport, effort):
        """Older Grok tops out at high; above-ceiling aliases land there."""
        kw = transport.build_kwargs(
            model="grok-4.5",
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            is_xai_responses=True,
            reasoning_config={"effort": effort},
        )

        assert kw["reasoning"]["effort"] == "high"

    def test_older_grok_clamps_xhigh_to_high(self, transport):
        kw = transport.build_kwargs(
            model="grok-4.5",
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            is_xai_responses=True,
            reasoning_config={"effort": "xhigh"},
        )

        assert kw["reasoning"]["effort"] == "high"
