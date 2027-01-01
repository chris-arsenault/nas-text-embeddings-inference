"""Exercise the image's enrollment script with a disposable, isolated TLS authority."""

import http.server
import json
import os
import ssl
import subprocess
import sys
import threading
from pathlib import Path

if __name__ != "__main__" or not Path("/.dockerenv").exists() or any(Path("/identity").iterdir()):
    raise SystemExit("Run via make identity-check with an empty temporary identity volume")
os.chdir("/tmp")


def openssl(args):
    subprocess.run(["openssl", *args.split()], check=True, capture_output=True)


openssl("req -x509 -newkey rsa:2048 -nodes -keyout ca.key -out ca.pem -subj /CN=TestCA -days 100")
openssl(
    "req -new -newkey rsa:2048 -nodes -keyout srv.key -out srv.csr -subj /CN=localhost -addext subjectAltName=IP:127.0.0.1"
)
openssl(
    "x509 -req -in srv.csr -CA ca.pem -CAkey ca.key -copy_extensions copy -days 90 -out srv.pem"
)
calls = []


class Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert data["workload_id"] == os.environ["AWS_RA_ROUTER_WORKLOAD_ID"]
        assert bool(self.connection.getpeercert()) == (self.path == "/renew")
        calls.append(self.path)
        Path("client.csr").write_text(data["csr_pem"])
        # Force one early renewal, then issue a full-lifetime certificate.
        days = 30 if len(calls) == 1 else 90
        openssl(
            f"x509 -req -in client.csr -CA ca.pem -CAkey ca.key -copy_extensions copy -days {days} -out client.pem"
        )
        self.send_response(200)
        self.end_headers()
        self.wfile.write(
            json.dumps(
                {
                    "certificate_pem": Path("client.pem").read_text(),
                    "chain_pem": Path("ca.pem").read_text(),
                }
            ).encode()
        )


srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.load_cert_chain("srv.pem", "srv.key")
ctx.load_verify_locations("ca.pem")
ctx.verify_mode = ssl.CERT_OPTIONAL
srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
threading.Thread(target=srv.serve_forever, daemon=True).start()
os.environ.update(
    AWS_RA_ROUTER_WORKLOAD_ID="spiffe://ahara/nas-text-embeddings-inference/router",
    AWS_RA_ROUTER_ENROLLMENT_URL=f"https://127.0.0.1:{srv.server_port}",
    AWS_RA_ROUTER_PROFILE_ARN="fixture",
    AWS_RA_ROUTER_TRUST_ANCHOR_ARN="fixture",
    AWS_RA_ROUTER_ENTRY_ROLE_ARN="fixture",
)


def enroll():
    proc = subprocess.run(["/app/credentials", "renew"], check=False, capture_output=True)
    if proc.returncode:
        sys.exit(proc.stderr[-500:])
    assert not proc.stdout


enroll()
key = Path("/identity/private-key.pem")
assert key.stat().st_mode & 0o777 == 0o600
original = key.read_bytes()
enroll()
enroll()
assert calls == ["/enroll", "/renew"] and key.read_bytes() == original
Path("/identity/certificate-chain.pem").write_text("malformed")
assert (
    subprocess.run(["/app/credentials", "renew"], check=False, capture_output=True).returncode
    and len(calls) == 2
)
print("OK: enrollment, mTLS renewal, key reuse, fresh cert reuse, corrupt pin rejection")
