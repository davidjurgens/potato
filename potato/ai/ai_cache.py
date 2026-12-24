from __future__ import annotations
import json
import logging
import os
from typing import Any, Dict, Optional, Union
import requests
from tqdm import tqdm
import time
from concurrent.futures import ThreadPoolExecutor
import threading
from builtins import open
from potato.server_utils.config_module import config

logger = logging.getLogger(__name__)

from potato.item_state_management import get_item_state_manager
from potato.ai.ai_endpoint import (
    AIEndpointFactory,
    Annotation_Type,
    AnnotationInput,
    ImageData,
    VisualAnnotationInput,
    ModelCapabilities,
)
from potato.ai.ai_prompt import ModelManager, get_ai_prompt


AICACHEMANAGER = None


def _get_scheme_field(annotation_id: int, field: str, default=None):
    """Safely get a field from an annotation scheme with a clear error message."""
    schemes = config.get("annotation_schemes", [])
    if annotation_id >= len(schemes):
        raise ValueError(
            f"AI cache: annotation_id {annotation_id} out of range "
            f"(only {len(schemes)} scheme(s) configured)"
        )
    scheme = schemes[annotation_id]
    if default is not None:
        return scheme.get(field, default)
    if field not in scheme:
        scheme_name = scheme.get("name", f"index {annotation_id}")
        scheme_type = scheme.get("annotation_type", "unknown")
        raise ValueError(
            f"AI cache: annotation scheme '{scheme_name}' (type '{scheme_type}') "
            f"missing required field '{field}'"
        )
    return scheme[field]


def _resolve_item(instance_id):
    """The item an AI request is about, from its id.

    Callers pass the **instance id**. They used to pass a position, and the
    position they had was the annotator's place in their own ordering while
    this indexed the corpus in file order -- the same number only under
    `fixed_order`. Under `random`, `active_learning` or any other reordering
    strategy the two diverge from the first item on, so the hint an annotator
    read was about a different review than the one on their screen, and the
    model's answer was stamped onto the visible item as a suggestion. Nothing
    said so.

    An int is still accepted and resolved positionally, because
    `start_prefetch` walks corpus positions and `special_include` is keyed by
    page number.
    """
    ism = get_item_state_manager()
    if isinstance(instance_id, str):
        item = ism.find_item(instance_id)
        if item is None:
            raise KeyError(instance_id)
        return item
    return ism.items()[instance_id]


def _is_error_result(result) -> bool:
    """True for a failed generation, which must never be cached.

    A cached failure is served after the provider recovers, for good: the
    warm-up and prefetch paths used to cache whatever came back.
    """
    if result is None:
        return True
    if isinstance(result, dict):
        return "error" in result
    if isinstance(result, str):
        return (result.startswith("Unable to generate")
                or result.startswith("Error:")
                or "error" in result.lower()[:50])
    return False


def _get_instance_text(instance_id) -> str:
    """Get the text content from an instance using the configured text_key."""
    item = _resolve_item(instance_id)
    item_data = item.get_data()

    # Get the configured text_key
    text_key = config.get("item_properties", {}).get("text_key", "text")

    # Try the configured text_key first
    if text_key in item_data:
        return item_data[text_key]

    # Fall back to common keys
    for key in ['text', 'content', 'message']:
        if key in item_data:
            return item_data[key]

    # Last resort: return any string value
    for value in item_data.values():
        if isinstance(value, str):
            return value

    return str(item_data)

def _get_instance_image(instance_id) -> Optional[str]:
    """The item's image, when the config names a field that holds one.

    `_get_instance_text` returns exactly one field -- `item_properties.text_key`
    -- and `_is_image_url` then sniffs that one string to decide whether the
    item is a picture. So a multimodal item could send its review or its
    photograph, never both: pointing `text_key` at the body meant the
    photograph never left the server, and pointing it at the photo meant the
    review did not. An `openai_vision` endpoint on an item whose text_key is
    text is a vision endpoint that never sees an image, and nothing said so.

    Reading a second key closes that. Resolution order:
      1. `ai_support.image_key`, when the author names one
      2. `item_properties.image_key`
      3. the first `instance_display` field whose value looks like an image
    Returns None when the item has no image, which restores the old
    single-field behaviour exactly.
    """
    try:
        item = _resolve_item(instance_id)
        item_data = item.get_data()
    except Exception:
        return None
    if not isinstance(item_data, dict):
        return None

    for key in (
        (config.get("ai_support", {}) or {}).get("image_key"),
        (config.get("item_properties", {}) or {}).get("image_key"),
    ):
        if key and isinstance(item_data.get(key), str):
            return item_data[key]

    # No key named: fall back to any displayed field that looks like an image,
    # so a config that already declares the photo through instance_display does
    # not have to name it twice.
    # `instance_display.fields[]` entries are keyed `key` -- the validator
    # rejects an entry without one. This read `field`, which no entry has and
    # nothing writes, so `name` was always None and the branch could never
    # fire: a config that declared its photo through instance_display and
    # trusted the documented fallback sent the model text, every time.
    #
    # A field the author typed as an image is taken at its word; otherwise the
    # value is sniffed, as before.
    fields = (config.get("instance_display", {}) or {}).get("fields", []) or []
    sniffed = None
    for field in fields:
        if isinstance(field, dict):
            name = field.get("key") or field.get("field")
            declared_image = str(field.get("type") or "").lower() == "image"
        else:
            name = field
            declared_image = False
        value = item_data.get(name) if isinstance(name, str) else None
        if not isinstance(value, str) or not value:
            continue
        if declared_image:
            return value
        if sniffed is None and _is_image_url(value):
            sniffed = value
    return sniffed


def _item_text_block(text: Any, vision_image: Optional[str]) -> str:
    """The item's text, as a block to drop into a vision prompt, or "".

    Every vision prompt was built from the scheme description, the labels and
    the picture, and never from the item -- `text` was in scope at all nine of
    them and unused. With `image_key` naming the photograph and `text_key` the
    body, the model was handed the photograph *instead of* the ticket rather
    than as well as it, and said so: asked to triage "The export button spins
    forever and the CSV never downloads" it replied that there was "no text,
    error message, or specific context provided" and suggested Other. The
    annotator sees that written with confidence, and the label it names
    highlighted in their form.

    Returns "" when the text is absent or is itself the image being sent, so a
    single-field image task keeps the prompt it had.
    """
    if not isinstance(text, str):
        return ""
    stripped = text.strip()
    if not stripped or stripped == (vision_image or "").strip():
        return ""
    if _is_image_url(stripped):
        return ""
    return f"\nThe item's text:\n{stripped}\n"


def _is_image_url(text: str) -> bool:
    """Check if text appears to be an image URL."""
    if not isinstance(text, str):
        return False
    text_lower = text.lower()
    # Check for image extensions
    image_extensions = ['.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp']
    if any(ext in text_lower for ext in image_extensions):
        return True
    # Check for common image hosting services
    image_hosts = ['unsplash.com', 'imgur.com', 'flickr.com', 'picsum.photos']
    if any(host in text_lower for host in image_hosts):
        return True
    # Check if URL starts with http and might be an image
    if text_lower.startswith(('http://', 'https://')) and 'image' in text_lower:
        return True
    return False

def _sampled_frame_times(endpoint, video_metadata, count: int) -> list:
    """Seconds into the video of each frame `extract_video_frames` returned.

    A tracking answer names frames by their position in the list the model
    was sent (`frame_index`), and the browser needs a time to put a keyframe
    on. The list is sampled, not consecutive: BaseVisualAIEndpoint reads
    every `int(video_fps / default_video_fps)`-th frame from frame 0 (every
    frame when the sampling rate is at or above the video's), so index k is
    video frame k * interval. Returns [] when the video's rate is unknown,
    which leaves the positions without a time rather than at a wrong one.
    """
    try:
        video_fps = float((video_metadata or {}).get("fps") or 0)
        sample_fps = float(getattr(endpoint, "default_video_fps", 1) or 1)
    except (TypeError, ValueError):
        return []
    if video_fps <= 0 or count <= 0:
        return []
    interval = max(1, int(video_fps / sample_fps)) if sample_fps < video_fps else 1
    return [round(k * interval / video_fps, 4) for k in range(count)]


def _add_track_position_times(result, frame_times: list) -> None:
    """Stamp each tracking position with `time` (seconds), in place.

    A position whose `frame_index` is not one of the frames sent has no time
    and is dropped, as is a track left with no positions: there is no moment
    in the video to put it on.
    """
    if not isinstance(result, dict) or not isinstance(result.get("tracks"), list):
        return
    kept = []
    for track in result["tracks"]:
        if not isinstance(track, dict):
            continue
        positions = []
        for position in track.get("positions") or []:
            if not isinstance(position, dict):
                continue
            index = position.get("frame_index")
            if isinstance(index, bool) or not isinstance(index, int):
                continue
            if 0 <= index < len(frame_times):
                position["time"] = frame_times[index]
                positions.append(position)
        if positions:
            track["positions"] = positions
            kept.append(track)
    result["tracks"] = kept


def _local_video_path(reference: str) -> Optional[str]:
    """The file a video reference names under media_directory, or None
    (a remote URL, or nothing local by that name)."""
    try:
        from potato.media.paths import resolve_media_url
        return resolve_media_url(config, reference, context="ai video")
    except Exception as e:  # noqa: BLE001 - fall back to the reference as given
        logger.debug("Could not resolve %r as local media: %s", reference, e)
        return None


def _image_data_from_local_media(reference: str) -> Optional[ImageData]:
    """Read an image the project ships itself, or None if it does not.

    `image_key` names a data field, and a project that ships its images the
    ordinary way puts a bare filename there and sets `media_directory` -- which
    the display resolves and the AI path did not. The value went straight to
    the URL fetcher, which refused it as a non-HTTP URL and returned None, and
    the model then answered from the caption alone. The annotator got a fluent
    hint about a picture the model was never given, with nothing on the page to
    say so.

    Reading it off disk rather than fetching `/media/...` over HTTP keeps this
    off the network entirely -- the server already has the bytes, and a
    loopback fetch is exactly what the SSRF guard below exists to refuse.
    """
    import base64
    import mimetypes

    try:
        from potato.media.paths import resolve_media_url
        path = resolve_media_url(config, reference, context="ai image")
    except Exception as e:  # noqa: BLE001 - never break a hint over this
        logger.debug("Could not resolve %r as local media: %s", reference, e)
        return None
    if not path:
        return None

    try:
        with open(path, "rb") as f:
            payload = f.read()
    except OSError as e:
        logger.warning("Could not read local image %s: %s", path, e)
        return None

    mime_type = mimetypes.guess_type(path)[0] or "image/jpeg"
    logger.debug("Sending local media %s to the model as %s", path, mime_type)
    return ImageData(source='base64',
                     data=base64.b64encode(payload).decode('utf-8'),
                     mime_type=mime_type)


def _get_image_data_from_url(url: str) -> ImageData:
    """Resolve an image reference to bytes the model can be given.

    A project's own media is read from disk; anything else is downloaded, with
    SSRF protection to prevent fetching from private/internal IPs.
    """
    import base64
    import ipaddress
    import socket
    from urllib.parse import urlparse

    # The project's own files first: a bare filename or a `/media/...` path
    # under `media_directory` is not a URL and never will be.
    local = _image_data_from_local_media(url)
    if local is not None:
        return local

    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https'):
        logger.warning(
            "Cannot send %r to the model: it is neither an http(s) URL nor "
            "a file under media_directory (%s). The model will answer "
            "without seeing the image.",
            url[:100], (config.get("media_directory") or "media"))
        return None

    # The shared guard (url_guard): every redirect hop re-checked, the
    # connection pinned to the address that was checked, a size cap. The
    # check that was here resolved the name once and let requests resolve
    # it again, followed redirects, and missed ranges the guard blocks.
    try:
        from potato.server_utils.url_guard import fetch_media_bytes
        body, headers = fetch_media_bytes(url, timeout=30)
        b64_data = base64.b64encode(body).decode('utf-8')
        content_type = headers.get('content-type', 'image/jpeg')
        return ImageData(source='base64', data=b64_data, mime_type=content_type)
    except Exception as e:
        logger.error(f"Failed to download image from {url[:100]}: {e}")
        return None

def init_ai_cache_manager():
    global AICACHEMANAGER
    if AICACHEMANAGER is None:
        AICACHEMANAGER = AiCacheManager()    

    return AICACHEMANAGER

def get_ai_cache_manager():
    """Get the AI cache manager instance. Returns None if not initialized (AI support disabled)."""
    global AICACHEMANAGER
    return AICACHEMANAGER

def clear_ai_cache_manager():
    """Clear the AI cache manager singleton. Used for testing."""
    global AICACHEMANAGER
    AICACHEMANAGER = None

#: Response keys that name a label the annotator is being pointed at.
_SUGGESTION_KEYS = ("suggestive_choice", "suggestive_choices")


def _label_names(labels) -> list:
    """The scheme's label names, however the config spelled them."""
    if not isinstance(labels, (list, tuple)):
        return []
    names = []
    for label in labels:
        if isinstance(label, dict):
            name = label.get("name")
        else:
            name = label
        if name is not None and str(name) != "":
            names.append(str(name))
    return names


def validate_suggested_choice(result, labels):
    """Drop a suggested choice that is not one of the scheme's labels.

    `suggestive_choice` was passed to the client unchecked, and the client
    highlighted any label whose name appeared anywhere inside it. So a model
    declining to commit -- "The reviewer does not say anything about the food."
    -- was rendered to the annotator as an endorsement of `No`, sparkle and
    all, because "does not" contains "no". A model that answers with a whole
    sentence of advice is not rare, and neither is a two-way scheme with short
    labels.

    Checked here rather than only in the client because the client fix depends
    on the model returning a bare label, and this does not. A rejected value is
    kept under `suggestive_choice_rejected` rather than deleted, so the record
    still shows what the model said.
    """
    if not isinstance(result, dict):
        return result
    names = _label_names(labels)
    if not names:
        # Numeric scales and free-text schemes have nothing to check against.
        return result
    lowered = {name.lower(): name for name in names}

    for key in _SUGGESTION_KEYS:
        if key not in result:
            continue
        value = result[key]
        values = value if isinstance(value, list) else [value]
        kept, rejected = [], []
        for candidate in values:
            match = lowered.get(str(candidate).strip().lower())
            (kept if match else rejected).append(match or candidate)
        if rejected:
            logger.warning(
                "AI suggested %r, which is not one of this scheme's labels "
                "(%s); not highlighting it.", rejected, ", ".join(names))
            result[f"{key}_rejected"] = (
                rejected if isinstance(value, list) else rejected[0])
        result[key] = kept if isinstance(value, list) else (
            kept[0] if kept else "")

    return result


class AiCacheManager:
    def __init__(self):
        ai_support = config["ai_support"]
        if not ai_support["enabled"]:
            return
        cache_config = ai_support.get("cache_config", {})
        ai_config = ai_support.get("ai_config", {})
        include = ai_config.get("include") or {}
        special_include = include.get("special_include", None)
        self.include_all = include.get("all", False)
        self.special_includes = {}

        self.model_manager = ModelManager()
        self.model_manager.load_models_module()
        
        if special_include:
            for page_key, page_value in special_include.items():
                # Convert string keys to integers for easier lookup
                page_index = int(page_key)
                self.special_includes[page_index] = {}
                for annotation_id, annotation_types in page_value.items():
                    annotation_id_int = int(annotation_id)
                    self.special_includes[page_index][annotation_id_int] = annotation_types

        # Disk cache configuration.
        # F-028: tolerate a partial/absent ai_cache config (e.g. AI support
        # enabled for ICL with no disk_cache block) instead of crashing boot
        # with KeyError: 'disk_cache'.
        disk_cache_cfg = cache_config.get("disk_cache", {}) if isinstance(cache_config, dict) else {}
        self.disk_cache_enabled = disk_cache_cfg.get("enabled", False)

        disk_cache_path = disk_cache_cfg.get("path")
        if self.disk_cache_enabled and not disk_cache_path:
            raise Exception("You have enable disk cache, but you did not specific the path!")
        self.disk_persistence_path = disk_cache_path

        # Validate cache path stays within task directory
        if self.disk_persistence_path:
            task_dir = os.path.abspath(config.get("task_dir", "."))
            cache_abs = os.path.abspath(
                os.path.join(task_dir, self.disk_persistence_path)
                if not os.path.isabs(self.disk_persistence_path)
                else self.disk_persistence_path
            )
            if not cache_abs.startswith(task_dir + os.sep) and cache_abs != task_dir:
                raise ValueError(
                    f"Cache path '{self.disk_persistence_path}' resolves to "
                    f"'{cache_abs}' which is outside the task directory "
                    f"'{task_dir}'. Path traversal is not allowed."
                )

        # Prefetch configuration — clamp to sane ranges.
        # F-028: default to no prefetch when the prefetch block is absent
        # (e.g. cache_config: {enabled: false}) instead of KeyError on boot.
        prefetch_cfg = cache_config.get("prefetch", {}) if isinstance(cache_config, dict) else {}
        self.warm_up_page_count = max(0, min(int(prefetch_cfg.get("warm_up_page_count", 0)), 10000))
        self.prefetch_page_count_on_next = max(0, min(int(prefetch_cfg.get("on_next", 0)), 10000))
        self.prefetch_page_count_on_prev = max(0, min(int(prefetch_cfg.get("on_prev", 0)), 10000))

        # Option highlighting configuration
        option_highlighting = ai_support.get("option_highlighting", {})
        self.option_highlighting_enabled = option_highlighting.get("enabled", False)
        self.option_highlighting_top_k = option_highlighting.get("top_k", 3)
        self.option_highlighting_dim_opacity = option_highlighting.get("dim_opacity", 0.4)
        self.option_highlighting_auto_apply = option_highlighting.get("auto_apply", True)
        self.option_highlighting_schemas = option_highlighting.get("schemas", None)  # None means all
        # Prefetch count for option highlighting — clamp to sane range
        self.option_highlighting_prefetch_count = max(0, min(
            int(option_highlighting.get("prefetch_count", 20)), 10000
        ))
        
        # Threading
        self.in_progress = {}
        self.lock = threading.RLock()
        self.executor = ThreadPoolExecutor(max_workers=20)
        
        # Text and visual endpoint types are registered lazily by
        # potato.ai.ai_endpoint at import time — no SDK imports happen here.

        # Degrade gracefully if the AI backend (e.g. a local Ollama/vLLM server)
        # is unreachable at boot: log a warning and serve the task with AI
        # support disabled rather than aborting server startup.
        try:
            self.ai_endpoint = AIEndpointFactory.create_endpoint(config)
            # assist_policy: redact_remote masks a remote endpoint's prompts.
            from potato.ai.assist_router import guard
            ai_support = config.get("ai_support") or {}
            self.ai_endpoint = guard(config, self.ai_endpoint, ai_support.get("endpoint_type"),
                                     ai_support.get("ai_config") or {})
        except Exception as e:
            logger.warning(
                "AI endpoint unavailable at startup (%s). Continuing with AI "
                "support disabled. Check that your AI backend is running.", e
            )
            self.ai_endpoint = None

        # Create visual endpoint if different from main endpoint
        self.visual_endpoint = None
        visual_endpoint_type = config.get("ai_support", {}).get("visual_endpoint_type")
        if visual_endpoint_type and visual_endpoint_type != config.get("ai_support", {}).get("endpoint_type"):
            visual_config = {
                "ai_support": {
                    "enabled": True,
                    "endpoint_type": visual_endpoint_type,
                    "ai_config": config.get("ai_support", {}).get("visual_ai_config", config.get("ai_support", {}).get("ai_config", {}))
                }
            }
            try:
                self.visual_endpoint = AIEndpointFactory.create_endpoint(visual_config)
                from potato.ai.assist_router import guard as _guard
                self.visual_endpoint = _guard(config, self.visual_endpoint, visual_endpoint_type,
                                              visual_config["ai_support"]["ai_config"])
            except Exception as e:
                logger.warning(
                    "Visual AI endpoint unavailable at startup (%s). Continuing "
                    "without visual AI support.", e
                )
                self.visual_endpoint = None

        annotation_scheme = config.get("annotation_schemes")
        self.annotations = []
        for scheme in annotation_scheme:
            self.annotations.append(scheme)

        # Check if main endpoint supports vision.
        #
        # Reported as three states, not two. "supports vision: False" was
        # printed both for a text-only endpoint that started fine and for an
        # endpoint that never started at all, so the boot log could not tell
        # an author which had happened.
        self.endpoint_supports_vision = hasattr(self.ai_endpoint, 'query_with_image')
        if self.ai_endpoint is None:
            logger.warning(
                "No AI endpoint: assistants will not appear and AI support is "
                "off for this run.")
        else:
            logger.info("AI endpoint ready (%s), vision: %s",
                        type(self.ai_endpoint).__name__,
                        self.endpoint_supports_vision)

        # Initialize cache
        if self.disk_cache_enabled:
            self.load_cache_from_disk()
            self.start_warmup()

    def _validate_assistant_compatibility(
        self, instance_id, annotation_id: int, ai_assistant: str
    ) -> tuple:
        """
        Validate that the AI assistant is compatible with the input type and model capabilities.

        Args:
            instance_id: The instance/item index
            annotation_id: The annotation scheme index
            ai_assistant: Type of assistance ('hint', 'keyword', 'rationale', 'detection', etc.)

        Returns:
            Tuple of (is_valid: bool, error_message: str)
            If valid, error_message is empty string.
        """
        try:
            annotation_type = _get_scheme_field(
                annotation_id, "annotation_type", default="")
            is_video = annotation_type == Annotation_Type.VIDEO_ANNOTATION.value
            is_image_scheme = annotation_type == Annotation_Type.IMAGE_ANNOTATION.value

            if is_image_scheme:
                # generate_image_annotation reads the item's image field
                # (_extract_image_url) and asks the visual endpoint, whatever
                # the item's text is. Deciding from the text sent an image
                # item whose text is a caption to the TEXT endpoint's rules.
                is_image = True
                endpoint = self._configured_visual_endpoint()
                if endpoint is None:
                    return True, ""
            elif is_video:
                # A video item's text is a video URL, which is neither an
                # image nor text to `_is_image_url`, so the branch below
                # checked the TEXT endpoint while generate_video_annotation
                # sent the request to the visual one. Check the endpoint the
                # generator will use, with visual input.
                is_image = False
                endpoint = self._configured_visual_endpoint()
                if endpoint is None:
                    # Nothing configured reads images. The generator looks
                    # for one it can build and reports if there is none.
                    return True, ""
            else:
                text = _get_instance_text(instance_id)
                is_image = _is_image_url(text)

                # Determine which endpoint to use
                if is_image and self.visual_endpoint:
                    endpoint = self.visual_endpoint
                elif is_image and self.endpoint_supports_vision:
                    endpoint = self.ai_endpoint
                else:
                    endpoint = self.ai_endpoint

            # Get capabilities from endpoint
            capabilities = getattr(endpoint, 'CAPABILITIES', None)

            if capabilities is None:
                # No capabilities declared - allow all (backward compatibility)
                logger.debug(f"Endpoint {type(endpoint).__name__} has no CAPABILITIES, allowing {ai_assistant}")
                return True, ""

            # Check if the assistant type is supported
            if not capabilities.supports_assistant(ai_assistant, is_image,
                                                   has_video_input=is_video):
                input_type = "video" if is_video else ("image" if is_image else "text")
                return False, (
                    f"Model {type(endpoint).__name__} does not support '{ai_assistant}' "
                    f"for {input_type} content"
                )

            return True, ""

        except Exception as e:
            logger.warning(f"Error validating assistant compatibility: {e}")
            # On validation error, allow the request (fail open for now)
            return True, ""

    def get_endpoint_capabilities(self, for_image: bool = False) -> ModelCapabilities:
        """
        Get the capabilities of the appropriate endpoint for the given input type.

        Args:
            for_image: Whether the input is an image

        Returns:
            ModelCapabilities instance, or a default permissive one if not declared
        """
        if for_image and self.visual_endpoint:
            endpoint = self.visual_endpoint
        elif for_image and self.endpoint_supports_vision:
            endpoint = self.ai_endpoint
        else:
            endpoint = self.ai_endpoint

        capabilities = getattr(endpoint, 'CAPABILITIES', None)
        if capabilities is None:
            # Return permissive defaults for backward compatibility
            return ModelCapabilities(
                text_generation=True,
                vision_input=for_image,
                bounding_box_output=False,
                text_classification=True,
                image_classification=for_image,
                rationale_generation=True,
                keyword_extraction=not for_image,
            )
        return capabilities

    def _get_ai_with_vision_support(self, text: str, prompt: str, output_format,
                                    instance_id: Optional[int] = None) -> str:
        """
        Get AI response, using vision if the item has an image and the endpoint
        supports it.

        `instance_id` is optional so the old single-field behaviour still works
        for a caller that only has the text: without it the image can only be
        the text itself, which is what this did before.
        """
        # Check if we should use vision
        vision_image = (
            _get_instance_image(instance_id) if instance_id is not None else None
        ) or (text if _is_image_url(text) else None)
        if self.endpoint_supports_vision and vision_image:
            logger.debug(f"Using vision query for image URL: {text[:50]}...")
            image_data, _attached = self.resolve_vision_image(
                instance_id, vision_image)
            if image_data:
                try:
                    return self.ai_endpoint.query_with_image(prompt, image_data, output_format)
                except Exception as e:
                    logger.error(f"Vision query failed: {e}")
                    # Fall back to text query

        # Fall back to regular text query
        return self.ai_endpoint.query(prompt, output_format)
    
    def start_warmup(self):
        self.start_prefetch(0, self.warm_up_page_count)

        # Also prefetch option highlights if enabled
        if self.option_highlighting_enabled:
            self.start_option_highlight_prefetch(0, self.warm_up_page_count)

        total = len(self.in_progress)
        desc = "Preloading the AI"

        progress_bar = tqdm(total=total, desc=desc, unit="item")

        def count_completed():
            return total - len(self.in_progress)
        
        prev_done = 0
        while self.in_progress:
            current_done = count_completed()
            progress_bar.update(current_done - prev_done)
            prev_done = current_done
            time.sleep(0.2)

        final_done = count_completed()
        if final_done > prev_done:
            progress_bar.update(final_done - prev_done)

        progress_bar.close()

    def load_disk_cache_data(self, file_path: str) -> Dict[str, Any]:
        """loads the cache JSON from disk and returns a dictionary of stringified keys to values."""
        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception as e:
            logger.error(f"Error loading disk cache: {e}")
            return {}

    def load_cache_from_disk(self):
        """Initializes disk cache file if it doesn't exist."""
        if not self.disk_cache_enabled or not self.disk_persistence_path:
            return

        if os.path.exists(self.disk_persistence_path):
            data = self.load_disk_cache_data(self.disk_persistence_path)
            logger.info(f"Disk cache initialized with {len(data)} items")
        else: 
            try:
                # Create parent directory if it doesn't exist
                os.makedirs(os.path.dirname(self.disk_persistence_path), exist_ok=True)
                with open(self.disk_persistence_path, 'w', encoding='utf-8') as file:
                    json.dump({}, file)
                logger.info(f"Initialized empty disk cache at {self.disk_persistence_path}")
            except Exception as e:
                logger.error(f"Failed to create disk cache: {e}")

    def save_cache_to_disk(self, key, value):
        """saves a single key-value pair to disk cache using atomic write."""
        if not self.disk_cache_enabled or not self.disk_persistence_path:
            return

        try:
            os.makedirs(os.path.dirname(self.disk_persistence_path), exist_ok=True)
            
            # Load existing disk data first
            existing_disk_data = {}
            if os.path.exists(self.disk_persistence_path):
                existing_disk_data = self.load_disk_cache_data(self.disk_persistence_path)
            
            # Add the new key-value pair
            existing_disk_data[str(key)] = value
            
            temp_path = self.disk_persistence_path + ".tmp"
            with open(temp_path, 'w', encoding='utf-8') as f:
                json.dump(existing_disk_data, f, indent=2, ensure_ascii=False)
            os.rename(temp_path, self.disk_persistence_path)
        except Exception as e:
            logger.error(f"Error saving cache to disk: {e}")

    def _fingerprint(self, key) -> str:
        """Hash of everything besides the key that decides the answer.

        The stored key was ``(instance_id, annotation_id, assistant)`` alone,
        on disk across restarts. After a change of model, of prompt, of the
        scheme's labels, or of the item's data, the old answer was still
        served; and inserting a scheme ahead of another moved one scheme's
        suggestions onto the other, because ``annotation_id`` is a position.
        """
        import hashlib

        instance_id, annotation_id, assistant = key
        parts = {"assistant": assistant}
        for name, endpoint in (("text", getattr(self, "ai_endpoint", None)),
                               ("visual", getattr(self, "visual_endpoint", None))):
            if endpoint is not None:
                parts[name] = [type(endpoint).__name__,
                               getattr(endpoint, "model", None)]
        try:
            scheme = config["annotation_schemes"][annotation_id]
            parts["scheme"] = scheme
            prompts = get_ai_prompt() or {}
            parts["prompt"] = (prompts.get(scheme.get("annotation_type"), {})
                               .get(assistant))
        except (IndexError, KeyError, TypeError, AttributeError):
            parts["scheme"] = None
        try:
            parts["item"] = _resolve_item(instance_id).get_data()
        except Exception:  # noqa: BLE001 -- an unknown item still gets a key
            parts["item"] = None
        blob = json.dumps(parts, sort_keys=True, default=str)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]

    def _storage_key(self, key) -> str:
        """The on-disk key: the request plus its fingerprint."""
        return f"{key}#{self._fingerprint(key)}"

    def add_to_cache(self, key, value):
        """inserts a key-value into the disk cache. Failures are not cached."""
        if _is_error_result(value):
            logger.warning("Not caching failed AI result for %s", key)
            return
        with self.lock:
            if self.disk_cache_enabled:
                self.save_cache_to_disk(self._storage_key(key), value)

    def get_from_cache(self, key):
        """Tries to retrieve the item from disk cache."""
        with self.lock:
            # Try disk cache
            if self.disk_cache_enabled and self.disk_persistence_path and os.path.exists(self.disk_persistence_path):
                try:
                    disk_data = self.load_disk_cache_data(self.disk_persistence_path)
                    key_str = self._storage_key(key)
                    if key_str in disk_data:
                        return disk_data[key_str]
                except Exception as e:
                    logger.error(f"Error reading from disk: {e}")
            return None
    
    def generate_likert(self, instance_id, annotation_id: int, ai_assistant: str) -> str:
        from string import Template
        annotation_type = _get_scheme_field(annotation_id, "annotation_type")
        description = _get_scheme_field(annotation_id, "description")
        text = _get_instance_text(instance_id)
        min_label = _get_scheme_field(annotation_id, "min_label")
        max_label = _get_scheme_field(annotation_id, "max_label")
        size = _get_scheme_field(annotation_id, "size")

        ai_prompt = get_ai_prompt()
        output_format = self.model_manager.get_model_class_by_name(ai_prompt[annotation_type].get(ai_assistant).get("output_format"))

        # Check if we should use vision endpoint for image-based content
        vision_image = _get_instance_image(instance_id) or (
            text if _is_image_url(text) else None)
        text_block = _item_text_block(text, vision_image)
        if self.endpoint_supports_vision and vision_image:
            logger.debug(f"Using vision for likert {ai_assistant} on image: {text[:50]}...")
            image_data, _attached = self.resolve_vision_image(
                instance_id, vision_image)
            if image_data:
                # Build vision-specific prompts based on ai_assistant type
                if ai_assistant == "hint":
                    prompt = f"""Look at this image and help with the following annotation task:

Task: {description}
{text_block}Rating scale: {size} points, from "{min_label}" (1) to "{max_label}" ({size})

Please analyze the image and suggest an appropriate rating with a brief explanation.
Respond in JSON format: {{"hint": "<explanation>", "suggestive_choice": "<rating label>"}}"""
                elif ai_assistant == "rationale":
                    prompt = f"""Look at this image and explain the reasoning for different rating choices:

Task: {description}
{text_block}Rating scale: {size} points, from "{min_label}" (1) to "{max_label}" ({size})

For each possible rating, explain what visual evidence in the image would support that rating.
Respond in JSON format: {{"rationales": [{{"label": "<rating>", "reasoning": "<explanation>"}}]}}"""
                elif ai_assistant == "keyword":
                    prompt = f"""Look at this image and identify visual features relevant to the rating task:

Task: {description}
{text_block}Rating scale: {size} points, from "{min_label}" (1) to "{max_label}" ({size})

Identify key visual elements that would influence the rating.
Respond in JSON format: {{"keywords": ["<visual_feature_1>", "<visual_feature_2>"]}}"""
                else:
                    prompt = f"Analyze this image for: {description}"

                try:
                    return self.ai_endpoint.query_with_image(prompt, image_data, output_format)
                except Exception as e:
                    logger.error(f"Vision query failed for likert {ai_assistant}: {e}")

        # Fall back to standard text-based generation
        data = AnnotationInput(
            ai_assistant=ai_assistant,
            annotation_type=annotation_type,
            text=text,
            description=description,
            min_label=min_label,
            max_label=max_label,
            size=size
        )
        res = self.ai_endpoint.get_ai(data, output_format)
        return res
    
    def generate_multiselect(self, instance_id, annotation_id: int, ai_assistant: str) -> str:
        annotation_type = _get_scheme_field(annotation_id, "annotation_type")
        description = _get_scheme_field(annotation_id, "description")
        labels = _get_scheme_field(annotation_id, "labels")
        text = _get_instance_text(instance_id)

        ai_prompt = get_ai_prompt()
        output_format = self.model_manager.get_model_class_by_name(ai_prompt[annotation_type].get(ai_assistant).get("output_format"))

        # Check if we should use vision endpoint for image-based content
        vision_image = _get_instance_image(instance_id) or (
            text if _is_image_url(text) else None)
        text_block = _item_text_block(text, vision_image)
        if self.endpoint_supports_vision and vision_image:
            logger.debug(f"Using vision for multiselect {ai_assistant} on image: {text[:50]}...")
            image_data, _attached = self.resolve_vision_image(
                instance_id, vision_image)
            if image_data:
                # Format labels for the prompt
                label_names = [l.get('name', l) if isinstance(l, dict) else l for l in labels]
                labels_str = ', '.join(f'"{name}"' for name in label_names)

                # Build vision-specific prompts based on ai_assistant type
                if ai_assistant == "hint":
                    prompt = f"""Look at this image and help with the following annotation task:

Task: {description}
{text_block}Available options (select all that apply): {labels_str}

Please analyze the image and suggest which options apply.
Respond in JSON format: {{"hint": "<explanation>", "suggestive_choices": ["<option1>", "<option2>"]}}"""
                elif ai_assistant == "rationale":
                    prompt = f"""Look at this image and explain the reasoning for each option:

Task: {description}
{text_block}Available options: {labels_str}

For each option, explain what visual evidence supports or contradicts it.
Respond in JSON format: {{"rationales": [{{"label": "<option>", "reasoning": "<explanation>"}}]}}"""
                elif ai_assistant == "keyword":
                    prompt = f"""Look at this image and identify visual features for each option:

Task: {description}
{text_block}Available options: {labels_str}

For each option, identify visual cues that indicate its presence.
Respond in JSON format: {{"label_keywords": [{{"label": "<option>", "keywords": ["<feature1>", "<feature2>"]}}]}}"""
                else:
                    prompt = f"Analyze this image for: {description}. Options: {labels_str}"

                try:
                    return self.ai_endpoint.query_with_image(prompt, image_data, output_format)
                except Exception as e:
                    logger.error(f"Vision query failed for multiselect {ai_assistant}: {e}")

        # Fall back to standard text-based generation
        data = AnnotationInput(
            ai_assistant=ai_assistant,
            annotation_type=annotation_type,
            text=text,
            description=description,
            labels=labels
        )
        res = self.ai_endpoint.get_ai(data, output_format)
        return res
    
    def generate_radio(self, instance_id, annotation_id: int, ai_assistant: str) -> str:
        annotation_type = _get_scheme_field(annotation_id, "annotation_type")
        description = _get_scheme_field(annotation_id, "description")
        text = _get_instance_text(instance_id)
        labels = _get_scheme_field(annotation_id, "labels")

        ai_prompt = get_ai_prompt()
        output_format = self.model_manager.get_model_class_by_name(ai_prompt[annotation_type].get(ai_assistant).get("output_format"))

        # Check if we should use vision endpoint for image-based content
        vision_image = _get_instance_image(instance_id) or (
            text if _is_image_url(text) else None)
        text_block = _item_text_block(text, vision_image)
        if self.endpoint_supports_vision and vision_image:
            logger.debug(f"Using vision for radio {ai_assistant} on image: {text[:50]}...")
            image_data, _attached = self.resolve_vision_image(
                instance_id, vision_image)
            if image_data:
                # Format labels for the prompt
                label_names = [l.get('name', l) if isinstance(l, dict) else l for l in labels]
                labels_str = ', '.join(f'"{name}"' for name in label_names)

                # Build vision-specific prompts based on ai_assistant type
                if ai_assistant == "hint":
                    prompt = f"""Look at this image and help with the following annotation task:

Task: {description}
{text_block}Available options: {labels_str}

Please analyze the image and suggest the most appropriate option.
Respond in JSON format: {{"hint": "<explanation>", "suggestive_choice": "<selected option>"}}"""
                elif ai_assistant == "rationale":
                    prompt = f"""Look at this image and explain the reasoning for each option:

Task: {description}
{text_block}Available options: {labels_str}

For each option, explain what visual evidence in the image supports or contradicts it.
Respond in JSON format: {{"rationales": [{{"label": "<option>", "reasoning": "<explanation>"}}]}}"""
                elif ai_assistant == "keyword":
                    prompt = f"""Look at this image and identify visual features for each option:

Task: {description}
{text_block}Available options: {labels_str}

For each option, identify visual cues that would indicate its presence.
Respond in JSON format: {{"label_keywords": [{{"label": "<option>", "keywords": ["<feature1>", "<feature2>"]}}]}}"""
                else:
                    prompt = f"Analyze this image for: {description}. Options: {labels_str}"

                try:
                    return self.ai_endpoint.query_with_image(prompt, image_data, output_format)
                except Exception as e:
                    logger.error(f"Vision query failed for radio {ai_assistant}: {e}")

        # Fall back to standard text-based generation
        data = AnnotationInput(
            ai_assistant=ai_assistant,
            annotation_type=annotation_type,
            text=text,
            description=description,
            labels=labels
        )
        res = self.ai_endpoint.get_ai(data, output_format)
        return res
    
    def generate_number(self, instance_id, annotation_id: int, ai_assistant: str) -> str:
        annotation_type = _get_scheme_field(annotation_id, "annotation_type")
        description = _get_scheme_field(annotation_id, "description")
        text = _get_instance_text(instance_id)

        data = AnnotationInput(
            ai_assistant=ai_assistant,
            annotation_type=annotation_type,
            text=text,
            description=description,
        )
        ai_prompt = get_ai_prompt();
        output_format = self.model_manager.get_model_class_by_name(ai_prompt[annotation_type].get(ai_assistant).get("output_format"))
        res = self.ai_endpoint.get_ai(data, output_format)
        return res
    
    def generate_select(self, instance_id, annotation_id: int, ai_assistant: str) -> str:
        annotation_type = _get_scheme_field(annotation_id, "annotation_type")
        description = _get_scheme_field(annotation_id, "description")
        labels = _get_scheme_field(annotation_id, "labels")
        text = _get_instance_text(instance_id)


        data = AnnotationInput(
            ai_assistant=ai_assistant,
            annotation_type=annotation_type,
            text=text,
            description=description,
            labels=labels
        )
        ai_prompt = get_ai_prompt();
        output_format = self.model_manager.get_model_class_by_name(ai_prompt[annotation_type].get(ai_assistant).get("output_format"))
        res = self.ai_endpoint.get_ai(data, output_format)
        return res
    
    def generate_slider(self, instance_id, annotation_id: int, ai_assistant: str) -> str:
        annotation_type = _get_scheme_field(annotation_id, "annotation_type")
        description = _get_scheme_field(annotation_id, "description")
        min_value = _get_scheme_field(annotation_id, "min_value")
        max_value = _get_scheme_field(annotation_id, "max_value")
        step = _get_scheme_field(annotation_id, "step", default=1)
        text = _get_instance_text(instance_id)

        data = AnnotationInput(
            ai_assistant=ai_assistant,
            annotation_type=annotation_type,
            text=text,
            description=description,
            min_value=min_value,
            max_value=max_value,
            step=step
        )

        ai_prompt = get_ai_prompt();
        output_format = self.model_manager.get_model_class_by_name(ai_prompt[annotation_type].get(ai_assistant).get("output_format"))
        res = self.ai_endpoint.get_ai(data, output_format)
        return res
    
    def generate_span(self, instance_id, annotation_id: int, ai_assistant: str) -> str:
        annotation_type = _get_scheme_field(annotation_id, "annotation_type")
        description = _get_scheme_field(annotation_id, "description")
        labels = _get_scheme_field(annotation_id, "labels")
        text = _get_instance_text(instance_id)

        data = AnnotationInput(
            ai_assistant=ai_assistant,
            annotation_type=annotation_type,
            text=text,
            description=description,
            labels=labels
        )
        ai_prompt = get_ai_prompt();
        logger.debug(f"Generating span annotation with labels: {labels}")
        output_format = self.model_manager.get_model_class_by_name(ai_prompt[annotation_type].get(ai_assistant).get("output_format"))
        res = self.ai_endpoint.get_ai(data, output_format)
        return res
    
    def generate_textbox(self, instance_id, annotation_id: int, ai_assistant: str) -> str:
        logger.debug(f"Generating textbox for annotation_id: {annotation_id}")
        annotation_type = _get_scheme_field(annotation_id, "annotation_type")
        description = _get_scheme_field(annotation_id, "description")
        text = _get_instance_text(instance_id)

        data = AnnotationInput(
            ai_assistant=ai_assistant,
            annotation_type=annotation_type,
            text=text,
            description=description,
        )
        ai_prompt = get_ai_prompt();
        output_format = self.model_manager.get_model_class_by_name(ai_prompt[annotation_type].get(ai_assistant).get("output_format"))
        res = self.ai_endpoint.get_ai(data, output_format)
        return res

    def generate_image_annotation(self, instance_id, annotation_id: int, ai_assistant: str) -> Dict:
        """Generate AI assistance for image annotation tasks.

        Args:
            instance_id: The instance/item index
            annotation_id: The annotation scheme index
            ai_assistant: Type of assistance ('detection', 'classification', 'hint', 'pre_annotate', etc.)

        Returns:
            Dict with AI suggestions (detections, classifications, hints, etc.)
        """
        logger.debug(f"Generating image annotation for instance={instance_id}, annotation={annotation_id}, assistant={ai_assistant}")

        annotation_type = _get_scheme_field(annotation_id, "annotation_type")
        description = _get_scheme_field(annotation_id, "description", default="")
        labels = _get_scheme_field(annotation_id, "labels", default=[])

        # Extract label names if labels are dicts
        if labels and isinstance(labels[0], dict):
            labels = [l.get("name", str(l)) for l in labels]

        # Get image URL from item data
        item_data = _resolve_item(instance_id).get_data()
        image_url = self._extract_image_url(item_data)

        if not image_url:
            return {"error": "No image URL found in instance data"}

        # Determine which endpoint to use
        endpoint = self._get_visual_endpoint()
        if not endpoint:
            return {"error": "No visual AI endpoint configured"}

        # Check if endpoint supports visual queries
        if not hasattr(endpoint, 'query_with_image'):
            # Fall back to text-based hint
            return self._generate_text_hint_for_visual(instance_id, annotation_id, ai_assistant)

        # Prepare image data
        try:
            image_data = self._prepare_image_data(image_url)
        except ValueError as e:
            logger.warning("Not sending the item's image to the model: %s", e)
            return {"error": "The item's image is not a URL or a file in the media directory"}

        # Get confidence threshold from config
        confidence_threshold = _get_scheme_field(annotation_id, "ai_support", default={}).get(
            "confidence_threshold", 0.5
        )

        # Build VisualAnnotationInput
        data = VisualAnnotationInput(
            ai_assistant=ai_assistant,
            annotation_type=annotation_type,
            task_type=ai_assistant,  # detection, classification, hint, etc.
            image_data=image_data,
            description=description,
            labels=labels,
            confidence_threshold=confidence_threshold
        )

        # Get output format from prompt config
        ai_prompt = get_ai_prompt()
        prompt_config = ai_prompt.get(annotation_type, {}).get(ai_assistant, {})
        output_format_name = prompt_config.get("output_format", "visual_detection")
        output_format = self.model_manager.get_model_class_by_name(output_format_name)

        # Query the visual endpoint
        result = endpoint.get_visual_ai(data, output_format)
        # Name the model on the way out. An accepted detection is stored beside
        # hand-drawn shapes and is indistinguishable from one; recording that it
        # came from a model is only half the fact, because which model it came
        # from is what a later comparison needs and is not recoverable from the
        # annotation afterwards.
        if isinstance(result, dict) and not result.get("model"):
            result["model"] = getattr(endpoint, "model", "") or ""
        return result

    def generate_video_annotation(self, instance_id, annotation_id: int, ai_assistant: str) -> Dict:
        """Generate AI assistance for video annotation tasks.

        Args:
            instance_id: The instance/item index
            annotation_id: The annotation scheme index
            ai_assistant: Type of assistance ('scene_detection', 'frame_classification', etc.)

        Returns:
            Dict with AI suggestions (segments, keyframes, etc.)
        """
        logger.debug(f"Generating video annotation for instance={instance_id}, annotation={annotation_id}, assistant={ai_assistant}")

        annotation_type = _get_scheme_field(annotation_id, "annotation_type")
        description = _get_scheme_field(annotation_id, "description", default="")
        labels = _get_scheme_field(annotation_id, "labels", default=[])

        # Extract label names if labels are dicts
        if labels and isinstance(labels[0], dict):
            labels = [l.get("name", str(l)) for l in labels]

        # Get video URL from item data
        item_data = _resolve_item(instance_id).get_data()
        video_url = self._extract_video_url(item_data)

        if not video_url:
            return {"error": "No video URL found in instance data"}
        # A project that ships its videos puts a bare filename (or a /media/
        # path) in the item and sets media_directory; the display resolves
        # it, and the frame reader got the bare name and could not open it.
        # Anything else must be an http(s) URL, which the frame reader fetches
        # through url_guard. A path the media resolver refused (absolute, or
        # climbing out with ..) used to go to OpenCV as written, which opened
        # any image or video on the server and sent its frames to the model;
        # rtsp://, ftp:// and tcp:// went to FFmpeg unchecked.
        local = _local_video_path(video_url)
        if local:
            video_url = local
        elif not video_url.startswith(("http://", "https://")):
            logger.warning("AI video help: %r is neither a file in media_directory "
                           "nor an http(s) URL; not reading it", video_url[:200])
            return {"error": "The video is not in the media directory or at an "
                             "http(s) URL"}

        # Determine which endpoint to use
        endpoint = self._get_visual_endpoint()
        if not endpoint:
            return {"error": "No visual AI endpoint configured"}

        # Check if endpoint supports visual queries
        if not hasattr(endpoint, 'query_with_image'):
            return self._generate_text_hint_for_visual(instance_id, annotation_id, ai_assistant)

        # Extract video frames
        try:
            frames = endpoint.extract_video_frames(video_url)
            video_metadata = endpoint.get_video_metadata(video_url)
        except Exception as e:
            logger.exception("Failed to extract video frames")
            return {"error": "Failed to process the video; see the server log"}

        # Build VisualAnnotationInput
        data = VisualAnnotationInput(
            ai_assistant=ai_assistant,
            annotation_type=annotation_type,
            task_type=ai_assistant,
            image_data=frames,  # List of frame images
            description=description,
            labels=labels,
            video_metadata=video_metadata
        )

        # Get output format
        ai_prompt = get_ai_prompt()
        prompt_config = ai_prompt.get(annotation_type, {}).get(ai_assistant, {})
        output_format_name = prompt_config.get("output_format", "video_scene_detection")
        output_format = self.model_manager.get_model_class_by_name(output_format_name)

        # Query the visual endpoint
        result = endpoint.get_visual_ai(data, output_format)
        if ai_assistant == "tracking_suggestion":
            _add_track_position_times(
                result, _sampled_frame_times(endpoint, video_metadata, len(frames)))
        # Name the model on the way out. An accepted detection is stored beside
        # hand-drawn shapes and is indistinguishable from one; recording that it
        # came from a model is only half the fact, because which model it came
        # from is what a later comparison needs and is not recoverable from the
        # annotation afterwards.
        if isinstance(result, dict) and not result.get("model"):
            result["model"] = getattr(endpoint, "model", "") or ""
        return result

    def _configured_visual_endpoint(self):
        """The configured endpoint visual tasks go to, or None.

        `ai_support.visual_endpoint_type` first, then the main endpoint if it
        takes images. Builds nothing, so the compatibility gate can call it
        on every request.
        """
        visual = getattr(self, "visual_endpoint", None)
        if visual:
            return visual
        main = getattr(self, "ai_endpoint", None)
        if hasattr(main, 'query_with_image'):
            return main
        return None

    def _get_visual_endpoint(self):
        """Get the appropriate endpoint for visual tasks."""
        configured = self._configured_visual_endpoint()
        if configured is not None:
            return configured

        # Try to find a visual endpoint from registered types
        visual_types = ['yolo', 'ollama_vision', 'openai_vision', 'anthropic_vision']
        for vtype in visual_types:
            if AIEndpointFactory.has_endpoint(vtype):
                try:
                    visual_config = {
                        "ai_support": {
                            "enabled": True,
                            "endpoint_type": vtype,
                            "ai_config": config.get("ai_support", {}).get("ai_config", {})
                        }
                    }
                    return AIEndpointFactory.create_endpoint(visual_config)
                except Exception as e:
                    logger.debug(f"Could not create {vtype} endpoint: {e}")
                    continue

        return None

    def _extract_image_url(self, item_data: Dict) -> str:
        """Extract image URL from item data.

        Looks for common field names that might contain image URLs.
        """
        # Common field names for images
        image_fields = ['image', 'image_url', 'img', 'img_url', 'url', 'path', 'file', 'src']

        for field in image_fields:
            if field in item_data:
                value = item_data[field]
                if isinstance(value, str) and (
                    value.startswith(('http://', 'https://', '/')) or
                    value.endswith(('.jpg', '.jpeg', '.png', '.gif', '.webp'))
                ):
                    return value

        # Check 'text' field for URL (common in simple configs)
        if 'text' in item_data:
            text = item_data['text']
            if isinstance(text, str) and (
                text.startswith(('http://', 'https://')) and
                any(ext in text.lower() for ext in ['.jpg', '.jpeg', '.png', '.gif', '.webp'])
            ):
                return text

        return None

    def _extract_video_url(self, item_data: Dict) -> str:
        """Extract video URL from item data."""
        # Common field names for videos
        video_fields = ['video', 'video_url', 'url', 'path', 'file', 'src', 'media']

        for field in video_fields:
            if field in item_data:
                value = item_data[field]
                if isinstance(value, str) and (
                    value.startswith(('http://', 'https://', '/')) or
                    value.endswith(('.mp4', '.webm', '.ogg', '.avi', '.mov'))
                ):
                    return value

        # Check 'text' field for URL
        if 'text' in item_data:
            text = item_data['text']
            if isinstance(text, str) and (
                text.startswith(('http://', 'https://')) and
                any(ext in text.lower() for ext in ['.mp4', '.webm', '.ogg', '.avi', '.mov'])
            ):
                return text

        return None

    def _prepare_image_data(self, image_url: str) -> ImageData:
        """Prepare ImageData from URL or path."""
        if image_url.startswith(('http://', 'https://')):
            return ImageData(source="url", data=image_url)
        # A local file, only from the media directory. The path came from
        # item data and went to open() as given, so an item whose image was
        # "/home/potato/.ssh/id_rsa" sent that file to the model provider.
        from potato.media.paths import resolve_media_url
        local = resolve_media_url(config, image_url, context="AI image")
        if local is None:
            raise ValueError(f"{image_url[:100]!r} is not a file in the media directory")
        from potato.ai.visual_ai_endpoint import BaseVisualAIEndpoint
        return BaseVisualAIEndpoint.encode_image_to_base64(local)

    def _generate_text_hint_for_visual(self, instance_id, annotation_id: int, ai_assistant: str) -> Dict:
        """Generate text-based hint when visual endpoint is not available."""
        description = config["annotation_schemes"][annotation_id].get("description", "")
        # Every entry, not just a list whose first label is a dict.
        from potato.server_utils.presentation_order import label_names
        labels = label_names(config["annotation_schemes"][annotation_id])

        return {
            "hint": f"Review the {'image' if 'image' in config['annotation_schemes'][annotation_id]['annotation_type'] else 'video'} carefully. "
                    f"Look for: {', '.join(labels) if labels else 'relevant content'}. "
                    f"Task: {description}",
            "suggestive_choice": ""
        }

    def is_option_highlighting_enabled_for_scheme(self, annotation_id: int) -> bool:
        """Check if option highlighting is enabled for a specific annotation scheme."""
        if not self.option_highlighting_enabled:
            return False

        scheme = config["annotation_schemes"][annotation_id]
        annotation_type = scheme.get("annotation_type", "")
        scheme_name = scheme.get("name", "")

        # Only applicable to discrete option types
        discrete_types = ["radio", "multiselect", "likert", "select"]
        if annotation_type not in discrete_types:
            return False

        # Check if schemas filter is set
        if self.option_highlighting_schemas is not None:
            if scheme_name not in self.option_highlighting_schemas:
                return False

        return True

    def get_option_highlighting_config(self) -> Dict:
        """Get the option highlighting configuration for the frontend."""
        return {
            "enabled": self.option_highlighting_enabled,
            "top_k": self.option_highlighting_top_k,
            "dim_opacity": self.option_highlighting_dim_opacity,
            "auto_apply": self.option_highlighting_auto_apply,
            "schemas": self.option_highlighting_schemas,
            "prefetch_count": self.option_highlighting_prefetch_count,
        }

    def generate_option_highlights(self, instance_id, annotation_id: int) -> Dict:
        """Generate option highlighting suggestions for an annotation.

        Args:
            instance_id: The instance/item index
            annotation_id: The annotation scheme index

        Returns:
            Dict with highlighted options and configuration:
            {
                "highlighted": ["option1", "option2"],
                "top_k": 3,
                "confidence": 0.85
            }
        """
        from string import Template

        if not self.is_option_highlighting_enabled_for_scheme(annotation_id):
            return {"error": "Option highlighting not enabled for this scheme"}

        annotation_type = _get_scheme_field(annotation_id, "annotation_type", default="")
        description = _get_scheme_field(annotation_id, "description", default="")
        labels = _get_scheme_field(annotation_id, "labels", default=[])

        # Extract label names
        if labels and isinstance(labels[0], dict):
            label_names = [l.get("name", str(l)) for l in labels]
        else:
            label_names = [str(l) for l in labels]

        # For likert scales, generate label names from min/max labels
        if annotation_type == "likert":
            size = _get_scheme_field(annotation_id, "size", default=5)
            min_label = _get_scheme_field(annotation_id, "min_label", default="1")
            max_label = _get_scheme_field(annotation_id, "max_label", default=str(size))
            label_names = [f"{i+1} ({min_label if i == 0 else max_label if i == size-1 else ''})" for i in range(size)]
            # Clean up empty parentheses
            label_names = [l.replace(" ()", "") for l in label_names]

        text = _get_instance_text(instance_id)
        top_k = min(self.option_highlighting_top_k, len(label_names))

        # Get prompt template
        ai_prompt = get_ai_prompt()
        prompt_config = ai_prompt.get("option_highlight", {}).get("option_highlight", {})

        if not prompt_config:
            return {"error": "Option highlight prompt not configured"}

        prompt_template = prompt_config.get("prompt", "")
        output_format_name = prompt_config.get("output_format", "option_highlight")
        output_format = self.model_manager.get_model_class_by_name(output_format_name)

        # Build the prompt with clear delimiters to mitigate prompt injection.
        # The user content is wrapped in XML-style tags so the LLM can
        # distinguish between instructions and untrusted data.
        delimited_text = (
            f"<user_content>\n{text}\n</user_content>"
        )
        template = Template(prompt_template)
        prompt = template.safe_substitute(
            text=delimited_text,
            description=description,
            labels=", ".join(label_names),
            top_k=top_k
        )

        # Query the AI endpoint
        try:
            result = self.ai_endpoint.query(prompt, output_format)
            logger.debug(f"Option highlight raw result: {result}")

            # Parse the result
            if isinstance(result, str):
                import json as json_module
                try:
                    # Try to parse JSON from the response
                    result = json_module.loads(result)
                except json_module.JSONDecodeError:
                    # Try to extract JSON from markdown code block
                    if "```json" in result:
                        json_start = result.find("```json") + 7
                        json_end = result.find("```", json_start)
                        result = json_module.loads(result[json_start:json_end].strip())
                    elif "```" in result:
                        json_start = result.find("```") + 3
                        json_end = result.find("```", json_start)
                        result = json_module.loads(result[json_start:json_end].strip())
                    else:
                        return {"error": f"Could not parse response: {result[:100]}"}

            highlighted = result.get("highlighted_options", [])
            confidence = result.get("confidence", None)

            # Validate highlighted options against available labels
            valid_highlighted = [opt for opt in highlighted if opt in label_names]

            return {
                "highlighted": valid_highlighted[:top_k],
                "top_k": top_k,
                "confidence": confidence
            }

        except Exception as e:
            logger.exception("Error generating option highlights")
            return {"error": "Option highlighting failed; see the server log"}

    def get_option_highlights(self, instance_id, annotation_id: int) -> Dict:
        """Get option highlights from cache or generate them.

        Args:
            instance_id: The instance/item index
            annotation_id: The annotation scheme index

        Returns:
            Dict with highlighted options
        """
        key = (instance_id, annotation_id, "option_highlight")

        # Try cache first
        if self.disk_cache_enabled:
            cached = self.get_from_cache(key)
            if cached is not None:
                logger.debug(f"Option highlight cache hit for {key}")
                return cached

        # Generate
        result = self.generate_option_highlights(instance_id, annotation_id)

        # Cache if successful
        if "error" not in result and self.disk_cache_enabled:
            self.add_to_cache(key, result)

        return result

    def start_option_highlight_prefetch(self, page_id: int, prefetch_amount: int = None,
                                        instance_ids=None, skip=None):
        """Prefetch option highlights for upcoming items.

        Args:
            page_id: Position in `instance_ids` to start from
            prefetch_amount: Number of items to prefetch (uses config default if None)
            instance_ids: The annotator's ordering. Defaults to corpus order,
                which is the same list only under `fixed_order`.
            skip: Optional ``skip(instance_id) -> bool``: items this annotator
                will get no assistance on, so no model call is made for them.
        """
        if not self.option_highlighting_enabled or not self.disk_cache_enabled:
            return

        if prefetch_amount is None:
            prefetch_amount = self.option_highlighting_prefetch_count

        ism = get_item_state_manager()
        ordering = list(instance_ids) if instance_ids else ism.get_instance_ids()
        with self.lock:
            # Calculate range
            if prefetch_amount >= 0:
                start_idx = page_id
                end_idx = min(start_idx + prefetch_amount, len(ordering))
            else:
                start_idx = max(page_id + prefetch_amount, 0)
                end_idx = page_id

            keys = []
            for i in range(max(0, start_idx), end_idx):
                if skip is not None and skip(ordering[i]):
                    continue
                for annotation_id, scheme in enumerate(config["annotation_schemes"]):
                    if self.is_option_highlighting_enabled_for_scheme(annotation_id):
                        key = (ordering[i], annotation_id, "option_highlight")
                        # Check if not already cached or in progress
                        if self.get_from_cache(key) is None and key not in self.in_progress:
                            keys.append(key)

            # Submit prefetch jobs
            for key in keys:
                instance_id, annotation_id, _ = key
                future = self.executor.submit(self.generate_option_highlights, instance_id, annotation_id)
                self.in_progress[key] = future

                def callback(fut, cache_key=key):
                    with self.lock:
                        try:
                            result = fut.result()
                            if "error" not in result:
                                self.add_to_cache(cache_key, result)
                        except Exception as e:
                            logger.error(f"Option highlight prefetch failed for {cache_key}: {e}")
                        self.in_progress.pop(cache_key, None)

                future.add_done_callback(callback)

            if keys:
                logger.debug(f"Started option highlight prefetch for {len(keys)} items")

    def get_include_all(self):
        return self.include_all 
    
    def get_special_include(self, page_number_int, annotation_id_int):
        logger.debug(f"get_special_include: page={page_number_int}, annotation_id={annotation_id_int}")
        if not self.special_includes.get(page_number_int):
            return None
        elif not self.special_includes.get(page_number_int).get(annotation_id_int):
            return None
        return self.special_includes.get(page_number_int).get(annotation_id_int)

    def start_prefetch(self, page_id, prefetch_amount, instance_ids=None):
        """Warm the cache for the pages around `page_id`.

        `page_id` is a position, and `instance_ids` says what that position
        means. Callers in the annotation loop pass the annotator's own
        ordering, so a reordering assignment strategy prefetches the items
        that annotator will actually reach; without it the window is corpus
        order, which is what `fixed_order` gives anyway.

        Keys carry the resolved instance id, so a prefetched reply and the
        on-demand request for the same item are the same cache entry.
        """
        if not config.get("ai_support", {}).get("enabled") or not self.disk_cache_enabled:
            return

        ism = get_item_state_manager()
        ordering = list(instance_ids) if instance_ids else ism.get_instance_ids()
        with self.lock:
            # Calculate range bounds
            if prefetch_amount >= 0:
                start_idx = page_id
                end_idx = min(start_idx + prefetch_amount, len(ordering))
            else:
                start_idx = max(page_id - prefetch_amount, 0)
                end_idx = page_id

            logger.debug(f"Prefetch range: start_idx={start_idx}, end_idx={end_idx}")
            keys = []

            for i in range(max(0, start_idx), end_idx):
                # Check if this page should be included
                if not self.should_include_page(i):
                    continue
                instance_id = ordering[i]

                # Process each annotation scheme for this page
                for annotation_id, scheme in enumerate(config["annotation_schemes"]):
                    if not self.should_include_scheme(i, annotation_id):
                        continue
                    
                    annotation_type = scheme["annotation_type"]
                    ai_prompt = get_ai_prompt()
                    
                
                    if not ai_prompt[annotation_type]:
                        raise Exception(f"{annotation_type} is not defined in ai_prompt")
                    
                    # Generate keys for this page/scheme combination
                    scheme_keys = self.get_keys_for_scheme(
                        i, annotation_type, annotation_id, ai_prompt,
                        instance_id=instance_id)
                    keys.extend(scheme_keys)
            
            if keys:
                self.prefetch(keys)

    def should_include_page(self, page_index):
        """Determine if a page should be included based on include_all and special_includes."""
        if self.include_all:
            return True
        return page_index in self.special_includes

    def should_include_scheme(self, page_index, annotation_id):
        """Determine if a scheme should be included for a given page."""
        if self.include_all:
            return True
        
        # Check if page is in special_includes and scheme is specified
        if page_index in self.special_includes:
            page_includes = self.special_includes[page_index]
            # Handle both list and dict formats for page_includes
            if isinstance(page_includes, dict):
                return annotation_id in page_includes
            elif isinstance(page_includes, list):
                return annotation_id in page_includes
        
        return False

    def get_keys_for_scheme(self, page_index, annotation_type, annotation_id,
                            ai_prompt, instance_id=None):
        """Get all cache keys for one page/scheme combination.

        `page_index` selects the `special_include` entry (which is keyed by
        page number, as the config declares it); `instance_id` is what the key
        is built from, so it matches the on-demand lookup. They are the same
        number only when the annotator's ordering is the corpus order.
        """
        keys = []
        if instance_id is None:
            instance_id = page_index
        
        # Check if this page/annotation has specific overrides in special_includes
        if (page_index in self.special_includes and 
            isinstance(self.special_includes[page_index], dict) and
            annotation_id in self.special_includes[page_index]):
            
            # Use special_includes (overrides include_all setting)
            specified_keys = self.special_includes[page_index][annotation_id]
            for key in specified_keys:
                keys.append((instance_id, annotation_id, key))
        elif self.include_all:
            # No specific override, so include all available keys for this annotation type
            for key in ai_prompt[annotation_type]:
                keys.append((instance_id, annotation_id, key))
        # If include_all is False and no special_include entry, return empty keys
        
        return keys
    
    def prefetch(self, keys: list):
        """checks if keys are already cached and asynchronously generates missing ones"""
        with self.lock:
            for key in keys:
                if self.get_from_cache(key) is None and key not in self.in_progress:
                    # i, annotation_id, annotation_type, ai_prompt
                    instance_id, annotation_id, ai_assistant = key

                    future = self.executor.submit(self.compute_help, instance_id, annotation_id, ai_assistant)
                    self.in_progress[key] = future
                    def callback(fut, cache_key=key):
                            with self.lock:
                                try:
                                    result = fut.result()
                                    self.add_to_cache(cache_key, result)
                                except Exception as e:
                                    logger.error(f"Prefetch failed for key {cache_key}: {e}")
                                self.in_progress.pop(cache_key, None)

                    future.add_done_callback(callback)

    def get_ai_help(self, instance_id, annotation_id: int, ai_assistant: str) -> str:
        """retrieves AI help either from cache, waits for in-progress, or computes on-demand."""
        key = (instance_id, annotation_id, ai_assistant)

        # Check if caching is enabled for this help type
        if not self.disk_cache_enabled:
            return self.compute_help(instance_id, annotation_id, ai_assistant)

        # Try to get from cache if caching is enabled
        cached_value = self.get_from_cache(key)
        if cached_value is not None:
            logger.debug(f"Cache hit for key: {key}")
            # Checked against the scheme as it is now, as a fresh answer is.
            return validate_suggested_choice(
                cached_value, _get_scheme_field(annotation_id, "labels", []))

        with self.lock:
            if key in self.in_progress:
                future = self.in_progress[key]
            else:
                future = self.executor.submit(self.compute_help, instance_id, annotation_id, ai_assistant)
                self.in_progress[key] = future
        try:
            result = future.result(timeout=60)
            # Don't cache error responses
            is_error_response = _is_error_result(result)
            if self.disk_cache_enabled and not is_error_response:
                self.add_to_cache(key, result)
            elif is_error_response:
                logger.warning(f"Not caching error response for key {key}: {result[:100]}")
            with self.lock:
                self.in_progress.pop(key, None)
            return result
        except Exception as e:
            logger.exception(f"Error computing help for key {key}")
            with self.lock:
                self.in_progress.pop(key, None)
            # Keep the "Error:" prefix: _is_error_result keys on it so a
            # failure is never cached.
            return "Error: the AI request failed; see the server log"

    #: (instance_id, url) -> whether the bytes were obtained. Bounded because a
    #: long-running server would otherwise keep one entry per item ever asked
    #: about.
    _VISION_VERDICT_LIMIT = 2048

    def resolve_vision_image(self, instance_id, vision_image):
        """Bytes for the model, and whether they were actually obtained.

        A missing image, a moved media directory or a mistyped `image_key` all
        produced a normal-shaped reply in the normal time with the same JSON
        keys, because the code falls through to a text-only request. Nothing
        said so anywhere: not the response, not the log.

        On a vision study that is the difference between an answer about the
        picture and an answer about the prompt. The model that was measured
        happened to decline to guess and returned a generic hint, but that is a
        property of one model at temperature 0 rather than of the system -- a
        different model would invent a shape with the same confidence it
        invents everything else, and nothing downstream could tell.
        """
        if not (self.endpoint_supports_vision and vision_image):
            return None, False

        image_data = _get_image_data_from_url(vision_image)
        if not image_data:
            logger.warning(
                "Vision request for %s could not load %r, so the model is "
                "being sent TEXT ONLY. Its answer will have the same shape as "
                "a vision answer.", instance_id, vision_image)
        self._remember_vision_verdict(instance_id, bool(image_data))
        return image_data, bool(image_data)

    def _remember_vision_verdict(self, instance_id, attached: bool) -> None:
        verdicts = getattr(self, "_vision_verdicts", None)
        if verdicts is None:
            from collections import OrderedDict

            verdicts = self._vision_verdicts = OrderedDict()
        verdicts.pop(instance_id, None)
        verdicts[instance_id] = attached
        while len(verdicts) > self._VISION_VERDICT_LIMIT:
            verdicts.popitem(last=False)

    def vision_verdict(self, instance_id):
        """Whether the last request for this item carried an image, or None."""
        return getattr(self, "_vision_verdicts", {}).get(instance_id)

    def compute_help(self, instance_id, annotation_id: int, ai_assistant: str):
        # Validate that the assistant type is compatible with the model and input
        is_valid, error_message = self._validate_assistant_compatibility(
            instance_id, annotation_id, ai_assistant
        )
        if not is_valid:
            logger.warning(f"Assistant compatibility check failed: {error_message}")
            return {"error": error_message}

        annotation_type_str = config["annotation_schemes"][annotation_id]["annotation_type"]
        annotation_type = Annotation_Type(annotation_type_str)
        if annotation_type == Annotation_Type.LIKERT:
            result = self.generate_likert(instance_id, annotation_id, ai_assistant)
        elif annotation_type == Annotation_Type.RADIO:
            result = self.generate_radio(instance_id, annotation_id, ai_assistant)
        elif annotation_type == Annotation_Type.MULTISELECT:
            result = self.generate_multiselect(instance_id, annotation_id, ai_assistant)
        elif annotation_type == Annotation_Type.NUMBER:
            result = self.generate_number(instance_id, annotation_id, ai_assistant)
        elif annotation_type == Annotation_Type.SELECT:
            result = self.generate_select(instance_id, annotation_id, ai_assistant)
        elif annotation_type == Annotation_Type.SLIDER:
            result = self.generate_slider(instance_id, annotation_id, ai_assistant)
        elif annotation_type == Annotation_Type.SPAN:
            result = self.generate_span(instance_id, annotation_id, ai_assistant)
        elif annotation_type == Annotation_Type.TEXTBOX:
            result = self.generate_textbox(instance_id, annotation_id, ai_assistant)
        elif annotation_type == Annotation_Type.IMAGE_ANNOTATION:
            result = self.generate_image_annotation(instance_id, annotation_id, ai_assistant)
        elif annotation_type == Annotation_Type.VIDEO_ANNOTATION:
            result = self.generate_video_annotation(instance_id, annotation_id, ai_assistant)
        else:
            raise ValueError(f"Unknown annotation type: {annotation_type}")

        # Every generator funnels through here, so this is the one place a
        # suggested choice can be checked against what the scheme actually
        # offers.
        result = validate_suggested_choice(
            result, _get_scheme_field(annotation_id, "labels"))

        # And the one place to say whether the model actually saw the picture.
        # A text-only fallback is indistinguishable from a vision answer in
        # both shape and timing, so the distinction has to be recorded rather
        # than inferred.
        attached = self.vision_verdict(instance_id)
        if isinstance(result, dict) and attached is not None:
            result["image_attached"] = attached
        return result

    def get_cache_stats(self) -> Dict[str, int]:
        """returns statistics on disk cache and in-progress cache entries."""
        with self.lock:
            disk_count = 0
            if self.disk_cache_enabled and self.disk_persistence_path and os.path.exists(self.disk_persistence_path):
                try:
                    disk_data = self.load_disk_cache_data(self.disk_persistence_path)
                    disk_count = len(disk_data)
                except:
                    pass
                    
            return {
                'disk_cache_enabled': self.disk_cache_enabled,
                'cached_items_disk': disk_count,
                'in_progress_items': len(self.in_progress)
            }

    def clear_cache(self):
        """clears disk cache and cancels any ongoing generation."""
        with self.lock:
            for future in self.in_progress.values():
                future.cancel()
            self.in_progress.clear()
            
            if self.disk_cache_enabled and self.disk_persistence_path and os.path.exists(self.disk_persistence_path):
                try:
                    os.remove(self.disk_persistence_path)
                    logger.info("Disk cache file removed")
                except Exception as e:
                    logger.error(f"Error removing disk cache file: {e}")
            logger.info("Cache cleared")



