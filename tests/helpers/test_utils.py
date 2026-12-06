#!/usr/bin/env python3
"""
Test utilities for creating secure test configurations and data files.

This module provides helper functions that ensure all test files are created
within the tests/ directory structure to comply with path security requirements.
"""

import os
import json
import warnings
import yaml
import tempfile
import uuid
from typing import Dict, Any, List, Tuple
from pathlib import Path


def create_test_directory(test_name: str, base_dir: str = None) -> str:
    """
    Create a test directory within the tests/output/ structure.

    Args:
        test_name: Name for the test directory
        base_dir: Base directory (defaults to tests/output/)

    Returns:
        Path to the created test directory
    """
    if base_dir is None:
        # Get the tests directory
        tests_dir = Path(__file__).parent.parent
        base_dir = tests_dir / "output"

    # Create a unique test directory
    unique_id = str(uuid.uuid4())[:8]
    test_dir = Path(base_dir) / f"{test_name}_{unique_id}"
    test_dir.mkdir(parents=True, exist_ok=True)

    return str(test_dir)


def create_test_data_file(test_dir: str, data: List[Dict[str, Any]], filename: str = "test_data.jsonl") -> str:
    """
    Create a test data file in JSONL format.

    Args:
        test_dir: Directory to create the file in
        data: List of data objects to write
        filename: Name of the file to create

    Returns:
        Path to the created data file
    """
    data_file = Path(test_dir) / filename

    with open(data_file, 'w') as f:
        for item in data:
            f.write(json.dumps(item) + '\n')

    return str(data_file)


def create_test_config(
    test_dir: str,
    annotation_schemes: List[Dict[str, Any]],
    data_files: List[str] = None,
    **kwargs
) -> str:
    """
    Create a test configuration file.

    Args:
        test_dir: Directory to create the config in
        annotation_schemes: List of annotation schemes
        data_files: List of data file paths (relative to test_dir)
        **kwargs: Additional config options

    Returns:
        Path to the created config file
    """
    if data_files is None:
        data_files = ["test_data.jsonl"]

    # Ensure all data files are relative to test_dir
    relative_data_files = [os.path.basename(f) for f in data_files]

    # Convert test_dir to absolute path to avoid path resolution issues
    # when the server changes its working directory
    abs_test_dir = os.path.abspath(test_dir)

    # Default user config that shows login/register form
    default_user_config = {
        "allow_all_users": True,
        "users": []
    }

    config = {
        # The default carries the test directory's name: the page template is
        # generated to a file named after the task, so two tests running at
        # once under one name rendered each other's schemes.
        "annotation_task_name": kwargs.get(
            "annotation_task_name", f"Test Task {os.path.basename(abs_test_dir)}"),
        "task_dir": abs_test_dir,
        "data_files": relative_data_files,
        "item_properties": kwargs.get("item_properties", {"id_key": "id", "text_key": "text"}),
        "annotation_schemes": annotation_schemes,
        "output_annotation_dir": os.path.join(abs_test_dir, "output"),
        "site_dir": kwargs.get("site_dir", "default"),
        "alert_time_each_instance": kwargs.get("alert_time_each_instance", 0),
        "require_password": kwargs.get("require_password", False),
        "authentication": kwargs.get("authentication", {"method": "in_memory"}),
        "persist_sessions": kwargs.get("persist_sessions", False),
        "debug": kwargs.get("debug", False),
        "port": kwargs.get("port", 8000),
        "host": kwargs.get("host", "127.0.0.1"),
        "secret_key": kwargs.get("secret_key", "test-secret-key"),
        "session_lifetime_days": kwargs.get("session_lifetime_days", 1),
        "user_config": kwargs.get("user_config", default_user_config),
    }

    # Add optional kwargs that are passed through
    optional_fields = [
        "max_annotations_per_user", "assignment_strategy",
        "random_seed", "admin_api_key", "max_annotations_per_item",
        "icl_labeling", "adjudication", "mace", "list_as_text",
        "keystroke_logging", "annotation_telemetry",
        "num_annotators_per_item", "per_annotator_quota",
        "quality_control", "gold_standards", "attention_checks",
    ]
    for field in optional_fields:
        if field in kwargs:
            config[field] = kwargs[field]

    # Anything not recognised is DROPPED, which silently produces a server that
    # is not configured the way the test says it is — and a test that passes for
    # the wrong reason. Warn loudly rather than swallowing it; add the key to
    # ``optional_fields`` above (or pass it via ``additional_config``) to fix.
    _known = set(optional_fields) | {
        "annotation_task_name", "item_properties", "site_dir",
        "alert_time_each_instance", "require_password", "authentication",
        "persist_sessions", "debug", "port", "host", "secret_key",
        "session_lifetime_days", "user_config", "phases", "additional_config",
    }
    for unknown in sorted(set(kwargs) - _known):
        warnings.warn(
            f"create_test_config ignored unknown option {unknown!r}; the test "
            f"server will NOT be configured with it. Add it to optional_fields "
            f"or pass it inside additional_config.",
            stacklevel=2,
        )

    # Support multi-phase workflows in tests
    if "phases" in kwargs:
        config["phases"] = kwargs["phases"]

    # Merge additional_config dict into config (for extra sections like diversity_ordering)
    if "additional_config" in kwargs:
        config.update(kwargs["additional_config"])

    config_file = Path(test_dir) / "config.yaml"

    with open(config_file, 'w') as f:
        yaml.dump(config, f)

    return str(config_file)


def create_span_annotation_config(test_dir: str, **kwargs) -> Tuple[str, str]:
    """
    Create a test configuration with span annotation support.

    Args:
        test_dir: Directory to create the config in
        **kwargs: Additional config options

    Returns:
        Tuple of (config_file_path, data_file_path)
    """
    # Create test data
    test_data = [
        {"id": "1", "text": "I am absolutely thrilled about this new technology that will revolutionize our industry."},
        {"id": "2", "text": "The weather is terrible today and I'm feeling quite disappointed."},
        {"id": "3", "text": "This is a neutral statement with no strong emotional content."}
    ]

    data_file = create_test_data_file(test_dir, test_data)

    # Create span annotation scheme
    annotation_schemes = [
        {
            "name": "emotion_spans",
            "annotation_type": "span",
            "labels": ["positive", "negative", "neutral"],
            "description": "Mark emotional content in text spans",
            "color_scheme": {
                "positive": "#d4edda",
                "negative": "#f8d7da",
                "neutral": "#d1ecf1"
            }
        }
    ]

    config_file = create_test_config(
        test_dir,
        annotation_schemes,
        data_files=[data_file],
        **kwargs
    )

    return config_file, data_file


def create_comprehensive_annotation_config(test_dir: str, **kwargs) -> Tuple[str, str]:
    """
    Create a test configuration with multiple annotation types.

    Args:
        test_dir: Directory to create the config in
        **kwargs: Additional config options

    Returns:
        Tuple of (config_file_path, data_file_path)
    """
    # Create test data
    test_data = [
        {"id": "1", "text": "This is a test item for comprehensive annotation testing."},
        {"id": "2", "text": "Another test item with different content for validation."}
    ]

    data_file = create_test_data_file(test_dir, test_data)

    # Create comprehensive annotation schemes
    annotation_schemes = [
        {
            "name": "likert_rating",
            "annotation_type": "likert",
            "min_label": "1",
            "max_label": "5",
            "size": 5,
            "description": "Rate on a scale of 1-5"
        },
        {
            "name": "radio_choice",
            "annotation_type": "radio",
            "labels": ["option_a", "option_b", "option_c"],
            "description": "Choose one option"
        },
        {
            "name": "slider_value",
            "annotation_type": "slider",
            "min_value": 1,
            "max_value": 10,
            "starting_value": 5,
            "description": "Rate on a scale of 1-10"
        },
        {
            "name": "text_input",
            "annotation_type": "text",
            "description": "Enter your response"
        },
        {
            "name": "span_annotation",
            "annotation_type": "span",
            "labels": ["positive", "negative"],
            "description": "Mark spans of text"
        }
    ]

    config_file = create_test_config(
        test_dir,
        annotation_schemes,
        data_files=[data_file],
        **kwargs
    )

    return config_file, data_file


def cleanup_test_directory(test_dir: str):
    """
    Clean up a test directory and all its contents.

    Args:
        test_dir: Path to the test directory to clean up
    """
    import shutil
    try:
        if os.path.exists(test_dir):
            shutil.rmtree(test_dir)
    except Exception as e:
        print(f"Warning: Failed to clean up test directory: {e}")


def get_project_root() -> str:
    """
    Get the project root directory.

    Returns:
        Path to the project root
    """
    return str(Path(__file__).parent.parent.parent)


def get_tests_dir() -> str:
    """
    Get the tests directory.

    Returns:
        Path to the tests directory
    """
    return str(Path(__file__).parent.parent)


def validate_test_paths(test_dir: str, config_file: str, data_files: List[str]):
    """
    Validate that all test paths are within the tests directory.

    Args:
        test_dir: Test directory path
        config_file: Config file path
        data_files: List of data file paths

    Raises:
        ValueError: If any path is outside the tests directory
    """
    tests_dir = get_tests_dir()

    paths_to_check = [test_dir, config_file] + data_files

    for path in paths_to_check:
        if not os.path.abspath(path).startswith(os.path.abspath(tests_dir)):
            raise ValueError(f"Test path {path} is outside the tests directory {tests_dir}")


class TestConfigManager:
    """
    Context manager for creating and cleaning up test configurations.
    """

    def __init__(self, test_name: str, annotation_schemes: List[Dict[str, Any]], num_instances: int = 2, num_items: int = None, **kwargs):
        self.test_name = test_name
        self.annotation_schemes = annotation_schemes
        self.num_instances = num_items if num_items is not None else num_instances
        self.kwargs = kwargs
        self.test_dir = None
        self.config_file = None
        self.data_file = None

    def __enter__(self):
        # Create test directory
        self.test_dir = create_test_directory(self.test_name)

        # Create test data with requested number of instances
        test_data = [
            {"id": str(i + 1), "text": f"Test item {i + 1}"}
            for i in range(self.num_instances)
        ]
        self.data_file = create_test_data_file(self.test_dir, test_data)

        # Create config
        self.config_file = create_test_config(
            self.test_dir,
            self.annotation_schemes,
            data_files=[self.data_file],
            **self.kwargs
        )

        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        # Clean up
        if self.test_dir:
            cleanup_test_directory(self.test_dir)

    @property
    def config_path(self) -> str:
        return self.config_file

    @property
    def data_path(self) -> str:
        return self.data_file

    @property
    def task_dir(self) -> str:
        return self.test_dir


def copy_config_to_test_dir(config_path: str, test_name: str = None) -> Tuple[str, str]:
    """
    Copy an existing config file to a test directory and update paths for security compliance.

    The new config file location requirement means configs must be in the task_dir.
    This function copies a config to a test directory and updates all paths accordingly.

    Args:
        config_path: Path to the original config file
        test_name: Optional name for the test directory

    Returns:
        Tuple of (new_config_path, test_dir)
    """
    import shutil

    if test_name is None:
        test_name = Path(config_path).stem

    # Create test directory
    test_dir = create_test_directory(test_name)

    # Load the original config
    with open(config_path, 'r') as f:
        config_data = yaml.safe_load(f)

    # Update task_dir to point to test_dir
    config_data['task_dir'] = test_dir

    # Update output_annotation_dir to be within test_dir
    output_dir = os.path.join(test_dir, 'output')
    os.makedirs(output_dir, exist_ok=True)
    config_data['output_annotation_dir'] = output_dir

    # Handle data files - copy them to test_dir if they exist
    original_config_dir = Path(config_path).parent
    new_data_files = []

    for data_file in config_data.get('data_files', []):
        # Resolve the original data file path
        if os.path.isabs(data_file):
            original_data_path = data_file
        else:
            original_data_path = original_config_dir / data_file

        if os.path.exists(original_data_path):
            # Copy to test_dir
            new_data_path = os.path.join(test_dir, os.path.basename(data_file))
            shutil.copy2(original_data_path, new_data_path)
            new_data_files.append(os.path.basename(data_file))
        else:
            # Create a minimal test data file
            new_data_path = os.path.join(test_dir, os.path.basename(data_file))
            with open(new_data_path, 'w') as f:
                f.write(json.dumps({"id": "1", "text": "Test item 1"}) + '\n')
                f.write(json.dumps({"id": "2", "text": "Test item 2"}) + '\n')
            new_data_files.append(os.path.basename(data_file))

    # If no data files, create a default one
    if not new_data_files:
        default_data_file = os.path.join(test_dir, 'test_data.jsonl')
        with open(default_data_file, 'w') as f:
            f.write(json.dumps({"id": "1", "text": "Test item 1"}) + '\n')
            f.write(json.dumps({"id": "2", "text": "Test item 2"}) + '\n')
        new_data_files.append('test_data.jsonl')

    config_data['data_files'] = new_data_files

    # Write the new config file to test_dir
    new_config_path = os.path.join(test_dir, 'config.yaml')
    with open(new_config_path, 'w') as f:
        yaml.dump(config_data, f)

    return new_config_path, test_dir


def create_image_annotation_config(test_dir: str, **kwargs) -> Tuple[str, str]:
    """
    Create a test configuration with image annotation support.

    Args:
        test_dir: Directory to create the config in
        **kwargs: Additional config options

    Returns:
        Tuple of (config_file_path, data_file_path)
    """
    # Create test data with image URLs
    test_data = [
        {"id": "img_001", "image_url": "https://picsum.photos/id/1011/800/600"},
        {"id": "img_002", "image_url": "https://picsum.photos/id/1025/800/600"},
        {"id": "img_003", "image_url": "https://picsum.photos/id/1035/800/600"}
    ]

    data_file = create_test_data_file(test_dir, test_data, filename="image_data.jsonl")

    # Create image annotation scheme
    annotation_schemes = [
        {
            "annotation_type": "image_annotation",
            "name": "object_detection",
            "description": "Draw boxes around objects in the image",
            "tools": ["bbox", "polygon"],
            "labels": [
                {"name": "person", "color": "#FF0000", "key_value": "1"},
                {"name": "animal", "color": "#00FF00", "key_value": "2"},
                {"name": "vehicle", "color": "#0000FF", "key_value": "3"}
            ],
            "zoom_enabled": True,
            "pan_enabled": True
        }
    ]

    config_file = create_test_config(
        test_dir,
        annotation_schemes,
        data_files=[data_file],
        item_properties={"id_key": "id", "text_key": "image_url"},
        **kwargs
    )

    return config_file, data_file


def create_segmentation_annotation_config(test_dir: str, **kwargs) -> Tuple[str, str]:
    """
    Create a test configuration with segmentation mask annotation support.

    This config includes brush, eraser, and fill tools for pixel-level mask annotation.

    Args:
        test_dir: Directory to create the config in
        **kwargs: Additional config options

    Returns:
        Tuple of (config_file_path, data_file_path)
    """
    # Create test data with image URLs
    test_data = [
        {"id": "seg_001", "image": "https://picsum.photos/id/1011/400/300"},
        {"id": "seg_002", "image": "https://picsum.photos/id/1025/400/300"},
    ]

    data_file = create_test_data_file(test_dir, test_data, filename="segmentation_data.jsonl")

    # Create segmentation annotation scheme with brush/mask tools
    annotation_schemes = [
        {
            "annotation_type": "image_annotation",
            "name": "segmentation",
            "description": "Paint regions in the image using the brush tool",
            "source_field": "image",
            "tools": ["brush", "eraser", "fill", "bbox"],
            "labels": [
                {"name": "foreground", "color": "#FF6B6B", "key_value": "1"},
                {"name": "background", "color": "#4ECDC4", "key_value": "2"},
            ],
            "zoom_enabled": True,
            "pan_enabled": True,
            "brush_size": 20,
            "eraser_size": 20,
            "mask_opacity": 0.5
        }
    ]

    config_file = create_test_config(
        test_dir,
        annotation_schemes,
        data_files=[data_file],
        item_properties={"id_key": "id", "text_key": "image"},
        **kwargs
    )

    return config_file, data_file


def create_multiselect_annotation_config(test_dir: str, num_items: int = 3, **kwargs) -> Tuple[str, str]:
    """
    Create a test configuration with multiselect/checkbox annotation support.

    Args:
        test_dir: Directory to create the config in
        num_items: Number of test items to create
        **kwargs: Additional config options

    Returns:
        Tuple of (config_file_path, data_file_path)
    """
    # Create test data with multiple items
    test_data = [
        {"id": f"item_{i+1}", "text": f"This is test item {i+1} with some content to annotate."}
        for i in range(num_items)
    ]

    data_file = create_test_data_file(test_dir, test_data)

    # Create multiselect annotation scheme (checkboxes)
    annotation_schemes = [
        {
            "name": "favorite_color",
            "annotation_type": "multiselect",
            "labels": ["red", "blue", "green", "yellow"],
            "description": "Select all colors that apply to this item"
        }
    ]

    config_file = create_test_config(
        test_dir,
        annotation_schemes,
        data_files=[data_file],
        **kwargs
    )

    return config_file, data_file


def create_audio_annotation_config(test_dir: str, **kwargs) -> Tuple[str, str]:
    """
    Create a test configuration with audio annotation support.

    Args:
        test_dir: Directory to create the config in
        **kwargs: Additional config options
            - use_local_audio: If True (default), use local test audio file served by Flask.
                              If False, use external SoundHelix URLs (slower, requires internet).

    Returns:
        Tuple of (config_file_path, data_file_path)
    """
    # Use local test audio by default for faster tests
    # The Flask test server serves files from /test-audio/ route
    use_local_audio = kwargs.pop('use_local_audio', True)

    if use_local_audio:
        # Use local test audio file (served by Flask test server at /test-audio/)
        # This is much faster than downloading from external URLs
        test_data = [
            {"id": "audio_001", "audio_url": "/test-audio/test_audio_short.mp3"},
            {"id": "audio_002", "audio_url": "/test-audio/test_audio_short.mp3"}
        ]
    else:
        # Use external URLs (slower, requires internet)
        test_data = [
            {"id": "audio_001", "audio_url": "https://www.soundhelix.com/examples/mp3/SoundHelix-Song-1.mp3"},
            {"id": "audio_002", "audio_url": "https://www.soundhelix.com/examples/mp3/SoundHelix-Song-2.mp3"}
        ]

    data_file = create_test_data_file(test_dir, test_data, filename="audio_data.jsonl")

    # Create audio annotation scheme
    annotation_schemes = [
        {
            "annotation_type": "audio_annotation",
            "name": "audio_segmentation",
            "description": "Segment the audio by content type",
            "mode": "label",
            "labels": [
                {"name": "speech", "color": "#4ECDC4", "key_value": "1"},
                {"name": "music", "color": "#FF6B6B", "key_value": "2"},
                {"name": "silence", "color": "#95A5A6", "key_value": "3"}
            ],
            "zoom_enabled": True,
            "playback_rate_control": True
        }
    ]

    config_file = create_test_config(
        test_dir,
        annotation_schemes,
        data_files=[data_file],
        item_properties={"id_key": "id", "text_key": "audio_url"},
        **kwargs
    )

    return config_file, data_file


def create_video_annotation_config(test_dir: str, **kwargs) -> Tuple[str, str]:
    """
    Create a test configuration with video (temporal segment) annotation support.

    Mirrors create_audio_annotation_config. The Flask test server serves the
    local test clip from the /test-video/ route (see FlaskTestServer).

    Args:
        test_dir: Directory to create the config in
        **kwargs: Additional config options
            - use_local_video: If True (default), use the local test clip.
            - with_prompt: If True, add a real transcript/prompt to the item text
                           (text_key stays audio/video url unless prompt_as_text set).

    Returns:
        Tuple of (config_file_path, data_file_path)
    """
    use_local_video = kwargs.pop('use_local_video', True)

    if use_local_video:
        # WebM (VP9/Opus): plays in Playwright's bundled Chromium, which lacks H.264.
        video_url = "/test-video/test_video_6s.webm"
    else:
        video_url = "https://www.w3schools.com/html/mov_bbb.mp4"

    test_data = [
        {"id": "video_001", "video_url": video_url},
        {"id": "video_002", "video_url": video_url},
        {"id": "video_003", "video_url": video_url},
    ]

    data_file = create_test_data_file(test_dir, test_data, filename="video_data.jsonl")

    annotation_schemes = [
        {
            "annotation_type": "video_annotation",
            "name": "video_segmentation",
            "description": "Segment the video by content type",
            "mode": "segment",
            "labels": [
                {"name": "intro", "color": "#4ECDC4", "key_value": "1"},
                {"name": "main", "color": "#FF6B6B", "key_value": "2"},
                {"name": "outro", "color": "#95A5A6", "key_value": "3"},
            ],
            "timeline_height": 70,
            "overview_height": 40,
            "zoom_enabled": True,
            "playback_rate_control": True,
        }
    ]

    config_file = create_test_config(
        test_dir,
        annotation_schemes,
        data_files=[data_file],
        item_properties={"id_key": "id", "text_key": "video_url"},
        **kwargs
    )

    return config_file, data_file


# ==================== Selenium Wait Helpers ====================

def wait_for_audio_ready(driver, timeout: int = 10) -> bool:
    """
    Wait for AudioAnnotationManager to be fully initialized.

    Args:
        driver: Selenium WebDriver instance
        timeout: Maximum time to wait in seconds

    Returns:
        True if audio manager is ready, False if timeout
    """
    import time
    end_time = time.time() + timeout
    while time.time() < end_time:
        ready = driver.execute_script("""
            var container = document.querySelector('.audio-annotation-container');
            if (!container || !container.audioAnnotationManager) return false;
            var manager = container.audioAnnotationManager;
            return manager.isReady === true && manager.peaks !== null;
        """)
        if ready:
            return True
        time.sleep(0.5)
    return False


def wait_for_span_manager_ready(driver, timeout: int = 10) -> bool:
    """
    Wait for SpanManager to be initialized.

    Args:
        driver: Selenium WebDriver instance
        timeout: Maximum time to wait in seconds

    Returns:
        True if span manager is ready, False if timeout
    """
    import time
    end_time = time.time() + timeout
    while time.time() < end_time:
        ready = driver.execute_script("""
            return window.spanManager && window.spanManager.isInitialized === true;
        """)
        if ready:
            return True
        time.sleep(0.5)
    return False


def wait_for_annotation_inputs(driver, timeout: int = 10) -> bool:
    """
    Wait for annotation inputs (checkboxes, radios, or text inputs) to appear.

    Args:
        driver: Selenium WebDriver instance
        timeout: Maximum time to wait in seconds

    Returns:
        True if inputs found, False if timeout
    """
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC

    try:
        WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located((
                By.CSS_SELECTOR,
                "input[type='checkbox'], input[type='radio'], textarea, input.annotation-input"
            ))
        )
        return True
    except Exception:
        return False


def wait_for_page_load(driver, timeout: int = 10) -> bool:
    """
    Wait for page to be fully loaded (document.readyState == 'complete').

    Args:
        driver: Selenium WebDriver instance
        timeout: Maximum time to wait in seconds

    Returns:
        True if page loaded, False if timeout
    """
    import time
    end_time = time.time() + timeout
    while time.time() < end_time:
        state = driver.execute_script("return document.readyState")
        if state == "complete":
            return True
        time.sleep(0.2)
    return False

def issue_account(username, password):
    """Create an account whose name the config gives a role, as an admin would.

    A name in ``rbac.user_role_assignments``, ``adjudication.adjudicator_users``
    or a permissioned ``user_roles`` entry cannot be self-registered: whoever
    registered it first got the role. In a study the administrator issues it
    with ``POST /admin/create_reset_token``; a test running the server in
    process does the same directly. Does nothing for any other name, so a
    test's register-then-sign-in helper can call it for every user.

    Returns True when the name is reserved (the account now exists).
    """
    from potato.authentication import UserAuthenticator
    from potato.server_utils.rbac import is_reserved_username
    if not is_reserved_username(username):
        return False
    authenticator = UserAuthenticator.get_instance()
    if not authenticator.is_valid_username(username):
        authenticator.add_user(username, password)
    return True


def signed_in_session(base_url, username="media_viewer", password="pw"):
    """A requests.Session signed in as an ordinary participant.

    Study media (/media/*, tiles, IIIF, point clouds), the study's schemes and
    the QDA routes answer only a signed-in session, so a test that fetches
    them as a client would needs one.
    """
    import requests
    s = requests.Session()
    s.post(f"{base_url}/register", data={"email": username, "pass": password}, timeout=10)
    s.post(f"{base_url}/auth", data={"email": username, "pass": password}, timeout=10)
    return s
