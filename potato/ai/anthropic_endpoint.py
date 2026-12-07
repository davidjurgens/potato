"""
Anthropic AI endpoint implementation.

Integration with Anthropic's Claude API for LLM inference.
"""

from typing import Dict, List
import anthropic
from .ai_endpoint import (BaseAIEndpoint, AIEndpointRequestError, ModelCapabilities,
                          json_schema_instruction)
from .anthropic_models import effort_kwargs, response_text, sampling_kwargs

# Claude 3.5 Sonnet stood here until 2026-09-05. It is retired, so the
# default failed outright, and it was also unpriced: the spend cap binds
# only models in potato.ai.cost.PRICE_TABLE, and "claude-3-5-sonnet-..."
# matches no row, so a study that never set a model had no cap at all.
# Both properties are requirements of a default, not nice-to-haves.
DEFAULT_MODEL = "claude-haiku-4-5-20251001"
DEFAULT_HINT_PROMPT = '''
    You are assisting a user with an annotation task.
        The annotation instruction is : {description}
        The annotation task type is: {annotation_type}
        The sentence (or item) to annotate is : {text}
        Your goal is to generate a short, helpful hint that guides the annotator in how to think about the input — **without providing the answer**.

        The hint should:
        - Highlight key aspects of the input relevant to the task
        - Encourage thoughtful reasoning or observation
        - Point to subtle features (tone, wording, structure, implication) that matter for the annotation
        - Be specific and informative, not vague or generic
        '''

DEFAULT_KEYWORD_PROMPT = '''
    You are assisting a user with an annotation task.
        The annotation instruction is : {description}
        The annotation task type is: {annotation_type}
        The sentence (or item) to annotate is : {text}
        Your goal is : Print out just a sequence of keywords, not sentences, in the text that most relate to the task. Do not explain your answer. Do not print out the entire text. If no part of the text relates to the task, print the empty string.
    '''

class AnthropicEndpoint(BaseAIEndpoint):
    """Anthropic Claude endpoint for cloud-based LLM inference."""

    # Capabilities declaration for text-based Anthropic Claude models
    CAPABILITIES = ModelCapabilities(
        text_generation=True,
        vision_input=False,
        bounding_box_output=False,
        text_classification=True,
        image_classification=False,
        rationale_generation=True,
        keyword_extraction=True,
    )

    def _initialize_client(self) -> None:
        """Initialize the Anthropic client."""
        api_key = self.ai_config.get("api_key", "")
        if not api_key:
            raise AIEndpointRequestError("Anthropic API key is required")

        # Default timeout of 30 seconds, configurable via ai_config
        timeout = self.ai_config.get("timeout", 30)
        self.client = anthropic.Anthropic(api_key=api_key, timeout=timeout)

    def _get_default_model(self) -> str:
        """Get the default Anthropic model."""
        return DEFAULT_MODEL

    def _get_default_hint_prompt(self) -> str:
        """Get the default hint prompt for Anthropic."""
        return DEFAULT_HINT_PROMPT

    def _get_default_keyword_prompt(self) -> str:
        """Get the default keyword prompt for Anthropic."""
        return DEFAULT_KEYWORD_PROMPT

    def query(self, prompt: str, output_format=None) -> str:
        """
        Send a query to Anthropic Claude and return the response.

        Args:
            prompt: The prompt to send to the model
            output_format: Pydantic model for a JSON reply, or None for free
                text. The Messages API has no schema parameter, so the schema
                goes in the prompt and the caller parses the text.

        Returns:
            The model's response as a string

        Raises:
            AIEndpointRequestError: If the request fails
        """
        try:
            response = self.client.messages.create(
                model=self.model,
                max_tokens=self.max_tokens,
                **sampling_kwargs(self.model, self.temperature,
                                  explicit="temperature" in self.ai_config),
                **effort_kwargs(self.model),
                messages=[{"role": "user",
                           "content": prompt + json_schema_instruction(output_format)}]
            )
            self._warn_if_truncated(response.stop_reason)
            usage = getattr(response, "usage", None)
            if usage is not None:
                self._note_usage(getattr(usage, "input_tokens", None),
                                 getattr(usage, "output_tokens", None))
            return response_text(response)
        except Exception as e:
            raise AIEndpointRequestError(f"Anthropic request failed: {e}")

    def query_with_prefix(self, prefix: str, prompt: str, output_format=None) -> str:
        """``query`` with the shared prefix in its own block, marked for caching.

        Later prompts that start with the same block read it from Anthropic's
        prompt cache (below the model's minimum cacheable length nothing is
        cached, and the call is an ordinary one). The usage records how many
        input tokens came from, or went into, the cache.
        """
        try:
            response = self.client.messages.create(
                model=self.model,
                max_tokens=self.max_tokens,
                **sampling_kwargs(self.model, self.temperature,
                                  explicit="temperature" in self.ai_config),
                **effort_kwargs(self.model),
                messages=[{"role": "user", "content": [
                    {"type": "text", "text": prefix, "cache_control": {"type": "ephemeral"}},
                    {"type": "text", "text": prompt + json_schema_instruction(output_format)},
                ]}]
            )
            self._warn_if_truncated(response.stop_reason)
            usage = getattr(response, "usage", None)
            if usage is not None:
                self._note_usage(getattr(usage, "input_tokens", None),
                                 getattr(usage, "output_tokens", None),
                                 getattr(usage, "cache_read_input_tokens", None),
                                 getattr(usage, "cache_creation_input_tokens", None))
            return response_text(response)
        except Exception as e:
            raise AIEndpointRequestError(f"Anthropic request failed: {e}")

    def chat_query(self, messages: List[Dict[str, str]]) -> str:
        """Send a multi-turn chat to Anthropic using native messages API."""
        try:
            # Extract system message if present
            system_text = ""
            chat_messages = []
            for msg in messages:
                if msg["role"] == "system":
                    system_text = msg["content"]
                else:
                    chat_messages.append({"role": msg["role"], "content": msg["content"]})

            kwargs = {
                "model": self.model,
                "max_tokens": self.max_tokens,
                "messages": chat_messages,
                **sampling_kwargs(self.model, self.temperature,
                                  explicit="temperature" in self.ai_config),
            }
            if system_text:
                kwargs["system"] = system_text

            response = self.client.messages.create(**kwargs)
            self._warn_if_truncated(response.stop_reason, where="chat reply")
            return response_text(response)
        except Exception as e:
            raise AIEndpointRequestError(f"Anthropic chat request failed: {e}")