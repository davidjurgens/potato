"""SSH and SFTP against a provisioned host.

Every VM provider needs the same four things — wait until the machine accepts
connections, run a command, push the bundle up, pull annotations back down — so
they live here once rather than in each provider.

The reason this exists at all rather than a pure-API bootstrap: DigitalOcean
caps cloud-init `user_data` at 64 KB, which a bundle with data files exceeds
immediately. SSH also delivers `logs` and `pull` for free, so one dependency
covers three of the five provider verbs.

paramiko is an optional dependency (`pip install potato-annotation[deploy]`),
imported lazily so that importing a provider module never requires it.
"""

from __future__ import annotations

import io
import logging
import os
import posixpath
import shlex
import stat
import shutil
import tarfile
import tempfile
import time
from dataclasses import dataclass
from typing import Iterator, List, Optional

from potato.deploy.providers.base import ProviderError

logger = logging.getLogger(__name__)

# Databases that must be snapshotted rather than copied. See sqlite_safe_fetch.
WAL_DATABASES = ("project.sqlite", "datasets.sqlite")

# Regenerable, large, or a credential. None of it is worth pulling.
PULL_EXCLUDES = (".item_cache.sqlite", "admin_api_key.txt", "__pycache__")


def _paramiko():
    try:
        import paramiko
    except ImportError as exc:
        raise ProviderError(
            "This provider needs paramiko for SSH. Install it with:\n"
            "    pip install 'potato-annotation[deploy]'") from exc
    return paramiko


@dataclass
class CommandResult:
    command: str
    exit_status: int
    stdout: str = ""
    stderr: str = ""

    @property
    def ok(self) -> bool:
        return self.exit_status == 0

    def output(self) -> str:
        return (self.stdout + self.stderr).strip()


def generate_keypair(comment: str = "potato-deploy") -> tuple:
    """A fresh ed25519 keypair, as (private_openssh, public_openssh).

    Generated per deployment and never reused, so revoking one deployment's
    access cannot affect another and nothing touches the operator's own ~/.ssh.

    Generated through `cryptography` rather than paramiko: paramiko's RSAKey and
    ECDSAKey have a `generate` classmethod but Ed25519Key does not, in any
    version. `cryptography` is a paramiko dependency, so it is present whenever
    this code can run at all.
    """
    _paramiko()      # fail with the install hint if the extra is missing
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey)
    except ImportError as exc:      # pragma: no cover - paramiko requires it
        raise ProviderError(
            "Generating a deploy key needs the `cryptography` package, which "
            "paramiko normally installs. Try: pip install --upgrade paramiko"
        ) from exc

    key = Ed25519PrivateKey.generate()
    private = key.private_bytes(
        serialization.Encoding.PEM,
        # OpenSSH format, not PKCS8: this is what sshd and paramiko read back.
        serialization.PrivateFormat.OpenSSH,
        serialization.NoEncryption()).decode("ascii")
    public_blob = key.public_key().public_bytes(
        serialization.Encoding.OpenSSH,
        serialization.PublicFormat.OpenSSH).decode("ascii")
    return private, f"{public_blob} {comment}"


class HostKeyMismatch(ProviderError):
    """The host presented a different SSH host key from the one recorded."""


def host_key_text(key) -> str:
    """A paramiko host key as ``"<type> <base64>"``, the known_hosts form."""
    return f"{key.get_name()} {key.get_base64()}"


def host_key_fingerprint(text: str) -> str:
    """``SHA256:...``, as ``ssh-keygen -lf`` and the ssh client print it."""
    import base64
    import hashlib
    blob = base64.b64decode(text.split(" ", 1)[1])
    digest = base64.b64encode(hashlib.sha256(blob).digest()).decode("ascii")
    return "SHA256:" + digest.rstrip("=")


class SSHSession:
    """A connection to one host, opened lazily and reused.

    The host key is trusted on first use. A deployment's first connection
    records the key the host presents (``on_new_host_key``), and every later
    connection must present the same key (``host_key``) or nothing is sent.
    The first connection cannot be checked against anything, because the
    machine was created moments before and its key exists nowhere else.
    Later connections carry the environment file with the study's secrets, so
    a changed key stops them.
    """

    def __init__(self, host: str, *, username: str = "root",
                 private_key_pem: Optional[str] = None,
                 port: int = 22, console=None,
                 host_key: Optional[str] = None,
                 on_new_host_key=None,
                 host_key_reset_hint: str = ""):
        self.host = host
        self.username = username
        self.private_key_pem = private_key_pem
        self.port = port
        self.console = console or logger.info
        self.host_key = host_key or None
        self.on_new_host_key = on_new_host_key
        self.host_key_reset_hint = host_key_reset_hint
        self._client = None

    # -- connection ----------------------------------------------------

    def _load_key(self):
        paramiko = _paramiko()
        if not self.private_key_pem:
            return None
        for key_class in (paramiko.Ed25519Key, paramiko.RSAKey, paramiko.ECDSAKey):
            try:
                return key_class.from_private_key(io.StringIO(self.private_key_pem))
            except Exception:
                continue
        raise ProviderError("Could not parse the stored deploy key.")

    def connect(self, timeout: int = 20):
        if self._client is not None:
            return self._client
        paramiko = _paramiko()
        session = self

        class TrustOnFirstUse(paramiko.MissingHostKeyPolicy):
            # Paramiko asks this policy only when it knows no key for the
            # host: the first connection. Later connections register the
            # recorded key below, and paramiko compares the two itself.
            def missing_host_key(self, client, hostname, key):
                seen = host_key_text(key)
                if session.host_key is None:
                    session.host_key = seen
                    if session.on_new_host_key is not None:
                        session.on_new_host_key(seen)
                    return
                if seen != session.host_key:
                    raise HostKeyMismatch(session._mismatch_message(seen))

        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(TrustOnFirstUse())
        if self.host_key:
            # A known key also fixes the key type paramiko asks the host for.
            # Without it the host offers whichever type paramiko prefers, and
            # a change in that order would read as a changed key.
            name = (self.host if self.port == 22
                    else f"[{self.host}]:{self.port}")
            try:
                entry = paramiko.hostkeys.HostKeyEntry.from_line(
                    f"{name} {self.host_key}")
            except Exception:       # InvalidHostKey, or a key type it lacks
                entry = None
            if entry is None or entry.key is None:
                raise ProviderError(
                    f"The recorded SSH host key for {self.host} cannot be read."
                    + ("\n" + self.host_key_reset_hint
                       if self.host_key_reset_hint else ""))
            client.get_host_keys().add(name, entry.key.get_name(), entry.key)
        try:
            client.connect(hostname=self.host, port=self.port,
                           username=self.username, pkey=self._load_key(),
                           timeout=timeout, allow_agent=False,
                           look_for_keys=False)
        except paramiko.BadHostKeyException as exc:
            client.close()
            raise HostKeyMismatch(
                self._mismatch_message(host_key_text(exc.key))) from None
        except BaseException:
            client.close()
            raise
        self._client = client
        return client

    def _mismatch_message(self, seen: str) -> str:
        message = (
            f"The SSH host key of {self.host} is not the one recorded when "
            f"Potato first connected to it, so nothing was sent.\n"
            f"    recorded: {host_key_fingerprint(self.host_key)}\n"
            f"    now:      {host_key_fingerprint(seen)}\n"
            "The key changes when the server is rebuilt or reinstalled. If "
            "nothing like that happened, something between you and the host "
            "may be intercepting the connection.")
        if self.host_key_reset_hint:
            message += "\n" + self.host_key_reset_hint
        return message

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()

    # -- waiting -------------------------------------------------------

    def wait_for_ssh(self, timeout: int = 300, interval: int = 5) -> None:
        """Block until the host accepts an SSH connection.

        A droplet reports `active` well before sshd is listening. Conflating the
        two is the classic source of "it just hangs" reports, so this gets its
        own wait and its own message, separate from waiting on cloud-init.
        """
        deadline = time.time() + timeout
        last_error = None
        while time.time() < deadline:
            try:
                self.connect(timeout=10)
                return
            except HostKeyMismatch:
                # Retrying cannot change the key, and the message says what to do.
                raise
            except Exception as exc:
                last_error = exc
                self._client = None
                time.sleep(interval)
        raise ProviderError(
            f"{self.host} never accepted an SSH connection within {timeout}s. "
            f"Last error: {last_error}")

    def wait_for_cloud_init(self, timeout: int = 900) -> None:
        """Block until first-boot provisioning finishes.

        Separate from wait_for_ssh: sshd comes up minutes before Docker is
        installed and the image is pulled. On failure the tail of
        cloud-init-output.log is surfaced, because the status code alone says
        nothing about what broke.
        """
        result = self.run("cloud-init status --wait || true", timeout=timeout)
        combined = result.output()
        if "status: done" in combined:
            return
        if "status: error" in combined or not result.ok:
            log = self.run(
                "tail -n 40 /var/log/cloud-init-output.log 2>/dev/null || true")
            raise ProviderError(
                "First-boot provisioning failed on the host.\n"
                f"cloud-init reported: {combined.strip() or '(no output)'}\n"
                f"Last lines of /var/log/cloud-init-output.log:\n{log.output()}")

    def wait_for_http(self, url: str, timeout: int = 600,
                      interval: int = 5) -> bool:
        """Poll a URL until it answers. Returns False rather than raising."""
        import requests

        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                response = requests.get(url, timeout=10, verify=False)
                if response.status_code < 500:
                    return True
            except Exception:
                pass
            time.sleep(interval)
        return False

    # -- commands ------------------------------------------------------

    @property
    def needs_sudo(self) -> bool:
        """Ubuntu images on Lightsail, EC2 and OpenStack log in as `ubuntu`."""
        return self.username != "root"

    def _privileged(self, command: str) -> str:
        """Run as root whatever the login. ``-n``: fail rather than prompt."""
        if not self.needs_sudo:
            return command
        return f"sudo -n sh -c {shlex.quote(command)}"

    def _hand_to_login(self, path: str) -> None:
        """Give a file root made to the login, so the login's SFTP can read it.

        A file made under umask 077 through sudo is root's alone. Nothing to do
        when the login is root.
        """
        if not self.needs_sudo:
            return
        result = self.run(f"chown {shlex.quote(self.username)} {shlex.quote(path)}")
        if not result.ok:
            raise ProviderError(
                f"Could not give {path} to {self.username} on the host so it can "
                f"be downloaded: {result.output()}")

    def run(self, command: str, *, timeout: int = 300,
            check: bool = False) -> CommandResult:
        client = self.connect()
        command = self._privileged(command)
        try:
            _stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
            out = stdout.read().decode("utf-8", "replace")
            err = stderr.read().decode("utf-8", "replace")
            status = stdout.channel.recv_exit_status()
        except Exception as exc:
            raise ProviderError(f"SSH command failed on {self.host}: {exc}") from exc
        result = CommandResult(command, status, out, err)
        if check and not result.ok:
            raise ProviderError(
                f"Command failed on {self.host} (exit {status}): {command}\n"
                f"{result.output()[:800]}")
        return result

    def stream(self, command: str) -> Iterator[str]:
        client = self.connect()
        _stdin, stdout, _stderr = client.exec_command(self._privileged(command),
                                                      get_pty=True)
        for line in iter(stdout.readline, ""):
            yield line.rstrip("\n")

    # -- file transfer -------------------------------------------------

    def put_archive(self, local_dir: str, remote_dir: str) -> int:
        """Upload a directory as one tarball and unpack it remotely.

        One transfer rather than thousands: a bundle is typically several
        hundred small files, and per-file SFTP round trips over a fresh droplet
        turn seconds into minutes.
        """
        with tempfile.NamedTemporaryFile(suffix=".tar.gz", delete=False) as handle:
            archive_path = handle.name
        try:
            with tarfile.open(archive_path, "w:gz") as archive:
                for entry in sorted(os.listdir(local_dir)):
                    archive.add(os.path.join(local_dir, entry), arcname=entry)
            size = os.path.getsize(archive_path)

            self.run(f"mkdir -p {remote_dir}", check=True)
            # A fixed name in the host's shared /tmp could be pre-created or
            # swapped by another user there before tar unpacks it into the app.
            remote_archive = posixpath.join(
                "/tmp", f"potato-bundle-{os.urandom(8).hex()}.tar.gz")
            client = self.connect()
            sftp = client.open_sftp()
            try:
                # Mode first, as in put_text: the bundle carries the task's
                # config, and a world-readable moment is still a disclosure.
                # "x": O_EXCL, so a file already at that name is an error
                # rather than written through.
                with sftp.file(remote_archive, "wx") as handle, \
                        open(archive_path, "rb") as source:
                    handle.chmod(0o600)
                    shutil.copyfileobj(source, handle)
            finally:
                sftp.close()
            self.run(f"tar -xzf {remote_archive} -C {remote_dir} && "
                     f"rm -f {remote_archive}", check=True)
            return size
        finally:
            os.unlink(archive_path)

    def put_text(self, content: str, remote_path: str, *, mode: int = 0o644) -> None:
        """Write a file remotely, setting its mode before its contents land.

        The mode matters: this carries the environment file holding the Flask
        signing key and the admin API key, and a world-readable moment is still
        a disclosure on a shared host.
        """
        client = self.connect()
        target = remote_path
        if self.needs_sudo:
            # SFTP writes as the login, which cannot write under /opt. Stage in
            # /tmp at the final mode, then install as root.
            target = f"/tmp/.potato-{os.urandom(6).hex()}"
        sftp = client.open_sftp()
        try:
            with sftp.file(target, "w") as handle:
                handle.chmod(mode)
                handle.write(content)
        finally:
            sftp.close()
        if target != remote_path:
            self.run(f"install -m {mode:o} -o root -g root {shlex.quote(target)} "
                     f"{shlex.quote(remote_path)} && rm -f {shlex.quote(target)}",
                     check=True)

    def fetch_dir(self, remote_dir: str, local_dir: str,
                  excludes: tuple = PULL_EXCLUDES) -> List[str]:
        """Recursively download a directory. Returns the relative paths written."""
        if self.needs_sudo:
            return self._fetch_dir_as_archive(remote_dir, local_dir, excludes)
        client = self.connect()
        sftp = client.open_sftp()
        written: List[str] = []
        try:
            self._fetch_recursive(sftp, remote_dir, local_dir, excludes, "", written)
        finally:
            sftp.close()
        return written

    def _fetch_dir_as_archive(self, remote_dir: str, local_dir: str,
                              excludes: tuple) -> List[str]:
        """Pack as root, download one file, unpack locally.

        A non-root login cannot be relied on to read files the container wrote
        as uid 1000; Ubuntu's `ubuntu` user happens to be 1000, an OpenStack
        image's login often is not.
        """
        probe = self.run(f"test -d {shlex.quote(remote_dir)}")
        if not probe.ok:
            return []
        remote_archive = f"/tmp/potato-pull-{os.urandom(6).hex()}.tar.gz"
        exclude_args = " ".join(f"--exclude={shlex.quote(e)}" for e in excludes)
        with tempfile.NamedTemporaryFile(suffix=".tar.gz", delete=False) as handle:
            local_archive = handle.name
        try:
            try:
                # The archive holds every annotation: mode 0600, handed to the
                # login so SFTP can read it, rather than readable by every user
                # on the host.
                self.run(f"umask 077 && tar -czf {remote_archive} {exclude_args} "
                         f"-C {shlex.quote(remote_dir)} .", check=True, timeout=900)
                self._hand_to_login(remote_archive)
                client = self.connect()
                sftp = client.open_sftp()
                try:
                    sftp.get(remote_archive, local_archive)
                finally:
                    sftp.close()
            finally:
                self.run(f"rm -f {remote_archive}")
            return _safe_extract(local_archive, local_dir)
        finally:
            os.unlink(local_archive)

    def _fetch_recursive(self, sftp, remote_dir, local_dir, excludes,
                         prefix, written) -> None:
        try:
            entries = sftp.listdir_attr(remote_dir)
        except IOError:
            return
        for entry in entries:
            if entry.filename in excludes:
                continue
            relative = posixpath.join(prefix, entry.filename) if prefix else entry.filename
            remote_path = posixpath.join(remote_dir, entry.filename)
            local_path = os.path.join(local_dir, *relative.split("/"))
            if stat.S_ISDIR(entry.st_mode or 0):
                os.makedirs(local_path, exist_ok=True)
                self._fetch_recursive(sftp, remote_path, local_dir, excludes,
                                      relative, written)
                continue
            os.makedirs(os.path.dirname(local_path), exist_ok=True)
            sftp.get(remote_path, local_path)
            written.append(relative)

    def sqlite_safe_fetch(self, remote_path: str, local_path: str) -> bool:
        """Snapshot a live SQLite database, then fetch the snapshot.

        Copying the file directly is the wrong thing and fails silently.
        `project.sqlite` runs in WAL mode with a live writer: the `-wal` file
        holds committed pages the main file does not yet have, so a plain copy
        yields a database that is either corrupt or missing recent work, and
        nothing reports it. Weeks later a researcher finds their memos gone.

        `.backup` takes a consistent snapshot through SQLite itself, which is
        the only correct way to copy a database with a writer attached.
        """
        probe = self.run(f"test -f {remote_path}")
        if not probe.ok:
            return False

        # Random, for the same reason as the bundle: a snapshot file another
        # user on the host created first would receive the whole database.
        snapshot = (f"/tmp/potato-snapshot-{os.urandom(8).hex()}-"
                    f"{os.path.basename(remote_path)}")
        try:
            result = self.run(
                f"umask 077 && sqlite3 {remote_path} \".backup '{snapshot}'\"",
                timeout=300)
            if not result.ok:
                raise ProviderError(
                    f"Could not snapshot {remote_path} on the host: {result.output()}\n"
                    "Refusing to copy the file directly — a WAL-mode database copied "
                    "while a writer holds it is corrupt or stale, and the damage is "
                    "silent.")
            self._hand_to_login(snapshot)
            client = self.connect()
            sftp = client.open_sftp()
            try:
                os.makedirs(os.path.dirname(os.path.abspath(local_path)), exist_ok=True)
                sftp.get(snapshot, local_path)
            finally:
                sftp.close()
        finally:
            # A failed download must not leave a copy of the database in /tmp.
            self.run(f"rm -f {snapshot}")
        return True


def _safe_extract(archive_path: str, local_dir: str) -> List[str]:
    """Unpack regular files only, refusing anything that escapes local_dir."""
    written: List[str] = []
    root = os.path.realpath(local_dir)
    os.makedirs(root, exist_ok=True)
    with tarfile.open(archive_path, "r:gz") as archive:
        for member in archive.getmembers():
            name = posixpath.normpath(member.name)
            if name in (".", "") or member.isdir():
                continue
            if not member.isfile():
                continue
            target = os.path.realpath(os.path.join(root, *name.split("/")))
            if not target.startswith(root + os.sep):
                raise ProviderError(f"Refusing to unpack {member.name}: outside "
                                    "the destination directory.")
            os.makedirs(os.path.dirname(target), exist_ok=True)
            source = archive.extractfile(member)
            with open(target, "wb") as handle:
                handle.write(source.read())
            written.append(name)
    return written
