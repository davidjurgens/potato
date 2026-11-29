"""A copy of a task config that is safe to hand to an agent or a page.

A config carries secrets at every depth: ``ai_support.ai_config.api_key``,
``database.password``, a crowd platform's ``token``, OIDC ``client_secret``,
a password inside ``authentication.database_url``. Writing one as
``${OPENAI_API_KEY}`` does not keep it out, because the variable is expanded
when the config loads, so the live dict holds the value.

``redacted_config`` walks the whole tree and replaces:

* every scalar under a key whose name is a secret's name (``api_key``,
  ``password``, ``client_secret``, and the plurals ``api_keys``, ``tokens``)
  or ends like one (``hf_token``, ``db_password``, ``x-api-key``), including
  each item of a list or mapping held under such a key;
* secrets inside URLs: the ``user:password@`` password, a token used as the
  whole ``token@`` user part, and secret-named query parameters
  (``?key=``, ``?token=``, ``?api_key=``, ``?sig=``);
* the path and query of every webhook URL under ``webhooks``, since a Discord
  or Slack webhook URL is itself the credential;
* ``AccountKey=``, ``SharedAccessKey=``, ``Password=`` and ``Pwd=`` values in
  a connection string;
* any occurrence of the value of an environment variable whose name says it is
  a secret (``*KEY*``, ``*TOKEN*``, ``*SECRET*``, ``*PASSWORD*``), which
  catches a ``${VAR}`` placed under a key with an ordinary name, alone or
  inside a longer string such as ``Bearer ${VAR}``.

Booleans stay, so ``require_password: true`` still reads as what it is.
"""

from __future__ import annotations

import os
import re
from typing import Any, Dict, Iterable, Optional

REDACTED = "[redacted]"

#: Key names that hold a secret, compared after lower-casing and turning ``-``
#: into ``_``. Matched whole, not as substrings: ``text_key`` and ``state_key``
#: are options, and ``max_tokens`` is a number. Plurals are listed one by one:
#: stripping a trailing ``s`` in general would turn ``max_tokens`` into a
#: ``*_token`` and ``private_keys`` (a list of field names) into a secret.
SECRET_KEY_NAMES = frozenset({
    "api_key", "apikey", "token", "secret", "secret_key", "password", "passwd",
    "pass", "passphrase", "authorization", "access_token", "refresh_token",
    "id_token", "bearer", "client_secret", "private_key", "credentials",
    "aws_access_key_id", "aws_secret_access_key", "admin_api_key",
    "session_token", "cookie", "signing_key", "webhook_secret",
    "subscription_key", "connection_string", "account_key", "sas_token",
    "api_keys", "tokens", "secrets", "passwords", "access_tokens",
})

#: Endings that mark a secret on a key name not listed above.
SECRET_KEY_SUFFIXES = (
    "_api_key", "_apikey", "_token", "_secret", "_secret_key", "_password",
    "_passwd", "_access_key", "_access_key_id", "_private_key", "_credentials",
    "_subscription_key", "_connection_string", "_account_key",
)

#: URL query parameters that carry a secret, beyond ``is_secret_key`` names.
_SECRET_QUERY_NAMES = frozenset({"key", "sig", "signature", "code", "auth"})

#: Environment variable names whose values are secrets.
_SECRET_ENV_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL",
                              re.IGNORECASE)

#: Shorter values are too likely to occur as ordinary config text ("true",
#: "8000") to be matched against the environment.
_MIN_ENV_SECRET_LENGTH = 8

#: The user part of a URL: ``scheme://user:password@`` or ``scheme://token@``.
#: A user name with a password stays, since it says which account is used; a
#: user part with no password is a token as often as a name, so it goes.
_URL_USERINFO = re.compile(r"(?P<head>[a-zA-Z][a-zA-Z0-9+.\-]*://)"
                           r"(?P<user>[^/\s:@]*)(?::(?P<password>[^@\s/]*))?@")

#: ``?name=value`` and ``&name=value`` in a URL.
_QUERY_PARAM = re.compile(r"(?P<sep>[?&])(?P<name>[^=&#\s]+)=(?P<value>[^&#\s]*)")

#: Secret fields of an ODBC/ADO/Azure connection string.
_CONNECTION_SECRET = re.compile(
    r"(?P<name>AccountKey|SharedAccessKey|Password|Pwd)=(?P<value>[^;]+)",
    re.IGNORECASE)

_WEBHOOK_URL = re.compile(r"^(?P<origin>[a-zA-Z][a-zA-Z0-9+.\-]*://[^/?#\s]+)[/?#].*$")


def _normal(name: str) -> str:
    return name.strip().lower().replace("-", "_")


def is_secret_key(name: Any) -> bool:
    """Whether a config key's name says its value is a secret."""
    if not isinstance(name, str):
        return False
    key = _normal(name)
    return key in SECRET_KEY_NAMES or key.endswith(SECRET_KEY_SUFFIXES)


def _environment_secrets(environ: Optional[Dict[str, str]] = None) -> tuple:
    env = os.environ if environ is None else environ
    values = {
        value for name, value in env.items()
        if _SECRET_ENV_NAME.search(name) and isinstance(value, str)
        and len(value) >= _MIN_ENV_SECRET_LENGTH}
    # Longest first, so a secret that contains another is replaced whole.
    return tuple(sorted(values, key=len, reverse=True))


def _redact_userinfo(match: "re.Match") -> str:
    if match.group("password") is not None:
        return f"{match.group('head')}{match.group('user')}:{REDACTED}@"
    return f"{match.group('head')}{REDACTED}@"


def _redact_query(match: "re.Match") -> str:
    name = match.group("name")
    if is_secret_key(name) or _normal(name) in _SECRET_QUERY_NAMES:
        return f"{match.group('sep')}{name}={REDACTED}"
    return match.group(0)


def _redact_string(value: str, env_secrets: tuple) -> str:
    for secret in env_secrets:
        if secret in value:
            value = value.replace(secret, REDACTED)
    value = _URL_USERINFO.sub(_redact_userinfo, value)
    if "://" in value:
        value = _QUERY_PARAM.sub(_redact_query, value)
    return _CONNECTION_SECRET.sub(
        lambda m: f"{m.group('name')}={REDACTED}", value)


def _redact_all(value: Any) -> Any:
    """Every scalar leaf of ``value`` redacted; booleans and empties kept."""
    if isinstance(value, dict):
        return {k: _redact_all(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_all(v) for v in value]
    if value in (None, "") or isinstance(value, bool):
        return value
    return REDACTED


def _walk(value: Any, env_secrets: tuple, in_webhooks: bool = False) -> Any:
    if isinstance(value, dict):
        out = {}
        for key, child in value.items():
            if is_secret_key(key):
                out[key] = _redact_all(child)
            elif in_webhooks and isinstance(key, str) and _normal(key).endswith("url") \
                    and isinstance(child, str):
                out[key] = _WEBHOOK_URL.sub(
                    lambda m: f"{m.group('origin')}/{REDACTED}",
                    _redact_string(child, env_secrets))
            else:
                out[key] = _walk(child, env_secrets, in_webhooks)
        return out
    if isinstance(value, (list, tuple)):
        return [_walk(child, env_secrets, in_webhooks) for child in value]
    if isinstance(value, str):
        return _redact_string(value, env_secrets)
    return value


def redacted_config(config: Dict[str, Any], *,
                    drop: Iterable[str] = (),
                    environ: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """A deep copy of ``config`` with every secret replaced by ``[redacted]``.

    Top-level keys in ``drop`` and keys starting with ``_`` (server-internal
    state) are left out entirely. ``config`` itself is not modified.
    """
    dropped = set(drop)
    env_secrets = _environment_secrets(environ)
    out = {}
    for key, value in config.items():
        if key in dropped or (isinstance(key, str) and key.startswith("_")):
            continue
        out[key] = _walk({key: value}, env_secrets,
                         in_webhooks=(key == "webhooks"))[key]
    return out
