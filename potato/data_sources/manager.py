"""
Data Source Manager

The central manager for all data sources, implementing
the singleton pattern for thread-safe access across the application.
"""

import logging
import threading
import time
from typing import Any, Dict, Iterator, List, Optional, Type, TYPE_CHECKING

from potato.data_sources.base import DataSource, SourceConfig, SourceType
from potato.data_sources.credentials import CredentialManager
from potato.data_sources.cache_manager import CacheManager
from potato.data_sources.partial_reader import PartialReader, PartialLoadingConfig
from potato.data_sources.parsing import SourceDataError

if TYPE_CHECKING:
    from potato.item_state_management import ItemStateManager

logger = logging.getLogger(__name__)

#: The only source whose rows are the admin's own files. Rows from every
#: other source (a URL, a shared Google Sheet or Drive folder, Dropbox, a
#: Hugging Face dataset, the live sources other systems write to) are marked
#: as from an outside sender, so no value in them is read as a server path.
#: Listed the other way round, a shared sheet's cell naming the sheet's own
#: credentials_file had its private key shown to annotators.
TRUSTED_SOURCE_TYPES = ("file",)

# Singleton instance with thread-safe initialization
DATA_SOURCE_MANAGER: Optional["DataSourceManager"] = None
_MANAGER_LOCK = threading.Lock()


# Minimum gap between two auto-load checks started by annotation saves.
# The check counts annotated items across the whole pool, so it is rate
# limited rather than run on every save.
AUTO_LOAD_MIN_INTERVAL_SECONDS = 5.0


def count_annotated_items(item_state_manager: "ItemStateManager") -> int:
    """Number of items with at least one registered annotator.

    Reads ``ItemStateManager.instance_annotators``, the item side of every
    annotation save. An annotator who clears every answer is unregistered and
    leaves an empty set behind, so empty sets are not counted.
    """
    annotators = getattr(item_state_manager, "instance_annotators", None) or {}
    # list() snapshots the values in one C-level call, so a save on another
    # thread adding a key cannot break the iteration.
    return sum(1 for who in list(annotators.values()) if who)


# Registry of source type implementations
_SOURCE_REGISTRY: Dict[SourceType, Type[DataSource]] = {}


def register_source_type(source_type: SourceType, source_class: Type[DataSource]) -> None:
    """
    Register a data source implementation.

    Args:
        source_type: The SourceType enum value
        source_class: The DataSource subclass
    """
    _SOURCE_REGISTRY[source_type] = source_class
    logger.debug(f"Registered source type: {source_type.value} -> {source_class.__name__}")


def get_source_class(source_type: SourceType) -> Optional[Type[DataSource]]:
    """
    Get the source class for a given type.

    Args:
        source_type: The SourceType to look up

    Returns:
        The DataSource subclass, or None if not registered
    """
    return _SOURCE_REGISTRY.get(source_type)


def get_registered_types() -> List[str]:
    """Get list of registered source type names."""
    return [t.value for t in _SOURCE_REGISTRY.keys()]


class DataSourceManager:
    """
    Central manager for all data sources.

    This class provides:
    - Registration and lifecycle management of data sources
    - Credential management with environment variable substitution
    - Caching for remote sources
    - Partial/incremental loading coordination
    - Thread-safe access to all sources

    Attributes:
        config: The application configuration
        credential_manager: Handles credential resolution
        cache_manager: Manages cached remote files
        partial_reader: Coordinates incremental loading
    """

    def __init__(
        self,
        config: Dict[str, Any],
        item_state_manager: "ItemStateManager"
    ):
        """
        Initialize the data source manager.

        Args:
            config: Application configuration dictionary
            item_state_manager: The ItemStateManager for adding items
        """
        self._config = config
        self._item_state_manager = item_state_manager
        self._sources: Dict[str, DataSource] = {}
        self._lock = threading.RLock()

        # Auto-load triggered by annotation saves. The guard is only ever
        # taken non-blocking, so a save never waits on a running load.
        self._auto_load_guard = threading.Lock()
        self._auto_load_interval = AUTO_LOAD_MIN_INTERVAL_SECONDS
        self._auto_load_last_started = float("-inf")
        # A save inside the throttle window leaves one check owed, run when
        # the window ends, so the save that crosses the threshold is not lost.
        self._auto_load_timer: Optional[threading.Timer] = None
        self._auto_load_timer_lock = threading.Lock()
        self._auto_load_thread: Optional[threading.Thread] = None
        self._closed = False

        # Initialize sub-managers
        self.credential_manager = CredentialManager.from_config(config)

        # Set up cache manager if caching is enabled
        cache_config = config.get("data_cache", {})
        if cache_config.get("enabled", True):
            cache_dir = cache_config.get(
                "cache_dir",
                ".potato_cache/data_sources"
            )
            # Resolve relative to task_dir
            task_dir = config.get("task_dir", ".")
            if not cache_dir.startswith("/"):
                import os
                cache_dir = os.path.join(task_dir, cache_dir)

            self.cache_manager = CacheManager(
                cache_dir=cache_dir,
                ttl_seconds=cache_config.get("ttl_seconds", 3600),
                max_size_mb=cache_config.get("max_size_mb", 500)
            )
        else:
            self.cache_manager = None

        # Set up partial reader if incremental loading is configured
        partial_config = PartialLoadingConfig.from_dict(config)
        if partial_config.enabled:
            output_dir = config.get("output_annotation_dir", ".")
            self.partial_reader = PartialReader(partial_config, output_dir)
        else:
            self.partial_reader = None

        # Get item property keys
        item_props = config.get("item_properties", {})
        self._id_key = item_props.get("id_key", "id")
        self._text_key = item_props.get("text_key", "text")

        # Live ingestion. The coordinator is an attribute rather than its own
        # module singleton, so the existing clear_data_source_manager() ->
        # close() teardown already stops every poll thread.
        from potato.data_sources.live_ingestion import (
            LiveCursorStore,
            LiveIngestionCoordinator,
        )
        self._live_ingestion = LiveIngestionCoordinator(
            LiveCursorStore(config.get("output_annotation_dir", "."))
        )

        # Initialize sources from configuration
        self._init_sources()
        self._init_live_workers()

        logger.info(f"DataSourceManager initialized with {len(self._sources)} sources")

    def _init_live_workers(self) -> None:
        """Register a poll worker for every source that opted into live mode."""
        for source_id, source in self._sources.items():
            if not source.supports_live_ingestion():
                continue

            live_config = getattr(source, "live_config", None)
            if live_config is None:
                continue

            self._live_ingestion.register(
                source,
                live_config,
                lambda item, sid=source_id: self.ingest_item(item, sid),
            )
            logger.info(
                "Live ingestion registered for %s (poll interval: %.1fs, cursor: %s)",
                source_id, live_config.poll_interval_seconds,
                live_config.cursor_column or "<query-supplied>",
            )

    def _init_sources(self) -> None:
        """Initialize data sources from configuration.

        A source whose configuration is wrong (its own validate_config, an
        unknown type, or a failure building it) stops startup with every
        problem listed. It used to be logged and skipped, so the study ran
        without that source's items. A source that is only unavailable
        right now (is_available) is still registered: that can pass.
        """
        data_sources = self._config.get("data_sources", [])
        problems: List[str] = []

        for index, source_dict in enumerate(data_sources):
            try:
                # Process credentials in the source config
                processed_config = self.credential_manager.process_config(source_dict)

                # Parse source configuration
                source_config = SourceConfig.from_dict(processed_config, index)

                if not source_config.enabled:
                    logger.debug(f"Skipping disabled source: {source_config.source_id}")
                    continue

                # Get the source class for this type
                source_class = get_source_class(source_config.source_type)
                if not source_class:
                    problems.append(
                        f"{source_config.source_id}: no implementation for source type "
                        f"{source_config.source_type.value} (available: "
                        f"{', '.join(map(str, get_registered_types()))})")
                    continue

                # Create the source instance
                source = source_class(source_config)

                # Validate configuration
                errors = source.validate_config()
                if errors:
                    problems.append(f"{source_config.source_id}: {'; '.join(errors)}")
                    continue

                # Check availability
                if not source.is_available():
                    logger.warning(
                        f"Source {source_config.source_id} is not available. "
                        f"Check dependencies and credentials."
                    )
                    # Still register the source, but log the warning
                    # It may become available later

                self._sources[source_config.source_id] = source
                logger.info(
                    f"Initialized source: {source_config.source_id} "
                    f"(type={source_config.source_type.value})"
                )

            except Exception as e:
                problems.append(f"data_sources[{index}]: {e}")

        if problems:
            from potato.server_utils.config_module import ConfigValidationError
            raise ConfigValidationError(
                "These data sources cannot be used, so the study would run without "
                "their items: " + " | ".join(problems))

    def get_source(self, source_id: str) -> Optional[DataSource]:
        """
        Get a data source by ID.

        Args:
            source_id: The source identifier

        Returns:
            The DataSource instance, or None if not found
        """
        with self._lock:
            return self._sources.get(source_id)

    def get_all_sources(self) -> Dict[str, DataSource]:
        """
        Get all registered sources.

        Returns:
            Dictionary mapping source_id to DataSource
        """
        with self._lock:
            return dict(self._sources)

    def list_sources(self) -> List[Dict[str, Any]]:
        """
        List all sources with their status.

        Returns:
            List of source status dictionaries
        """
        with self._lock:
            statuses = []
            for source in self._sources.values():
                status = source.get_status()

                # Add partial loading state if available
                if self.partial_reader:
                    state = self.partial_reader.get_state(source.source_id)
                    if state:
                        status["items_loaded"] = state.items_loaded
                        status["is_complete"] = state.is_complete
                        status["last_loaded_at"] = state.last_loaded_at

                # Live state rides along on the existing payload, so the admin
                # dashboard shows it without any client change.
                worker = self._live_ingestion.get_worker(source.source_id)
                if worker is not None:
                    status["live_ingestion"] = worker.get_status()

                statuses.append(status)

            return statuses

    def load_initial_data(self) -> int:
        """
        Load initial data from all sources.

        If partial loading is enabled, loads only the initial_count items
        from each source. Otherwise, loads all data.

        Returns:
            Total number of items loaded
        """
        total_loaded = 0

        with self._lock:
            for source_id, source in self._sources.items():
                try:
                    count = self._load_from_source(source, is_initial=True)
                    total_loaded += count
                    logger.info(f"Loaded {count} items from {source_id}")
                except SourceDataError:
                    # Malformed rows and duplicate ids stop the boot, as they
                    # do for data_files: a study that silently loads short is
                    # worse than one that refuses to start.
                    raise
                except Exception as e:
                    logger.error(f"Failed to load from {source_id}: {e}")

        return total_loaded

    def load_more(
        self,
        source_id: str,
        count: Optional[int] = None
    ) -> int:
        """
        Load more items from a specific source.

        Args:
            source_id: The source to load from
            count: Number of items to load (uses batch_size if not specified)

        Returns:
            Number of items loaded

        Raises:
            ValueError: If source_id is not found
        """
        with self._lock:
            source = self._sources.get(source_id)
            if not source:
                raise ValueError(f"Unknown source: {source_id}")

            return self._load_from_source(source, is_initial=False, count=count)

    def _load_from_source(
        self,
        source: DataSource,
        is_initial: bool = True,
        count: Optional[int] = None
    ) -> int:
        """
        Load items from a source into the ItemStateManager.

        Args:
            source: The data source
            is_initial: Whether this is the initial load
            count: Number of items to load (overrides config)

        Returns:
            Number of items loaded
        """
        source_id = source.source_id

        # A live source does its startup read through the cursor path, so the
        # cursor is seeded and persisted by the same code that will maintain
        # it. On a restart this reads only what arrived while the server was
        # down, instead of re-reading the whole table.
        if source.supports_live_ingestion():
            worker = self._live_ingestion.get_worker(source_id)
            if worker is not None:
                loaded = worker.prime()
                logger.info(
                    f"Live source {source_id}: {loaded} items loaded in the "
                    f"initial catch-up read"
                )
                return loaded

        partial = self.partial_reader is not None and self.partial_reader.config.enabled
        state = self.partial_reader.get_state(source_id) if partial else None

        if not partial:
            start, count = 0, None  # Load all
        elif is_initial:
            # The item pool is empty at boot, so the first read starts from
            # the top and re-reads everything an earlier run had loaded.
            # Resuming at the saved position dropped those rows from the pool
            # on every restart, annotated or not.
            start = 0
            if count is None:
                if state is not None and state.is_complete:
                    count = None
                else:
                    already = self.partial_reader.get_start_position(source_id)
                    count = max(self.partial_reader.get_load_count(source_id, True), already)
        else:
            if state is not None and state.is_complete:
                logger.debug(f"Source {source_id} is already complete")
                return 0
            start = self.partial_reader.get_start_position(source_id)
            if count is None:
                count = self.partial_reader.get_load_count(source_id, False)

        # Check if source supports partial reading
        if start > 0 and not source.supports_partial_reading():
            logger.warning(
                f"Source {source_id} does not support partial reading, "
                f"cannot continue from position {start}"
            )
            return 0

        # Load items. The position advances by records READ, not items added:
        # a row with no id or a duplicate is still a row, and counting only
        # the added ones re-read rows and marked a source complete early.
        items_loaded = 0
        records_read = 0
        for item in source.read_items(start=start, count=count):
            records_read += 1
            outcome = self.ingest_item(item, source_id)
            if outcome == "added":
                items_loaded += 1
            elif outcome == "duplicate":
                message = (f"Duplicate instance ID '{item.get(self._id_key)}' in "
                           f"source {source_id}")
                if is_initial:
                    raise SourceDataError(message)
                logger.error(message + "; keeping the first")
            elif is_initial:
                raise SourceDataError(
                    f"Item {start + records_read} in source {source_id} has no "
                    f"'{self._id_key}'")

        is_complete = count is None or records_read < count

        if partial:
            self.partial_reader.update_state(
                source_id=source_id,
                items_added=items_loaded,
                line_number=start + records_read,
                is_complete=is_complete,
                total_estimate=source.get_total_count(),
                replace=is_initial,
            )

        return items_loaded

    def ingest_item(self, item: Dict[str, Any], source_id: str = "") -> str:
        """
        Add a single item to the ItemStateManager.

        This is the one insertion path for every source, static or live. That
        matters for more than tidiness: the id is stringified here, and a
        second path that skipped the ``str()`` would dedupe integer ``1``
        against string ``"1"`` incorrectly and admit the same row twice.

        Note this method does NOT take ``self._lock``. It is called from the
        live poll thread, and ``DataSourceManager._lock`` is held by
        ``load_more()`` and the background auto-load thread
        (``check_auto_load()``) for as long as their fetch runs. Taking it
        here would make the poll thread wait out another source's fetch.

        Args:
            item: The raw item dictionary
            source_id: Source identifier, for log messages only

        Returns:
            ``"added"``, ``"duplicate"`` or ``"invalid"``
        """
        if self._id_key not in item:
            logger.warning(
                f"Missing id_key '{self._id_key}' in item from {source_id or 'source'}"
            )
            return "invalid"

        instance_id = str(item[self._id_key])

        # Cheap unlocked pre-filter; add_item re-checks under its own lock.
        if self._item_state_manager.has_item(instance_id):
            # A live source re-reads its overlap window on purpose, so the
            # same row arriving twice is routine. A different row under an
            # id already in the pool is not: keep the first and say so.
            existing = self._item_state_manager.get_item(instance_id)
            old = dict(existing.get_data()) if existing is not None else {}
            # The server's own keys are not the row's content.
            old.pop("displayed_text", None)
            old.pop("_potato_untrusted_source", None)
            new = {k: v for k, v in item.items()
                   if k not in ("displayed_text", "_potato_untrusted_source")}
            if old and old != new:
                logger.error(
                    f"Instance ID '{instance_id}' from {source_id or 'a source'} is already "
                    f"in the pool with different content; keeping the first")
            else:
                logger.debug(f"Skipping duplicate ID: {instance_id}")
            return "duplicate"

        self._prepare_displayed_text(item)

        # Rows from any source but a local file are someone else's content:
        # none of their values is read as a file on this server
        # (potato/server_utils/item_files.py).
        source = self._sources.get(source_id) if source_id else None
        stype = getattr(getattr(getattr(source, "_config", None), "source_type", None),
                        "value", None)
        if stype is not None and stype not in TRUSTED_SOURCE_TYPES:
            from potato.server_utils.item_files import mark_untrusted
            item = mark_untrusted(dict(item), f"data_source:{stype}")

        try:
            self._item_state_manager.add_item(instance_id, item)
            return "added"
        except ValueError:
            # Lost a race with another ingest path. That is a duplicate, not
            # a failure -- it must never be counted against a poll.
            logger.debug(f"Concurrent duplicate ID: {instance_id}")
            return "duplicate"

    def _prepare_displayed_text(self, item: Dict[str, Any]) -> None:
        """
        Precompute ``displayed_text`` before the item enters the pool.

        ``_render_displayed_text()`` only ever runs at startup, over the items
        loaded by then. There is a lazy fallback when rendering an instance,
        but it does not cover exports, search indexing or the quality-control
        injection path, so runtime-added items need this up front.
        """
        if "displayed_text" in item:
            return
        try:
            from potato.flask_server import get_displayed_text
            raw_text = item.get(self._text_key, item.get("text", ""))
            item["displayed_text"] = get_displayed_text(raw_text) if raw_text is not None else ""
        except Exception as e:
            # Never let display rendering block ingestion.
            logger.debug(f"Could not precompute displayed_text: {e}")

    def refresh_source(self, source_id: str) -> bool:
        """
        Refresh a data source (re-fetch from remote).

        Args:
            source_id: The source to refresh

        Returns:
            True if refresh was successful

        Raises:
            ValueError: If source_id is not found
        """
        with self._lock:
            source = self._sources.get(source_id)
            if not source:
                raise ValueError(f"Unknown source: {source_id}")

            # Invalidate cache
            if self.cache_manager:
                self.cache_manager.invalidate(source_id)

            # Reset partial reader state
            if self.partial_reader:
                self.partial_reader.reset_state(source_id)

            return source.refresh()

    def auto_load_active(self) -> bool:
        """True when partial loading and auto-loading are both switched on."""
        reader = self.partial_reader
        return (reader is not None and reader.config.enabled
                and reader.config.auto_load_enabled)

    def maybe_auto_load_async(self) -> bool:
        """
        Start a background auto-load check, if one is due.

        Called after every annotation save (``finish_annotation_write``). It
        returns at once and never takes ``self._lock``: the check itself, and
        any fetch it triggers, run on a background thread. A check starts only
        when partial loading with ``auto_load_enabled`` is configured, at
        most once every ``AUTO_LOAD_MIN_INTERVAL_SECONDS``, and never while
        an earlier check is still running.

        Returns:
            True if a background check was started
        """
        if self._closed or not self.auto_load_active():
            return False

        now = time.monotonic()
        wait = self._auto_load_interval - (now - self._auto_load_last_started)
        if wait > 0:
            self._owe_auto_load_check(wait)
            return False

        if not self._auto_load_guard.acquire(blocking=False):
            # A check or load is running; it may have counted before this
            # save, so check again once the window has passed.
            self._owe_auto_load_check(self._auto_load_interval)
            return False

        self._auto_load_last_started = now
        try:
            thread = threading.Thread(
                target=self._run_auto_load,
                name="potato-data-source-auto-load",
                daemon=True,
            )
            self._auto_load_thread = thread
            thread.start()
        except Exception as e:  # noqa: BLE001 - must not break the save
            self._auto_load_guard.release()
            logger.error(f"Could not start the data source auto-load thread: {e}")
            return False
        return True

    def _owe_auto_load_check(self, delay: float) -> None:
        """Run one more check after ``delay`` seconds, unless one is already
        owed. Never blocks the caller."""
        with self._auto_load_timer_lock:
            if self._closed or (self._auto_load_timer is not None
                                and self._auto_load_timer.is_alive()):
                return
            timer = threading.Timer(max(0.0, delay) + 0.01, self._owed_check)
            timer.daemon = True
            self._auto_load_timer = timer
            timer.start()

    def _owed_check(self) -> None:
        with self._auto_load_timer_lock:
            self._auto_load_timer = None
        try:
            self.maybe_auto_load_async()
        except Exception:  # noqa: BLE001 - a timer thread must not die loudly
            logger.exception("Owed data source auto-load check failed")

    def _run_auto_load(self) -> None:
        """Body of the auto-load thread. Logs failures; never raises."""
        try:
            if self._closed:
                return
            ism = self._item_state_manager
            total_loaded = ism.item_count()
            annotated = count_annotated_items(ism)
            self.check_auto_load(annotated, total_loaded)
        except Exception:
            logger.exception("Data source auto-load check failed")
        finally:
            self._auto_load_guard.release()

    def check_auto_load(
        self,
        annotated_count: int,
        total_loaded: int
    ) -> Dict[str, int]:
        """
        Load the next batch from every source that has reached the threshold.

        A source loads ``batch_size`` more rows when ``annotated_count /
        total_loaded`` is at least ``partial_loading.auto_load_threshold`` and
        the source has rows left. Live sources are skipped: their poll worker
        already reads new rows.

        This holds ``self._lock`` while it fetches, so it must not run on a
        request thread. Annotation saves reach it through
        ``maybe_auto_load_async()``, which runs it on a background thread.

        Args:
            annotated_count: Number of items with at least one annotation
            total_loaded: Number of items in the pool

        Returns:
            Dictionary mapping source_id to items loaded (for sources that triggered)
        """
        if not self.auto_load_active():
            return {}

        results = {}

        with self._lock:
            for source_id, source in self._sources.items():
                if self._live_ingestion.get_worker(source_id) is not None:
                    continue
                if self.partial_reader.should_load_more(
                    source_id, annotated_count, total_loaded
                ):
                    try:
                        loaded = self._load_from_source(source, is_initial=False)
                        if loaded > 0:
                            results[source_id] = loaded
                            logger.info(
                                f"Auto-loaded {loaded} items from {source_id} "
                                f"({annotated_count} of {total_loaded} items annotated)"
                            )
                    except Exception as e:
                        logger.error(f"Auto-load failed for {source_id}: {e}")

        return results

    # =========================================================================
    # Live ingestion
    # =========================================================================

    def has_live_sources(self) -> bool:
        """True when at least one source is configured for live polling."""
        return self._live_ingestion.has_workers()

    def start_live_ingestion(self) -> int:
        """
        Start every live poll worker.

        Must be called after the initial load and after user state has been
        loaded -- see the call site in ``flask_server.configure_app()``.

        Returns:
            Number of workers started
        """
        return self._live_ingestion.start_all()

    def stop_live_ingestion(self) -> None:
        """Stop every live poll worker and wait briefly for them to exit."""
        self._live_ingestion.stop_all()

    def poll_source_now(self, source_id: str) -> Dict[str, int]:
        """
        Run one poll immediately, outside the normal interval.

        Args:
            source_id: The source to poll

        Returns:
            Counts for this poll: rows_fetched, items_added, duplicates_skipped

        Raises:
            ValueError: If the source is unknown or has no live worker
        """
        worker = self._live_ingestion.get_worker(source_id)
        if worker is None:
            raise ValueError(f"Source '{source_id}' has no live ingestion worker")
        return worker.poll_once()

    def get_live_ingestion_status(self, source_id: Optional[str] = None):
        """
        Status for one live worker, or all of them.

        Returns:
            A single status dict, None if that source has no worker, or a list
            of dicts when ``source_id`` is omitted
        """
        if source_id is None:
            return self._live_ingestion.get_status()

        worker = self._live_ingestion.get_worker(source_id)
        return worker.get_status() if worker else None

    def clear_cache(self) -> int:
        """
        Clear the download cache for all sources.

        Returns:
            Number of cache entries cleared
        """
        if self.cache_manager:
            return self.cache_manager.clear()
        return 0

    def get_stats(self) -> Dict[str, Any]:
        """
        Get comprehensive statistics.

        Returns:
            Dictionary with source and manager statistics
        """
        stats = {
            "source_count": len(self._sources),
            "sources": self.list_sources(),
        }

        if self.cache_manager:
            stats["cache"] = self.cache_manager.get_stats()

        if self.partial_reader:
            stats["partial_loading"] = self.partial_reader.get_stats()

        if self._live_ingestion.has_workers():
            stats["live_ingestion"] = self._live_ingestion.get_status()

        return stats

    def close(self) -> None:
        """Close all sources and release resources."""
        # Stop the poll threads BEFORE taking the lock. stop_all() joins
        # threads that may currently be inside ingest_item(); joining while
        # holding a lock they could want is a deadlock. Stopping first also
        # means no worker is mid-query when its engine is disposed below.
        self._live_ingestion.stop_all()

        # No new auto-load starts after this; one already fetching finishes
        # under the lock below before the sources are closed.
        self._closed = True
        with self._auto_load_timer_lock:
            if self._auto_load_timer is not None:
                self._auto_load_timer.cancel()
                self._auto_load_timer = None

        with self._lock:
            for source in self._sources.values():
                try:
                    source.close()
                except Exception as e:
                    logger.warning(f"Error closing source {source.source_id}: {e}")

            self._sources.clear()


def init_data_source_manager(config: Dict[str, Any]) -> Optional[DataSourceManager]:
    """
    Initialize the global DataSourceManager singleton.

    This function creates the manager if data_sources is configured in
    the configuration. Thread-safe initialization using double-checked
    locking pattern.

    Args:
        config: Application configuration dictionary

    Returns:
        The DataSourceManager instance, or None if not configured
    """
    global DATA_SOURCE_MANAGER

    # Check if data_sources is configured
    if "data_sources" not in config or not config["data_sources"]:
        return None

    # Double-checked locking
    if DATA_SOURCE_MANAGER is None:
        with _MANAGER_LOCK:
            if DATA_SOURCE_MANAGER is None:
                from potato.item_state_management import get_item_state_manager
                ism = get_item_state_manager()
                DATA_SOURCE_MANAGER = DataSourceManager(config, ism)

    return DATA_SOURCE_MANAGER


def get_data_source_manager() -> Optional[DataSourceManager]:
    """
    Get the global DataSourceManager singleton.

    Returns:
        The DataSourceManager instance, or None if not initialized
    """
    return DATA_SOURCE_MANAGER


def clear_data_source_manager() -> None:
    """
    Clear the global DataSourceManager singleton.

    This function closes all sources and clears the singleton instance.
    Thread-safe. Used primarily for testing.
    """
    global DATA_SOURCE_MANAGER

    with _MANAGER_LOCK:
        if DATA_SOURCE_MANAGER is not None:
            DATA_SOURCE_MANAGER.close()
            DATA_SOURCE_MANAGER = None
