"""Option highlighting on a Likert scheme.

The Likert branch of ``generate_option_highlights`` read ``scheme.get(...)``
with no ``scheme`` in scope, so every Likert request raised NameError and the
route answered 500. Radio and multiselect never reached that branch, which is
why the existing tests passed.
"""

from unittest.mock import MagicMock, patch


def _manager():
    from potato.ai.ai_cache import AiCacheManager

    manager = MagicMock(spec=AiCacheManager)
    manager.model_manager = MagicMock()
    manager.ai_endpoint = MagicMock()
    manager.is_option_highlighting_enabled_for_scheme.return_value = True
    manager.option_highlighting_top_k = 2
    manager.model_manager.get_model_class_by_name.return_value = None
    manager.ai_endpoint.query.return_value = {
        "highlighted_options": ["1 (Disagree)", "5 (Agree)"],
        "confidence": 0.7,
    }
    return manager


def test_a_likert_scheme_gets_highlights():
    from potato.ai.ai_cache import AiCacheManager

    config = {"annotation_schemes": [{
        "annotation_type": "likert", "name": "stance", "description": "Agree?",
        "size": 5, "min_label": "Disagree", "max_label": "Agree",
    }]}
    prompt = {"option_highlight": {"option_highlight": {
        "prompt": "Pick $top_k of: $labels\n$text", "output_format": "x"}}}
    manager = _manager()
    with patch("potato.ai.ai_cache.config", config), \
            patch("potato.ai.ai_cache._get_instance_text", return_value="text"), \
            patch("potato.ai.ai_cache.get_ai_prompt", return_value=prompt):
        result = AiCacheManager.generate_option_highlights(manager, 0, 0)

    assert result == {"highlighted": ["1 (Disagree)", "5 (Agree)"],
                      "top_k": 2, "confidence": 0.7}
    sent = manager.ai_endpoint.query.call_args[0][0]
    assert "1 (Disagree), 2, 3, 4, 5 (Agree)" in sent
