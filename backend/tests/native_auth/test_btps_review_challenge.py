"""BTPS reviewer enrollment uses the real email routes, PG17 and the host generator."""
import ast
from contextlib import closing
import hashlib
from pathlib import Path
import secrets
import time
import uuid

import pytest

from backend.routers import main_extracted_auth_email as auth
from test_mobile_contract import isolated_rate_limits, register, service


def test_bound_challenge_uses_the_system_random_source(service):
    _, _, namespace = service
    generate = namespace["_generate_code"]
    assert auth._generate_code is generate
    assert generate.__globals__["secrets"] is secrets
    assert "randbelow" in generate.__code__.co_names
    module = ast.parse(Path(generate.__code__.co_filename).read_bytes())
    function, = [n for n in module.body if isinstance(n, ast.FunctionDef) and n.name == "_generate_code"]
    call, = [n for n in ast.walk(function) if isinstance(n, ast.Call)]
    assert ast.unparse(call.func) == "secrets.randbelow"
    assert len(call.args) == 1 and ast.literal_eval(call.args[0]) == 1_000_000
    for _ in range(16):
        code = generate()
        assert isinstance(code, str) and code.isascii() and code.isdecimal() and len(code) == 6


@pytest.mark.parametrize("handler", ["email_send_code", "email_send_reset_code"])
def test_email_challenges_delegate_to_the_bound_source(handler):
    tree = ast.parse(Path(auth.__file__).read_bytes())
    function, = [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == handler]
    calls = [n for n in ast.walk(function) if isinstance(n, ast.Call)]
    assert sum(ast.unparse(n.func) == "_generate_code" for n in calls) == 1


def test_synthetic_reviewer_registration_and_reset_issuance_keep_codes_private(service, capfd):
    client, database, _ = service
    email = uuid.uuid4().hex + "@example.test"

    def issue(path, lifetime):
        capfd.readouterr()
        start = time.time()
        response = client.post("/api/auth/email/" + path, json={"email": email})
        end = time.time()
        assert response.status_code == 200
        code = response.json()["dev_code"]
        assert isinstance(code, str) and code.isascii() and code.isdecimal() and len(code) == 6
        with auth._CODE_LOCK:
            entry = auth._CODE_STORE[email]
            assert secrets.compare_digest(entry["code"], code)
            assert start + lifetime <= entry["expires"] <= end + lifetime
        output, errors = capfd.readouterr()
        if any(code in line.replace(email, "") for line in (output + errors).splitlines()):
            pytest.fail("Email challenge appeared in a diagnostic")
        return code

    client.cookies.clear()
    challenge = issue("send-code", 300)
    registration = client.post("/api/auth/email/register", json={
        "email": email, "password": secrets.token_urlsafe(18), "code": challenge,
        "nickname": "Local BTPS", "session_transport": "bearer",
    })
    assert registration.status_code == 200
    with auth._CODE_LOCK:
        assert email not in auth._CODE_STORE
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_backend_pid(), u.id, u.is_admin, count(t.token) "
                    "FROM users u JOIN user_tokens t ON t.email=u.email AND t.expires_at>now() "
                    "WHERE u.email=%s GROUP BY u.id", (email,))
        pid, *rows = cur.fetchone()
        assert pid > 0 and rows[0] > 0 and rows[1:] == [False, 1]
    issue("send-reset-code", 600)
    print("ENROLLMENT_POSTIMAGE", pid, hashlib.sha256(repr(rows).encode()).hexdigest())


def test_registration_with_an_unparseable_origin_keeps_cookie_transport(service):
    client, _, _ = service
    client.cookies.clear()
    response, _ = register(client, headers={"Origin": "https://[invalid"})
    assert response.status_code == 200
    assert "token" not in response.json()
    assert "httponly" in response.headers["set-cookie"].lower()
    client.cookies.clear()
