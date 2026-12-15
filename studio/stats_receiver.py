"""Receive aggregate block reports over Tailscale for the current user's Studio."""
from __future__ import annotations

from contextlib import closing
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import threading
import time

if __package__:
    from . import block_stats
else:
    # The Windows login shortcut runs this file with isolated Python (-I).
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import block_stats


NETWORK = ipaddress.ip_network("100.64.0.0/10")
MAX_BYTES = 2 * 1024 * 1024
FIELDS = {"schema", "id", "game", "flow", "started", "agent", "status", "ms", "blocks"}
ROW = {"flow", "instance", "block", "label", "success", "skipped", "failed", "cancelled", "ms"}


def validate(data):
    doc = json.loads(data.decode("utf-8"))
    if (not isinstance(doc, dict) or set(doc) != FIELDS or not isinstance(doc["blocks"], list)
            or len(doc["blocks"]) > 10000 or not isinstance(doc["id"], str)
            or not block_stats.RUN_ID.fullmatch(doc["id"])):
        raise ValueError("invalid report")
    for row in doc["blocks"]:
        if not isinstance(row, dict) or set(row) != ROW:
            raise ValueError("invalid block")
    # Enforce the same types, counters, timestamps and uniqueness as Studio.
    with closing(block_stats.connect(None)) as db:
        block_stats.import_report(db, doc, doc["id"])
    return doc["id"]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, body=b""):
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            return self.reply(200, b"vmharvest.block-stats.v1")
        self.reply(404)

    def do_POST(self):
        if self.path != "/v1/block-stats":
            return self.reply(404)
        if (self.headers.get_content_type() != "application/json" or "Transfer-Encoding" in self.headers
                or len(self.headers.get_all("Content-Length", [])) != 1):
            return self.reply(400)
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= MAX_BYTES:
                return self.reply(413)
            data = self.rfile.read(size)
            if len(data) != size:
                return self.reply(400)
            ident = validate(data)
        except (ValueError, TypeError, KeyError, OverflowError, RecursionError, sqlite3.IntegrityError):
            return self.reply(422)
        try:
            accepted = self.server.store(ident, data)
        except OSError:
            logging.exception("Could not persist report")
            return self.reply(503)
        if not accepted:
            return self.reply(409)
        self.reply(200, ident.encode("ascii"))


class Receiver(ThreadingHTTPServer):
    allow_reuse_address = False
    request_queue_size = 32

    def __init__(self, host, inbox, port=19012):
        ip = ipaddress.IPv4Address(host)
        if ip not in NETWORK and not ip.is_loopback:
            raise ValueError("仅允许绑定 Tailscale 或本机回环地址")
        self.local_test = ip.is_loopback
        self.inbox = Path(inbox)
        self.inbox.mkdir(parents=True, exist_ok=True)
        self.writer = threading.Lock()
        self.slots = threading.BoundedSemaphore(8)
        super().__init__((host, port), Handler)

    def verify_request(self, request, client_address):
        ip = ipaddress.IPv4Address(client_address[0])
        return ip.is_loopback if self.local_test else ip in NETWORK

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        request.settimeout(10)
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def store(self, ident, data):
        target = self.inbox / (ident + ".json")
        with self.writer:
            if target.exists():
                return target.read_bytes() == data
            if shutil.disk_usage(self.inbox).free < 512 * 1024**2:
                raise OSError("Insufficient disk space")
            with tempfile.NamedTemporaryFile(dir=self.inbox, delete=False) as tmp:
                name = Path(tmp.name)
                try:
                    tmp.write(data)
                    tmp.flush()
                    os.fsync(tmp.fileno())
                except BaseException:
                    tmp.close()
                    name.unlink(missing_ok=True)
                    raise
            try:
                # Never overwrite an existing run, even if a local agent wrote it concurrently.
                os.link(name, target)
            except FileExistsError:
                return target.read_bytes() == data
            finally:
                name.unlink(missing_ok=True)
            logging.info("Received %s", ident)
            return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", required=True)
    host = parser.parse_args().host
    inbox = block_stats.default_inbox()
    inbox.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s",
        handlers=[RotatingFileHandler(inbox.parent / "stats-receiver.log",
                                      maxBytes=500000, backupCount=2, encoding="utf8")])
    while True:
        try:
            server = Receiver(host, inbox)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 10049:  # Tailscale may start after login.
                time.sleep(10)
                continue
            logging.exception("Cannot bind stats receiver")
            return 1
        with server:
            logging.info("Listening on %s:19012", host)
            server.serve_forever()


if __name__ == "__main__":
    sys.exit(main())
