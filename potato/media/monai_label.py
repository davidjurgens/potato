"""
MONAI Label as a starting point for volume_annotation.

A scheme can start each item from a model on a MONAI Label server instead
of from a file the item names::

    monai_label:
      servers:
        local: {url: "http://127.0.0.1:8000", token_env: MONAI_LABEL_TOKEN}

    annotation_schemes:
      - annotation_type: volume_annotation
        prefill_model: {server: local, model: segmentation_spleen}

When an annotator opens an item with no answer yet, Potato sends the volume
(canonical NIfTI with a fresh header, as the 3D view gets it) to
``POST /infer/<model>?output=image``, reads the label map it returns, and
lays it on the item like ``prefill_labelmap_field``: each scheme label takes
the model's value for the label of the same name (from ``GET /info/``), or
its own ``value`` when the model has no such name. A label map on another
grid is refused, as for a file. The result is kept per item and model, so
the model runs once per item.

MONAI Label's own documentation says to run it on a trusted network only:
the server has no authentication of its own beyond an optional token. Name
only servers on the same machine or network as Potato.
"""

from __future__ import annotations

import io
import os
import threading
from collections import OrderedDict
from typing import Any, Dict, Optional, Tuple

TIMEOUT = 300
_cache: "OrderedDict[Tuple[str, str, str], Tuple[Any, Dict[str, int]]]" = OrderedDict()
_lock = threading.Lock()


class MonaiLabelError(Exception):
    pass


def _server(config: Dict[str, Any], name: str) -> Dict[str, str]:
    block = ((config or {}).get("monai_label") or {}).get("servers") or {}
    item = block.get(name) if isinstance(block, dict) else None
    if not isinstance(item, dict) or not str(item.get("url", "")).startswith(("http://", "https://")):
        raise MonaiLabelError(f"no MONAI Label server '{name}' in the config (monai_label.servers)")
    token = os.environ.get(str(item.get("token_env"))) if item.get("token_env") else ""
    return {"url": str(item["url"]).rstrip("/"), "token": token or ""}


def _headers(server):
    return {"Authorization": f"Bearer {server['token']}"} if server["token"] else {}


def model_labels(config, server_name: str, model: str, session=None) -> Dict[str, int]:
    """``{label name: value}`` the model declares in ``GET /info/``."""
    import requests
    server = _server(config, server_name)
    session = session or requests.Session()
    try:
        r = session.get(f"{server['url']}/info/", headers=_headers(server), timeout=30,
                        allow_redirects=False)
    except requests.RequestException as exc:
        raise MonaiLabelError(f"could not reach MONAI Label: {type(exc).__name__}") from None
    if not 200 <= r.status_code < 300:
        raise MonaiLabelError(f"MONAI Label answered HTTP {r.status_code} for /info/")
    models = (r.json() or {}).get("models") or {}
    if model not in models:
        raise MonaiLabelError(f"MONAI Label has no model '{model}' (it has "
                              f"{', '.join(sorted(models)) or 'none'})")
    labels = models[model].get("labels") or {}
    if isinstance(labels, list):                 # some apps list names, numbered from 1
        labels = {name: n for n, name in enumerate(labels, start=1)}
    return {str(k): int(v) for k, v in labels.items()}


def infer(config, server_name: str, model: str, volume, cache_key: str, session=None):
    """``(label volume, {name: value})`` for ``volume`` from the model."""
    import requests
    from potato.media.volumes import VolumeError, _canonical, engine_nifti
    key = (server_name, model, cache_key)
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    server = _server(config, server_name)
    labels = model_labels(config, server_name, model, session)
    session = session or requests.Session()
    try:
        r = session.post(f"{server['url']}/infer/{model}", params={"output": "image"},
                         files={"file": ("volume.nii.gz", engine_nifti(volume),
                                         "application/octet-stream")},
                         headers=_headers(server), timeout=TIMEOUT, allow_redirects=False)
    except requests.RequestException as exc:
        raise MonaiLabelError(f"could not reach MONAI Label: {type(exc).__name__}") from None
    except VolumeError as exc:
        raise MonaiLabelError(str(exc)) from None
    if not 200 <= r.status_code < 300:
        raise MonaiLabelError(f"MONAI Label answered HTTP {r.status_code} for /infer/{model}")
    import gzip
    import nibabel as nib
    raw = r.content
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    try:
        image = nib.Nifti1Image.from_bytes(raw)
    except Exception:  # noqa: BLE001 - not a NIfTI
        # nibabel's reason goes to the log; the page gets the fixed sentence.
        import logging
        logging.getLogger(__name__).warning("MONAI Label's answer is not a NIfTI", exc_info=True)
        raise MonaiLabelError("MONAI Label's answer is not a NIfTI label map") from None
    import numpy as np
    image = nib.Nifti1Image(np.asanyarray(image.dataobj).astype(np.float32), image.affine)
    result = (_canonical(image, "nifti"), labels)
    with _lock:
        _cache[key] = result
        while len(_cache) > 8:
            _cache.popitem(last=False)
    return result


def scheme_values(scheme: Dict[str, Any], model_values: Dict[str, int]) -> Dict[str, int]:
    """Each scheme label's value in the model's label map: the model's value
    for the same name (case-insensitive), else the label's own value."""
    from potato.server_utils.schemas.volume_annotation import label_values
    own = label_values(scheme)
    by_name = {name.lower(): value for name, value in model_values.items()}
    return {name: by_name.get(name.lower(), value) for name, value in own.items()}
