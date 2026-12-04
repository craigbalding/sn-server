"""Exercise the production launcher with disposable state and a trusted local TLS proxy.

Run after the Home Server build with Python 3 and OpenSSL on PATH.
The upstream SNJS suite covers client-side encryption and sync behavior.
"""

import base64
from contextlib import contextmanager
import hashlib
from http import client, server
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import tempfile
from threading import Thread
import time
from urllib import error, request
import uuid


LAUNCHER = Path(__file__).with_name("start.sh").resolve()
API = "20200115"


class Proxy(server.BaseHTTPRequestHandler):
    def forward(self):
        headers = {key: value for key, value in self.headers.items() if key.lower() != "connection"}
        headers["X-Forwarded-Proto"] = "https"
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        with_backend = client.HTTPConnection("127.0.0.1", self.server.backend_port, timeout=10)
        try:
            with_backend.request(self.command, self.path, body or None, headers)
            response = with_backend.getresponse()
            body = response.read()
            self.send_response(response.status)
            for key, value in response.getheaders():
                if key.lower() not in ("connection", "transfer-encoding", "content-length"):
                    self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        finally:
            with_backend.close()

    do_GET = do_POST = forward

    def log_message(self, *_):
        pass


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def tls_proxy(root, backend_port):
    crt, key = root / "cert.pem", root / "key.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
         "-keyout", key, "-out", crt],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(crt, key)
    with server.ThreadingHTTPServer(("127.0.0.1", 0), Proxy) as proxy:
        proxy.backend_port = backend_port
        proxy.socket = tls.wrap_socket(proxy.socket, server_side=True)
        worker = Thread(target=proxy.serve_forever, daemon=True)
        worker.start()
        opener = request.build_opener(
            request.ProxyHandler({}), request.HTTPSHandler(context=ssl.create_default_context(cafile=crt))
        )
        try:
            yield f"https://localhost:{proxy.server_port}", opener
        finally:
            proxy.shutdown()
            worker.join()


def call(opener, base_url, path, *, payload=None, bearer=None, headers=None, status=200):
    headers = {"User-Agent": "Home Server deployment smoke test", **(headers or {})}
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    if payload is not None and not isinstance(payload, bytes):
        payload = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = request.Request(base_url + path, data=payload, headers=headers)
    try:
        response = opener.open(req, timeout=10)
    except error.HTTPError as failure:
        response = failure
    with response:
        assert response.code == status, f"{path}: expected HTTP {status}, got {response.code}"
        body = response.read()
        if response.headers.get_content_type() == "application/json":
            body = json.loads(body)
        return body, response.headers


@contextmanager
def launcher(root, state, origin, port):
    # The standalone production setting must take precedence over the inherited environment.
    environment = {**os.environ, "E2E_TESTING": "true"}
    local = request.build_opener(request.ProxyHandler({}))
    with tempfile.TemporaryFile(dir=root) as log:
        proc = subprocess.Popen([LAUNCHER, state, origin, str(port)], env=environment, stdout=log, stderr=log)
        try:
            for _ in range(150):
                if proc.poll() is not None:
                    log.seek(0)
                    raise RuntimeError(log.read().decode())
                try:
                    health, _ = call(local, f"http://127.0.0.1:{port}", "/healthcheck")
                    assert health == b"OK"
                    break
                except error.URLError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("Server did not become ready.")
            yield
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    assert proc.wait(timeout=30) == 0
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait()


def main():
    with tempfile.TemporaryDirectory(prefix="sn-standalone-") as tmp:
        root = Path(tmp)
        port = free_port()
        state = root / "state"
        state.mkdir(mode=0o700)
        with tls_proxy(root, port) as (origin, opener):
            def api(path, **kwargs):
                return call(opener, origin, path, **kwargs)[0]

            def sync(token, items=()):
                data = api("/v1/items", bearer=token, payload={"api": API, "items": list(items)})
                assert data["meta"]["server"]["filesServerUrl"] == origin
                return data["data"]

            resource = str(uuid.uuid4())
            file_content = secrets.token_bytes(128)

            def valet(operation, access_token):
                response = api("/v1/files/valet-tokens", bearer=access_token, payload={
                    "operation": operation,
                    "resources": [{"remoteIdentifier": resource, "unencryptedFileSize": len(file_content)}],
                })
                return response["meta"]["server"]["filesServerUrl"], response["data"]["valetToken"]

            def download(access_token):
                files_url, ticket = valet("read", access_token)
                assert files_url == origin
                file, _ = call(opener, files_url, "/v1/files", status=206, headers={
                    "X-Valet-Token": ticket, "Range": "bytes=0-", "X-Chunk-Size": str(len(file_content)),
                })
                assert file == file_content
                return ticket

            email = f"launcher-{uuid.uuid4()}@example.com"
            password = secrets.token_hex(32)
            item = {"uuid": str(uuid.uuid4()), "content_type": "Note", "content": "opaque test payload",
                    "enc_item_key": "opaque test item key", "deleted": False}

            hold = state / ".sn-promotion-pending"
            hold.touch()
            with launcher(root, state, origin, port):
                assert api("/v1/users", payload={}, status=503) == b"Promotion pending"
                hold.unlink()
                account, headers = call(opener, origin, "/v1/users", payload={
                    "email": email, "password": password, "api": API, "version": "004",
                    "pw_nonce": secrets.token_hex(32),
                })
                assert account["data"]["user"]["email"] == email
                assert account["meta"]["server"]["filesServerUrl"] == origin
                access_token = account["data"]["session"]["access_token"]
                api("/e2e/activate-premium", payload={}, status=404)
                assert headers.get_all("Set-Cookie") is not None
                assert any("Secure" in cookie for cookie in headers.get_all("Set-Cookie"))
                sync(access_token, [item])

                collision_state = root / "collision"
                collision_state.mkdir(mode=0o700)
                collision = subprocess.run(
                    [LAUNCHER, collision_state, origin, str(port)], capture_output=True, timeout=20,
                )
                assert collision.returncode == 1 and b"EADDRINUSE" in collision.stderr, collision.stderr.decode()

            secret_file = state / "secrets.json"
            original_secrets = secret_file.read_bytes()
            assert secret_file.stat().st_mode & 0o777 == 0o600
            provision_port = free_port()
            provisioned = subprocess.run(
                [LAUNCHER, state, origin, "--provision-files", email, "1001", "2099-01-01T00:00:00Z",
                 "1048576", str(provision_port)],
                check=True, capture_output=True, timeout=20,
            )
            assert f"Server started on port {provision_port}." in provisioned.stdout.decode()

            with launcher(root, state, origin, port):
                assert secret_file.read_bytes() == original_secrets
                assert any(note["uuid"] == item["uuid"] and note["content"] == item["content"]
                           for note in sync(access_token)["retrieved_items"])
                files_url, upload_token = valet("write", access_token)
                assert files_url == origin
                upload_headers = {"X-Valet-Token": upload_token}
                call(opener, files_url, "/v1/files/upload/create-session", payload={}, headers=upload_headers)
                call(opener, files_url, "/v1/files/upload/chunk", payload=file_content, headers={
                    **upload_headers, "X-Chunk-Id": "1", "Content-Type": "application/octet-stream",
                })
                call(opener, files_url, "/v1/files/upload/close-session", payload={}, headers=upload_headers)
                call(opener, files_url, "/v1/files/upload/close-session", payload={}, headers=upload_headers, status=401)
                used_download = download(access_token)

            backup = root / "snapshot.tar.gz"
            restored = root / "restored"
            restored.mkdir(mode=0o700)
            subprocess.run(["tar", "-C", state, "-czf", backup, "secrets.json", "database", "uploads"], check=True)
            subprocess.run(["tar", "-xzf", backup, "-C", restored], check=True)

            for directory in (state, restored):
                with launcher(root, directory, origin, port):
                    assert (directory / "secrets.json").read_bytes() == original_secrets
                    assert any(note["uuid"] == item["uuid"] for note in sync(access_token)["retrieved_items"])
                    call(opener, origin, "/v1/files", status=401, headers={
                        "X-Valet-Token": used_download, "Range": "bytes=0-",
                    })
                    download(access_token)
                    verifier = secrets.token_urlsafe(32)
                    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).hexdigest().encode()).decode().rstrip("=")
                    api("/v2/login-params", payload={"email": email, "code_challenge": challenge})
                    session = api("/v1/login", payload={
                        "email": email, "password": password, "api": API, "code_verifier": verifier,
                    })
                    assert session["data"]["user"]["email"] == email

        print("PASS: production HTTPS advertisement, shutdown, account/session/note/file restart and restore")


if __name__ == "__main__":
    main()
