"""A scratch Postgres in podman for the live tests, started once: NE_PG_LIVE=1. Nothing outside it is touched."""
from __future__ import annotations

import atexit
import os
import subprocess
import time
import unittest
import uuid

IMAGE = "docker.io/pgvector/pgvector@sha256:38681dc6eaf55308e2a4c6de392d131652dcfac70e1263e35cd9b5ea3fe39782"
LIVE = os.environ.get("NE_PG_LIVE") == "1"
live = unittest.skipUnless(LIVE, "NE_PG_LIVE=1 to run")
_name = f"ne-pgtest-{uuid.uuid4().hex[:8]}"
_port: list = []


def podman(*a, check=True):
    return subprocess.run(["podman", *a], check=check, capture_output=True, text=True).stdout.strip()


def _ready():
    for _ in range(120):
        if subprocess.run(["podman", "exec", _name, "pg_isready", "-qh", "127.0.0.1", "-U", "postgres"],
                          capture_output=True).returncode == 0:
            return
        time.sleep(0.5)
    raise RuntimeError("scratch Postgres did not start")


def url() -> str:
    if not _port:
        import socket
        with socket.socket() as s:                       # fixed, so it survives a restart
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        atexit.register(lambda: podman("rm", "-fv", "-t", "5", _name, check=False))
        podman("run", "-d", "--name", _name, "-p", f"127.0.0.1:{port}:5432", "-e", "POSTGRES_PASSWORD=t", IMAGE)
        _port.append(port)
        _ready()
    return f"postgresql://postgres:t@127.0.0.1:{_port[0]}/postgres"


def kill():
    podman("kill", "-s", "KILL", _name)


def stop():
    podman("stop", "-t", "20", _name)


def start():
    for _ in range(40):                                  # podman's port forwarder outlives the container a moment
        r = subprocess.run(["podman", "start", _name], capture_output=True, text=True)
        if r.returncode == 0 or "Address already in use" not in r.stderr:
            break
        time.sleep(0.25)
    if r.returncode:
        raise RuntimeError(r.stderr)
    _ready()


class Scratch:
    """A schema of its own, migrated."""

    def __init__(self, migrated=True):
        import sqlalchemy as sa

        from campaign import db
        self.schema = "t_" + uuid.uuid4().hex[:12]
        root = db.open_engine(url())
        with root.begin() as c:
            c.execute(sa.text(f"create schema {self.schema}"))
        root.dispose()
        self.engine = db.open_engine(url(), self.schema)
        self.db = db.Db(self.engine)
        if migrated:
            db.migrate(self.engine)

    def close(self):
        self.engine.dispose()
