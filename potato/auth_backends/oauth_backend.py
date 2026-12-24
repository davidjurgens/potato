"""
OAuth 2.0 / OpenID Connect Authentication Backend

Supports Google, GitHub, Hugging Face and generic OIDC providers for single
sign-on.
Uses Authlib for OAuth flow management, token exchange, and OIDC discovery.
"""

import logging
import os
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin

from authlib.integrations.flask_client import OAuth

from potato.authentication import (SSO_PASSWORD_ACCOUNT_REFUSAL, AuthBackend,
                                   InMemoryAuthBackend)

logger = logging.getLogger(__name__)

# Well-known OAuth provider configurations
PROVIDER_CONFIGS = {
    "google": {
        "display_name": "Google",
        "server_metadata_url": "https://accounts.google.com/.well-known/openid-configuration",
        "client_kwargs": {"scope": "openid email profile"},
        "icon_class": "fab fa-google",
        "button_class": "oauth-btn-google",
    },
    "github": {
        "display_name": "GitHub",
        "api_base_url": "https://api.github.com/",
        "access_token_url": "https://github.com/login/oauth/access_token",
        "authorize_url": "https://github.com/login/oauth/authorize",
        "client_kwargs": {"scope": "user:email"},
        "icon_class": "fab fa-github",
        "button_class": "oauth-btn-github",
    },
    "huggingface": {
        "display_name": "HuggingFace",
        "server_metadata_url": "https://huggingface.co/.well-known/openid-configuration",
        # `email` and `read-memberships` are granted only when asked for, and a
        # Space grants only the scopes its README lists; see _huggingface_kwargs.
        "client_kwargs": {"scope": "openid profile"},
        "icon_class": "fas fa-robot",
        "button_class": "oauth-btn-huggingface",
    },
}


class OAuthBackend(AuthBackend):
    """Authentication backend using OAuth 2.0 / OIDC providers.

    This backend delegates authentication to external identity providers
    (Google, GitHub, or any OIDC-compliant provider). After a user
    authenticates with the provider, they are mapped to a Potato user
    identity based on the configured identity field (email, username, etc.).
    """

    def __init__(self, auth_config: Dict[str, Any]):
        """Initialize the OAuth backend from authentication config.

        Args:
            auth_config: The 'authentication' section of the Potato YAML config.
                Must contain 'providers' dict with at least one provider.
        """
        self.users = {}  # username -> user profile data
        self.providers_config = auth_config.get("providers", {})
        self.user_identity_field = auth_config.get("user_identity_field", "email")
        self.auto_register = auth_config.get("auto_register", True)
        self.allow_local_login = auth_config.get("allow_local_login", False)
        # Username/password accounts, kept apart from SSO identities so a
        # password can never sign in as an account a provider vouched for.
        self._local = InMemoryAuthBackend()
        self._oauth = None  # Initialized later via init_oauth()
        self._provider_metadata = {}  # Cached display info per provider

        if not self.providers_config:
            raise ValueError(
                "OAuth authentication requires at least one provider in "
                "'authentication.providers'"
            )

        # Build provider metadata for login page rendering
        for name, pconfig in self.providers_config.items():
            well_known = PROVIDER_CONFIGS.get(name, {})
            self._provider_metadata[name] = {
                "name": name,
                "display_name": pconfig.get(
                    "display_name", well_known.get("display_name", name.title())
                ),
                "icon_class": well_known.get("icon_class", "fas fa-sign-in-alt"),
                "button_class": well_known.get("button_class", "oauth-btn-generic"),
            }

        logger.info(
            "OAuth backend initialized with %d provider(s)",
            len(self.providers_config),
        )

    def init_oauth(self, app):
        """Register OAuth providers with the Flask app.

        Must be called after the Flask app is created but before any
        OAuth routes are used.

        Args:
            app: The Flask application instance.
        """
        self._oauth = OAuth(app)

        for name, pconfig in self.providers_config.items():
            well_known = PROVIDER_CONFIGS.get(name, {})

            # Build the registration kwargs
            reg_kwargs = {
                "client_id": self._resolve_env(pconfig.get("client_id", "")),
                "client_secret": self._resolve_env(pconfig.get("client_secret", "")),
            }

            # For well-known providers, use built-in config
            if name == "huggingface":
                reg_kwargs.update(self._huggingface_kwargs(pconfig))
            elif name == "google":
                reg_kwargs["server_metadata_url"] = well_known["server_metadata_url"]
                reg_kwargs["client_kwargs"] = well_known["client_kwargs"]
            elif name == "github":
                reg_kwargs["api_base_url"] = well_known["api_base_url"]
                reg_kwargs["access_token_url"] = well_known["access_token_url"]
                reg_kwargs["authorize_url"] = well_known["authorize_url"]
                # GitHub needs read:org scope if allowed_org is set
                scope = "user:email"
                if pconfig.get("allowed_org"):
                    scope = "user:email read:org"
                reg_kwargs["client_kwargs"] = {"scope": scope}
            elif name == "oidc" or "discovery_url" in pconfig:
                # Generic OIDC provider
                discovery_url = pconfig.get("discovery_url", "")
                if not discovery_url:
                    raise ValueError(
                        f"OIDC provider '{name}' requires 'discovery_url'"
                    )
                reg_kwargs["server_metadata_url"] = discovery_url
                scopes = pconfig.get("scopes", ["openid", "email", "profile"])
                reg_kwargs["client_kwargs"] = {"scope": " ".join(scopes)}

            self._oauth.register(name, **reg_kwargs)
            logger.info("Registered OAuth provider: %s", name)

    @classmethod
    def _huggingface_kwargs(cls, pconfig: Dict[str, Any]) -> Dict[str, Any]:
        """Registration for Sign in with Hugging Face.

        The provider was listed but never registered with its OpenID metadata,
        so the sign-in redirect failed. Inside a Space with ``hf_oauth: true``
        in its README, Hugging Face creates the OAuth app and passes it in
        ``OAUTH_CLIENT_ID``, ``OAUTH_CLIENT_SECRET``, ``OAUTH_SCOPES`` and
        ``OPENID_PROVIDER_URL``; those fill whatever the config leaves out.
        Outside a Space the config supplies the client id and secret of an app
        created at huggingface.co/settings/applications.
        """
        kwargs: Dict[str, Any] = {}
        if not cls._resolve_env(pconfig.get("client_id", "")):
            kwargs["client_id"] = os.environ.get("OAUTH_CLIENT_ID", "")
        if not cls._resolve_env(pconfig.get("client_secret", "")):
            kwargs["client_secret"] = os.environ.get("OAUTH_CLIENT_SECRET", "")
        discovery = pconfig.get("discovery_url")
        if not discovery:
            base = os.environ.get("OPENID_PROVIDER_URL") or "https://huggingface.co"
            discovery = base.rstrip("/") + "/.well-known/openid-configuration"
        kwargs["server_metadata_url"] = discovery
        scopes = pconfig.get("scopes")
        if isinstance(scopes, str):
            scopes = scopes.split()
        if not scopes:
            scopes = (os.environ.get("OAUTH_SCOPES") or "openid profile").split()
        scopes = list(scopes)
        # An organization check reads the user's memberships, which need
        # their own scope.
        if pconfig.get("allowed_org") and "read-memberships" not in scopes:
            scopes.append("read-memberships")
        kwargs["client_kwargs"] = {"scope": " ".join(scopes)}
        return kwargs

    def get_oauth_client(self, provider_name: str):
        """Get the Authlib OAuth client for a provider.

        Args:
            provider_name: The provider key (e.g. 'google', 'github', 'oidc').

        Returns:
            The Authlib OAuth client, or None if provider not found.
        """
        if self._oauth is None:
            logger.error("OAuth not initialized — call init_oauth(app) first")
            return None
        client = getattr(self._oauth, provider_name, None)
        if client is None:
            logger.error("Unknown OAuth provider: %s", provider_name)
        return client

    def get_login_providers(self) -> List[Dict[str, str]]:
        """Return display metadata for all configured providers.

        Used by the login template to render SSO buttons.

        Returns:
            List of dicts with keys: name, display_name, icon_class, button_class, login_url
        """
        providers = []
        for name, meta in self._provider_metadata.items():
            providers.append({
                **meta,
                "login_url": f"/auth/login/{name}",
            })
        return providers

    def extract_user_id(self, profile: Dict[str, Any], provider_name: str = None) -> str:
        """Extract the Potato user identity from an OAuth profile.

        Args:
            profile: The user profile dict from the OAuth provider.
            provider_name: The provider name (for fallback logic).

        Returns:
            The user identity string.

        Raises:
            ValueError: If no usable identity field is found.
        """
        field = self.user_identity_field

        # An address the provider says it has not verified is anybody's to
        # type: a generic OIDC provider lets a user set any email. Used as
        # the account name, it signed the typist in as that person.
        if profile.get("email_verified") is False:
            unverified_email = True
        else:
            unverified_email = False

        # Try the configured field first
        if field == "email" and profile.get("email"):
            if unverified_email:
                raise ValueError("the provider has not verified this email address")
            return profile["email"]
        if field == "username":
            # GitHub uses 'login', others may use 'preferred_username'
            for key in ("login", "preferred_username", "username"):
                if profile.get(key):
                    return profile[key]
        if field == "sub" and profile.get("sub"):
            return str(profile["sub"])
        if field == "name" and profile.get("name"):
            return profile["name"]

        # Fallback chain: email -> login -> sub
        if profile.get("email") and not unverified_email:
            return profile["email"]
        if profile.get("login"):
            return profile["login"]
        if profile.get("sub"):
            return str(profile["sub"])

        raise ValueError(
            f"Cannot extract user identity from OAuth profile. "
            f"Configured field '{field}' not found, and no fallback available. "
            f"Profile keys: {list(profile.keys())}"
        )

    def check_restrictions(self, provider_name: str, profile: Dict[str, Any]) -> tuple:
        """Check domain/org restrictions for a provider.

        Args:
            provider_name: The provider key.
            profile: The user profile dict.

        Returns:
            Tuple of (allowed: bool, reason: str). reason is empty if allowed.
        """
        pconfig = self.providers_config.get(provider_name, {})

        # Check Google domain restriction
        allowed_domain = pconfig.get("allowed_domain")
        if allowed_domain:
            email = profile.get("email", "")
            if email and profile.get("email_verified") is False:
                return False, ("Access is restricted to %s accounts, and the "
                               "provider has not verified your email address."
                               % allowed_domain)
            domain = email.split("@")[-1] if "@" in email else ""
            if domain.lower() != allowed_domain.lower():
                return False, (
                    f"Access restricted to {allowed_domain} accounts. "
                    f"Your email domain ({domain}) is not allowed."
                )

        # GitHub org restriction is checked separately via API (see routes)
        # We store the config here for routes to use
        # Note: allowed_org check requires an API call with the user's token,
        # which happens in the route handler, not here.

        return True, ""

    # --- AuthBackend interface ---

    def authenticate(self, username: str, password: Optional[str]) -> bool:
        """Check a username/password sign-in.

        SSO identities sign in only through the provider redirect, which sets
        the session itself and never calls this. This used to return True for
        any username the provider had registered, whatever password came with
        it, so the password form signed anyone in as any SSO user. Only local
        accounts are checked here, and only when allow_local_login is on.
        """
        if not self.allow_local_login or username in self.users:
            return False
        return self._local.authenticate(username, password)

    def add_user(self, username: str, password: Optional[str], **kwargs) -> str:
        """Register a user: an SSO identity from the callback, or a local account."""
        if "oauth_provider" in kwargs:
            if username not in self.users and self._local.has_credential(username):
                return SSO_PASSWORD_ACCOUNT_REFUSAL
            if username in self.users:
                self.users[username].update(kwargs)
            else:
                self.users[username] = kwargs
            return "Success"
        if not self.allow_local_login:
            return ("This task signs in through single sign-on only. "
                    "Use a sign-in button above.")
        if username in self.users:
            return "Duplicate user"
        return self._local.add_user(username, password, **kwargs)

    def add_user_prehashed(self, username: str, hashed_password: str, **kwargs) -> str:
        if not self.allow_local_login:
            return "Local accounts are disabled"
        return self._local.add_user_prehashed(username, hashed_password, **kwargs)

    def is_valid_username(self, username: str) -> bool:
        """True for an SSO identity or a local account."""
        return username in self.users or self._local.is_valid_username(username)

    def has_credential(self, username: str) -> bool:
        """An identity from the provider, or a local account with a password."""
        return username in self.users or self._local.has_credential(username)

    def update_password(self, username: str, new_password: str) -> bool:
        """Set a local account's password. An SSO identity has no password
        here (its provider manages it), so that is refused with False.

        This raised NotImplementedError for every account, so in mixed mode
        the admin reset link, /reset/<token> and `potato reset-password` all
        failed with a server error for the local accounts they exist for.
        """
        if username in self.users or not self._local.is_valid_username(username):
            return False
        return self._local.update_password(username, new_password)

    def has_settable_password(self, username: str) -> bool:
        """Only local accounts have a password Potato can set."""
        return username not in self.users and self._local.is_valid_username(username)

    def get_all_users(self) -> list:
        """Return every SSO identity and local account."""
        return list(self.users.keys()) + [
            u for u in self._local.users if u not in self.users]

    @staticmethod
    def huggingface_org_check(profile: Dict[str, Any], allowed_org: str) -> tuple:
        """Whether a Hugging Face profile belongs to ``allowed_org``.

        Returns ``(allowed, reason, orgs)``. ``allowed_org`` is matched
        against each organization's handle (``preferred_username``) or its
        id (``sub``, which survives a rename), never its display ``name``:
        an organization's owners write that freely, so any account could
        found an org displayed as "acme-lab". The memberships arrive only
        with the ``read-memberships`` scope; a profile without them is
        refused, because "no list" cannot be told apart from "not a member".
        """
        listed = profile.get("orgs")
        if listed is None:
            listed = profile.get("organizations")
        if not isinstance(listed, list):
            return False, ("This task is limited to members of the "
                           f"'{allowed_org}' Hugging Face organization, and the "
                           "sign-in did not include your memberships (the "
                           "read-memberships scope)."), []
        orgs, ids = [], set()
        for org in listed:
            if not isinstance(org, dict):
                continue
            if org.get("preferred_username"):
                orgs.append(str(org["preferred_username"]).lower())
            if org.get("sub"):
                ids.add(str(org["sub"]))
        wanted = allowed_org.strip()
        if wanted.lower() in orgs or wanted in ids:
            return True, "", orgs
        return False, (f"Access restricted to members of the '{allowed_org}' "
                       "Hugging Face organization."), orgs

    def get_allowed_org(self, provider_name: str) -> Optional[str]:
        """Get the allowed_org restriction for a provider, if any."""
        return self.providers_config.get(provider_name, {}).get("allowed_org")

    # --- Helpers ---

    @staticmethod
    def _resolve_env(value: str) -> str:
        """Resolve ${ENV_VAR} references in a config value."""
        if not isinstance(value, str):
            return value
        if value.startswith("${") and value.endswith("}"):
            env_name = value[2:-1]
            resolved = os.environ.get(env_name, "")
            if not resolved:
                logger.warning(
                    "Environment variable referenced in OAuth config is not set"
                )
            return resolved
        return value
