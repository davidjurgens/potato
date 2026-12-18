"""
``GET /media/proxy/<path>`` — serve a browser-displayable rendering of a file
the browser cannot display.

Registered from ``configure_routes()`` (invariant 4: a bare ``@app.route``
decorator 404s under ``potato start``).

The route is deliberately thin. It resolves the path against the media
directory with the same traversal guard ``serve_media`` uses, decides whether a
transcode is needed, and serves from cache. All the format knowledge lives in
:mod:`potato.media.images` and :mod:`potato.media.video`.

Errors are returned as JSON with the actionable message from the transcoder —
"install pillow-heif", or the ffmpeg command to run — rather than a 500. A
broken image icon with a stack trace in the log is precisely the failure this
package exists to replace.
"""

from __future__ import annotations

import json
import logging
import math
import os
from pathlib import Path

logger = logging.getLogger(__name__)

#: Query parameters that change the rendering, and so the cache key.
WINDOW_PARAMS = ("window_min", "window_max", "gamma", "page")

#: The live config, captured at registration time.
#:
#: NOT re-imported per request. `from potato.routes import config` inside a
#: handler looks harmless, but under `python potato/flask_server.py` the routes
#: module is already loaded under a DIFFERENT name, so the import re-executes
#: it and its module-level @app.route decorators fire again against the running
#: app -- every media request then died with "View function mapping is
#: overwriting an existing endpoint function: home". Same __main__-vs-package
#: split that has bitten module-level state before.
_registered_config: dict = {}



from potato.server_utils.public_errors import public_error as _public_error  # noqa: E402
from potato.server_utils.public_errors import user_message as _user_message  # noqa: E402


def _config() -> dict:
    return _registered_config


def _resolve_media_path(config, filepath: str):
    """
    Resolve a request path inside the media directory.

    Delegates to :func:`potato.media.paths.resolve_media_path` so this route,
    ``routes.serve_media`` and the critique service share one traversal guard.
    This route hands the result to a decoder, so it must not be the one place
    the check is subtly weaker.
    """
    from potato.media.paths import resolve_media_path

    return resolve_media_path(config, filepath, context="Media proxy")


def _float_arg(args, name):
    raw = args.get(name)
    if raw in (None, ""):
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def media_proxy(filepath: str):
    """Serve a transcoded rendering of ``filepath``, caching the result."""
    from flask import jsonify, request, send_file

    from potato.media.cache import get_media_cache
    from potato.media.images import (IMAGE_PASSTHROUGH, ImageTranscodeError,
                                     TRANSCODE_IMAGE_EXTENSIONS,
                                     transcode_image)
    from potato.media.video import (TRANSCODE_VIDEO_EXTENSIONS,
                                    VIDEO_PASSTHROUGH, VideoTranscodeError,
                                    transcode_video)

    media_dir, resolved = _resolve_media_path(_config(), filepath)
    if resolved is None:
        return jsonify({"error": "forbidden"}), 403
    # A listening test's stimuli are heard only through their opaque slot
    # URLs, as on /media/<path>; by its real path here a participant could
    # fetch a blinded stimulus and match it by hash.
    from potato.listening.blind import is_protected_media
    if is_protected_media(_config(), resolved):
        return jsonify({"error": f"{Path(filepath).name} not found"}), 404
    if not os.path.isfile(resolved):
        return jsonify({"error": f"{Path(filepath).name} not found"}), 404

    source = Path(resolved)
    suffix = source.suffix.lower()

    # Nothing to do: hand it straight back rather than re-encoding a JPEG.
    # Deliberately no max-age here, unlike the transcoded branches below: this
    # is the user's own file at a stable path, and a researcher who swaps it
    # mid-study should see the new one. Flask still sends Last-Modified/ETag, so
    # a prefetched copy revalidates with a 304 instead of re-downloading.
    if suffix in IMAGE_PASSTHROUGH or suffix in VIDEO_PASSTHROUGH:
        response = send_file(resolved)
        # Same rule as routes.serve_media: media is project data, possibly
        # from someone else's export, so an SVG opened directly must not run
        # script as this site. An <img> of it is unaffected.
        response.headers["X-Content-Type-Options"] = "nosniff"
        if suffix in (".svg", ".svgz"):
            response.headers["Content-Security-Policy"] = "sandbox"
        return response

    output_dir = _config().get("output_annotation_dir") or _config().get(
        "task_dir", ".")
    cache = get_media_cache(str(output_dir))
    cache.ensure_dir()

    if suffix in TRANSCODE_IMAGE_EXTENSIONS:
        params = {
            "page": int(_float_arg(request.args, "page") or 0),
            "window_min": _float_arg(request.args, "window_min"),
            "window_max": _float_arg(request.args, "window_max"),
            "gamma": _float_arg(request.args, "gamma") or 1.0,
        }
        target = cache.path_for(source, ".webp", **params)
        with cache.lock_for(target):
            if not target.exists():
                try:
                    transcode_image(str(source), str(target), **params)
                except ImageTranscodeError as exc:
                    # 415: the file is fine, we cannot render it. A 500 would
                    # suggest a bug and hide the actionable message.
                    return jsonify({"error": _public_error(exc)}), 415
                cache.prune()
        response = send_file(str(target), mimetype="image/webp")
        # Derived from an immutable (path, size, mtime, params) cache key, same
        # as the deep-zoom tiles below, so it can be cached hard. Without this a
        # prefetched image is re-validated on every Next click.
        response.headers["Cache-Control"] = "public, max-age=604800"
        return response

    if suffix in TRANSCODE_VIDEO_EXTENSIONS:
        target = cache.path_for(source, ".webm")
        with cache.lock_for(target):
            if not target.exists():
                try:
                    transcode_video(str(source), str(target))
                except VideoTranscodeError as exc:
                    return jsonify({"error": _public_error(exc)}), 415
                cache.prune()
        response = send_file(str(target), mimetype="video/webm")
        # Immutable cache key, as above.
        response.headers["Cache-Control"] = "public, max-age=604800"
        return response

    return jsonify({
        "error": f"{suffix or 'This file'} is not a media format Potato knows "
                 f"how to convert. Supported: "
                 f"{', '.join(sorted(TRANSCODE_IMAGE_EXTENSIONS))} and "
                 f"{', '.join(sorted(TRANSCODE_VIDEO_EXTENSIONS))}."
    }), 415


def media_info(filepath: str):
    """
    Describe a source without rendering it.

    The windowing sliders need the real value range before the first render, so
    that a 16-bit scan opens with sensible bounds instead of 0-65535.
    """
    from flask import jsonify

    from potato.media.images import ImageTranscodeError, describe_image
    from potato.media.video import probe_video

    _media_dir, resolved = _resolve_media_path(_config(), filepath)
    if resolved is None:
        return jsonify({"error": "forbidden"}), 403
    if not os.path.isfile(resolved):
        return jsonify({"error": f"{Path(filepath).name} not found"}), 404

    suffix = Path(resolved).suffix.lower()
    from potato.media.video import TRANSCODE_VIDEO_EXTENSIONS, VIDEO_PASSTHROUGH

    if suffix in TRANSCODE_VIDEO_EXTENSIONS or suffix in VIDEO_PASSTHROUGH:
        return jsonify({"kind": "video", **probe_video(resolved)})

    try:
        return jsonify({"kind": "image", **describe_image(resolved)})
    except ImageTranscodeError as exc:
        return jsonify({"error": _public_error(exc)}), 415


def _tile_spec(filepath: str, args):
    """
    ``(resolved_path, spec, settings, page, None)`` or ``(..., error_response)``.

    Shared by all four tile routes so the descriptor and the tiles are computed
    from the same arithmetic. A descriptor that disagreed with the tiles by one
    pixel renders correctly until the last column and then 404s across it.
    """
    from flask import jsonify

    from potato.media.tiles import DEFAULT_MAX_PIXELS, TileError, describe

    _media_dir, resolved = _resolve_media_path(_config(), filepath)
    if resolved is None:
        return None, None, None, 0, (jsonify({"error": "forbidden"}), 403)
    if not os.path.isfile(resolved):
        return None, None, None, 0, (
            jsonify({"error": f"{Path(filepath).name} not found"}), 404)

    def _int(name, default):
        try:
            return int(args.get(name) or default)
        except (TypeError, ValueError):
            return default

    settings = {
        "tile_size": _int("tile_size", 254),
        "overlap": _int("overlap", 1),
        "max_pixels": _int("max_pixels", DEFAULT_MAX_PIXELS),
    }
    page = _int("page", 0)
    from potato.media import slides
    try:
        if slides.is_slide(resolved):
            # A whole-slide image is read from its own pyramid, a tile at a
            # time (potato/media/slides.py); the flat-image path would decode
            # the full-resolution level.
            spec = slides.describe_slide(resolved, tile_size=settings["tile_size"],
                                         overlap=settings["overlap"])
        else:
            spec = describe(resolved, tile_size=settings["tile_size"],
                            overlap=settings["overlap"], page=page)
    except TileError as exc:
        # 415, not 500: the request is well formed and the *source* cannot be
        # tiled, and the message names what to do about it.
        return None, None, None, 0, (jsonify({"error": _public_error(exc)}), 415)
    return resolved, spec, settings, page, None


def tile_descriptor(filepath: str):
    """The DZI descriptor, plus the same geometry as JSON for the client."""
    from flask import Response, jsonify, request

    resolved, spec, _settings, _page, error = _tile_spec(filepath, request.args)
    if error is not None:
        return error

    if (request.args.get("format") or "dzi").lower() == "json":
        payload = spec.to_json()
        from potato.media import slides
        if slides.is_slide(resolved):
            # The scale, so a viewer can show it and measurements can be
            # converted to microns.
            payload["slide"] = slides.slide_metadata(resolved)
        return jsonify(payload)
    return Response(spec.dzi(), mimetype="application/xml")


def tile_image(filepath: str, level: int, column: int, row: int):
    """
    One tile. Builds its whole level on first touch — see potato/media/tiles.py.

    The first request into a level is slow and the rest are not, which is the
    intended shape: zooming in costs one decode, panning around costs nothing.
    """
    from flask import jsonify, request, send_file

    from potato.media.cache import get_media_cache
    from potato.media.tiles import TileError, tile_file

    resolved, spec, settings, page, error = _tile_spec(filepath, request.args)
    if error is not None:
        return error

    cache = get_media_cache(_config().get("output_annotation_dir"))
    from potato.media import slides
    try:
        if slides.is_slide(resolved):
            path = slides.slide_tile(cache.ensure_dir(), Path(resolved), spec,
                                     int(level), int(column), int(row))
        else:
            path = tile_file(cache.ensure_dir(), Path(resolved), spec, int(level),
                             int(column), int(row), page=page,
                             max_pixels=settings["max_pixels"])
    except TileError as exc:
        return jsonify({"error": _public_error(exc)}), 415

    response = send_file(str(path))
    # A tile is derived from an immutable (path, size, mtime) key, so it can be
    # cached hard. Deep zoom fetches dozens per pan and re-validating each one
    # would put the network back in the interaction it exists to remove.
    response.headers["Cache-Control"] = "public, max-age=604800"
    return response


def iiif_info(filepath: str):
    """IIIF Image API 3.0 ``info.json`` over the same pyramid."""
    from flask import jsonify, request

    _resolved, spec, _settings, _page, error = _tile_spec(filepath, request.args)
    if error is not None:
        return error

    base = request.url_root.rstrip("/") + "/media/iiif"
    response = jsonify(spec.iiif_info(filepath, base))
    # The IIIF spec asks for this so a viewer on another origin can read it.
    response.headers["Access-Control-Allow-Origin"] = "*"
    return response


def iiif_image(filepath: str, region: str, size: str, rotation: str,
               quality_format: str):
    """A IIIF ``{region}/{size}/{rotation}/{quality}.{format}`` request."""
    from flask import Response, jsonify, request

    from potato.media.cache import get_media_cache
    from potato.media.tiles import TileError, iiif_region

    resolved, spec, settings, page, error = _tile_spec(filepath, request.args)
    if error is not None:
        return error

    quality, _dot, fmt = quality_format.partition(".")
    fmt = (fmt or "jpg").lower()
    if fmt not in ("jpg", "jpeg", "png"):
        return jsonify({"error": f"'{fmt}' is not a supported IIIF format; "
                                 f"use jpg or png."}), 400

    cache = get_media_cache(_config().get("output_annotation_dir"))
    try:
        payload, mimetype = iiif_region(
            cache.ensure_dir(), Path(resolved), spec, region, size, rotation,
            quality or "default", "png" if fmt == "png" else "jpg", page=page,
            max_pixels=settings["max_pixels"])
    except TileError as exc:
        return jsonify({"error": _public_error(exc)}), 415

    response = Response(payload, mimetype=mimetype)
    response.headers["Cache-Control"] = "public, max-age=604800"
    response.headers["Access-Control-Allow-Origin"] = "*"
    return response


def serve_model_file(filepath: str):
    """
    Serve a downloaded segmentation model or the ONNX runtime.

    These live in ``potato/models/``, NOT in the static tree, because they are
    a per-install download rather than package source — gitignored, 45 MB for
    the weights and 13.5 MB for the runtime. Serving them from ``/models``
    keeps that distinction visible: a 404 here means "nobody ran
    download-models", which is a different problem from a missing asset.
    """
    from flask import jsonify, send_from_directory

    from potato.models_cli import DEFAULT_MODEL_DIR

    root = os.path.realpath(str(DEFAULT_MODEL_DIR))
    requested = os.path.realpath(os.path.join(root, filepath))
    # Same traversal guard as the media routes: this path comes from a config
    # value that an admin controls, but it still reaches the filesystem.
    if not requested.startswith(root + os.sep):
        return jsonify({"error": "forbidden"}), 403
    if not os.path.isfile(requested):
        return jsonify({
            "error": f"{filepath} is not installed. An administrator can add "
                     f"it with:  potato download-models"
        }), 404

    response = send_from_directory(root, filepath)
    # Weights are content-addressed by their pinned checksum and never change
    # in place, so a long cache is safe and saves a 28 MB re-fetch per item.
    response.headers["Cache-Control"] = "public, max-age=604800"
    return response


#: Part of the point-cloud cache key. Bumped when the reader starts serving
#: positions relative to an origin, so a cache built before that is not served
#: with its float32-rounded map coordinates.
POINT_CLOUD_FRAME = 2


def point_cloud(filepath: str):
    """
    Serve a point cloud as the PNT1 buffer the 3D viewer fetches.

    Converted and cached exactly like a transcoded image, for the same reason:
    parsing PCD/PLY/LAS in JavaScript would mean four parsers, and re-parsing a
    two-million-point scan on every page load.

    ``max_points`` is part of the cache key, so lowering it for a slow machine
    does not serve the previous decimation from cache.

    With ``?lod=1`` the same path serves an octree instead: the bare request
    returns the manifest, and ``?lod=1&node=r03`` returns one node's points.
    See :mod:`potato.media.octree`.
    """
    from flask import jsonify, request, send_file

    from potato.media.cache import get_media_cache
    from potato.media.pointcloud import (DEFAULT_MAX_POINTS, PointCloudError,
                                         read_point_cloud, to_wire)

    _media_dir, resolved = _resolve_media_path(_config(), filepath)
    if resolved is None:
        return jsonify({"error": "forbidden"}), 403
    if not os.path.isfile(resolved):
        return jsonify({"error": f"{Path(filepath).name} not found"}), 404

    if request.args.get("lod") in ("1", "true", "yes"):
        return _point_cloud_lod(Path(resolved), request)

    raw_max = _float_arg(request.args, "max_points")
    max_points = int(raw_max) if raw_max and raw_max > 0 else DEFAULT_MAX_POINTS

    output_dir = _config().get("output_annotation_dir") or _config().get(
        "task_dir", ".")
    cache = get_media_cache(str(output_dir))
    cache.ensure_dir()

    source = Path(resolved)
    target = cache.path_for(source, ".pnt", max_points=max_points,
                            frame=POINT_CLOUD_FRAME)
    with cache.lock_for(target):
        if not target.exists():
            try:
                cloud = read_point_cloud(str(source), max_points=max_points)
            except PointCloudError as exc:
                # 415, not 500: the file is fine, we cannot read it, and the
                # message names the conversion command to run.
                return jsonify({"error": _public_error(exc)}), 415
            target.write_bytes(to_wire(cloud))
            cache.prune()

    response = send_file(str(target), mimetype="application/octet-stream")
    return response


def depth_map(filepath: str):
    """
    ``GET /media/depth/<path>`` — a depth map, in whichever form is asked for.

    Four representations of the same file, because they answer different
    questions and none of them substitutes for another:

    - no flag: a **colourised PNG**, so the browser has something to show;
    - ``?info=1``: the real value range, needed to set the window before the
      first render — a 16-bit depth map opened blind renders as a black
      rectangle;
    - ``?raw=1``: the **float metres**, because a colourmap is not injective at
      8 bits and the cursor readout cannot be recovered from the picture;
    - ``?pointcloud=1&fx=..``: the same data **unprojected**, so a depth item
      is annotatable in the 3D viewer rather than only lookable-at.
    """
    from flask import Response, jsonify, request, send_file

    from potato.media.cache import get_media_cache
    from potato.media.depth import (COLORMAPS, DEFAULT_COLORMAP, DepthError,
                                    describe, read_depth, to_png, to_wire)

    _media_dir, resolved = _resolve_media_path(_config(), filepath)
    if resolved is None:
        return jsonify({"error": "forbidden"}), 403
    if not os.path.isfile(resolved):
        return jsonify({"error": f"{Path(filepath).name} not found"}), 404

    source = Path(resolved)
    scale = _float_arg(request.args, "scale")
    try:
        depth = read_depth(str(source), scale=scale)
    except DepthError as exc:
        # 415, not 500: the file is fine and we cannot read it. The message
        # names the dependency or the conversion command.
        return jsonify({"error": _public_error(exc)}), 415

    if request.args.get("info") in ("1", "true", "yes"):
        return jsonify({"kind": "depth", **describe(depth)})

    if request.args.get("raw") in ("1", "true", "yes"):
        return Response(to_wire(depth), mimetype="application/octet-stream")

    if request.args.get("pointcloud") in ("1", "true", "yes"):
        return _depth_pointcloud(depth, request)

    colormap = request.args.get("colormap") or DEFAULT_COLORMAP
    if colormap not in COLORMAPS:
        return jsonify({
            "error": f"'{colormap}' is not a colormap. Available: "
                     f"{', '.join(sorted(COLORMAPS))}."}), 400

    window_min = _float_arg(request.args, "window_min")
    window_max = _float_arg(request.args, "window_max")
    window = ((window_min, window_max)
              if window_min is not None and window_max is not None else None)
    invert = request.args.get("invert") in ("1", "true", "yes")

    output_dir = _config().get("output_annotation_dir") or _config().get(
        "task_dir", ".")
    cache = get_media_cache(str(output_dir))
    cache.ensure_dir()
    target = cache.path_for(source, ".depth.png", scale=scale,
                            colormap=colormap, invert=invert,
                            window_min=window_min, window_max=window_max)
    with cache.lock_for(target):
        if not target.exists():
            try:
                target.write_bytes(to_png(depth, window, colormap,
                                          invert=invert))
            except DepthError as exc:
                return jsonify({"error": _public_error(exc)}), 415
            cache.prune()
    return send_file(str(target), mimetype="image/png")


def _depth_pointcloud(depth, request):
    """Unproject a depth map with intrinsics supplied by the caller."""
    from flask import Response, jsonify

    from potato.media.depth import DepthError, unproject
    from potato.media.pointcloud import to_wire as cloud_to_wire

    needed = ("fx", "fy", "cx", "cy")
    values = [_float_arg(request.args, name) for name in needed]
    if any(v is None for v in values):
        missing = [n for n, v in zip(needed, values) if v is None]
        return jsonify({
            "error": f"unprojecting a depth map needs camera intrinsics; "
                     f"missing {', '.join(missing)}. They come from the item's "
                     f"calibration field."}), 400

    frame = request.args.get("frame") or "z_up"
    if frame not in ("z_up", "camera"):
        return jsonify({"error": f"'{frame}' is not a frame; use z_up or "
                                 f"camera."}), 400

    stride = _float_arg(request.args, "stride")
    max_points = _float_arg(request.args, "max_points")
    try:
        cloud = unproject(
            depth, values,
            stride=int(stride) if stride and stride > 0 else 1,
            max_points=int(max_points) if max_points and max_points > 0
            else 500_000,
            frame=frame)
    except DepthError as exc:
        return jsonify({"error": _public_error(exc)}), 400

    return Response(cloud_to_wire(cloud, extra={"from_depth": True}),
                    mimetype="application/octet-stream")


def _point_cloud_lod(source: Path, request):
    """
    Serve the octree manifest, or one node of it.

    The octree is built from the **undecimated** cloud — its whole purpose is
    the density decimation throws away — and cached as one OCT1 file. Building
    is the expensive step and happens once per (file, parameters).

    A node request re-reads the manifest to find its byte range. That is one
    small read per node fetch rather than holding a parsed manifest in a
    process-global cache, which would be a second cache to invalidate and would
    not survive the multi-worker deployments Potato supports.
    """
    from flask import Response, jsonify

    from potato.media.cache import get_media_cache
    from potato.media.octree import (DEFAULT_GRID, DEFAULT_MAX_LEVEL,
                                     DEFAULT_MIN_POINTS, build_octree,
                                     manifest_for_client, node_key_is_safe,
                                     read_manifest, read_node, to_octree_bytes)
    from potato.media.pointcloud import PointCloudError, read_point_cloud

    def _int_arg(name, default):
        raw = _float_arg(request.args, name)
        return int(raw) if raw and raw > 0 else default

    grid = min(128, _int_arg("grid", DEFAULT_GRID))
    max_level = min(12, _int_arg("max_level", DEFAULT_MAX_LEVEL))
    min_points = _int_arg("min_points", DEFAULT_MIN_POINTS)

    node_key = request.args.get("node") or ""
    if node_key and not node_key_is_safe(node_key):
        return jsonify({"error": f"'{node_key}' is not an octree node key"}), 400

    output_dir = _config().get("output_annotation_dir") or _config().get(
        "task_dir", ".")
    cache = get_media_cache(str(output_dir))
    cache.ensure_dir()

    target = cache.path_for(source, ".oct", grid=grid, max_level=max_level,
                            min_points=min_points, frame=POINT_CLOUD_FRAME)
    with cache.lock_for(target):
        if not target.exists():
            try:
                # max_points=0: no decimation. Decimating first and then
                # building an octree over the result would produce a structure
                # that promises detail it discarded before it started.
                cloud = read_point_cloud(str(source), max_points=0)
                tree = build_octree(cloud, grid=grid, max_level=max_level,
                                    min_points=min_points)
            except PointCloudError as exc:
                return jsonify({"error": _public_error(exc)}), 415
            target.write_bytes(to_octree_bytes(tree))
            cache.prune()

    try:
        if node_key:
            blob = read_node(target, node_key)
            return Response(blob, mimetype="application/octet-stream")
        return jsonify(manifest_for_client(read_manifest(target)))
    except PointCloudError as exc:
        return jsonify({"error": _public_error(exc)}), 404


def _volume_schema(name):
    """The volume_annotation scheme called ``name``, or None. A read-only
    ``volume`` display's viewer names its field as ``display:<key>``; its
    display options stand in for the scheme (display_tags, labels)."""
    for scheme in _config().get("annotation_schemes") or []:
        if isinstance(scheme, dict) and scheme.get("name") == name \
                and scheme.get("annotation_type") == "volume_annotation":
            return scheme
    from potato.server_utils.displays.volume_display import SCHEME_PREFIX, display_scheme
    if isinstance(name, str) and name.startswith(SCHEME_PREFIX):
        key = name[len(SCHEME_PREFIX):]
        for field in ((_config().get("instance_display") or {}).get("fields") or []):
            if isinstance(field, dict) and field.get("type") == "volume" \
                    and str(field.get("key")) == key:
                from potato.server_utils.displays.volume_display import VolumeDisplay
                return display_scheme(field, VolumeDisplay().get_display_options(field))
    return None


def _open_volume(filepath):
    """(volume, None) or (None, error response) for a media-relative path."""
    from flask import jsonify

    from potato.media.volumes import VolumeError, load_volume

    from potato.media import dicomweb
    if dicomweb.is_ref(filepath):
        # A series on a DICOMweb server (per-item access was checked by the
        # media gate, which refuses a series no item names).
        try:
            return load_volume(str(dicomweb.fetch_series(_config(), filepath))), None
        except dicomweb.DicomWebError as exc:
            return None, (jsonify({"error": _public_error(exc)}), 502)
        except VolumeError as exc:
            return None, (jsonify({"error": _public_error(exc)}), 415)
        except Exception:
            logger.exception("volume %s could not be read", filepath)
            return None, (jsonify({"error": "the series could not be read"}), 415)
    _media_dir, resolved = _resolve_media_path(_config(), filepath)
    if resolved is None:
        return None, (jsonify({"error": "forbidden"}), 403)
    if not os.path.exists(resolved):
        return None, (jsonify({"error": f"{Path(filepath).name} not found"}), 404)
    try:
        return load_volume(resolved), None
    except VolumeError as exc:
        return None, (jsonify({"error": _public_error(exc)}), 415)
    except Exception:
        # The readers turn what they expect into a VolumeError; anything else
        # is still the file's problem, not a reason for a bare 500.
        logger.exception("volume %s could not be read", filepath)
        return None, (jsonify({"error": f"{Path(filepath).name} could not be read"}), 415)


def volume(filepath: str):
    """
    ``GET /media/volume/<path>`` -- a NIfTI file or a DICOM series directory.

    - ``?info=1``: shape, voxel spacing, window presets, and the header tags
      the named schema (``?schema=``) shows. Tags are only ever those the
      schema's ``display_tags`` list, with identifying ones filtered unless
      ``allow_identifying_tags`` names them, so a request cannot ask for more.
    - ``?axis=axial|coronal|sagittal&index=N&wc=&ww=``: one slice as an 8-bit
      PNG after the window, in radiological orientation.
    - ``?format=nii``: the whole volume as .nii.gz in canonical order with a
      fresh header, for the 3D engine (``engine: niivue``).
    - ``?axis=&index=&raw=1``: the same slice's values, unwindowed, as
      little-endian int16 or float32 (``X-Volume-Dtype: i2|f4``), row by row.
    - ``?axis=oblique&center=i,j,k&tilt=a,b&offset=mm``: a plane at any
      angle (geometry in volumes.py, "oblique slices"), as a PNG or, with
      ``raw=1``, float32 values (NaN outside the volume).
    - ``&frame=t`` on any of these: that frame of a 4D volume (default 0).
    """
    from flask import Response, jsonify, request, session

    from potato.media.volumes import AXES, VolumeError, describe, render_png, windows

    # Slices are patient images and the description carries header tags:
    # signed-in users only, like the volume tools.
    if not session.get("username"):
        return jsonify({"error": "sign in first"}), 401
    vol, error = _open_volume(filepath)
    if error:
        return error
    if request.args.get("info") in ("1", "true", "yes"):
        scheme = _volume_schema(request.args.get("schema", "")) or {}
        return jsonify(describe(vol, scheme.get("display_tags") or (),
                                scheme.get("allow_identifying_tags") or ()))
    vol, error = _volume_frame(vol, request.args)
    if error:
        return error
    axis = request.args.get("axis", "axial")
    if axis == "oblique":
        return _oblique(vol, request.args)
    if axis not in AXES:
        return jsonify({"error": f"axis must be one of {', '.join(AXES)} or oblique"}), 400
    try:
        index = int(request.args.get("index", "0"))
    except ValueError:
        return jsonify({"error": "index must be an integer"}), 400
    if request.args.get("format") == "nii":
        from potato.media.volumes import engine_nifti
        try:
            payload = engine_nifti(vol)
        except VolumeError as exc:
            return jsonify({"error": _public_error(exc)}), 413
        response = Response(payload, mimetype="application/octet-stream")
        response.headers["Cache-Control"] = "private, max-age=3600"
        return response
    if request.args.get("raw") in ("1", "true", "yes"):
        from potato.media.volumes import raw_slice
        try:
            payload, dtype = raw_slice(vol, axis, index)
        except VolumeError as exc:
            return jsonify({"error": _public_error(exc)}), 400
        response = Response(payload, mimetype="application/octet-stream")
        response.headers["X-Volume-Dtype"] = dtype
        response.headers["Cache-Control"] = "private, max-age=3600"
        return response
    default = windows(vol)[0]
    center = _float_arg(request.args, "wc")
    width = _float_arg(request.args, "ww")
    try:
        png = render_png(vol, axis, index,
                         default["center"] if center is None else center,
                         default["width"] if width is None or width <= 0 else width)
    except VolumeError as exc:
        return jsonify({"error": _public_error(exc)}), 400
    response = Response(png, mimetype="image/png")
    response.headers["Cache-Control"] = "private, max-age=3600"
    return response


def _volume_frame(vol, args):
    """(frame ``?frame=`` of ``vol``, None) or (None, error response)."""
    from flask import jsonify

    from potato.media.volumes import VolumeError, frame_of
    raw = args.get("frame")
    if raw in (None, "", "0"):
        return vol, None
    try:
        return frame_of(vol, int(raw)), None
    except ValueError:
        return None, (jsonify({"error": "frame must be an integer"}), 400)
    except VolumeError as exc:
        return None, (jsonify({"error": _public_error(exc)}), 400)


def _numbers(text, count, name):
    values = [float(v) for v in str(text or "").split(",") if v.strip() != ""]
    if len(values) != count or not all(math.isfinite(v) for v in values):
        raise ValueError(f"{name} must be {count} comma-separated numbers")
    return values


def _oblique(vol, args):
    """An oblique plane (see ``volume``)."""
    from flask import Response, jsonify

    from potato.media.volumes import oblique_slice, render_plane_png, windows
    try:
        center = _numbers(args.get("center"), 3, "center")
        tilt = _numbers(args.get("tilt", "0,0"), 2, "tilt")
        offset = float(args.get("offset", 0) or 0)
        if not math.isfinite(offset) or any(abs(t) > 360 for t in tilt):
            raise ValueError("tilt and offset are out of range")
    except ValueError as exc:
        return jsonify({"error": _public_error(exc)}), 400
    plane = oblique_slice(vol, center, tilt[0], tilt[1], offset)
    if args.get("raw") in ("1", "true", "yes"):
        response = Response(plane.astype("<f4").tobytes(), mimetype="application/octet-stream")
        response.headers["X-Volume-Dtype"] = "f4"
        response.headers["X-Oblique-Size"] = str(plane.shape[0])
    else:
        default = windows(vol)[0]
        center_w = _float_arg(args, "wc")
        width_w = _float_arg(args, "ww")
        response = Response(render_plane_png(
            plane, default["center"] if center_w is None else center_w,
            default["width"] if width_w is None or width_w <= 0 else width_w), mimetype="image/png")
    response.headers["Cache-Control"] = "private, max-age=3600"
    return response


#: Upper bounds on what /media/volume-tools/interpolate will decode.
MAX_VOLUME_EDGE = 2048
MAX_INTERPOLATE_SLICES = 4096


def volume_interpolate():
    """
    ``POST /media/volume-tools/interpolate`` -- fill the slices between
    painted slices of one label (shape-based interpolation).

    Body: ``{"shape": [nI, nJ, nK], "slices": {"k": rle, ...}}``. Answers
    ``{"filled": {"k": rle}, "gaps": [...]}``: the new slices, and the
    painted pairs whose outlines did not overlap, with the slices left empty
    between them. Signed-in users only: it is computation on request.
    """
    from flask import jsonify, request, session

    from potato.media.volume_masks import (interpolate_slices, interpolation_gaps,
                                           rle_decode, rle_encode)

    if not session.get("username"):
        return jsonify({"error": "sign in first"}), 401
    body = request.get_json(silent=True) or {}
    try:
        ni, nj, nk = (int(n) for n in body.get("shape") or ())
        slices = body.get("slices") or {}
        if not (0 < ni <= MAX_VOLUME_EDGE and 0 < nj <= MAX_VOLUME_EDGE
                and 0 < nk <= MAX_VOLUME_EDGE) or len(slices) > MAX_INTERPOLATE_SLICES:
            raise ValueError("volume too large")
        decoded = {int(k): rle_decode(counts, (nj, ni)) for k, counts in slices.items()
                   if 0 <= int(k) < nk}
    except (TypeError, ValueError) as exc:
        return jsonify({"error": f"bad request: {_public_error(exc)}"}), 400
    filled = interpolate_slices(decoded)
    return jsonify({"filled": {str(k): rle_encode(mask) for k, mask in filled.items()
                               if mask.any()},
                    "gaps": interpolation_gaps(decoded, filled)})


def volume_prefill():
    """
    ``GET /media/volume-tools/prefill?volume=&schema=`` with ``rtstruct=``,
    ``seg=`` or ``labelmap=`` -- starting masks for an item.

    - ``rtstruct``: an RTSTRUCT's ROIs, matched to the schema's labels by name
      (case-insensitive). ROIs with no matching label are listed in
      ``unmatched``. A DICOM SEG named here is read as ``seg`` is, so an
      item's ``prefill_rtstruct_field`` can name either.
    - ``seg``: a DICOM SEG's segments, matched to labels by SegmentLabel
      (case-insensitive), or by SegmentNumber against a label's ``value`` for
      a segment with no name of its own. Unmatched segments are listed in
      ``unmatched``. A SEG made on another series, or on a volume that is not
      a DICOM series, is refused with the reason (422).
    - ``labelmap``: an integer label volume (NIfTI or MGZ) on the image's
      grid, each label read from its ``value``. Values no label has are listed
      in ``unmatched``. A label map on another grid is refused with the
      reason (422): nothing is resampled.
    """
    from flask import jsonify, request, session

    from potato.media.volume_masks import labelmap_masks, masks_from_volume, rtstruct_masks

    if not session.get("username"):
        return jsonify({"error": "sign in first"}), 401
    scheme = _volume_schema(request.args.get("schema", ""))
    if scheme is None:
        return jsonify({"error": "unknown volume_annotation schema"}), 404
    vol, error = _open_volume(request.args.get("volume", ""))
    if error:
        return error
    if request.args.get("model") in ("1", "true", "yes"):
        # The scheme's MONAI Label model (prefill_model): its label map for
        # this volume, laid on as a label-map prefill.
        from potato.media.monai_label import MonaiLabelError, infer, scheme_values
        spec = scheme.get("prefill_model") if isinstance(scheme.get("prefill_model"), dict) else None
        if not spec:
            return jsonify({"error": "this schema has no prefill_model"}), 400
        try:
            labels_volume, model_values = infer(
                _config(), str(spec.get("server")), str(spec.get("model")), vol,
                cache_key=str(request.args.get("volume", "")))
            found, unmatched = labelmap_masks(labels_volume, vol, scheme_values(scheme, model_values))
        except MonaiLabelError as exc:
            return jsonify({"error": _public_error(exc)}), 502
        except ValueError as exc:
            return jsonify({"error": _user_message(exc, "Reading the model's label map")}), 422
        return jsonify({"masks": {label: masks_from_volume(mask)
                                  for label, mask in found.items() if mask.any()},
                        "unmatched": [str(v) for v in unmatched]})
    if request.args.get("labelmap"):
        from potato.server_utils.schemas.volume_annotation import label_values
        labels_volume, error = _open_volume(request.args.get("labelmap", ""))
        if error:
            return error
        try:
            found, unmatched = labelmap_masks(labels_volume, vol, label_values(scheme))
        except ValueError as exc:
            return jsonify({"error": _user_message(exc, "Reading the label map")}), 422
        return jsonify({"masks": {label: masks_from_volume(mask)
                                  for label, mask in found.items() if mask.any()},
                        "unmatched": [str(v) for v in unmatched]})
    seg_arg = request.args.get("seg", "")
    _media_dir, rt_path = _resolve_media_path(_config(),
                                              seg_arg or request.args.get("rtstruct", ""))
    if rt_path is None:
        return jsonify({"error": "forbidden"}), 403
    if not os.path.isfile(rt_path):
        return jsonify({"error": f"{'SEG' if seg_arg else 'RTSTRUCT'} not found"}), 404
    labels = {}
    for item in scheme.get("labels") or []:
        name = item if isinstance(item, str) else (item or {}).get("name")
        if name:
            labels[str(name).lower()] = str(name)
    if seg_arg or _dicom_modality(rt_path) == "SEG":
        from potato.media.volume_masks import match_segments, seg_masks
        from potato.server_utils.schemas.volume_annotation import label_values
        try:
            segments = seg_masks(rt_path, vol)
        except ValueError as exc:
            return jsonify({"error": _user_message(exc, "Reading the DICOM SEG")}), 422
        except Exception as exc:
            logger.warning("DICOM SEG %s could not be read: %s", rt_path, exc)
            return jsonify({"error": "the DICOM SEG could not be read"}), 415
        found, unmatched = match_segments(segments, list(labels.values()), label_values(scheme))
        # ``source`` says what was read: a SEG named in the RTSTRUCT field
        # was announced on the page as "the item's RTSTRUCT".
        return jsonify({"masks": {label: masks_from_volume(mask)
                                  for label, mask in found.items() if mask.any()},
                        "unmatched": unmatched, "source": "seg"})
    try:
        rois = rtstruct_masks(rt_path, vol)
    except Exception as exc:
        logger.warning("RTSTRUCT %s could not be read: %s", rt_path, exc)
        return jsonify({"error": "the RTSTRUCT could not be read"}), 415
    masks, unmatched = {}, []
    for roi_name, mask in rois.items():
        label = labels.get(roi_name.lower())
        if label is None:
            unmatched.append(roi_name)
        elif mask.any():
            masks[label] = masks_from_volume(mask)
    return jsonify({"masks": masks, "unmatched": unmatched, "source": "rtstruct"})


def _dicom_modality(path: str) -> str:
    """A DICOM file's Modality ("SEG", "RTSTRUCT"), or "" when it has none."""
    try:
        import pydicom
        return str(getattr(pydicom.dcmread(path, stop_before_pixels=True,
                                            specific_tags=["Modality"]), "Modality", "") or "")
    except Exception:
        return ""


def _signed_in_volume():
    """(volume at frame ``?frame=``, None) for ``?volume=``, or (None, error)."""
    from flask import jsonify, request, session
    if not session.get("username"):
        return None, (jsonify({"error": "sign in first"}), 401)
    vol, error = _open_volume(request.args.get("volume", ""))
    if error:
        return None, error
    return _volume_frame(vol, request.args)


def volume_threshold():
    """
    ``POST /media/volume-tools/threshold?volume=&frame=`` -- Otsu's threshold
    in a box on one slice (see potato/media/volume_tools.py).

    Body: ``{"axis": "axial", "index": k, "box": [c0, r0, c1, r1]}`` in the
    view's columns and rows. Answers ``{"cells": rle, "low": a, "high": b,
    "voxels": n}``: the region as an RLE over the view's rows x columns, in
    the view's own order, and the value range it was cut from (values above
    ``low`` and at most ``high``; null for an open end).
    """
    from flask import jsonify, request

    from potato.media.volume_masks import rle_encode
    from potato.media.volume_tools import ToolError, threshold_region
    from potato.media.volumes import AXES, VolumeError, view_slice

    vol, error = _signed_in_volume()
    if error:
        return error
    body = request.get_json(silent=True) or {}
    try:
        axis = str(body.get("axis"))
        if axis not in AXES:
            raise ValueError(f"axis must be one of {', '.join(AXES)}")
        plane = view_slice(vol, axis, int(body.get("index")))
        box = [float(v) for v in body.get("box") or ()]
        if len(box) != 4 or not all(math.isfinite(v) for v in box):
            raise ValueError("box must be four numbers")
        mask, low, high = threshold_region(plane, box)
    except (ToolError, VolumeError) as exc:
        return jsonify({"error": _public_error(exc)}), 422
    except (TypeError, ValueError) as exc:
        return jsonify({"error": "bad request: " + _user_message(exc, "The threshold tool")}), 400
    return jsonify({"cells": rle_encode(mask), "low": low, "high": high,
                    "voxels": int(mask.sum())})


def volume_grow_cut():
    """
    ``POST /media/volume-tools/grow-cut?volume=&frame=`` -- grow a label from
    its strokes (see potato/media/volume_tools.py).

    Body: ``{"seeds": {"k": rle}, "blocked": {"k": rle}, "margin": n}``: the
    label's axial slices, and the other labels' (background). Answers
    ``{"grown": {"k": rle}, "region": ..., "passes": n, "converged": bool}``
    with the label's voxels after growing, its strokes included.
    """
    from flask import jsonify, request

    from potato.media.volume_masks import rle_decode, rle_encode
    import numpy as np

    from potato.media.volume_tools import ToolBusy, ToolError, grow_cut, grow_cut_slot

    vol, error = _signed_in_volume()
    if error:
        return error
    body = request.get_json(silent=True) or {}
    ni, nj, nk = vol.shape
    try:
        def volume_of(slices):
            out = np.zeros((ni, nj, nk), dtype=bool)
            if not isinstance(slices, dict) or len(slices) > MAX_INTERPOLATE_SLICES:
                raise ValueError("slices must be a mapping of at most "
                                 f"{MAX_INTERPOLATE_SLICES} axial slices")
            for k, counts in slices.items():
                k = int(k)
                if 0 <= k < nk:
                    # rle_decode gives (rows=j, cols=i); the volume is [i, j, k].
                    out[:, :, k] = rle_decode(counts, (nj, ni)).T
            return out
        seeds = volume_of(body.get("seeds") or {})
        blocked = volume_of(body.get("blocked") or {})
        margin = int(body.get("margin") or 16)
        if not 1 <= margin <= 128:
            raise ValueError("margin must be from 1 to 128 voxels")
        from flask import session
        with grow_cut_slot(str(session.get("username"))):
            mask, info = grow_cut(vol.data, seeds, blocked, margin=margin)
    except ToolBusy as exc:
        return jsonify({"error": _public_error(exc)}), 409
    except ToolError as exc:
        return jsonify({"error": _public_error(exc)}), 422
    except (TypeError, ValueError) as exc:
        return jsonify({"error": "bad request: " + _user_message(exc, "Grow cut")}), 400
    grown = {str(k): rle_encode(mask[:, :, k].T) for k in range(nk) if mask[:, :, k].any()}
    return jsonify({"grown": grown, **info})


def volume_overlay():
    """
    ``GET /media/volume-tools/overlay?path=&volume=`` -- a surface or a
    tractogram on the volume's grid, in the binary form described in
    potato/media/volume_overlays.py. Display only.
    """
    from flask import Response, jsonify, request

    from potato.media.volume_overlays import OverlayError, overlay_payload

    vol, error = _signed_in_volume()
    if error:
        return error
    _media_dir, path = _resolve_media_path(_config(), request.args.get("path", ""))
    if path is None:
        return jsonify({"error": "forbidden"}), 403
    if not os.path.isfile(path):
        return jsonify({"error": f"{Path(request.args.get('path', '')).name} not found"}), 404
    try:
        kind, payload, info = overlay_payload(path, vol, cache_key=request.args.get("volume"))
    except OverlayError as exc:
        return jsonify({"error": _public_error(exc)}), 415
    response = Response(payload, mimetype="application/octet-stream")
    response.headers["X-Overlay-Kind"] = kind
    response.headers["X-Overlay-Info"] = json.dumps(info)
    response.headers["Cache-Control"] = "private, max-age=3600"
    return response


def volume_transform():
    """
    ``GET /media/volume-tools/transform?path=`` -- a registration transform
    file as a 4 x 4 RAS matrix: ``{"matrix": [[...] x 4]}``.
    """
    from flask import jsonify, request, session

    from potato.media.volume_overlays import OverlayError, describe_transform, read_transform

    if not session.get("username"):
        return jsonify({"error": "sign in first"}), 401
    _media_dir, path = _resolve_media_path(_config(), request.args.get("path", ""))
    if path is None:
        return jsonify({"error": "forbidden"}), 403
    if not os.path.isfile(path):
        return jsonify({"error": "transform not found"}), 404
    try:
        return jsonify({"matrix": describe_transform(read_transform(path))})
    except OverlayError as exc:
        return jsonify({"error": _public_error(exc)}), 422


def register_media_routes(app, config: dict) -> None:
    """
    Wire the proxy routes.

    Called from ``configure_routes``; a ``@app.route`` decorator alone is not
    enough, because the live server serves the app built by ``create_app()``.

    ``config`` is passed in rather than imported, so these handlers read the
    same object ``serve_media`` does without importing the routes module a
    second time -- see the note on ``_registered_config``.
    """
    global _registered_config
    _registered_config = config

    app.add_url_rule("/media/proxy/<path:filepath>", "media_proxy",
                     media_proxy, methods=["GET"])
    app.add_url_rule("/media/info/<path:filepath>", "media_info",
                     media_info, methods=["GET"])
    # Point clouds, converted server-side to one wire format (see
    # potato/media/pointcloud.py for why the browser is not handed the original).
    app.add_url_rule("/media/pointcloud/<path:filepath>", "media_point_cloud",
                     point_cloud, methods=["GET"])
    # 3D medical volumes (NIfTI, DICOM series) for volume_annotation.
    app.add_url_rule("/media/volume/<path:filepath>", "media_volume",
                     volume, methods=["GET"])
    app.add_url_rule("/media/volume-tools/interpolate", "media_volume_interpolate",
                     volume_interpolate, methods=["POST"])
    app.add_url_rule("/media/volume-tools/prefill", "media_volume_prefill",
                     volume_prefill, methods=["GET"])
    app.add_url_rule("/media/volume-tools/threshold", "media_volume_threshold",
                     volume_threshold, methods=["POST"])
    app.add_url_rule("/media/volume-tools/grow-cut", "media_volume_grow_cut",
                     volume_grow_cut, methods=["POST"])
    app.add_url_rule("/media/volume-tools/overlay", "media_volume_overlay",
                     volume_overlay, methods=["GET"])
    app.add_url_rule("/media/volume-tools/transform", "media_volume_transform",
                     volume_transform, methods=["GET"])
    # Depth maps: colourised, described, raw, or unprojected. See depth_map.
    app.add_url_rule("/media/depth/<path:filepath>", "media_depth",
                     depth_map, methods=["GET"])
    # Deep zoom. The descriptor is registered before the tile route because
    # Flask matches in registration order and `<path:filepath>` would otherwise
    # swallow `.../<level>/<col>_<row>.jpg` whole.
    app.add_url_rule("/media/tiles/<path:filepath>.dzi", "media_tile_descriptor",
                     tile_descriptor, methods=["GET"])
    app.add_url_rule(
        "/media/tiles/<path:filepath>_files/<int:level>/<int:column>_<int:row>.<ext>",
        "media_tile_image",
        lambda filepath, level, column, row, ext: tile_image(
            filepath, level, column, row),
        methods=["GET"])
    # IIIF over the same pyramid, for viewers that speak it (Mirador, and
    # OpenSeadragon's IIIF tile source).
    app.add_url_rule("/media/iiif/<path:filepath>/info.json", "media_iiif_info",
                     iiif_info, methods=["GET"])
    app.add_url_rule(
        "/media/iiif/<path:filepath>/<region>/<size>/<rotation>/<quality_format>",
        "media_iiif_image", iiif_image, methods=["GET"])
    # Segmentation weights and the ONNX runtime, downloaded per install.
    app.add_url_rule("/models/<path:filepath>", "serve_model_file",
                     serve_model_file, methods=["GET"])
    # The MONAI Label loop (monai_label.loop): its worker and admin endpoints.
    from potato.media.monai_loop import register_monai_label_routes
    register_monai_label_routes(app, config)
