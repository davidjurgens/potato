"""
LLM Labeler for Solo Mode

Background LLM labeling for Solo Mode. A thread labels instances continuously
while the human annotator works, so the two run in parallel.
"""

import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Set
from queue import Queue, Empty

logger = logging.getLogger(__name__)


# Re-exported: the solo labeller's callers import it from here.
from potato.ai.ai_endpoint import normalize_confidence  # noqa: E402


@dataclass
class LabelingResult:
    """Result of labeling a single instance."""
    instance_id: str
    schema_name: str
    label: Any
    confidence: float
    uncertainty: float
    reasoning: str
    prompt_version: int
    model_name: str
    timestamp: datetime = field(default_factory=datetime.now)
    error: Optional[str] = None

    # Edge case rule discovery (Co-DETECT-style)
    is_edge_case: bool = False
    edge_case_rule: Optional[str] = None      # "When <condition> -> <action>"
    edge_case_condition: Optional[str] = None  # The <condition> part
    edge_case_action: Optional[str] = None     # The <action> part
    # The confidence the model stated in its reply (0-1). ``confidence`` may
    # be replaced by an uncertainty estimator's score; the edge-case cutoff
    # the prompt states applies to this one.
    stated_confidence: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        """Serialize to dictionary."""
        result = {
            'instance_id': self.instance_id,
            'schema_name': self.schema_name,
            'label': self.label,
            'confidence': self.confidence,
            'uncertainty': self.uncertainty,
            'reasoning': self.reasoning,
            'prompt_version': self.prompt_version,
            'model_name': self.model_name,
            'timestamp': self.timestamp.isoformat(),
            'error': self.error,
        }
        if self.is_edge_case:
            result['is_edge_case'] = True
            result['edge_case_rule'] = self.edge_case_rule
            result['edge_case_condition'] = self.edge_case_condition
            result['edge_case_action'] = self.edge_case_action
        return result


class LLMLabelingThread(threading.Thread):
    """
    Background thread for LLM labeling.

    Continuously labels instances from a queue, respecting configured
    limits on parallel labeling and batch sizes.
    """

    def __init__(
        self,
        config: Dict[str, Any],
        solo_config: Any,
        prompt_getter: callable,
        result_callback: callable,
        prompt_version_getter: Optional[callable] = None,
        examples_getter: Optional[callable] = None,
    ):
        """
        Initialize the labeling thread.

        Args:
            config: Full application configuration
            solo_config: SoloModeConfig instance
            prompt_getter: Callable that returns the current prompt text
            result_callback: Callable to handle labeling results
            prompt_version_getter: Optional callable that returns current prompt version int
            examples_getter: Optional callable that returns ICL examples list
        """
        super().__init__(name="LLMLabelingThread", daemon=True)

        self.config = config
        self.solo_config = solo_config
        self.prompt_getter = prompt_getter
        self.examples_getter = examples_getter
        #: Set by the manager when solo_mode.cache is on (label_cache.py)
        self.label_cache = None
        self.result_callback = result_callback
        self.prompt_version_getter = prompt_version_getter

        # Threading control
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()

        # Instance queue
        self._queue: Queue = Queue()

        # State
        self._labeled_count = 0
        self._error_count = 0
        self._last_error: Optional[str] = None

        # AI endpoint (lazy init)
        self._endpoint = None
        self._uncertainty_estimator = None

    def _get_endpoint(self) -> Optional[Any]:
        """Get or create the labeling AI endpoint."""
        if self._endpoint is not None:
            return self._endpoint

        if not self.solo_config.labeling_models:
            logger.warning("No labeling models configured")
            return None

        try:
            from potato.ai.ai_endpoint import AIEndpointFactory

            for model_config in self.solo_config.labeling_models:
                try:
                    endpoint_config = model_config.to_endpoint_config()

                    endpoint = AIEndpointFactory.create_endpoint(endpoint_config)
                    if endpoint:
                        self._endpoint = endpoint
                        logger.info(
                            f"Using labeling endpoint: "
                            f"{model_config.endpoint_type}/{model_config.model}"
                        )
                        return endpoint
                except Exception as e:
                    logger.debug(f"Failed to create endpoint {model_config.model}: {e}")
                    continue

        except Exception as e:
            logger.error(f"Error creating labeling endpoint: {e}")

        return None

    def _get_uncertainty_estimator(self) -> Optional[Any]:
        """Get or create the uncertainty estimator."""
        if self._uncertainty_estimator is not None:
            return self._uncertainty_estimator

        try:
            from .uncertainty import create_uncertainty_estimator

            strategy = self.solo_config.uncertainty.strategy
            estimator_config = {}

            if strategy == 'sampling_diversity':
                estimator_config = {
                    'num_samples': self.solo_config.uncertainty.num_samples,
                    'temperature': self.solo_config.uncertainty.sampling_temperature,
                }

            self._uncertainty_estimator = create_uncertainty_estimator(
                strategy,
                estimator_config
            )
            return self._uncertainty_estimator

        except Exception as e:
            logger.warning(f"Could not create uncertainty estimator: {e}")
            return None

    def enqueue(self, instance_id: str, instance_text: str, schema_name: str) -> None:
        """Add an instance to the labeling queue."""
        self._queue.put({
            'instance_id': instance_id,
            'text': instance_text,
            'schema_name': schema_name,
        })

    def enqueue_batch(
        self,
        instances: List[Dict[str, Any]],
        schema_name: str
    ) -> int:
        """
        Add a batch of instances to the labeling queue.

        Args:
            instances: List of {'instance_id': str, 'text': str}
            schema_name: The schema to label for

        Returns:
            Number of instances enqueued
        """
        count = 0
        for inst in instances:
            self.enqueue(
                inst['instance_id'],
                inst['text'],
                schema_name
            )
            count += 1
        return count

    def stop(self) -> None:
        """Signal the thread to stop."""
        self._stop_event.set()
        # Put sentinel to unblock queue
        self._queue.put(None)

    def pause(self) -> None:
        """Pause labeling."""
        self._pause_event.set()

    def resume(self) -> None:
        """Resume labeling."""
        self._pause_event.clear()

    def is_paused(self) -> bool:
        """Check if labeling is paused."""
        return self._pause_event.is_set()

    def get_queue_size(self) -> int:
        """Get the current queue size."""
        return self._queue.qsize()

    def run(self) -> None:
        """Main thread loop."""
        logger.info("LLM labeling thread started")

        while not self._stop_event.is_set():
            # Check pause
            while self._pause_event.is_set() and not self._stop_event.is_set():
                time.sleep(1)

            try:
                # Get next item (with timeout to check stop event)
                item = self._queue.get(timeout=1.0)

                if item is None:  # Sentinel
                    continue

                # Process the item
                result = self._label_instance(
                    item['instance_id'],
                    item['text'],
                    item['schema_name']
                )

                if result:
                    self._labeled_count += 1
                    self.result_callback(result)
                else:
                    self._error_count += 1

            except Empty:
                continue
            except Exception as e:
                logger.error(f"Error in labeling thread: {e}")
                self._error_count += 1
                self._last_error = str(e)
                time.sleep(1)  # Back off on error

        logger.info("LLM labeling thread stopped")

    @staticmethod
    def create_endpoint_from_model_config(model_config):
        """Create an AI endpoint from a ModelConfig."""
        from potato.ai.ai_endpoint import AIEndpointFactory
        endpoint_config = model_config.to_endpoint_config()
        return AIEndpointFactory.create_endpoint(endpoint_config)

    def _label_instance(
        self,
        instance_id: str,
        text: str,
        schema_name: str,
        endpoint=None,
        prompt_override: Optional[str] = None,
    ) -> Optional[LabelingResult]:
        """Label a single instance.

        ``prompt_override`` labels with a prompt other than the current one:
        a gold-set evaluation of an earlier version, or a trial of a draft.
        """
        if endpoint is None:
            endpoint = self._get_endpoint()
        if endpoint is None:
            return None

        prompt = prompt_override if prompt_override is not None else self.prompt_getter()
        if not prompt:
            logger.warning("No prompt available for labeling")
            return None

        try:
            # Get schema info
            schemes = self.config.get('annotation_schemes', [])
            schema_info = next(
                (s for s in schemes if s.get('name') == schema_name),
                None
            )
            if not schema_info:
                logger.warning(f"Schema {schema_name} not found")
                return None

            if getattr(endpoint, 'is_decision_model', False) is True:
                return self._label_with_decision_model(
                    instance_id, text, schema_name, schema_info, prompt, endpoint)

            # Build labeling prompt
            labels = self._extract_labels(schema_info)
            is_multiselect = schema_info.get('annotation_type') == 'multiselect'
            is_span = schema_info.get('annotation_type') == 'span'
            if is_multiselect:
                label_hint = "comma-separated list of ALL applicable labels"
            elif is_span:
                label_hint = ('JSON array of objects like '
                              '[{"text": "<exact substring copied from the text>", '
                              '"label": "<one of the available labels>"}] '
                              'for every span to mark; use [] if nothing applies')
            else:
                label_hint = "your label"

            # Check if edge case rule extraction is enabled
            ecr_config = getattr(self.solo_config, 'edge_case_rules', None)
            request_edge_case = (
                ecr_config is not None
                and ecr_config.enabled
                and ecr_config.auto_extract_on_labeling
            )

            # Build ICL examples section if available
            icl_section = ""
            if self.examples_getter:
                try:
                    examples = self.examples_getter()
                    if examples:
                        icl_lines = ["## Examples"]
                        for ex in examples:
                            icl_lines.append(f'Text: "{ex["text"]}"')
                            icl_lines.append(f'Label: {ex["label"]}')
                            icl_lines.append("")
                        icl_section = "\n".join(icl_lines) + "\n"
                except Exception:
                    pass

            if request_edge_case:
                # The cutoff the model is told is the one the manager gates
                # rule recording on (edge_case_rules.confidence_threshold, a
                # 0-1 value; the model answers on 0-100).
                edge_case_cutoff = round(
                    float(getattr(ecr_config, 'confidence_threshold', 0.75)) * 100)
                full_prompt = f"""{prompt}

{icl_section}Text to label:
{text}

Available labels: {labels}

Respond with JSON. If you are uncertain about the label (confidence below {edge_case_cutoff}), also identify a generalizable edge case rule that describes when this type of ambiguity occurs:
{{
    "label": "<{label_hint}, or -1 if unclassifiable>",
    "confidence": <0-100>,
    "reasoning": "<brief explanation>",
    "is_edge_case": <true if this is an ambiguous/edge case, false otherwise>,
    "edge_case_rule": "<When [condition] -> [action]> (only if is_edge_case is true)"
}}
"""
            else:
                full_prompt = f"""{prompt}

{icl_section}Text to label:
{text}

Available labels: {labels}

Respond with JSON:
{{
    "label": "<{label_hint}>",
    "confidence": <0-100>,
    "reasoning": "<brief explanation>"
}}
"""

            # Query endpoint. The response schema names the scheme's labels,
            # so a backend that enforces it (vLLM, OpenAI, Gemini, Ollama)
            # cannot answer outside the label set.
            query_endpoint = endpoint
            if self.label_cache is not None:
                from .label_cache import CachingEndpoint
                query_endpoint = CachingEndpoint(endpoint, self.label_cache)
            response = query_endpoint.query(
                full_prompt,
                self._response_model(schema_info, request_edge_case))

            # Parse response
            if isinstance(response, str):
                response_data = self._parse_json_response(response)
            elif hasattr(response, 'model_dump'):
                response_data = response.model_dump()
            else:
                response_data = response

            label = response_data.get('label', '')
            confidence = normalize_confidence(response_data.get('confidence', 50))
            stated_confidence = confidence
            reasoning = response_data.get('reasoning', '')

            # Validate label
            valid_labels = self._get_valid_labels(schema_info)
            if is_span:
                # The model returns [{"text","label"}]; locate each snippet's
                # char offsets in the source text and store as a JSON array of
                # {start, end, text, label} (the human span format).
                try:
                    raw = label if isinstance(label, list) else json.loads(str(label))
                except (ValueError, TypeError):
                    raw = []
                spans_out = []
                # Where to look for the next copy of each snippet, so a name
                # the model lists twice lands on its second occurrence rather
                # than on the first one again.
                search_from: Dict[str, int] = {}
                if isinstance(raw, list):
                    for sp in raw:
                        if not isinstance(sp, dict):
                            continue
                        snippet = str(sp.get('text', '')).strip()
                        lbl = str(sp.get('label', ''))
                        if not snippet:
                            continue
                        if valid_labels and lbl not in valid_labels:
                            # A label outside the schema is not an answer the
                            # annotator could have given; drop the span rather
                            # than store it.
                            lbl = self._fuzzy_match_label(lbl, valid_labels)
                            if lbl is None:
                                continue
                        idx = text.find(snippet, search_from.get(snippet, 0))
                        if idx < 0:
                            continue
                        search_from[snippet] = idx + len(snippet)
                        spans_out.append({
                            'start': idx, 'end': idx + len(snippet),
                            'text': snippet, 'label': lbl,
                        })
                label = json.dumps(spans_out)
            elif is_multiselect:
                # The model may return one or more labels (comma/JSON). Validate
                # each against the label set and store as a JSON array string so
                # it matches the human multiselect format and the agreement
                # check's set parsing.
                if isinstance(label, list):
                    parts = [str(p) for p in label]
                else:
                    parts = [p.strip() for p in re.split(r'[;,]', str(label)) if p.strip()]
                matched = []
                for p in parts:
                    if valid_labels and p not in valid_labels:
                        m = self._fuzzy_match_label(p, valid_labels)
                        if m:
                            matched.append(m)
                    elif p:
                        matched.append(p)
                # de-duplicate, preserve order
                seen = set()
                matched = [x for x in matched if not (x in seen or seen.add(x))]
                if not matched:
                    return LabelingResult(
                        instance_id=instance_id, schema_name=schema_name,
                        label=None, confidence=0, uncertainty=1, reasoning="",
                        prompt_version=0, model_name=getattr(endpoint, 'model', ''),
                        error="No valid labels returned",
                    )
                label = json.dumps(matched)
            elif valid_labels and label not in valid_labels:
                label = self._fuzzy_match_label(label, valid_labels)
                if label is None:
                    return LabelingResult(
                        instance_id=instance_id,
                        schema_name=schema_name,
                        label=None,
                        confidence=0,
                        uncertainty=1,
                        reasoning="",
                        prompt_version=0,
                        model_name=getattr(endpoint, 'model', ''),
                        error="Invalid label returned"
                    )

            # Estimate uncertainty using configured strategy
            uncertainty = 1.0 - confidence
            estimator = self._get_uncertainty_estimator()
            if estimator:
                try:
                    logger.debug(f"Running uncertainty estimation ({estimator.__class__.__name__}) for {instance_id}")
                    # The one-question estimators are deterministic and are
                    # cached with the label. Sampling needs fresh samples.
                    cache_estimate = self.solo_config.uncertainty.strategy in (
                        'direct_confidence', 'direct_uncertainty')
                    estimate = estimator.estimate_uncertainty(
                        instance_id=instance_id,
                        text=text,
                        prompt=full_prompt,
                        predicted_label=label,
                        endpoint=query_endpoint if cache_estimate else endpoint,
                        schema_info=schema_info
                    )
                    uncertainty = estimate.uncertainty_score
                    confidence = estimate.confidence_score
                    logger.debug(
                        f"Uncertainty estimate for {instance_id}: "
                        f"conf={confidence:.3f}, unc={uncertainty:.3f}, "
                        f"method={estimate.method}"
                    )
                except Exception as e:
                    logger.warning(f"Uncertainty estimation failed for {instance_id}: {e}")

            # Extract edge case rule if present
            is_edge_case = False
            edge_case_rule = None
            edge_case_condition = None
            edge_case_action = None

            if request_edge_case and response_data.get('is_edge_case'):
                raw_rule = response_data.get('edge_case_rule', '')
                if raw_rule:
                    is_edge_case = True
                    edge_case_rule = raw_rule
                    edge_case_condition, edge_case_action = (
                        self._parse_edge_case_rule(raw_rule)
                    )

            prompt_version = 0
            if self.prompt_version_getter:
                try:
                    prompt_version = self.prompt_version_getter()
                except Exception:
                    pass

            return LabelingResult(
                instance_id=instance_id,
                schema_name=schema_name,
                label=label,
                confidence=confidence,
                uncertainty=uncertainty,
                reasoning=reasoning,
                prompt_version=prompt_version,
                model_name=getattr(endpoint, 'model', ''),
                is_edge_case=is_edge_case,
                edge_case_rule=edge_case_rule,
                edge_case_condition=edge_case_condition,
                edge_case_action=edge_case_action,
                stated_confidence=stated_confidence,
            )

        except Exception as e:
            logger.error(f"Error labeling {instance_id}: {e}")
            return LabelingResult(
                instance_id=instance_id,
                schema_name=schema_name,
                label=None,
                confidence=0,
                uncertainty=1,
                reasoning="",
                prompt_version=0,
                model_name='',
                error=str(e)
            )

    def _response_model(self, schema_info: Dict[str, Any], request_edge_case: bool):
        """The JSON reply the labeling prompt asks for, as a Pydantic model.

        Backends that enforce a response schema produce only the fields it
        names. The schema used to have label, confidence and reasoning alone,
        so under vLLM's guided decoding the is_edge_case and edge_case_rule
        fields the prompt asked for never came back, and edge-case discovery
        during labeling did nothing.

        Every field is listed as required in the JSON schema, so guided
        decoding cannot omit one. The Pydantic defaults stay, so a backend
        that does not enforce the schema can still omit them.
        """
        from typing import List, Literal
        from pydantic import ConfigDict, create_model

        atype = schema_info.get('annotation_type')
        valid = self._get_valid_labels(schema_info)
        if not valid:
            label_type, label_default = str, ''
        elif atype == 'span':
            span_model = create_model(
                'SpanResponse',
                text=(str, ...),
                label=(Literal[tuple(valid)], ...),
            )
            label_type, label_default = List[span_model], []
        elif atype == 'multiselect':
            label_type, label_default = List[Literal[tuple(valid)]], []
        else:
            # The edge-case prompt allows -1 for "unclassifiable".
            choices = tuple(valid) + (('-1',) if request_edge_case else ())
            label_type, label_default = Literal[choices], valid[0]

        fields = {
            'label': (label_type, label_default),
            'confidence': (float, 50.0),
            'reasoning': (str, ''),
        }
        if request_edge_case:
            fields['is_edge_case'] = (bool, False)
            fields['edge_case_rule'] = (str, '')
        return create_model(
            'LabelResponse',
            __config__=ConfigDict(json_schema_extra={'required': list(fields)}),
            **fields,
        )

    def _label_with_decision_model(self, instance_id, text, schema_name,
                                   schema_info, prompt, endpoint):
        """Label with a decision model (systemone, laya): one forward pass.

        The model returns a probability for every option, so its confidence
        is the probability of the chosen one and no uncertainty estimator
        runs: those ask a generative model a follow-up question, which a
        decision model cannot answer.
        """
        from potato.ai.decision_endpoint import (
            UnsupportedSchemeError, questions_for_scheme)

        model_name = getattr(endpoint, 'model', '')
        prompt_version = 0
        if self.prompt_version_getter:
            try:
                prompt_version = self.prompt_version_getter()
            except Exception:
                pass
        try:
            # Solo mode labels one value per scheme. questions_for_scheme also
            # maps multiselect (one yes/no per label) and triage for the page's
            # decision assistance; those are not single labels.
            kind = (schema_info or {}).get('annotation_type')
            if kind not in ('radio', 'select', 'likert', 'slider'):
                raise UnsupportedSchemeError(
                    f"annotation_type '{kind}' (scheme '{schema_name}') cannot be labelled by "
                    f"a decision model in solo mode: it answers one-of-N schemes (radio, "
                    f"select, likert, slider)")
            questions = questions_for_scheme(schema_info, instructions=prompt)
            answer = endpoint.decide(text, questions)[0]
        except UnsupportedSchemeError as e:
            return LabelingResult(
                instance_id=instance_id, schema_name=schema_name, label=None,
                confidence=0, uncertainty=1, reasoning='', prompt_version=0,
                model_name=model_name, error=str(e))

        top = sorted(answer.probabilities.items(), key=lambda kv: -kv[1])[:3]
        reasoning = 'Decision model probabilities: ' + ', '.join(
            f'{label} {p:.2f}' for label, p in top)
        confidence = max(0.0, min(1.0, float(answer.confidence)))
        return LabelingResult(
            instance_id=instance_id,
            schema_name=schema_name,
            label=str(answer.value),
            confidence=confidence,
            uncertainty=1.0 - confidence,
            reasoning=reasoning,
            prompt_version=prompt_version,
            model_name=model_name,
        )

    def _extract_labels(self, schema_info: Dict[str, Any]) -> str:
        """Extract label names from schema (for the prompt)."""
        labels = self._get_valid_labels(schema_info)
        # For a likert scale, hint the endpoints so the model knows the direction.
        if (not schema_info.get('labels')
                and schema_info.get('annotation_type') == 'likert'
                and schema_info.get('size')):
            lo = schema_info.get('min_label', '')
            hi = schema_info.get('max_label', '')
            hint = f" (1 = {lo}, {schema_info['size']} = {hi})" if (lo or hi) else ""
            return ', '.join(labels) + hint
        return ', '.join(labels)

    def _get_valid_labels(self, schema_info: Dict[str, Any]) -> List[str]:
        """Get valid label list from schema."""
        labels = schema_info.get('labels', [])
        valid = []
        for label in labels:
            if isinstance(label, str):
                valid.append(label)
            elif isinstance(label, dict):
                valid.append(label.get('name', str(label)))
        # Likert scales carry size + min/max labels rather than a label list;
        # derive numeric scale points so the model has valid options to choose.
        if (not valid
                and schema_info.get('annotation_type') == 'likert'
                and schema_info.get('size')):
            valid = [str(i) for i in range(1, int(schema_info['size']) + 1)]
        return valid

    def _fuzzy_match_label(self, label, valid: List[str]) -> Optional[str]:
        """Match a model's label to a valid one (the engine's matcher, which
        also ignores quotes and a trailing period). Non-strings that are not
        labels return None."""
        from potato.labeling_engine.schemes import normalize_label
        try:
            return normalize_label(label, [str(v) for v in valid])
        except Exception:
            return None

    def _parse_edge_case_rule(self, rule_text: str) -> tuple:
        """Parse a rule in 'When <condition> -> <action>' format.

        Returns:
            Tuple of (condition, action). Falls back to (rule_text, "") if
            the format doesn't match.
        """
        # Try "When <condition> -> <action>" format
        match = re.match(
            r'[Ww]hen\s+(.+?)\s*->\s*(.+)',
            rule_text.strip()
        )
        if match:
            return match.group(1).strip(), match.group(2).strip()

        # Try "If <condition>, then <action>" format
        match = re.match(
            r'[Ii]f\s+(.+?),?\s+then\s+(.+)',
            rule_text.strip()
        )
        if match:
            return match.group(1).strip(), match.group(2).strip()

        # Fallback: use full text as condition
        return rule_text.strip(), ""

    def _parse_json_response(self, response: str) -> Dict[str, Any]:
        """Parse a reply into a dict with the shared parser.

        It handles prose before the JSON, ``<think>`` blocks and fences, which
        the private parser this replaced did not: those replies came back as
        ``{'label': <the whole reply>}`` and failed label validation.
        """
        from potato.ai.ai_endpoint import parse_llm_json

        content = response.strip()
        try:
            parsed = parse_llm_json(content)
        except ValueError:
            return {'label': ''}
        if not isinstance(parsed, dict):
            return {'label': content}
        if set(parsed) == {'response'}:
            # No JSON in the reply: treat the bare text as the label.
            return {'label': str(parsed['response']).strip()}
        return parsed

    def get_stats(self) -> Dict[str, Any]:
        """Get labeling statistics."""
        return {
            'labeled_count': self._labeled_count,
            'error_count': self._error_count,
            'queue_size': self.get_queue_size(),
            'is_paused': self.is_paused(),
            'is_running': self.is_alive(),
            'last_error': self._last_error,
        }
