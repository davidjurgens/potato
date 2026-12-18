"""
CLI password reset utility for the Potato annotation platform.

Usage:
    python potato/flask_server.py reset-password <config.yaml> --username <user>
"""

import getpass
import logging
import sys

from potato.server_utils.config_module import init_config, config
from potato.authentication import UserAuthenticator

logger = logging.getLogger(__name__)


def cli_reset_password(args):
    """Reset a user's password from the command line.

    Args:
        args: Parsed command-line arguments (must include config_file, optionally username)
    """
    # Initialize config (loads YAML, sets up paths)
    init_config(args)

    # Initialize authenticator from config
    authenticator = UserAuthenticator.init_from_config(config)

    # Get username
    username = args.username
    if not username:
        username = input("Username: ").strip()
        if not username:
            print("Error: Username is required.")
            sys.exit(1)

    # Check that user exists. A name the config gives a role (an admin, an
    # adjudicator, a solo-mode owner) cannot be registered by its owner, so
    # this command, run on the server, may create it.
    # So may a name that already owns annotations and has no account, such as
    # a coder whose codes were loaded from human_annotations_file: /register
    # refuses it, so that a stranger cannot adopt the work.
    from potato.server_utils.rbac import RBACManager
    from potato.server_utils.usernames import has_stored_state
    creating = False
    if not authenticator.is_valid_username(username):
        if not (RBACManager(config).is_reserved_username(username)
                or has_stored_state(config.get("output_annotation_dir"), username)):
            print(f"Error: User '{username}' does not exist.")
            sys.exit(1)
        creating = True
    if not creating and not authenticator.has_settable_password(username):
        print(f"Error: '{username}' signs in through SSO; its password is "
              f"managed by the identity provider.")
        sys.exit(1)

    # Get new password
    new_password = getpass.getpass("New password: ")
    confirm_password = getpass.getpass("Confirm password: ")

    if new_password != confirm_password:
        print("Error: Passwords do not match.")
        sys.exit(1)

    if not new_password:
        print("Error: Password cannot be empty.")
        sys.exit(1)

    if creating:
        result = authenticator.add_user(username, new_password)
        if result != "Success":
            print(f"Error: could not create '{username}': {result}")
            sys.exit(1)
        authenticator.save_user_config()
        print(f"Created the account '{username}'.")
        return

    # Update password
    if authenticator.update_password(username, new_password):
        authenticator.save_user_config()
        # As the web resets do: the sessions and API tokens signed in with
        # the old password end. A running server reads the revocation file
        # when it changes.
        from potato.server_utils.session_revocation import revoke
        from potato.server_utils.user_tokens import revoke_all_for_user
        revoke(config, username)
        revoked = revoke_all_for_user(config, username, by="password reset")
        print(f"Password for '{username}' has been reset successfully.")
        if revoked:
            print(f"Revoked {revoked} API token(s) of '{username}'.")
    else:
        print(f"Error: Failed to reset password for '{username}'.")
        sys.exit(1)
