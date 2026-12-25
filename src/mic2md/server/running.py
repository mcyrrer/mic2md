"""Talk to a mic2md server that already runs on the port."""

from __future__ import annotations

import http.client
import json
import secrets

from mic2md.server.auth import Auth


def login_code(port: int, auth: Auth, ttl: float, timeout: float = 3.0) -> str | None:
    """A one-time sign-in code from the mic2md server on ``port``, or None if something else is
    there (or a mic2md with another key).

    The key is only sent once the server has proved that it knows it, and on that same
    connection, so no other program can take the port in between.
    """
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        connection.connect()
        connection.auto_open = 0  # never reconnect: it could be to someone else
        nonce = secrets.token_hex(32)
        answer = _ask(connection, "GET", f"/identify?nonce={nonce}", 200, {})
        if not auth.proof_ok(str(answer.get("proof")), port, nonce):
            return None
        bearer = {"Authorization": f"Bearer {auth.key}"}
        return str(_ask(connection, "POST", f"/api/login-code?ttl={int(ttl)}", 201, bearer)["code"])
    except (OSError, http.client.HTTPException, ValueError, KeyError):
        return None
    finally:
        connection.close()


def _ask(
    connection: http.client.HTTPConnection, method: str, path: str, expected: int, headers: dict
) -> dict:
    connection.request(method, path, headers=headers)
    response = connection.getresponse()
    data = response.read(10_000)
    if response.status != expected or not response.isclosed():
        raise ValueError("Not an answer from mic2md.")
    answer = json.loads(data)
    if not isinstance(answer, dict):
        raise ValueError("Not an answer from mic2md.")
    return answer
