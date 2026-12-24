"""
Authentication System Module

The authentication system for the Potato annotation platform, with backends for
in-memory storage, database storage, and third-party SSO providers such as Clerk.

The system is designed to be extensible and supports both password-based and passwordless
authentication modes. It includes user management, session validation, and secure
password handling.

Key Features:
- Multiple authentication backends (in-memory, database, Clerk SSO)
- Password hashing with PBKDF2 and per-user salts
- Passwordless authentication support
- User registration and management
- Password reset with secure tokens
- Session-based authentication
- Configurable authentication requirements
"""

import os
import json
import logging
import hashlib
import hmac
import secrets
import sqlite3
import requests
import threading
import time
from abc import ABC, abstractmethod
from typing import Optional, Dict, Any, List, Union

logger = logging.getLogger(__name__)

# Global singleton instance of the user authenticator with thread-safe lock
USER_AUTHENTICATOR_SINGLETON = None
_USER_AUTHENTICATOR_LOCK = threading.Lock()

# Format for per-user salt storage: "<32-char-hex-salt>$<hash-hex>"
_SALT_HASH_SEPARATOR = "$"


def _is_salted_hash(value: str) -> bool:
    """Check if a stored password value is in the per-user salt$hash format."""
    if not value or _SALT_HASH_SEPARATOR not in value:
        return False
    parts = value.split(_SALT_HASH_SEPARATOR, 1)
    # salt is 32 hex chars (16 bytes), hash is 64 hex chars (32 bytes sha256)
    return len(parts) == 2 and len(parts[0]) == 32 and len(parts[1]) == 64


def _hash_password_with_salt(password: str, salt: str = None) -> str:
    """Hash a password with a per-user salt using PBKDF2.

    Args:
        password: The plain text password to hash
        salt: Hex-encoded salt string. If None, generates a new random salt.

    Returns:
        str: The combined "salt$hash" string
    """
    if not password:
        return ""
    if salt is None:
        salt = secrets.token_hex(16)
    hash_value = hashlib.pbkdf2_hmac(
        'sha256',
        password.encode('utf-8'),
        salt.encode('utf-8'),
        100000
    ).hex()
    return f"{salt}{_SALT_HASH_SEPARATOR}{hash_value}"


def _verify_password(password: str, stored: str) -> bool:
    """Verify a password against a stored salt$hash value using constant-time comparison."""
    if not isinstance(password, str) or not password or not stored:
        return False
    if not _is_salted_hash(stored):
        return False
    salt, expected_hash = stored.split(_SALT_HASH_SEPARATOR, 1)
    actual_hash = hashlib.pbkdf2_hmac(
        'sha256',
        password.encode('utf-8'),
        salt.encode('utf-8'),
        100000
    ).hex()
    return hmac.compare_digest(expected_hash, actual_hash)


_timing_dummy_hash = None


def _timing_dummy() -> str:
    """A hash to verify against for unknown users, made on first use.

    Computing it at import cost every process 100k PBKDF2 iterations, CLI
    tools included, and broke the import under Pyodide, whose hashlib has
    no pbkdf2_hmac.
    """
    global _timing_dummy_hash
    if _timing_dummy_hash is None:
        _timing_dummy_hash = _hash_password_with_salt(secrets.token_hex(8))
    return _timing_dummy_hash



#: What an SSO sign-in gets when the name it asserts is a local account with a
#: password. The provider vouches for its user, not for whoever registered that
#: name here first; letting it in would give both people one account.
SSO_PASSWORD_ACCOUNT_REFUSAL = (
    "That name belongs to an account that signs in with a password. "
    "Sign in with it, or ask the study administrator.")

class AuthBackend(ABC):
    """
    Abstract base class for authentication backends.

    This class defines the interface that all authentication backends must implement.
    It provides a consistent API for user authentication, registration, and validation
    regardless of the underlying storage mechanism.
    """
    @abstractmethod
    def authenticate(self, username: str, password: Optional[str]) -> bool:
        """Authenticate a user against this backend."""
        pass

    @abstractmethod
    def add_user(self, username: str, password: Optional[str], **kwargs) -> str:
        """Add a user to this backend. Returns status message."""
        pass

    @abstractmethod
    def is_valid_username(self, username: str) -> bool:
        """Check if a username exists in this backend."""
        pass

    @abstractmethod
    def has_credential(self, username: str) -> bool:
        """Whether this account signs in with a password or an identity
        provider, so it must not be entered without one (a crowd link names
        a worker and carries no credential). Abstract so a new backend has
        to answer it rather than inherit an open default."""
        pass

    @abstractmethod
    def update_password(self, username: str, new_password: str) -> bool:
        """Update a user's password. Returns True on success."""
        pass

    @abstractmethod
    def get_all_users(self) -> List[str]:
        """Return list of all usernames."""
        pass

    def add_user_prehashed(self, username: str, hashed_password: str, **kwargs) -> str:
        """Load user with already-hashed password (for file loading). Override in subclasses."""
        raise NotImplementedError("This backend does not support loading pre-hashed passwords")

    def has_settable_password(self, username: str) -> bool:
        """Whether Potato holds this account's password, so it can be reset."""
        return self.is_valid_username(username)


class InMemoryAuthBackend(AuthBackend):
    """
    Authentication backend that stores users in memory with per-user salts.

    Password storage format: "salt$hash" where salt is 32 hex chars and hash is 64 hex chars.
    """
    def __init__(self):
        self.users = {}  # username -> "salt$hash"
        self.user_data = {}  # username -> additional data

    def authenticate(self, username: str, password: Optional[str]) -> bool:
        if username not in self.users:
            # Spend the same hashing time as a wrong password, so response
            # time does not reveal which usernames exist.
            if password:
                _verify_password(password, _timing_dummy())
            return False
        if password is None:  # Passwordless login
            return True
        return _verify_password(password, self.users[username])

    def add_user(self, username: str, password: Optional[str], **kwargs) -> str:
        if username in self.users:
            return "Duplicate user"
        self.users[username] = _hash_password_with_salt(password) if password else ""
        self.user_data[username] = kwargs
        return "Success"

    def add_user_prehashed(self, username: str, hashed_password: str, **kwargs) -> str:
        """Store a user with an already-hashed password (salt$hash format)."""
        if username in self.users:
            return "Duplicate user"
        self.users[username] = hashed_password
        self.user_data[username] = kwargs
        return "Success"

    def is_valid_username(self, username: str) -> bool:
        return username in self.users

    def has_credential(self, username: str) -> bool:
        return bool(self.users.get(username))

    def update_password(self, username: str, new_password: str) -> bool:
        if username not in self.users:
            return False
        self.users[username] = _hash_password_with_salt(new_password)
        return True

    def get_all_users(self) -> List[str]:
        return list(self.users.keys())


class DatabaseAuthBackend(AuthBackend):
    """
    Authentication backend using SQLite (stdlib) or PostgreSQL (psycopg2).

    Connection string formats:
        sqlite:///path/to/db.db     (relative or absolute)
        postgresql://user:pass@host/dbname
    """
    def __init__(self, db_connection_string: str):
        self.db_connection_string = db_connection_string
        self._lock = threading.Lock()
        self._db_type = None  # 'sqlite' or 'postgresql'
        self._connection = None

        if db_connection_string.startswith("sqlite:///"):
            self._db_type = "sqlite"
            self._init_sqlite(db_connection_string[len("sqlite:///"):])
        elif db_connection_string.startswith("postgresql://"):
            self._db_type = "postgresql"
            self._init_postgresql(db_connection_string)
        else:
            raise ValueError(
                f"Unsupported database URL: {db_connection_string}. "
                "Use sqlite:///path/to/db or postgresql://user:pass@host/dbname"
            )

        logger.info(f"Database auth backend initialized ({self._db_type})")

    def _init_sqlite(self, db_path: str):
        """Initialize SQLite database."""
        # Create parent directories if needed
        db_dir = os.path.dirname(db_path)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)

        self._connection = sqlite3.connect(db_path, check_same_thread=False)
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("""
            CREATE TABLE IF NOT EXISTS users (
                username TEXT PRIMARY KEY,
                password_hash TEXT NOT NULL,
                email TEXT,
                created_at TEXT DEFAULT (datetime('now')),
                updated_at TEXT DEFAULT (datetime('now'))
            )
        """)
        self._connection.commit()

    def _init_postgresql(self, connection_string: str):
        """Initialize PostgreSQL database."""
        try:
            import psycopg2
        except ImportError:
            raise ImportError(
                "psycopg2 is required for PostgreSQL authentication backend. "
                "Install it with: pip install psycopg2-binary"
            )
        self._connection = psycopg2.connect(connection_string)
        self._connection.autocommit = True
        with self._connection.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    username TEXT PRIMARY KEY,
                    password_hash TEXT NOT NULL,
                    email TEXT,
                    created_at TIMESTAMP DEFAULT NOW(),
                    updated_at TIMESTAMP DEFAULT NOW()
                )
            """)

    def _execute(self, query: str, params: tuple = (), fetch: str = None):
        """Thread-safe query execution.

        Args:
            query: SQL query with ? placeholders (auto-converted to %s for PostgreSQL)
            params: Query parameters
            fetch: None, 'one', or 'all'

        Returns:
            Query result based on fetch parameter
        """
        with self._lock:
            if self._db_type == "postgresql":
                query = query.replace("?", "%s")

            if self._db_type == "sqlite":
                cursor = self._connection.cursor()
                cursor.execute(query, params)
                if fetch == "one":
                    result = cursor.fetchone()
                elif fetch == "all":
                    result = cursor.fetchall()
                else:
                    self._connection.commit()
                    result = None
                cursor.close()
                return result
            else:
                with self._connection.cursor() as cur:
                    cur.execute(query, params)
                    if fetch == "one":
                        return cur.fetchone()
                    elif fetch == "all":
                        return cur.fetchall()
                    return None

    def authenticate(self, username: str, password: Optional[str]) -> bool:
        row = self._execute(
            "SELECT password_hash FROM users WHERE username = ?",
            (username,), fetch="one"
        )
        if not row:
            if password:
                _verify_password(password, _timing_dummy())
            return False
        if password is None:  # Passwordless login
            return True
        return _verify_password(password, row[0])

    def add_user(self, username: str, password: Optional[str], **kwargs) -> str:
        existing = self._execute(
            "SELECT 1 FROM users WHERE username = ?",
            (username,), fetch="one"
        )
        if existing:
            return "Duplicate user"

        hashed = _hash_password_with_salt(password) if password else ""
        email = kwargs.get("email", "")
        self._execute(
            "INSERT INTO users (username, password_hash, email) VALUES (?, ?, ?)",
            (username, hashed, email)
        )
        return "Success"

    def add_user_prehashed(self, username: str, hashed_password: str, **kwargs) -> str:
        """Store a user with an already-hashed password."""
        existing = self._execute(
            "SELECT 1 FROM users WHERE username = ?",
            (username,), fetch="one"
        )
        if existing:
            return "Duplicate user"

        email = kwargs.get("email", "")
        self._execute(
            "INSERT INTO users (username, password_hash, email) VALUES (?, ?, ?)",
            (username, hashed_password, email)
        )
        return "Success"

    def is_valid_username(self, username: str) -> bool:
        row = self._execute(
            "SELECT 1 FROM users WHERE username = ?",
            (username,), fetch="one"
        )
        return row is not None

    def has_credential(self, username: str) -> bool:
        row = self._execute(
            "SELECT password_hash FROM users WHERE username = ?",
            (username,), fetch="one"
        )
        return bool(row and row[0])

    def update_password(self, username: str, new_password: str) -> bool:
        if not self.is_valid_username(username):
            return False
        hashed = _hash_password_with_salt(new_password)
        if self._db_type == "sqlite":
            self._execute(
                "UPDATE users SET password_hash = ?, updated_at = datetime('now') WHERE username = ?",
                (hashed, username)
            )
        else:
            self._execute(
                "UPDATE users SET password_hash = ?, updated_at = NOW() WHERE username = ?",
                (hashed, username)
            )
        return True

    def get_all_users(self) -> List[str]:
        rows = self._execute("SELECT username FROM users", fetch="all")
        return [r[0] for r in rows]

    def close(self):
        """Close the database connection."""
        if self._connection:
            self._connection.close()
            self._connection = None


class ClerkAuthBackend(AuthBackend):
    """
    Authentication backend that uses Clerk for SSO.
    """
    def __init__(self, api_key: str, frontend_api: str):
        self.api_key = api_key
        self.frontend_api = frontend_api
        self.users = {}  # Cache of known users
        logger.info("Clerk SSO backend initialized")

    def authenticate(self, username: str, token: Optional[str]) -> bool:
        if not token:
            return False
        try:
            headers = {
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json"
            }
            # Quoted as one path segment: a token of "../users" made this a
            # request to another Clerk endpoint, sent with the server's key.
            from urllib.parse import quote
            response = requests.get(
                f"https://api.clerk.dev/v1/sessions/{quote(str(token), safe='')}",
                headers=headers,
                timeout=10,
            )
            if response.status_code == 200:
                user_data = response.json()
                # A valid session proves who its owner is, not that they are
                # `username`: the form field is the caller's claim. Accept only
                # an active session whose Clerk user is that username.
                if user_data.get("status") != "active" or user_data.get("user_id") != username:
                    logger.warning("Clerk session does not belong to %r", username)
                    return False
                self.users[username] = user_data
                return True
            return False
        except Exception as e:
            logger.error(f"Error authenticating with Clerk: {str(e)}")
            return False

    def add_user(self, username: str, password: Optional[str], **kwargs) -> str:
        return "User management happens through Clerk dashboard"

    def is_valid_username(self, username: str) -> bool:
        return username in self.users

    def has_credential(self, username: str) -> bool:
        # Every Clerk account signs in through Clerk.
        return username in self.users

    def update_password(self, username: str, new_password: str) -> bool:
        raise NotImplementedError("Password management is handled by Clerk")

    def has_settable_password(self, username: str) -> bool:
        return False

    def get_all_users(self) -> List[str]:
        return list(self.users.keys())


def _parse_authorized_users(user_config: dict) -> list:
    """Build the authorized-username roster from a config's ``user_config`` block.

    Accepts both shapes that appear in the wild::

        user_config:
          users: ["alice", "bob"]
          # or
          users:
            - {username: alice, password: hunter2}
    """
    roster = []
    entries = user_config.get("users") or []
    if isinstance(entries, str):
        entries = [entries]
    for entry in entries:
        if isinstance(entry, str):
            username = entry
        elif isinstance(entry, dict):
            username = entry.get("username") or entry.get("user") or entry.get("id")
        else:
            logger.warning(
                "Ignoring unrecognized user_config.users entry of type %s",
                type(entry).__name__,
            )
            continue
        if username and username not in roster:
            roster.append(username)
    return roster


class UserAuthenticator:
    """
    A class for maintaining state on which users are allowed to use the system.

    This class provides a unified interface for user authentication and management
    regardless of the underlying backend. It supports multiple authentication methods
    and can be configured for passwordless operation.
    """

    def __init__(self, user_config_path, auth_method="in_memory", auth_config=None,
                 require_password=True, allow_all_users=True, authorized_users=None):
        # allow_all_users / authorized_users / require_password are set here rather
        # than by the caller after construction because the user-file load below
        # goes through add_single_user(), which consults all three. Assigning them
        # afterwards would load the roster under the wrong policy — in particular a
        # passwordless deployment whose user file lists bare usernames would have
        # every row rejected for "Missing password in user info".
        self.allow_all_users = allow_all_users
        self.user_config_path = user_config_path
        self.user_config_path_explicit = False  # Set to True if path was explicitly configured
        self.authorized_users = list(authorized_users or [])
        self.userlist = []
        self.usernames = set()
        self.users = {}
        self.required_user_info_keys = ["username", "password"]
        self.require_password = require_password
        self.auth_method = auth_method
        self.auth_config = auth_config or {}
        self.auth_backend = self._initialize_backend(auth_method, auth_config)

        # Token management for password reset
        self._reset_tokens = {}  # token -> {username, expires}
        self._token_lock = threading.Lock()

        # Track load outcomes so init_from_config can warn on a silently empty
        # (e.g. wrong-format) user file. F-036.
        self.users_loaded_from_file = 0
        self.user_file_parse_errors = 0
        #: Say where the roster lives once, not on every registration.
        self._roster_path_announced = False

        # Load users from config file if it exists
        if os.path.isfile(self.user_config_path):
            logger.info(f"Loading users from {self.user_config_path}")
            before = len(self.users)
            with open(self.user_config_path, "rt", encoding="utf-8") as f:
                for lineno, line in enumerate(f.readlines(), start=1):
                    line = line.strip()
                    if not line:
                        continue
                    # Tolerate a malformed line instead of aborting the whole
                    # load (and crashing server boot) on one bad row.
                    try:
                        single_user = json.loads(line)
                    except (ValueError, TypeError) as e:
                        self.user_file_parse_errors += 1
                        logger.error(
                            f"User file {self.user_config_path} line {lineno}: "
                            f"not valid JSON ({e}); skipping. Expected JSONL — "
                            f'one object per line, e.g. {{"username": "alice", "password": "x"}}'
                        )
                        continue
                    # Detect salt$hash format in password field
                    password_val = single_user.get("password", "") if isinstance(single_user, dict) else ""
                    if password_val and _is_salted_hash(password_val):
                        self._add_user_prehashed(single_user)
                    else:
                        self.add_single_user(single_user)
            self.users_loaded_from_file = len(self.users) - before
            # Users provisioned through the user file are the roster an admin
            # explicitly wrote down, so they are authorized by definition. Without
            # this, `allow_all_users: false` plus a user_config_path but no
            # `user_config.users` list would lock out the very people it provisions.
            for username in self.users:
                if username not in self.authorized_users:
                    self.authorized_users.append(username)

    def _initialize_backend(self, auth_method: str, auth_config: dict = None) -> AuthBackend:
        if auth_method == "in_memory":
            return InMemoryAuthBackend()
        elif auth_method == "database":
            db_url = (auth_config or {}).get("database_url") or \
                     os.environ.get("POTATO_DB_CONNECTION", "sqlite:///potato_users.db")
            return DatabaseAuthBackend(db_url)
        elif auth_method == "clerk":
            api_key = os.environ.get("CLERK_API_KEY", "")
            frontend_api = os.environ.get("CLERK_FRONTEND_API", "")
            if not api_key:
                logger.error("CLERK_API_KEY environment variable is not set")
                raise ValueError("CLERK_API_KEY must be set for Clerk authentication")
            return ClerkAuthBackend(api_key, frontend_api)
        elif auth_method == "oauth":
            from potato.auth_backends.oauth_backend import OAuthBackend
            if not auth_config:
                raise ValueError("OAuth authentication requires an 'authentication' config section with 'providers'")
            return OAuthBackend(auth_config)
        elif auth_method == "saml":
            from potato.auth_backends.saml_backend import SAMLBackend
            if not auth_config or not auth_config.get("saml"):
                raise ValueError("SAML authentication requires an 'authentication.saml' section")
            return SAMLBackend(auth_config)
        else:
            logger.error(f"Unknown authentication method: {auth_method}")
            raise ValueError(f"Unknown authentication method: {auth_method}")

    @staticmethod
    def init_from_config(config: dict) -> "UserAuthenticator":
        """Initialize the UserAuthenticator from a configuration dictionary (singleton)."""
        global USER_AUTHENTICATOR_SINGLETON

        if USER_AUTHENTICATOR_SINGLETON is None:
            with _USER_AUTHENTICATOR_LOCK:
                if USER_AUTHENTICATOR_SINGLETON is None:
                    auth_method = config.get("authentication", {}).get("method", "in_memory")
                    user_config_path = config.get("authentication", {}).get("user_config_path", None)
                    require_password = config.get("require_password", True)

                    path_explicit = user_config_path is not None

                    if user_config_path is None:
                        config_dir = os.path.dirname(config['output_annotation_dir'])
                        user_config_path = os.path.join(config_dir, "user_config.json")
                    else:
                        # Don't raise if file doesn't exist — it will be created on first registration
                        if not os.path.isfile(user_config_path):
                            logger.info(f"user_config_path '{user_config_path}' does not exist yet; will be created on first registration")

                    logger.debug(f"User config path: {user_config_path}")

                    auth_config = config.get("authentication", {})

                    # user_config gates self-registration. Default stays True so
                    # existing configs keep open enrolment; setting it to false is
                    # what closes the task to a named roster.
                    user_config = config.get("user_config", {}) or {}
                    allow_all_users = user_config.get("allow_all_users", True)
                    authorized_users = _parse_authorized_users(user_config)

                    # A declared machine annotator is expected by the study just
                    # as a listed person is, so closed enrolment must admit it.
                    # Without this a study that sets
                    # machine_annotators.require_declaration -- which demands
                    # allow_all_users: false -- would lock out the very raters
                    # it declared: they are not on the human roster, so
                    # add_user() would refuse them and they could never log in.
                    #
                    # Merged here rather than in add_user() because the
                    # constructor loads the roster file under this policy, and
                    # because both enrolment and the login check read
                    # authorized_users; folding it in once covers both.
                    try:
                        from potato.annotator_origin import parse_machine_annotators

                        for declared_id in parse_machine_annotators(config):
                            if declared_id not in authorized_users:
                                authorized_users.append(declared_id)
                    except Exception:
                        logger.debug(
                            "machine_annotators roster unavailable while "
                            "building the authorized-user list", exc_info=True)
                    if not allow_all_users and not authorized_users:
                        logger.warning(
                            "user_config.allow_all_users is false but no roster was "
                            "given via user_config.users or "
                            "authentication.user_config_path. Only users already "
                            "present in the auth backend will be able to log in."
                        )

                    USER_AUTHENTICATOR_SINGLETON = UserAuthenticator(
                        user_config_path, auth_method, auth_config,
                        require_password=require_password,
                        allow_all_users=allow_all_users,
                        authorized_users=authorized_users,
                    )
                    USER_AUTHENTICATOR_SINGLETON.user_config_path_explicit = path_explicit

                    # F-036: a user file was explicitly configured and exists, but
                    # produced zero usable users (e.g. wrong format / all rows
                    # invalid). With closed enrolment this is a silently broken
                    # deployment — nobody can log in. Warn prominently.
                    _auth = USER_AUTHENTICATOR_SINGLETON
                    if (path_explicit and os.path.isfile(user_config_path)
                            and _auth.users_loaded_from_file == 0):
                        allow_all = allow_all_users
                        logger.warning(
                            "user_config_path '%s' was configured but loaded 0 users "
                            "(%d malformed line(s)). Expected JSONL — one object per "
                            'line, e.g. {"username": "alice", "password": "x"}. %s',
                            user_config_path, _auth.user_file_parse_errors,
                            ("Open registration is on, so new users can still self-register."
                             if allow_all else
                             "allow_all_users is false, so NO ONE will be able to log in."),
                        )

                    logger.info(f"Initialized UserAuthenticator with method: {auth_method}, require_password: {require_password}")

        return USER_AUTHENTICATOR_SINGLETON

    @staticmethod
    def get_instance():
        global USER_AUTHENTICATOR_SINGLETON
        if USER_AUTHENTICATOR_SINGLETON is None:
            raise ValueError("UserAuthenticator not initialized; call init_from_config first")
        return USER_AUTHENTICATOR_SINGLETON

    @staticmethod
    def authenticate(username: str, password: Optional[str]) -> bool:
        authenticator = UserAuthenticator.get_instance()

        # Clerk accounts live with Clerk; its backend verifies the token itself
        # and learns the user on first sign-in.
        if (not isinstance(authenticator.auth_backend, ClerkAuthBackend)
                and not authenticator.auth_backend.is_valid_username(username)):
            logger.debug(f"Authentication failed: user '{username}' does not exist")
            if password and authenticator.require_password:
                _verify_password(password, _timing_dummy())
            return False

        if not authenticator.require_password:
            logger.debug(f"Passwordless authentication for user: {username}")
            return authenticator.auth_backend.authenticate(username, None)

        # The backends read a None password as a passwordless sign-in. With
        # passwords required, a missing one (POST /auth without a "pass"
        # field) must fail here, or the username alone signs in
        # (GHSA-w8g6-25f8-rx4h). Clerk's token arrives in the same argument.
        if not isinstance(password, str) or not password:
            logger.debug("Authentication failed: no password given for %r", username)
            return False

        return authenticator.auth_backend.authenticate(username, password)

    def add_user(self, username, password: Optional[str], **kwargs):
        """Add a user to the authentication system."""
        # The roster check is independent of password mode. Passwordless only means
        # "no password is required to prove you are alice"; it does not mean anyone
        # may become alice. Previously this was an elif, so `require_password: false`
        # silently disabled closed enrolment entirely.
        if not self.allow_all_users and not self.is_authorized_user(username):
            logger.warning(
                "Rejected registration for '%s': allow_all_users is false and the "
                "user is not in the authorized roster", username
            )
            return "Unauthorized user"
        if not self.require_password:
            logger.debug(f"Passwordless mode - allowing any user: {username}")

        # The username names the account's directory on disk; see usernames.py.
        from potato.server_utils.usernames import colliding_username, username_problem
        problem = username_problem(username)
        if problem:
            logger.warning("Rejected registration for %r: %s", username, problem)
            return problem
        existing = list(self.userlist)
        try:
            from potato.user_state_management import get_user_state_manager
            existing += list(get_user_state_manager().get_user_ids())
        except Exception:
            pass
        clash = colliding_username(username, existing)
        if clash is not None:
            logger.warning("Rejected registration for %r: it shares a directory "
                           "with the existing account %r on case-insensitive "
                           "file systems", username, clash)
            return "That username is already in use on this task."

        result = self.auth_backend.add_user(username, password, **kwargs)
        if result == "Success":
            user_data = {"username": username}
            user_data.update(kwargs)
            self.users[username] = user_data
            self.userlist.append(username)
        return result

    def _add_user_prehashed(self, single_user):
        """Add a user with an already-hashed password (loaded from file)."""
        username = single_user["username"]
        hashed_password = single_user.get("password", "")

        result = self.auth_backend.add_user_prehashed(
            username,
            hashed_password,
            **{k: v for k, v in single_user.items() if k not in ["username", "password"]}
        )

        if result == "Success":
            self.users[username] = single_user
            self.userlist.append(username)

        return result

    def add_single_user(self, single_user):
        """Add a single user to the full user dict."""
        # No roster check here: this is the provisioning path (the user file), and
        # its contents ARE the roster. Self-registration is gated in add_user().
        if not self.require_password:
            logger.debug(f"Passwordless mode - allowing any user: {single_user['username']}")

        if not self.require_password:
            required_keys = ["username"]
        else:
            required_keys = self.required_user_info_keys

        for key in required_keys:
            if key not in single_user:
                logger.error(f"Missing {key} in user info")
                return f"Missing {key} in user info"

        extra = {k: v for k, v in single_user.items() if k not in ["username", "password"]}
        if self.auth_method in ("oauth", "saml") and not single_user.get("password"):
            # A passwordless roster row on an SSO task names someone who signs
            # in through the provider, not a local account.
            extra.setdefault("oauth_provider", None)
        result = self.auth_backend.add_user(
            single_user["username"],
            single_user.get("password"),
            **extra
        )

        if result == "Success":
            self.users[single_user["username"]] = single_user
            self.userlist.append(single_user["username"])

        return result

    def has_settable_password(self, username: str) -> bool:
        """Whether this account's password can be reset here. False for an SSO
        identity, whose provider holds its password."""
        check = getattr(self.auth_backend, "has_settable_password", None)
        if check is None:
            return self.auth_backend.is_valid_username(username)
        return bool(check(username))

    def update_password(self, username: str, new_password: str) -> bool:
        """Update a user's password via the backend."""
        if not self.has_settable_password(username):
            return False
        result = self.auth_backend.update_password(username, new_password)
        if result and username in self.users:
            # Update the stored user dict with the new hash for save_user_config.
            # The OAuth backend keeps local accounts in its own `_local` store;
            # its `users` holds SSO identities only.
            if isinstance(self.users[username], dict):
                store = getattr(getattr(self.auth_backend, "_local", None), "users", None)
                if store is None:
                    store = getattr(self.auth_backend, "users", None)
                self.users[username]["password"] = (
                    store[username] if store and username in store
                    else _hash_password_with_salt(new_password))
        return result

    def _stored_password(self, username: str) -> Any:
        """The password value to write to the user file for ``username``.

        The OAuth and SAML backends keep local password accounts in their
        ``_local`` store and SSO identities in ``users``, where the value is
        the provider's profile rather than a password. Reading ``users`` alone
        wrote local accounts with no password, so after a restart, with
        ``require_password`` on, they failed to load. Their names were then
        free for anyone to take through SSO. An SSO identity is written with
        an empty password: the provider holds it, and the row's
        ``oauth_provider`` / ``saml_attributes`` keep it an SSO identity.
        Returns None when the backend has no entry for the name.
        """
        backend = self.auth_backend
        store = getattr(backend, "users", None) or {}
        local = getattr(backend, "_local", None)
        if local is not None:
            if username in store:
                return ""
            store = getattr(local, "users", None) or {}
        return store.get(username)

    def save_user_config(self):
        """Write the roster, so an account survives a restart.

        Saves for every method except `database`, which persists its own.

        This used to skip `in_memory` unless `authentication.user_config_path`
        was set explicitly -- the default configuration, and the one every
        example ships. An annotator who signed up, worked through the study and
        came back after a restart was told their account did not exist, and the
        sign-up form then accepted the same username with ANY password and
        handed over the directory holding their annotations, because the
        annotator directory is keyed on the username alone. Across a restart
        the username WAS the whole credential. Nothing in the config could
        change that: `secret_key` and `persist_sessions` cover the Flask
        session, not the account.

        The file is written to `authentication.user_config_path` when the
        author names one, and next to the output directory otherwise.
        """
        if self.auth_method == "database":
            logger.debug("User config not saved - using database authentication (DB handles persistence)")
            return

        # Nothing to write, and no file to keep in step: don't create one. A
        # task nobody has registered on should not sprout an empty roster in
        # its directory.
        if not self.userlist and not os.path.isfile(self.user_config_path or ""):
            return

        if self.user_config_path:
            self._write_roster(self.user_config_path)
            if not self._roster_path_announced:
                self._roster_path_announced = True
                logger.info(
                    "Accounts are stored in %s. Keep it with the annotation "
                    "output: without it, a restart forgets every account that "
                    "signed up.", self.user_config_path)
            else:
                logger.debug(f"User info file saved at: {self.user_config_path}")
        else:
            logger.warning("WARNING: user_config_path not specified, user registration info are not saved")

    def _write_roster(self, path: str) -> None:
        """Write the roster to ``path`` readable by the server's user only.

        It holds every account's password hash. Opening it in plain write
        mode gave it the process umask (0644 by default, so any local user could
        read the hashes) and truncated it in place, so a crash mid-write left
        an empty roster. The new file is written beside it (0600, from
        mkstemp) and moved over it; a symlinked path keeps its link.
        """
        import tempfile
        target = os.path.realpath(path)
        fd, tmp = tempfile.mkstemp(prefix=".user_config.", suffix=".tmp",
                                   dir=os.path.dirname(target) or ".")
        try:
            with os.fdopen(fd, "wt", encoding="utf-8") as f:
                for k in self.userlist:
                    user_data = self.users.get(k, {})
                    if isinstance(user_data, dict):
                        output = dict(user_data)
                        stored = self._stored_password(k)
                        if stored is not None:
                            output["password"] = stored
                        f.write(json.dumps(output) + "\n")
                    else:
                        f.write(json.dumps({"username": k}) + "\n")
            os.replace(tmp, target)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    # --- Token-based password reset ---

    def create_reset_token(self, username: str, ttl_hours: int = 24) -> Optional[str]:
        """Create a password reset token for a user.

        Args:
            username: The username to create a token for
            ttl_hours: Token validity in hours (default 24)

        Returns:
            The token string, or None if user doesn't exist
        """
        if not self.auth_backend.is_valid_username(username):
            return None
        if not self.has_settable_password(username):
            # An SSO identity: the link would only fail when used.
            return None

        token = secrets.token_urlsafe(32)
        expires = time.time() + (ttl_hours * 3600)

        with self._token_lock:
            # Invalidate any existing tokens for this user
            self._reset_tokens = {
                t: v for t, v in self._reset_tokens.items()
                if v["username"] != username
            }
            self._reset_tokens[token] = {
                "username": username,
                "expires": expires
            }

        return token

    def validate_reset_token(self, token: str) -> Optional[str]:
        """Validate a reset token and return the username, or None if invalid/expired."""
        with self._token_lock:
            # Clean expired tokens
            now = time.time()
            self._reset_tokens = {
                t: v for t, v in self._reset_tokens.items()
                if v["expires"] > now
            }

            if token not in self._reset_tokens:
                return None
            return self._reset_tokens[token]["username"]

    def consume_reset_token(self, token: str) -> Optional[str]:
        """Validate, delete, and return the username for a reset token. Single-use."""
        with self._token_lock:
            now = time.time()
            self._reset_tokens = {
                t: v for t, v in self._reset_tokens.items()
                if v["expires"] > now
            }

            if token not in self._reset_tokens:
                return None
            username = self._reset_tokens[token]["username"]
            del self._reset_tokens[token]
            return username

    # --- End token management ---

    def is_authorized_user(self, username):
        return username in self.authorized_users

    def is_valid_username(self, username):
        return self.auth_backend.is_valid_username(username)

    def has_credential(self, username):
        return self.auth_backend.has_credential(username)

    def is_valid_password(self, username, password):
        return self.authenticate(username, password)

    def get_clerk_frontend_api(self) -> str:
        if self.auth_method == "clerk" and isinstance(self.auth_backend, ClerkAuthBackend):
            return self.auth_backend.frontend_api
        return ""

    def get_oauth_backend(self):
        if self.auth_method == "oauth":
            return self.auth_backend
        return None

    def get_saml_backend(self):
        if self.auth_method == "saml":
            return self.auth_backend
        return None

    def get_login_providers(self) -> list:
        sso_backend = self.get_oauth_backend() or self.get_saml_backend()
        if sso_backend:
            return sso_backend.get_login_providers()
        return []
