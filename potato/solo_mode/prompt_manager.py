"""
Prompt Manager for Solo Mode

Prompt synthesis, versioning and revision for Solo Mode: generates an annotation
prompt from the task description, then refines it from edge cases and human
feedback.
"""

import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
import threading

logger = logging.getLogger(__name__)


PROMPT_SYNTHESIS_TEMPLATE = """You are an expert at creating annotation guidelines and prompts.

Given a task description and annotation schema, synthesize a clear, actionable prompt
that an LLM can use to label text instances accurately.

## Task Description
{task_description}

## Annotation Schema
{schema_info}

## Available Labels
{labels}

## Requirements for the Prompt
1. Be clear and unambiguous about what each label means
2. Include decision criteria for edge cases
3. Provide examples if helpful (but keep it concise)
4. Specify what to do when uncertain
5. Format should be easy for an LLM to follow

## Output Format
Respond with JSON:
{{
    "prompt": "<the annotation prompt>",
    "explanation": "<brief explanation of design choices>"
}}
"""


PROMPT_REVISION_TEMPLATE = """You are an expert at refining annotation guidelines.

The current annotation prompt is not working well for certain cases.
Based on the feedback, revise the prompt to handle these cases correctly.

## Current Prompt
{current_prompt}

## Cases Where the Prompt Failed
{failed_cases}

## Expected vs. Actual Labels
{label_discrepancies}

## Requirements
1. Modify the prompt to handle these edge cases
2. Do not change things that are working well
3. Add specific guidance for the problematic patterns
4. Keep the prompt concise and clear, and under {max_chars} characters

## Output Format
Respond with JSON:
{{
    "prompt": "<the revised annotation prompt>",
    "changes_made": ["<change 1>", "<change 2>", ...],
    "explanation": "<why these changes should help>"
}}
"""


@dataclass
class PromptRevision:
    """Record of a prompt revision."""
    from_version: int
    to_version: int
    changes_made: List[str]
    trigger: str  # 'edge_case', 'disagreement', 'optimization', 'manual'
    failed_cases: List[Dict[str, Any]] = field(default_factory=list)
    timestamp: datetime = field(default_factory=datetime.now)

    def to_dict(self) -> Dict[str, Any]:
        """Serialize to dictionary."""
        return {
            'from_version': self.from_version,
            'to_version': self.to_version,
            'changes_made': self.changes_made,
            'trigger': self.trigger,
            'failed_cases': self.failed_cases,
            'timestamp': self.timestamp.isoformat(),
        }


def _strict_json_object(text: str) -> Optional[Dict[str, Any]]:
    """The JSON object in a reply (code fences and surrounding prose allowed),
    or None. No salvage: a cut-off object is not an object."""
    content = (text or "").strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", content)
    if fence:
        content = fence.group(1).strip()
    start, end = content.find("{"), content.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        parsed = json.loads(content[start:end + 1])
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


class RevisionRejected(ValueError):
    """A prompt revision that is not saved, with the reason to show."""


class PromptManager:
    """
    Manager for annotation prompts in Solo Mode.

    Responsibilities:
    - Synthesize initial prompts from task descriptions
    - Version and track prompt history
    - Revise prompts based on failures and edge cases
    - Store and retrieve prompts for labeling
    """

    def __init__(self, config: Dict[str, Any], solo_config: Any):
        """
        Initialize the prompt manager.

        Args:
            config: Full application configuration
            solo_config: SoloModeConfig instance
        """
        self.config = config
        self.solo_config = solo_config
        self._lock = threading.RLock()

        # Prompt state
        self.task_description: str = ""
        self.schema_info: Dict[str, Any] = {}
        self.prompts: List[Dict[str, Any]] = []  # Versioned prompts
        self.current_version: int = 0
        self.revisions: List[PromptRevision] = []

        # State directory
        self.state_dir = solo_config.state_dir
        self._prompt_file = 'prompts.json'

        # AI endpoint for synthesis/revision (lazy init)
        self._revision_endpoint = None

    def _get_revision_endpoint(self) -> Optional[Any]:
        """Get or create the AI endpoint for prompt revision."""
        if self._revision_endpoint is not None:
            return self._revision_endpoint

        if not self.solo_config.revision_models:
            logger.warning("No revision models configured")
            return None

        try:
            from potato.ai.ai_endpoint import AIEndpointFactory

            # Try revision models in order until one works
            for model_config in self.solo_config.revision_models:
                try:
                    endpoint_config = model_config.to_endpoint_config()

                    endpoint = AIEndpointFactory.create_endpoint(endpoint_config)
                    if endpoint:
                        self._revision_endpoint = endpoint
                        logger.info(f"Using revision endpoint: {model_config.endpoint_type}/{model_config.model}")
                        return endpoint
                except Exception as e:
                    logger.debug(f"Failed to create revision endpoint {model_config.model}: {e}")
                    continue

        except Exception as e:
            logger.error(f"Error creating revision endpoint: {e}")

        return None

    def set_task_description(self, description: str) -> None:
        """Set the task description for prompt synthesis."""
        with self._lock:
            self.task_description = description
            self._save_state()

    def get_task_description(self) -> str:
        """Get the current task description."""
        with self._lock:
            return self.task_description

    def set_schema_info(self, schema_info: Dict[str, Any]) -> None:
        """Set the annotation schema information."""
        with self._lock:
            self.schema_info = schema_info
            self._save_state()

    def synthesize_prompt(self, task_description: str) -> Optional[str]:
        """
        Synthesize an initial annotation prompt from a task description.

        Args:
            task_description: The user's description of the annotation task

        Returns:
            The synthesized prompt text, or None if synthesis failed
        """
        self.set_task_description(task_description)
        drafted = self.draft_prompt(task_description)
        if drafted is None:
            return self._create_fallback_prompt()
        prompt_text, explanation = drafted
        self._add_prompt_version(
            prompt_text=prompt_text,
            created_by='llm_synthesis',
            source_description=f"Synthesized from task description. {explanation}"
        )
        return prompt_text

    def draft_prompt(self, task_description: str) -> Optional[Tuple[str, str]]:
        """``(prompt, explanation)`` written by the revision model from the
        task description and the schemes, or None when there is no revision
        model or it gave no prompt. Stores nothing."""
        #: Why the last draft_prompt returned None, for the version's note.
        self.last_draft_failure = None
        endpoint = self._get_revision_endpoint()
        if endpoint is None:
            logger.warning("No endpoint available for prompt synthesis")
            self.last_draft_failure = "no revision model is configured"
            return None

        try:
            # Get schema info from config
            schemes = self.config.get('annotation_schemes', [])
            if not schemes:
                logger.warning("No annotation schemes configured")
                return None

            schema_info = self._format_schema_info(schemes)
            labels = self._extract_labels(schemes)

            # Build synthesis prompt
            synthesis_prompt = PROMPT_SYNTHESIS_TEMPLATE.format(
                task_description=task_description,
                schema_info=schema_info,
                labels=labels,
            )

            # Query endpoint
            from pydantic import BaseModel

            class SynthesisResponse(BaseModel):
                prompt: str
                explanation: str = ""

            try:
                endpoint.last_truncated = False
            except Exception:
                pass
            response = endpoint.query(synthesis_prompt, SynthesisResponse)
            if getattr(endpoint, 'last_truncated', False) is True:
                # The salvage step makes a cut-off reply look like a whole
                # one ({"prompt": <half a sentence>}); the finish reason is
                # the only reliable sign (potato-skill H5, live at 256 tokens).
                self.last_draft_failure = (
                    "the revision model's reply was cut off at max_tokens "
                    f"({getattr(endpoint, 'max_tokens', '?')}); raise it")
                logger.warning("Prompt synthesis: %s", self.last_draft_failure)
                return None

            # Only the JSON that was asked for counts. A reply that does not
            # parse (often one cut off at max_tokens) was stored whole as the
            # prompt, literal "\n"s and all, and labelled as written by the
            # model (potato-skill H5).
            if isinstance(response, str):
                response_data = _strict_json_object(response)
            elif hasattr(response, 'model_dump'):
                response_data = response.model_dump()
            else:
                response_data = response
            if not isinstance(response_data, dict) or set(response_data) == {'response'}:
                response_data = None

            prompt_text = (response_data or {}).get('prompt', '')
            explanation = (response_data or {}).get('explanation', '')
            if isinstance(prompt_text, str) and prompt_text.strip():
                return prompt_text, explanation
            self.last_draft_failure = (
                "the revision model's reply was not the JSON prompt asked for "
                "(a reply cut off at max_tokens looks like this)")
            logger.warning("Prompt synthesis: %s", self.last_draft_failure)

        except Exception as e:
            logger.error(f"Error synthesizing prompt: {e}")
            self.last_draft_failure = f"the revision model call failed ({type(e).__name__})"

        return None

    def _create_fallback_prompt(self) -> str:
        """Create a basic fallback prompt when synthesis fails."""
        schemes = self.config.get('annotation_schemes', [])
        labels = self._extract_labels(schemes)

        prompt = f"""Task: {self.task_description}

Please read the text carefully and assign the most appropriate label.

Available labels: {labels}

Respond with just the label name that best fits the text.
"""
        self._add_prompt_version(
            prompt_text=prompt,
            created_by='fallback',
            source_description="Basic fallback prompt"
        )
        return prompt

    def _format_schema_info(self, schemes: List[Dict[str, Any]]) -> str:
        """Format annotation schemes for the synthesis prompt."""
        info_parts = []
        for scheme in schemes:
            name = scheme.get('name', 'unknown')
            ann_type = scheme.get('annotation_type', 'unknown')
            description = scheme.get('description', '')
            info_parts.append(f"- {name}: {ann_type} ({description})")
        return '\n'.join(info_parts)

    def _extract_labels(self, schemes: List[Dict[str, Any]]) -> str:
        """Extract label names from annotation schemes."""
        all_labels = []
        for scheme in schemes:
            labels = scheme.get('labels', [])
            for label in labels:
                if isinstance(label, str):
                    all_labels.append(label)
                elif isinstance(label, dict):
                    all_labels.append(label.get('name', str(label)))
        return ', '.join(all_labels)

    def _add_prompt_version(
        self,
        prompt_text: str,
        created_by: str,
        source_description: str = ""
    ) -> int:
        """
        Add a new prompt version.

        Returns:
            The new version number
        """
        with self._lock:
            new_version = len(self.prompts) + 1
            parent = self.current_version if self.current_version > 0 else None

            prompt_data = {
                'version': new_version,
                'prompt_text': prompt_text,
                'created_at': datetime.now().isoformat(),
                'created_by': created_by,
                'source_description': source_description,
                'parent_version': parent,
                'validation_accuracy': None,
            }

            self.prompts.append(prompt_data)
            self.current_version = new_version
            self._save_state()

            logger.info(f"Added prompt version {new_version} by {created_by}")
            return new_version

    def get_current_prompt(self) -> Optional[str]:
        """Get the current prompt text."""
        with self._lock:
            if not self.prompts or self.current_version == 0:
                return None
            return self.prompts[self.current_version - 1]['prompt_text']

    def get_prompt_version(self, version: int) -> Optional[Dict[str, Any]]:
        """Get a specific prompt version."""
        with self._lock:
            if 0 < version <= len(self.prompts):
                return self.prompts[version - 1].copy()
            return None

    def get_all_versions(self) -> List[Dict[str, Any]]:
        """Get all prompt versions."""
        with self._lock:
            return [p.copy() for p in self.prompts]

    def update_prompt(self, prompt_text: str, created_by: str = 'user') -> int:
        """
        Update the prompt by creating a new version.

        Args:
            prompt_text: The new prompt text
            created_by: Who created this version

        Returns:
            The new version number
        """
        return self._add_prompt_version(
            prompt_text=prompt_text,
            created_by=created_by,
            source_description="Manual update"
        )

    def propose_revision(
        self,
        current_prompt: str,
        failed_cases: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Ask the revision model to rewrite ``current_prompt`` for these cases.

        Each case has ``text``, ``expected_label`` (the human's answer) and
        ``actual_label`` (the model's), and may have ``labeler_notes``.
        Stores nothing. Returns ``{prompt, changes_made, explanation}``.

        Raises RevisionRejected, with a message for the person, when there is
        no revision model, the reply is not a JSON object with a ``prompt``
        string (prose or a refusal is never taken as a prompt), the prompt is
        unchanged, or it is longer than prompt_length_limit() allows.
        """
        from .prompt_optimizer import prompt_length_limit
        if not current_prompt:
            raise RevisionRejected("There is no current prompt to revise")
        endpoint = self._get_revision_endpoint()
        if endpoint is None:
            raise RevisionRejected("No revision model: set solo_mode.revision_models")

        max_chars = prompt_length_limit(current_prompt)
        revision_prompt = PROMPT_REVISION_TEMPLATE.format(
            current_prompt=current_prompt,
            failed_cases=self._format_failed_cases(failed_cases),
            label_discrepancies=self._format_discrepancies(failed_cases) or "None recorded",
            max_chars=max_chars,
        )

        from pydantic import BaseModel

        class RevisionResponse(BaseModel):
            prompt: str
            changes_made: List[str] = []
            explanation: str = ""

        response = endpoint.query(revision_prompt, RevisionResponse)
        if isinstance(response, str):
            # Strict: the lenient _parse_json_response turns any text into
            # {'prompt': text}, which saved prose and refusals as prompts.
            response_data = _strict_json_object(response)
        elif hasattr(response, 'model_dump'):
            response_data = response.model_dump()
        else:
            response_data = response
        if not isinstance(response_data, dict) or not isinstance(
                response_data.get('prompt'), str):
            raise RevisionRejected(
                "The revision model did not answer with a JSON object holding a "
                "\"prompt\" field, so nothing was saved")

        new_prompt = response_data['prompt'].strip()
        if not new_prompt or new_prompt == current_prompt.strip():
            raise RevisionRejected("The revision model returned the prompt unchanged")
        if len(new_prompt) > max_chars:
            raise RevisionRejected(
                f"The revised prompt is {len(new_prompt)} characters, over the "
                f"{max_chars}-character limit, so nothing was saved")
        changes = response_data.get('changes_made') or []
        if not isinstance(changes, list):
            changes = [str(changes)]
        return {
            'prompt': new_prompt,
            'changes_made': [str(c) for c in changes][:50],
            'explanation': str(response_data.get('explanation') or '')[:2000],
        }

    def revise_prompt(
        self,
        failed_cases: List[Dict[str, Any]],
        trigger: str = 'edge_case'
    ) -> Optional[str]:
        """
        Revise this manager's own current prompt based on failed cases.

        Args:
            failed_cases: List of cases where the prompt produced wrong labels
            trigger: What triggered the revision

        Returns:
            The revised prompt text, or None if revision failed
        """
        current = self.get_current_prompt()
        if not current:
            logger.warning("No current prompt to revise")
            return None

        try:
            try:
                proposal = self.propose_revision(current, failed_cases)
            except RevisionRejected as e:
                logger.warning("Prompt revision not saved: %s", e)
                return None
            new_prompt = proposal['prompt']
            changes = proposal['changes_made']
            explanation = proposal['explanation']

            # Record revision
            from_version = self.current_version
            new_version = self._add_prompt_version(
                prompt_text=new_prompt,
                created_by='llm_revision',
                source_description=f"Revision triggered by {trigger}. {explanation}"
            )

            revision = PromptRevision(
                from_version=from_version,
                to_version=new_version,
                changes_made=changes,
                trigger=trigger,
                failed_cases=failed_cases,
            )
            self.revisions.append(revision)
            self._save_state()

            logger.info(f"Revised prompt: {len(changes)} changes made")
            return new_prompt

        except Exception as e:
            logger.error(f"Error revising prompt: {e}")

        return None

    def _format_failed_cases(self, cases: List[Dict[str, Any]]) -> str:
        """Format failed cases for the revision prompt."""
        formatted = []
        for i, case in enumerate(cases[:10]):  # Limit to 10 cases
            text = case.get('text', '')[:200]  # Truncate long text
            expected = case.get('expected_label', 'unknown')
            actual = case.get('actual_label', 'unknown')
            entry = f"{i+1}. Text: \"{text}\"\n   Expected: {expected}, Got: {actual}"
            notes = case.get('labeler_notes')
            if notes:
                entry += f"\n   Annotator's note: {str(notes)[:300]}"
            formatted.append(entry)
        return '\n\n'.join(formatted)

    def _format_discrepancies(self, cases: List[Dict[str, Any]]) -> str:
        """Summarize label discrepancies."""
        from collections import Counter
        discrepancies = Counter()
        for case in cases:
            expected = case.get('expected_label', 'unknown')
            actual = case.get('actual_label', 'unknown')
            if expected != actual:
                discrepancies[(actual, expected)] += 1

        formatted = []
        for (actual, expected), count in discrepancies.most_common(5):
            formatted.append(f"- '{actual}' was predicted but should be '{expected}' ({count} times)")
        return '\n'.join(formatted)

    def _parse_json_response(self, response: str) -> Dict[str, Any]:
        """Parse JSON from response, handling markdown code blocks."""
        from potato.ai.ai_endpoint import parse_llm_json

        # The shared parser also reads JSON after prose or a <think> block,
        # which the fence-only code below gave up on.
        try:
            parsed = parse_llm_json(response)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict) and set(parsed) != {'response'}:
            return parsed

        content = response.strip()

        if '```json' in content:
            match = re.search(r'```json\s*([\s\S]*?)\s*```', content)
            if match:
                content = match.group(1).strip()
        elif '```' in content:
            match = re.search(r'```\s*([\s\S]*?)\s*```', content)
            if match:
                content = match.group(1).strip()

        try:
            return json.loads(content)
        except json.JSONDecodeError:
            return {'prompt': content}

    def set_validation_accuracy(self, version: int, accuracy: float) -> None:
        """Set the validation accuracy for a prompt version."""
        with self._lock:
            if 0 < version <= len(self.prompts):
                self.prompts[version - 1]['validation_accuracy'] = accuracy
                self._save_state()

    def _save_state(self) -> None:
        """Save state to disk."""
        if not self.state_dir:
            return

        try:
            os.makedirs(self.state_dir, exist_ok=True)
            filepath = os.path.join(self.state_dir, self._prompt_file)

            state = {
                'task_description': self.task_description,
                'schema_info': self.schema_info,
                'prompts': self.prompts,
                'current_version': self.current_version,
                'revisions': [r.to_dict() for r in self.revisions],
            }

            temp_path = filepath + '.tmp'
            with open(temp_path, 'w', encoding="utf-8") as f:
                json.dump(state, f, indent=2)
            os.replace(temp_path, filepath)

        except Exception as e:
            logger.error(f"Error saving prompt state: {e}")

    def load_state(self) -> bool:
        """Load state from disk."""
        if not self.state_dir:
            return False

        filepath = os.path.join(self.state_dir, self._prompt_file)

        if not os.path.exists(filepath):
            return False

        try:
            with open(filepath, 'r', encoding="utf-8") as f:
                state = json.load(f)

            with self._lock:
                self.task_description = state.get('task_description', '')
                self.schema_info = state.get('schema_info', {})
                self.prompts = state.get('prompts', [])
                self.current_version = state.get('current_version', 0)

                self.revisions = []
                for r in state.get('revisions', []):
                    self.revisions.append(PromptRevision(
                        from_version=r['from_version'],
                        to_version=r['to_version'],
                        changes_made=r['changes_made'],
                        trigger=r['trigger'],
                        failed_cases=r.get('failed_cases', []),
                        timestamp=datetime.fromisoformat(r['timestamp']),
                    ))

            logger.info(f"Loaded prompt state: {len(self.prompts)} versions")
            return True

        except Exception as e:
            logger.error(f"Error loading prompt state: {e}")
            return False

    def get_status(self) -> Dict[str, Any]:
        """Get prompt manager status."""
        with self._lock:
            current = self.get_current_prompt()
            return {
                'has_task_description': bool(self.task_description),
                'current_version': self.current_version,
                'total_versions': len(self.prompts),
                'current_prompt_length': len(current) if current else 0,
                'revision_count': len(self.revisions),
            }
