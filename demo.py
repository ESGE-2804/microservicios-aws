"""Prueba funcional y de persistencia. Ejecutar con Python 3.10 o posterior."""
import json
import os
import sqlite3
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

ROOT = Path(__file__).resolve().parent
PORTS = {"users": 8000, "auth": 8001, "orders": 8002, "products": 8003}
URLS = {service: f"http://127.0.0.1:{port}" for service, port in PORTS.items()}
REQUEST_TIMEOUT = 4


def docker(*args, capture=False):
    result = subprocess.run(
        [os.getenv("DOCKER_EXE", "docker"), *args],
        cwd=ROOT, check=True, text=True, capture_output=capture,
    )
    return result.stdout.strip() if capture else None


def compose(*args, capture=False):
    return docker("compose", *args, capture=capture)


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def request(service, method, path, expected=200, data=None):
    url = f"{URLS[service]}{path}"
    body = json.dumps(data).encode() if data is not None else None
    req = Request(url, data=body, method=method, headers={"Content-Type": "application/json"})
    try:
        response = urlopen(req, timeout=REQUEST_TIMEOUT)
    except HTTPError as error:
        response = error
    with response:
        raw = response.read()
        check(response.status == expected, f"{method} {url} -> {response.status}: {raw[:400]!r}")
        check(response.headers.get_content_type() == "application/json", f"{url} no devolvió JSON")
        return json.loads(raw)


def wait_for_apis():
    for service in PORTS:
        deadline = time.monotonic() + 60
        while True:
            try:
                health = request(service, "GET", "/health")
                check(health == {"service": service, "status": "ok"}, f"Estado inesperado: {health}")
                print(f"OK {service} en {URLS[service]}", flush=True)
                break
            except (OSError, RuntimeError):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(1)


def query_database(service, sql, parameters=()):
    with tempfile.TemporaryDirectory() as folder:
        db_path = Path(folder) / f"{service}.db"
        compose("cp", f"{service}:/data/{service}.db", str(db_path))
        with sqlite3.connect(db_path) as db:
            result = db.execute(sql, parameters).fetchone()
        db.close()
        return result


def create_and_update(items, email):
    cases = {
        "users": ("PUT", {"name": "Ana", "email": email, "password": "Usuario-2026!"},
                  {"name": "Ana Pérez", "email": email}, {"name": "Ana Pérez", "email": email}),
        "orders": ("PATCH", {"customer": "Ana Pérez", "description": "Dos teclados"},
                   {"status": "shipped"}, {"status": "shipped", "customer": "Ana Pérez"}),
        "products": ("PUT", {"name": "Teclado", "description": "USB", "price": 25, "stock": 5},
                     {"name": "Teclado", "description": "USB", "price": 24.99, "stock": 4},
                     {"price": 24.99, "stock": 4}),
    }

    for service, (method, create, update, expected) in cases.items():
        endpoint = f"/{service}"
        item = request(service, "POST", endpoint, 201, create)
        item_id = item["id"]
        path = f"{endpoint}/{item_id}"
        items[service] = (path, item)
        check(any(row["id"] == item_id for row in request(service, "GET", endpoint)), f"{service}: listado")
        check(request(service, "GET", path) == item, f"{service}: consulta individual")
        updated = request(service, method, path, data=update)
        check(all(updated.get(k) == v for k, v in expected.items()), f"{service}: actualización")
        if service == "users":
            check(set(updated) == {"id", "name", "email"}, "Users expuso campos privados")
            request(service, "POST", endpoint, 409, create)
        items[service] = (path, updated)
        print(f"OK {service}: alta, lista, consulta y actualización. ID {item_id}", flush=True)


def exercise_auth(account, unknown_email):
    check(request("auth", "POST", "/login", data=account) == {"valid": True}, "Login válido")
    check(request("auth", "POST", "/login", 401, dict(account, password="incorrecta"))
          == {"valid": False}, "Login con contraseña incorrecta")
    check(request("auth", "POST", "/login", 401, dict(account, email=unknown_email))
          == {"valid": False}, "Login con correo desconocido")
    request("auth", "POST", "/login", 400, {})
    print("OK auth: credenciales válidas, inválidas y solicitud incompleta", flush=True)


def delete_items(items):
    for service, (path, _) in items.items():
        check(request(service, "DELETE", path) == {"deleted": True}, f"{service}: eliminación")
        request(service, "GET", path, 404)
        print(f"OK {service}: eliminación y respuesta 404", flush=True)


def main():
    compose("up", "-d", "--build")
    wait_for_apis()
    compose("ps")
    token = uuid4().hex
    email = f"{token}@example.test"
    unknown_email = f"invalid-{email}"
    account = {
        "email": os.getenv("AUTH_DEMO_EMAIL", "demo@example.test"),
        "password": os.getenv("AUTH_DEMO_PASSWORD", "Demo-2026!"),
    }
    items = {}
    create_and_update(items, email)
    exercise_auth(account, unknown_email)

    attempt = query_database(
        "auth", "SELECT id, valid, attempted_at FROM login_attempts WHERE email = ?", (unknown_email,),
    )
    check(attempt is not None and attempt[1] == 0, "Auth no guardó el intento fallido")
    old = {service: compose("ps", "-q", service, capture=True) for service in PORTS}
    compose("down")
    compose("up", "-d")
    wait_for_apis()
    for service, old_id in old.items():
        new_id = compose("ps", "-q", service, capture=True)
        check(old_id and new_id and old_id != new_id, f"{service}: el contenedor no cambió")
        mounts = json.loads(docker("inspect", "--format", "{{json .Mounts}}", new_id, capture=True))
        check(len(mounts) == 1, f"{service}: se esperaba un único volumen")
        mount = mounts[0]
        expected_volume = f"mini-microservicios_{service}_data"
        check(mount["Type"] == "volume" and mount["Destination"] == "/data"
              and mount["Name"] == expected_volume, f"{service}: montaje inesperado")
        print(f"OK {service}: volumen exclusivo {expected_volume} en /data", flush=True)
    print("OK Docker Compose: los cuatro contenedores tienen IDs nuevos", flush=True)

    for service, (path, updated) in items.items():
        table = service
        check(request(service, "GET", path) == updated, f"{service}: datos perdidos")
        check(query_database(service, f"SELECT id FROM {table} WHERE id = ?", (updated["id"],))
              == (updated["id"],), f"{service}: registro ausente de SQLite")
        print(f"OK {service}: registro persistente en {service}.db", flush=True)
    check(query_database("auth", "SELECT id, valid, attempted_at FROM login_attempts WHERE email = ?",
                         (unknown_email,)) == attempt, "Auth perdió el registro histórico")
    print("OK auth: registro histórico persistente en auth.db", flush=True)
    check(request("auth", "POST", "/login", data=account) == {"valid": True}, "Login tras recreación")

    delete_items(items)
    compose("ps")
    compose("logs", "--tail=12")
    print("RESULTADO: todas las comprobaciones pasaron. Servicios activos.", flush=True)


if __name__ == "__main__":
    main()
