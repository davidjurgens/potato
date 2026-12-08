"""
Which endpoints are free, and which are paid services with no price.

Decided 2026-12-08:

* ``huggingface`` is Hugging Face's hosted inference, billed per use, and
  the endpoint ignores base_url. It was priced at $0 as if self-hosted, so a
  spend cap never counted it. It is now unpriced (and so refused under a cap
  until ``ai_budget.prices`` names it).
* ``systemone`` is an API. OpenJev or laya-serve on the study's own server
  is free; hosted Jev (TypeSafe AI) bills per call. Free unless the base_url
  is TypeSafe's or the model is hosted Jev's.

PII redaction (``calls._is_local``) uses a stricter rule: free is about
money, not about where the prompt goes. A remote ``systemone`` that is not
TypeSafe's is priced at zero and still masked; only this machine counts, and
not when the model has a price row (a localhost proxy to a paid API).
"""

import pytest

from potato.ai import cost
from potato.labeling_engine.runtime.calls import _is_local

CAP = {"ai_budget": {"cap_usd": 1000.0}}
TEXTS = ["an item to label"] * 20


def _runs(model, endpoint_type, base_url=None, config=CAP):
    projected = cost.estimate(TEXTS, model, endpoint_type, base_url=base_url)
    try:
        cost.check_before_running(config, projected)
    except cost.SpendCapExceeded:
        return "refused"
    return "ran"


class TestHuggingFace:
    def test_it_is_not_priced_as_self_hosted(self):
        assert "huggingface" not in cost.LOCAL_ENDPOINTS
        assert cost.price_for("meta-llama/Llama-3.2-3B-Instruct", "huggingface") is None

    def test_a_local_looking_base_url_does_not_make_it_free(self):
        """The endpoint ignores base_url; one copied from a vLLM block
        changes where nothing goes."""
        assert cost.price_for("meta-llama/x", "huggingface",
                              base_url="http://localhost:8080") is None
        assert cost.is_self_hosted("huggingface", "http://localhost:8080") is False
        assert _is_local("huggingface", "http://localhost:8080") is False

    def test_a_capped_run_is_refused_until_it_has_a_price(self):
        assert _runs("meta-llama/x", "huggingface") == "refused"
        prices = {"meta-llama/x": [0.2, 0.2]}
        projected = cost.estimate(TEXTS, "meta-llama/x", "huggingface",
                                  price_overrides=prices)
        assert projected.cost_usd is not None and projected.cost_usd > 0
        assert projected.local is False
        cost.check_before_running({"ai_budget": {"cap_usd": 1000.0, "prices": prices}},
                                  projected)


class TestSystemone:
    TUNNEL = "http://127.0.0.1:18009"          # OpenJev on burger, through ssh
    BURGER = "http://burger.example.edu:8009"  # OpenJev reached directly
    HOSTED = "https://api.typesafe.ai"

    @pytest.mark.parametrize("model,url", [
        ("wev-8b", TUNNEL), ("openjev", BURGER), ("openjev/openjev", BURGER),
        ("laya", "http://localhost:8000"),
    ])
    def test_openjev_on_your_own_server_is_free(self, model, url):
        assert cost.price_for(model, "systemone", base_url=url) == (0.0, 0.0)
        projected = cost.estimate(TEXTS, model, "systemone", base_url=url)
        assert projected.cost_usd == 0 and projected.local is True
        assert _runs(model, "systemone", url) == "ran"
        # Free, but a prompt to another machine is still masked.
        assert _is_local("systemone", url, model) is (url != self.BURGER)

    @pytest.mark.parametrize("model,url", [
        ("jev-latest", HOSTED), ("openjev", HOSTED), ("anything", "https://eu.typesafe.ai"),
        ("jev-latest", BURGER), ("jev-1.13.0", TUNNEL), ("JEV", BURGER),
    ])
    def test_hosted_jev_is_not(self, model, url):
        assert cost.price_for(model, "systemone", base_url=url) is None
        assert _runs(model, "systemone", url) == "refused"
        # And a prompt to it is a third-party call: masked when redaction is on.
        assert _is_local("systemone", url, model) is False

    def test_no_base_url_cannot_be_told_apart(self):
        assert cost.price_for("openjev", "systemone") is None

    def test_a_remote_server_that_is_not_typesafe_still_redacts(self):
        """Review 2026-12-08: free is about money. Potato cannot tell who
        runs a remote host, so the prompt is masked."""
        url = "https://api.thirdparty-gpu.com/v1"
        assert cost.price_for("wev-8b", "systemone", base_url=url) == (0.0, 0.0)
        assert _is_local("systemone", url, "wev-8b") is False
        assert _is_local("systemone", self.TUNNEL, "wev-8b") is True

    def test_typesafe_with_a_trailing_dot_is_typesafe(self):
        assert cost.price_for("openjev", "systemone", base_url="https://typesafe.ai./v1") is None

    def test_a_base_url_without_a_scheme(self):
        assert cost.price_for("wev-8b", "systemone", base_url="localhost:18009") == (0.0, 0.0)
        assert _is_local("systemone", "localhost:18009", "wev-8b") is True

    def test_a_lookalike_host_is_not_typesafe(self):
        assert cost.price_for("openjev", "systemone",
                              base_url="http://nottypesafe.ai:8009") == (0.0, 0.0)


class TestAnUnlistedModelOnThisMachine:
    def test_is_free(self):
        """A tunnel to a self-hosted server: the projection agrees with what
        the labeling engine charges after the call."""
        assert cost.price_for("gemma-local", "openai",
                              base_url="http://localhost:18001/v1") == (0.0, 0.0)
        assert _runs("gemma-local", "openai", "http://127.0.0.1:18001/v1") == "ran"

    def test_a_listed_model_behind_a_local_proxy_keeps_its_price(self):
        """A proxy on localhost in front of OpenAI still bills gpt-4o, and
        still sends the prompt to OpenAI, so it is masked."""
        assert cost.price_for("gpt-4o", "openai", base_url="http://localhost:4000") == \
            cost.price_for("gpt-4o", "openai")
        assert _is_local("openai", "http://localhost:4000", "gpt-4o") is False
        assert _is_local("openai", "http://localhost:4000", "gemma-local") is True

    def test_a_remote_unlisted_model_is_unpriced(self):
        assert cost.price_for("gemma-local", "openai",
                              base_url="http://burger.example.edu:8001/v1") is None


class TestOtherEstimatesSeeTheServer:
    """Every pre-run estimate passes base_url, or a tunnelled model would be
    refused as unpriced while the call itself is charged nothing."""

    AI = {"endpoint_type": "openai",
          "ai_config": {"model": "gemma-local", "base_url": "http://localhost:18001/v1"}}

    def test_judge_alignment(self):
        from potato.server_utils.judge_alignment import estimate_batch_cost
        est = estimate_batch_cost({"ai_support": self.AI}, ["an item"] * 5)
        assert est.cost_usd == 0 and est.local is True

    def test_red_team(self):
        from potato.redteam.run import _estimate
        est = _estimate({"ai_support": self.AI}, attacker_calls=4, judge_calls=4)
        assert est["cost_usd"] == 0 and est["priced"] is True

    def test_red_team_judge_on_hosted_jev_is_unpriced(self):
        from potato.redteam.run import _estimate
        judges = [("gemma-local", "openai", "http://localhost:18001/v1"),
                  ("jev-latest", "systemone", "https://api.typesafe.ai")]
        est = _estimate({"ai_support": self.AI}, attacker_calls=4, judge_calls=4,
                        judges=judges)
        assert est["priced"] is False
        with pytest.raises(cost.UnpricedUnderCap):
            cost.check_before_running(CAP, est["_projected"])
