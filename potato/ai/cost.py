"""
What an AI action will cost, and refusing to start one that costs too much.

The loudest money complaint about the commercial annotation platforms is not
the price. It is the *surprise*: credits consumed by auto-labelling and
discovered at export time, when the work is already done and the bill is
already owed.

Potato's bring-your-own-key model avoids the lock-in and reproduces the
surprise exactly. The bill is unbounded and invisible until the provider sends
it, and nothing in the tool has ever said what a run was about to cost.

Three things, in the order they matter:

**A pre-run estimate.** Projected tokens and dollars for an action over N
items, *before* it starts. Most of the value is here: the number is usually
either obviously fine or obviously not.

**A cap that refuses up front.** Halting halfway through leaves a project with
a partly-labelled dataset and a bill for it. A cap that checks the estimate
first refuses to start, which is the only refusal that saves money.

**A running total**, so the estimate can be checked against reality and the
next one trusted.

On the price table
------------------
Prices change and this table will go stale. That is why every estimate carries
``priced`` and ``as_of``: an estimate from a stale price is still useful for
order of magnitude, but it must never be presented as though it were a quote.
A model that is not in the table reports tokens and ``cost: None`` rather than
guessing -- a made-up price is worse than no price, because it will be
believed.

Self-hosted models (vLLM, Ollama) are priced at zero, which is *correct*: the
marginal cost of a local call is electricity. The estimate still reports the
token count, because that is what predicts how long the run takes.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)

#: When the prices below were last checked, against the three vendors' own
#: pricing pages. Reported with every estimate so a stale table is visible
#: rather than silently trusted.
PRICES_AS_OF = "2026-09-05"

#: USD per 1,000,000 tokens, (input, output), keyed by a model-name substring.
#: Longest match wins, so "gpt-4o-mini" is not priced as "gpt-4o".
#:
#: These are BASE published rates. Batch (-50%), prompt caching, US-only
#: inference (x1.1) and long-context tiers all move the real number and none of
#: them is modeled here, so an estimate is a floor on a capped run rather than
#: an invoice.
#:
#: Rows are per GENERATION, not per family, because a family does not have one
#: price: Opus 4 and 4.1 are $15/$75 while Opus 4.5 and later are $5/$25, and
#: Sonnet 4.x is $3/$15 while Sonnet 5 is $2/$10. The single "claude-opus" row
#: that used to stand here carried the retired generation's number and so
#: over-priced every current Opus threefold -- an error in the direction that
#: makes a cap refuse runs the researcher could afford.
#:
#: Adding a model: put the price in from the vendor's page, never from memory
#: or from the family it resembles. `price_matched_exactly` exists because a
#: guessed price is read by a spend cap, not by a person, and gpt-4.1-nano at
#: its parent's rate is a twentyfold error nobody sees.
PRICE_TABLE: Dict[str, tuple] = {
    # --- OpenAI ---------------------------------------------------------
    "gpt-3.5-turbo": (0.50, 1.50),
    "gpt-3.5-turbo-1106": (1.00, 2.00),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    # A dated snapshot at a DIFFERENT price from the alias it snapshots.
    # Without this row it matches "gpt-4o", and `price_matched_exactly`
    # calls a dated suffix an exact match, so it would be priced at half
    # and stay silent about it.
    "gpt-4o-2024-05-13": (5.00, 15.00),
    "gpt-4.1": (2.00, 8.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1-nano": (0.10, 0.40),
    "o1": (15.00, 60.00),
    "o1-pro": (150.00, 600.00),
    "o3": (2.00, 8.00),
    "o3-mini": (1.10, 4.40),
    "o3-pro": (20.00, 80.00),
    "o4-mini": (1.10, 4.40),
    "gpt-5": (1.25, 10.00),
    "gpt-5-mini": (0.25, 2.00),
    "gpt-5-nano": (0.05, 0.40),
    "gpt-5-pro": (15.00, 120.00),
    "gpt-5.1": (1.25, 10.00),
    "gpt-5.2": (1.75, 14.00),
    "gpt-5.2-pro": (21.00, 168.00),
    "gpt-5.4": (2.50, 15.00),
    "gpt-5.4-mini": (0.75, 4.50),
    "gpt-5.4-nano": (0.20, 1.25),
    "gpt-5.4-pro": (30.00, 180.00),
    "gpt-5.5": (5.00, 30.00),
    "gpt-5.5-pro": (30.00, 180.00),
    "gpt-5.6-luna": (0.20, 1.20),
    "gpt-5.6-terra": (2.00, 12.00),
    "gpt-5.6-sol": (4.00, 20.00),
    "gpt-6-astra": (10.00, 50.00),
    # --- Anthropic ------------------------------------------------------
    "claude-3-5-haiku": (0.80, 4.00),
    "claude-haiku-3-5": (0.80, 4.00),
    "claude-haiku-4-5": (1.00, 5.00),
    "claude-sonnet-4": (3.00, 15.00),
    "claude-sonnet-4-5": (3.00, 15.00),
    "claude-sonnet-4-6": (3.00, 15.00),
    "claude-sonnet-5": (2.00, 10.00),
    # The three 5.5 rows come from Anthropic's model table of 2026-11-03,
    # later than PRICES_AS_OF. Without them claude-opus-5-5 priced from
    # the claude-opus-5 row at $5/$25 (it is $4/$20) and claude-haiku-5-5
    # matched nothing, so cap_usd did not bind.
    "claude-sonnet-5-5": (2.00, 10.00),
    # Prompts up to 100K tokens; longer ones are $0.50/$2.50.
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-opus-4": (15.00, 75.00),
    "claude-opus-4-1": (15.00, 75.00),
    "claude-opus-4-5": (5.00, 25.00),
    "claude-opus-4-6": (5.00, 25.00),
    "claude-opus-4-7": (5.00, 25.00),
    "claude-opus-4-8": (5.00, 25.00),
    "claude-opus-5": (5.00, 25.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-fable-5": (10.00, 50.00),
    "claude-mythos-5": (10.00, 50.00),
    # --- Google ---------------------------------------------------------
    # The pro rows are the <=200k-token tier; longer prompts cost more.
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-2.5-pro": (1.25, 10.00),
    "gemini-3.1-flash-lite": (0.25, 1.50),
    "gemini-3.1-pro": (2.00, 12.00),
    "gemini-3.5-flash": (1.50, 9.00),
    "gemini-3.5-flash-lite": (0.30, 2.50),
    # Promotional through 2026-12-31; the published rate doubles 2027-01-01.
    "gemini-3.6-flash": (0.75, 3.75),
    "gemini-3.7-flash": (0.75, 3.75),
    "gemini-3.8-flash": (0.75, 3.75),
    # Retired: no longer on Google's pricing page as of PRICES_AS_OF. Kept
    # because `cap_usd` binds only priced models, so deleting a row stops the
    # cap binding for anyone still on it -- worse than a price that cannot be
    # re-verified.
    "gemini-1.5-flash": (0.075, 0.30),
    "gemini-1.5-pro": (1.25, 5.00),
}

#: Endpoint types that run on hardware you already pay for. Zero is the right
#: marginal price, not a missing one, so these are priced rather than unknown.
#: Not "huggingface": that endpoint is Hugging Face's hosted inference, billed
#: per use, and it ignores base_url, so it cannot be pointed at your own server.
LOCAL_ENDPOINTS = frozenset({"vllm", "ollama", "yolo", "sam",
                             "sam2", "sam3", "laya", "trained", "fixture",
                             "static", "jury"})

#: Hosted services whose endpoint ignores base_url: never self-hosted, whatever
#: the config's base_url says.
HOSTED_ENDPOINT_TYPES = frozenset({"huggingface"})

#: ``systemone`` is an API, not a host. OpenJev behind vLLM and laya-serve
#: speak it on a server the study runs; so does hosted Jev (TypeSafe AI),
#: which bills per call. It counts as self-hosted unless the base_url is
#: TypeSafe's or the model is one of hosted Jev's (``jev-latest``,
#: ``jev-1.13.0``). OpenJev's names (``openjev``, ``wev-8b``) do not match.
DECISION_API_ENDPOINTS = frozenset({"systemone"})
_HOSTED_DECISION_HOSTS = ("typesafe.ai",)
_HOSTED_DECISION_MODEL = re.compile(r"^jev(?:[-_.]|$)", re.IGNORECASE)
_LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")


def _host(base_url: Optional[str]) -> str:
    """The host of ``base_url``, lower case, without a trailing dot
    (``typesafe.ai.`` is typesafe.ai). A URL written without a scheme
    (``localhost:8000``) is read as one with ``//`` in front."""
    from urllib.parse import urlparse
    url = (base_url or "").strip()
    if url and "://" not in url:
        url = "//" + url
    try:
        return (urlparse(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def _is_loopback(base_url: Optional[str]) -> bool:
    host = _host(base_url)
    return host in _LOOPBACK_HOSTS or host.endswith(".localhost")


def _is_free_type(endpoint_type: str, base_url: Optional[str] = None,
                  model: Optional[str] = None) -> bool:
    """Free because of what the endpoint type is (and, for ``systemone``,
    where it points), before any price row is consulted."""
    kind = (endpoint_type or "").lower()
    if kind in LOCAL_ENDPOINTS:
        return True
    if kind in DECISION_API_ENDPOINTS:
        host = _host(base_url)
        if not host:
            return False   # cannot tell OpenJev from hosted Jev
        if any(host == h or host.endswith("." + h) for h in _HOSTED_DECISION_HOSTS):
            return False
        if _HOSTED_DECISION_MODEL.match((model or "").strip()):
            return False
        return True
    return False


def prompt_stays_local(endpoint_type: str, base_url: Optional[str] = None,
                       model: Optional[str] = None,
                       overrides: Optional[Dict[str, Any]] = None) -> bool:
    """Whether a prompt stays on servers the study runs, for PII redaction.

    Stricter than `is_self_hosted`, which is about money: ``systemone`` on a
    remote host that is not TypeSafe is priced at zero, but the prompt still
    leaves this machine, and Potato cannot tell who runs that host. So:
    self-hosted endpoint types count wherever they run; any other type
    counts only on this machine (``localhost``) and only when no price row
    matches the model, since ``gpt-4o`` on localhost is a proxy to OpenAI;
    a hosted Jev model on localhost is a proxy to hosted Jev.
    """
    kind = (endpoint_type or "").lower()
    if kind in HOSTED_ENDPOINT_TYPES:
        return False
    if kind in LOCAL_ENDPOINTS:
        return True
    if not _is_loopback(base_url):
        return False
    if kind in DECISION_API_ENDPOINTS:
        return _is_free_type(kind, base_url, model)
    return _price_match(model or "", "", overrides) is None


def is_self_hosted(endpoint_type: str, base_url: Optional[str] = None,
                   model: Optional[str] = None) -> bool:
    """Whether calls cost nothing per call because the study runs the server
    (pricing; redaction uses the stricter `prompt_stays_local`).

    Self-hosted endpoint types count wherever they run; ``systemone`` counts
    unless it points at hosted Jev; any other type counts when its base_url
    is on this machine (a tunnel to a self-hosted server). A hosted service
    that ignores base_url never counts.
    """
    kind = (endpoint_type or "").lower()
    if kind in HOSTED_ENDPOINT_TYPES:
        return False
    if kind in DECISION_API_ENDPOINTS:
        # Already decided by host and model; a hosted Jev model behind a
        # localhost proxy is still hosted Jev.
        return _is_free_type(kind, base_url, model)
    if _is_free_type(kind, base_url, model):
        return True
    return _is_loopback(base_url)

#: Characters per token. A rule of thumb, and stated as one: real tokenizers
#: vary by 20-30% and by language, so this is for deciding "is this run
#: affordable", never for reconciling an invoice.
CHARS_PER_TOKEN = 4.0


@dataclass
class CostEstimate:
    """What a run is projected to cost, and how much to trust the projection."""

    n_items: int
    input_tokens: int
    output_tokens: int
    model: str = ""
    #: None when the model is not in the price table. Deliberately not zero:
    #: "free" and "unknown" are different, and only one of them is safe to
    #: budget against.
    cost_usd: Optional[float] = None
    priced: bool = False
    #: Whether the model runs on hardware you already pay for. Carried as a
    #: FACT rather than inferred from cost_usd == 0, which is also true of an
    #: empty batch on a paid model -- and reporting that as "self-hosted" is a
    #: claim about someone's infrastructure that happens to be wrong.
    local: bool = False
    as_of: str = PRICES_AS_OF
    notes: List[str] = field(default_factory=list)

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def rescaled(self, n_items: int) -> "CostEstimate":
        """
        This projection, for ``n_items`` instead of the number projected.

        A batch is priced before it runs and can then run short: calls fail,
        the loop is cut off, the whole thing errors on the first item. Charging
        the project for work that never left the machine makes the running
        total drift up and the cap refuse batches against money nobody spent.

        Scaled per item rather than measured. The endpoints do not report token
        usage, so this is still the same estimate -- it just covers the items
        actually attempted. A run that failed on every call is charged for
        those calls, because a call that reached the model and came back empty
        was still billed.
        """
        if n_items >= self.n_items or self.n_items <= 0:
            return self
        n_items = max(0, n_items)
        share = n_items / self.n_items
        return replace(
            self,
            n_items=n_items,
            input_tokens=int(self.input_tokens * share),
            output_tokens=int(self.output_tokens * share),
            cost_usd=(None if self.cost_usd is None
                      else round(self.cost_usd * share, 6)),
            notes=list(self.notes) + [
                f"Projected for {self.n_items} item(s); {n_items} were "
                f"attempted, so this is scaled to those."],
        )

    def to_dict(self) -> dict:
        return {
            "n_items": self.n_items,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
            "model": self.model,
            "cost_usd": self.cost_usd,
            "priced": self.priced,
            "local": self.local,
            "as_of": self.as_of,
            "notes": list(self.notes),
        }

    def summary(self) -> str:
        """One line for a human about to press the button."""
        if not self.n_items:
            return "Nothing to run."
        if self.cost_usd is None:
            return (f"{self.n_items} item(s), about {self.total_tokens:,} "
                    f"tokens. No price on record for {self.model or 'this model'}, "
                    f"so the cost is unknown.")
        if self.local:
            return (f"{self.n_items} item(s), about {self.total_tokens:,} "
                    f"tokens, on a self-hosted model: no per-token cost.")
        return (f"{self.n_items} item(s), about {self.total_tokens:,} tokens, "
                f"roughly ${self.cost_usd:.2f} at {self.as_of} prices. "
                f"An estimate, not a quote.")


#: A trailing component that names a dated snapshot of the SAME model rather
#: than a different one: "gpt-4o-2024-08-06" is gpt-4o. Anything else after a
#: matched prefix -- "-mini", "-nano", "-5", "-4-5" -- may be a different
#: model at a different price, which is what `price_matched_exactly` reports.
_SNAPSHOT_HEAD = re.compile(r"^(?:20\d{2}|20\d{6})$")


def _price_match(model: str, endpoint_type: str = "",
                 overrides: Optional[Dict[str, Any]] = None,
                 base_url: Optional[str] = None) -> Optional[tuple]:
    """``(matched_prefix, prices)`` or None. The prefix is what makes an
    inexact match reportable.

    `overrides` is `ai_budget.prices` from the config, merged over the built-in
    table. It exists because a table baked into a release is stale the moment a
    vendor ships a model: the rows here were three generations behind when they
    were last checked, and the person who notices is running a study today, not
    waiting for a Potato release. An override key is matched by the same
    longest-substring rule, so naming a whole family or one dated snapshot both
    work.
    """
    if _is_free_type(endpoint_type, base_url, model):
        return ("", (0.0, 0.0))

    table = PRICE_TABLE
    if overrides:
        table = {**PRICE_TABLE, **{str(k).lower(): tuple(v)
                                   for k, v in overrides.items()}}

    name = (model or "").lower()
    best = None
    for prefix, prices in table.items():
        if prefix in name and (best is None or len(prefix) > len(best[0])):
            best = (prefix, prices)
    if (best is None and (endpoint_type or "").lower() not in
            HOSTED_ENDPOINT_TYPES | DECISION_API_ENDPOINTS and _is_loopback(base_url)):
        # A server on this machine (or a tunnel to one the study runs) costs
        # nothing per call. Only when no row matched: a proxy on localhost in
        # front of a paid API still carries that API's model name and price.
        return ("", (0.0, 0.0))
    return best


def price_for(model: str, endpoint_type: str = "",
              overrides: Optional[Dict[str, Any]] = None,
              base_url: Optional[str] = None) -> Optional[tuple]:
    """
    ``(input, output)`` USD per million tokens, or None if unknown.

    Matches on the longest prefix so a cheaper variant is not priced as its
    expensive parent -- "gpt-4o-mini" costs a sixteenth of "gpt-4o", and
    getting that backwards is a sixteen-fold error in the direction that
    stops people using the feature.

    The rule only protects variants somebody listed, so it prevents that error
    for "gpt-4o-mini" and commits it for "gpt-4.1-nano", which inherits its
    parent's row. `price_matched_exactly` is how a caller finds out.
    """
    match = _price_match(model, endpoint_type, overrides, base_url)
    return match[1] if match else None


def price_matched_exactly(model: str, endpoint_type: str = "",
                          overrides: Optional[Dict[str, Any]] = None,
                          base_url: Optional[str] = None) -> bool:
    """Did this model get its OWN price, or its family's?

    True when the model is not priced by prefix at all (local, or absent from
    the table -- absence is reported elsewhere and loudly), when the name
    matches a table row exactly, or when the only thing after the row is a
    dated snapshot of the same model.

    False when a suffix follows the matched row that could name a different
    model: "gpt-4.1-nano" priced from "gpt-4.1", "claude-opus-5" priced from
    "claude-opus". Those are not unpriced -- they are confidently priced at
    another model's rate, and unlike an absent price nothing said so.

    The error runs both ways. An unlisted new generation tends to be priced
    from an older, cheaper row, so a cap lets spend through; an unlisted cheap
    variant is priced from its expensive parent, so a cap refuses runs that
    were affordable. The second is the one that makes someone believe the
    feature is broken.
    """
    match = _price_match(model, endpoint_type, overrides, base_url)
    if match is None or not match[0]:
        return True
    prefix = match[0]
    remainder = (model or "").lower().split(prefix, 1)[1]
    remainder = remainder.strip("-")
    if not remainder:
        return True
    head = remainder.split("-", 1)[0]
    return bool(_SNAPSHOT_HEAD.match(head))


def estimate_tokens(texts: Sequence[str], prompt_overhead_chars: int = 0,
                    max_output_tokens: int = 100) -> tuple:
    """
    ``(input_tokens, output_tokens)`` for a batch, from character counts.

    Output is counted at the configured *maximum*, not an average. An estimate
    that assumes short answers is the one that surprises you, and the whole
    point of this module is not being surprised.
    """
    total_chars = sum(len(t or "") for t in texts) + \
        prompt_overhead_chars * len(texts)
    input_tokens = int(total_chars / CHARS_PER_TOKEN)
    return input_tokens, int(max_output_tokens) * len(texts)


def estimate(texts: Sequence[str], model: str, endpoint_type: str = "",
             prompt_overhead_chars: int = 0, max_output_tokens: int = 100,
             calls_per_item: int = 1,
             price_overrides: Optional[Dict[str, Any]] = None,
             base_url: Optional[str] = None) -> CostEstimate:
    """
    Project the cost of running a model over ``texts``.

    Args:
        calls_per_item: More than one where an action queries per item more
            than once -- the position-bias probe judges everything twice, and
            an estimate that halved its cost would be exactly the surprise
            this exists to prevent.
        price_overrides: `ai_budget.prices` from the config. Lets a study price
            a model this release has never heard of, instead of running
            uncapped or against a neighbour's rate.
        base_url: The endpoint's server. It decides whether a ``systemone``
            endpoint is OpenJev on your own server or hosted Jev, and prices
            an unlisted model on this machine at zero.
    """
    input_tokens, output_tokens = estimate_tokens(
        texts, prompt_overhead_chars, max_output_tokens)
    input_tokens *= max(1, calls_per_item)
    output_tokens *= max(1, calls_per_item)

    prices = price_for(model, endpoint_type, price_overrides, base_url)
    result = CostEstimate(
        n_items=len(texts), input_tokens=input_tokens,
        output_tokens=output_tokens, model=model,
    )
    if prices is None:
        result.notes.append(
            f"No price on record for {model!r}. The token counts are still "
            f"projected; the cost is not, because a guessed price would be "
            f"believed.")
        return result

    result.priced = True
    result.local = prices == (0.0, 0.0) and is_self_hosted(endpoint_type, base_url, model)
    # Six decimals, not four. Individual runs are often fractions of a cent,
    # and rounding each one to 4dp before the running total sums them makes
    # the total drift from the invoice by more than the rounding saves in
    # readability. Display rounding belongs in the display.
    result.cost_usd = round(
        input_tokens / 1_000_000 * prices[0]
        + output_tokens / 1_000_000 * prices[1], 6)
    if result.local:
        result.notes.append(
            "Self-hosted: no per-token cost. The token count still predicts "
            "how long the run takes.")
    if calls_per_item > 1:
        result.notes.append(
            f"This action queries the model {calls_per_item} times per item.")
    return result


# --------------------------------------------------------------- the cap


class SpendCapExceeded(RuntimeError):
    """Raised instead of starting a run that would exceed the cap."""

    def __init__(self, message: str, estimate: Optional[CostEstimate] = None,
                 spent: float = 0.0, cap: float = 0.0):
        super().__init__(message)
        self.estimate = estimate
        self.spent = spent
        self.cap = cap


class UnpricedUnderCap(SpendCapExceeded):
    """Raised instead of starting a capped run whose model has no price."""


def cap_for(config: Dict[str, Any]) -> Optional[float]:
    """The configured USD ceiling for this project, or None."""
    settings = config.get("ai_budget") or {}
    value = settings.get("cap_usd")
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        logger.warning("ai_budget.cap_usd is not a number: %r", value)
        return None


def check_before_running(config: Dict[str, Any], projected: CostEstimate,
                         spent_usd: float = 0.0) -> None:
    """
    Refuse a run that would take the project past its cap.

    Checked BEFORE the first call, not during. Halting halfway leaves a
    part-labelled dataset and a bill for it, which is the worst of both --
    refusing up front is the only refusal that actually saves money.

    An unpriced model is refused too. The cap is a dollar ceiling, and a run
    with no dollar figure cannot be checked against it; someone who set a cap
    wants to be stopped, and a log line does not stop anything. The refusal
    says how to give the model a price (``ai_budget.prices``; ``[0, 0]`` for
    one you host yourself). A projection that is only partly priced (a red-team
    panel with one unpriced judge) is refused the same way. An empty run is
    not refused: there is nothing to spend.

    A model priced from its FAMILY rather than its own row does not block
    either, but it does say so. That is the quieter of the two failures: an
    absent price is reported, while "gpt-4.1-nano" priced at gpt-4.1's rate is
    a confident number nobody was told to doubt.

    Raises:
        SpendCapExceeded: When the projection crosses the cap, or has no
            price to check it with (`UnpricedUnderCap`).
    """
    cap = cap_for(config)
    if cap is None:
        return
    if projected.total_tokens == 0:
        return
    if projected.cost_usd is None or not projected.priced:
        logger.warning(
            "ai_budget.cap_usd is set but %r has no price on record, so this "
            "run cannot be checked against it and has been refused. Projected "
            "%s tokens.", projected.model, f"{projected.total_tokens:,}")
        raise UnpricedUnderCap(
            f"ai_budget.cap_usd is set, and {projected.model or 'this model'!r} "
            f"has no price on record, so this run cannot be checked against "
            f"the cap. Nothing has been run. Give it a price under "
            f"ai_budget.prices (USD per million input and output tokens, for "
            f"example [0.15, 0.60]; [0, 0] for a model you host yourself), or "
            f"remove the cap.",
            estimate=projected, spent=spent_usd, cap=cap)
    # Read with the same overrides the estimate was priced with. Checking
    # against the bare table would warn that a model has no row while the
    # study's own ai_budget.prices row is the one that priced it -- telling
    # somebody their fix did not work when it did.
    overrides = (config.get("ai_budget") or {}).get("prices")
    if not projected.local and not price_matched_exactly(
            projected.model, overrides=overrides):
        logger.warning(
            "ai_budget.cap_usd is being checked against a price %r does not "
            "have a row for: it was matched to the nearest family in "
            "PRICE_TABLE, so this projection may be wrong in either "
            "direction. Set ai_budget.prices[%r] in your config to check the "
            "cap against its real price, or add a PRICE_TABLE row in "
            "potato/ai/cost.py.",
            projected.model, projected.model)

    projected_total = spent_usd + projected.cost_usd
    if projected_total > cap:
        raise SpendCapExceeded(
            f"This run is projected to cost ${projected.cost_usd:.2f}, which "
            f"would take the project to ${projected_total:.2f} against a cap "
            f"of ${cap:.2f} (${spent_usd:.2f} already spent). Nothing has "
            f"been run. Raise ai_budget.cap_usd, or run fewer items.",
            estimate=projected, spent=spent_usd, cap=cap)


# ------------------------------------------------------------ the running total


_SPEND_MIGRATION = None


def _db(task_dir: str):
    from potato.persistence import Migration, get_db, register_migration

    global _SPEND_MIGRATION
    if _SPEND_MIGRATION is None:
        _SPEND_MIGRATION = Migration(
            name="0001_ai_spend",
            sql="""
            CREATE TABLE IF NOT EXISTS ai_spend (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                project       TEXT NOT NULL,
                action        TEXT NOT NULL,
                model         TEXT NOT NULL DEFAULT '',
                n_items       INTEGER NOT NULL DEFAULT 0,
                input_tokens  INTEGER NOT NULL DEFAULT 0,
                output_tokens INTEGER NOT NULL DEFAULT 0,
                cost_usd      REAL,
                estimated     INTEGER NOT NULL DEFAULT 1,
                created_at    REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_ai_spend_project
                ON ai_spend (project, created_at DESC);
            """,
        )
    register_migration(_SPEND_MIGRATION)
    return get_db(task_dir)


def record_spend(config: Dict[str, Any], action: str,
                 spend: CostEstimate, estimated: bool = True) -> None:
    """
    Log what a run cost.

    ``estimated`` is stored rather than assumed. A projection and a measured
    figure are different kinds of number, and a total that silently mixes them
    cannot be checked against an invoice -- which is the only way anyone finds
    out the estimate was wrong.
    """
    import time

    try:
        conn = _db(config.get("task_dir", "."))
        conn.execute(
            """INSERT INTO ai_spend (project, action, model, n_items,
                   input_tokens, output_tokens, cost_usd, estimated, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (config.get("annotation_task_name", "default"), action,
             spend.model, spend.n_items, spend.input_tokens,
             spend.output_tokens, spend.cost_usd, 1 if estimated else 0,
             time.time()),
        )
        conn.commit()
    except Exception:
        # A run that happened but was not logged beats an exception after the
        # model has already been paid for.
        logger.exception("Could not record AI spend for %s", action)


def total_spend(config: Dict[str, Any]) -> Dict[str, Any]:
    """
    The project's running AI total, and what it is made of.

    ``cost_usd`` sums only the priced rows. Unpriced runs are counted
    separately, because folding them in as zero would report a project using
    an unpriced model as having spent nothing.
    """
    try:
        rows = _db(config.get("task_dir", ".")).execute(
            """SELECT action, model, n_items, input_tokens, output_tokens,
                      cost_usd, estimated, created_at
               FROM ai_spend WHERE project = ? ORDER BY created_at DESC""",
            (config.get("annotation_task_name", "default"),),
        ).fetchall()
    except Exception:
        logger.debug("Could not read AI spend", exc_info=True)
        rows = []

    runs = [dict(r) for r in rows]
    priced = [r for r in runs if r["cost_usd"] is not None]
    return {
        "cost_usd": round(sum(r["cost_usd"] for r in priced), 6),
        "total_tokens": sum(r["input_tokens"] + r["output_tokens"] for r in runs),
        "n_runs": len(runs),
        "n_unpriced_runs": len(runs) - len(priced),
        "cap_usd": cap_for(config),
        "runs": runs[:50],
        "note": (
            f"{len(runs) - len(priced)} run(s) used a model with no price on "
            f"record and are not in the dollar total."
        ) if len(runs) != len(priced) else "",
    }
