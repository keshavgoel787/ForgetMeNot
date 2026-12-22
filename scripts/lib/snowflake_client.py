"""Snowflake database client for memory vault operations."""

import os
import threading
import time

import snowflake.connector
from concurrent.futures import ThreadPoolExecutor, as_completed
from .config import Config

# Idle connections kept warm per config. Bursts may open more; extras are closed on release.
POOL_MAX_IDLE = int(os.getenv("SNOWFLAKE_POOL_MAX_IDLE", "4"))
# Recycle well before Snowflake's 4h idle session timeout.
IDLE_TIMEOUT_SECONDS = 15 * 60
MAX_CONNECTION_AGE_SECONDS = 60 * 60


class _ConnectionPool:
    """Thread-safe pool that lends each borrower a connection for its exclusive use."""

    def __init__(self, config):
        self._config = config
        self._idle = []  # (conn, created_at, last_used)
        self._created = {}  # id(conn) -> created_at
        self._lock = threading.Lock()

    def acquire(self):
        now = time.monotonic()
        stale = []
        conn = None
        with self._lock:
            while self._idle:
                candidate, created, last_used = self._idle.pop()
                if (now - last_used < IDLE_TIMEOUT_SECONDS
                        and now - created < MAX_CONNECTION_AGE_SECONDS
                        and not candidate.is_closed()):
                    conn = candidate
                    break
                stale.append(candidate)
        for old in stale:
            self._discard(old)
        if conn is None:
            conn = snowflake.connector.connect(**self._config)
            with self._lock:
                self._created[id(conn)] = now
            print("✅ Connected to Snowflake")
        return conn

    def release(self, conn, healthy=True):
        if not healthy or conn.is_closed():
            self._discard(conn)
            return
        with self._lock:
            if len(self._idle) < POOL_MAX_IDLE:
                created = self._created.get(id(conn), time.monotonic())
                self._idle.append((conn, created, time.monotonic()))
                return
        self._discard(conn)

    def _discard(self, conn):
        with self._lock:
            self._created.pop(id(conn), None)
        try:
            conn.close()
        except Exception:
            pass

    def close_all(self):
        with self._lock:
            idle, self._idle = self._idle, []
        for conn, _, _ in idle:
            self._discard(conn)


_pools = {}
_pools_lock = threading.Lock()


def _pool_for(config):
    key = tuple(sorted((k, str(v)) for k, v in config.items()))
    with _pools_lock:
        if key not in _pools:
            _pools[key] = _ConnectionPool(config)
        return _pools[key]


def reset_pools():
    """Close every idle pooled connection (used by tests and shutdown)."""
    with _pools_lock:
        pools = list(_pools.values())
        _pools.clear()
    for pool in pools:
        pool.close_all()


class SnowflakeClient:
    """Client for interacting with Snowflake MEMORY_VAULT table."""

    def __init__(self, config=None):
        """
        Initialize Snowflake client.

        Args:
            config: Dictionary of Snowflake connection parameters.
                   Defaults to Config.SNOWFLAKE_CONFIG if not provided.
        """
        self.config = config or Config.SNOWFLAKE_CONFIG
        self.conn = None
        self.cursor = None
        self._pool = None

    def connect(self):
        """Open a dedicated (unpooled) connection; release it with close()."""
        self.conn = snowflake.connector.connect(**self.config)
        self.cursor = self.conn.cursor()
        print("✅ Connected to Snowflake")
        return self

    def insert_clip_with_embedding(self, clip_data):
        """
        Insert a memory clip into MEMORY_VAULT with generated embedding.

        Args:
            clip_data: Dictionary containing clip metadata with keys:
                - id, title, clip_name, description, scene_label,
                  emotion_label, context_tags_json, clip_url

        Returns:
            True if successful, False otherwise
        """
        try:
            self.cursor.execute("""
                INSERT INTO MEMORY_VAULT (
                    id, title, clip_name, description, scene_label,
                    emotion_label, context_tags, clip_url, embedding
                )
                SELECT %s, %s, %s, %s, %s, %s, PARSE_JSON(%s), %s,
                       SNOWFLAKE.CORTEX.EMBED_TEXT_768(%s, %s)
            """, (
                clip_data["id"],
                clip_data["title"],
                clip_data["clip_name"],
                clip_data["description"],
                clip_data["scene_label"],
                clip_data["emotion_label"],
                clip_data["context_tags_json"],
                clip_data["clip_url"],
                Config.EMBEDDING_MODEL,
                clip_data["description"]  # Text to embed
            ))
            return True
        except Exception as e:
            print(f"❌ Insert failed for {clip_data['clip_name']}: {e}")
            return False

    def batch_insert_clips(self, clips_data, max_workers=4):
        """
        Insert multiple clips in parallel using thread pool.

        Args:
            clips_data: List of clip data dictionaries
            max_workers: Maximum number of parallel threads (default: 4)

        Returns:
            Tuple of (success_count, failure_count)
        """
        success_count = 0
        failure_count = 0

        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            # Submit all insert tasks
            future_to_clip = {
                executor.submit(self.insert_clip_with_embedding, clip): clip
                for clip in clips_data
            }

            # Process completed tasks
            for future in as_completed(future_to_clip):
                clip = future_to_clip[future]
                try:
                    if future.result():
                        print(f"✅ Inserted {clip['clip_name']} with embedding")
                        success_count += 1
                    else:
                        failure_count += 1
                except Exception as e:
                    print(f"❌ Exception for {clip['clip_name']}: {e}")
                    failure_count += 1

        return success_count, failure_count

    def commit(self):
        """Commit pending transactions."""
        if self.conn:
            self.conn.commit()

    def close(self, healthy=True):
        """Close the cursor; return a pooled connection or close a dedicated one."""
        if self.cursor:
            try:
                self.cursor.close()
            except Exception:
                pass
            self.cursor = None
        if self.conn:
            if self._pool is not None:
                self._pool.release(self.conn, healthy=healthy)
            else:
                self.conn.close()
            self.conn = None
            self._pool = None

    def __enter__(self):
        """Borrow a pooled connection for the duration of the with-block."""
        self._pool = _pool_for(self.config)
        self.conn = self._pool.acquire()
        self.cursor = self.conn.cursor()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Return the connection; drop it if Snowflake itself raised (e.g. expired session)."""
        healthy = not isinstance(exc_val, snowflake.connector.errors.Error)
        self.close(healthy=healthy)
