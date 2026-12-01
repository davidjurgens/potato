"""
SSH host keys for deployments are trusted on first use (code scanning #372).

The deploy SSH client accepted any host key on every connection, so a machine
between the operator and the server could pose as the server and receive the
environment file with the study's secrets. The first connection now records
the key, and every later connection must present the same key.

These tests run a real SSH server in-process (paramiko's server side) on
127.0.0.1, so the client goes through paramiko's actual key exchange.
"""

import shutil
import socket
import subprocess
import threading
import time

import pytest

paramiko = pytest.importorskip("paramiko")

from potato.deploy.remote import (  # noqa: E402
    HostKeyMismatch, SSHSession, generate_keypair, host_key_fingerprint,
    host_key_text)
from potato.deploy.state import SecretStore  # noqa: E402


class _AcceptAnyKey(paramiko.ServerInterface):
    def __init__(self, authenticated):
        self.authenticated = authenticated

    def get_allowed_auths(self, username):
        return "publickey"

    def check_auth_publickey(self, username, key):
        self.authenticated.append(username)
        return paramiko.AUTH_SUCCESSFUL


class _Server:
    """An SSH server on 127.0.0.1 that presents ``host_key``."""

    def __init__(self, host_key, extra_keys=()):
        self.host_key = host_key
        self.extra_keys = list(extra_keys)
        self.authenticated = []
        self._transports = []
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(8)
        self._sock.settimeout(0.2)
        self.port = self._sock.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except (socket.timeout, OSError):
                continue
            transport = paramiko.Transport(conn)
            transport.add_server_key(self.host_key)
            for key in self.extra_keys:
                transport.add_server_key(key)
            self._transports.append(transport)
            try:
                transport.start_server(server=_AcceptAnyKey(self.authenticated))
            except Exception:
                pass

    def stop(self):
        self._stop.set()
        for transport in self._transports:
            transport.close()
        self._sock.close()
        self._thread.join(timeout=2)


@pytest.fixture
def client_key():
    private_pem, _public = generate_keypair("test")
    return private_pem


@pytest.fixture
def servers():
    started = []

    def start(host_key=None):
        server = _Server(host_key or paramiko.ECDSAKey.generate())
        started.append(server)
        return server
    yield start
    for server in started:
        server.stop()


def _session(server, client_key, **kwargs):
    return SSHSession("127.0.0.1", username="potato", port=server.port,
                      private_key_pem=client_key, **kwargs)


class TestTrustOnFirstUse:
    def test_the_first_connection_records_the_hosts_key(self, servers, client_key):
        server = servers()
        recorded = []
        with _session(server, client_key, on_new_host_key=recorded.append) as s:
            s.connect(timeout=5)
            assert recorded == [host_key_text(server.host_key)]
            assert s.host_key == recorded[0]

    def test_the_same_key_connects_again(self, servers, client_key):
        server = servers()
        recorded = []
        with _session(server, client_key, on_new_host_key=recorded.append) as s:
            s.connect(timeout=5)
        with _session(server, client_key, host_key=recorded[0],
                      on_new_host_key=recorded.append) as s:
            s.connect(timeout=5)
        assert len(recorded) == 1
        assert server.authenticated == ["potato", "potato"]

    def test_a_different_key_is_stopped_before_authentication(self, servers, client_key):
        genuine, impostor = servers(), servers()
        pinned = host_key_text(genuine.host_key)
        recorded = []
        with _session(impostor, client_key, host_key=pinned,
                      on_new_host_key=recorded.append,
                      host_key_reset_hint="delete it and retry") as s:
            with pytest.raises(HostKeyMismatch) as caught:
                s.connect(timeout=5)
        message = str(caught.value)
        assert host_key_fingerprint(pinned) in message
        assert host_key_fingerprint(host_key_text(impostor.host_key)) in message
        assert "delete it and retry" in message
        assert recorded == []
        assert impostor.authenticated == []

    def test_the_recorded_key_type_is_the_one_negotiated(self, client_key):
        # The host offers ed25519 and ecdsa, and the recorded key is the
        # ecdsa one. Paramiko prefers ed25519 when it knows no key, so a
        # client that did not ask for the recorded type got the ed25519 key
        # and reported the same machine as changed.
        import io
        ed25519_pem, _ = generate_keypair("host")
        ed25519 = paramiko.Ed25519Key.from_private_key(io.StringIO(ed25519_pem))
        ecdsa = paramiko.ECDSAKey.generate()
        server = _Server(ecdsa, extra_keys=[ed25519])
        try:
            first = []
            with _session(server, client_key, on_new_host_key=first.append) as s:
                s.connect(timeout=5)
            assert first == [host_key_text(ed25519)]

            with _session(server, client_key,
                          host_key=host_key_text(ecdsa)) as s:
                s.connect(timeout=5)
            assert len(server.authenticated) == 2
        finally:
            server.stop()

    def test_an_unreadable_recorded_key_names_the_fix(self, servers, client_key):
        server = servers()
        s = _session(server, client_key, host_key="ssh-ed25519 not-base64!",
                     host_key_reset_hint="delete it and retry")
        with pytest.raises(Exception) as caught:
            s.connect(timeout=5)
        assert "delete it and retry" in str(caught.value)
        assert server.authenticated == []

    def test_waiting_for_ssh_does_not_retry_a_changed_key(self, servers, client_key):
        genuine, impostor = servers(), servers()
        s = _session(impostor, client_key,
                     host_key=host_key_text(genuine.host_key))
        started = time.time()
        with pytest.raises(HostKeyMismatch):
            s.wait_for_ssh(timeout=60, interval=5)
        assert time.time() - started < 5


class TestProviderSessions:
    """The VM providers keep the key in the project's secret store."""

    def _provider_session(self, tmp_path, server, client_key):
        from potato.deploy.providers.base import get_provider
        provider = get_provider("digitalocean", console=lambda *a: None)
        config_path = str(tmp_path / "config.yaml")
        s = provider._ssh_session("study", config_path, "127.0.0.1", client_key)
        s.username = "potato"
        s.port = server.port
        return s, SecretStore(config_path)

    def test_the_key_is_stored_and_checked_on_the_next_command(
            self, tmp_path, servers, client_key):
        genuine, impostor = servers(), servers()
        s, secrets = self._provider_session(tmp_path, genuine, client_key)
        with s:
            s.connect(timeout=5)
        assert secrets.get("study", "ssh_host_key") == host_key_text(genuine.host_key)

        s, _ = self._provider_session(tmp_path, impostor, client_key)
        with pytest.raises(HostKeyMismatch) as caught:
            s.connect(timeout=5)
        assert secrets.path in str(caught.value)
        assert secrets.get("study", "ssh_host_key") == host_key_text(genuine.host_key)

    def test_a_cleared_key_is_recorded_afresh(self, tmp_path, servers, client_key):
        server = servers()
        s, secrets = self._provider_session(tmp_path, server, client_key)
        secrets.put("study", "ssh_host_key", None)
        with s:
            s.connect(timeout=5)
        assert secrets.get("study", "ssh_host_key") == host_key_text(server.host_key)


@pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="needs ssh-keygen")
def test_the_fingerprint_matches_ssh_keygen(tmp_path):
    key = paramiko.ECDSAKey.generate()
    line = host_key_text(key)
    path = tmp_path / "key.pub"
    path.write_text(line + "\n")
    out = subprocess.run(["ssh-keygen", "-lf", str(path)], capture_output=True,
                         text=True, check=True).stdout
    assert out.split()[1] == host_key_fingerprint(line)
