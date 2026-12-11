"""Archivio locale delle sessioni e delle fonti importate; nessun accesso ECU."""
from __future__ import annotations

import copy
import hashlib
import json
import re
import sqlite3
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def validate_id(value: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[a-f0-9]{32}", value) is None:
        raise ValueError("Identificativo sessione non valido.")
    return value


class SessionStore:
    def __init__(self, directory: Path):
        self.directory = Path(directory).resolve()
        self.raw_dir = self.directory / "sources"
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.database = self.directory / "sessions.sqlite3"
        with self._connect() as con:
            con.execute("""CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY, created_at TEXT NOT NULL,
                filename TEXT NOT NULL, kind TEXT NOT NULL,
                raw_sha256 TEXT NOT NULL, payload TEXT NOT NULL)""")
            con.execute("""CREATE TABLE IF NOT EXISTS notes (
                id TEXT PRIMARY KEY, session_id TEXT NOT NULL,
                created_at TEXT NOT NULL, content TEXT NOT NULL,
                FOREIGN KEY(session_id) REFERENCES sessions(id))""")

    @contextmanager
    def _connect(self):
        # The transaction ends before the database handle is released on Windows.
        with closing(sqlite3.connect(self.database, timeout=10)) as con, con:
            con.execute("PRAGMA foreign_keys=ON")
            con.row_factory = sqlite3.Row
            yield con

    def save(self, session: dict, raw: bytes, filename: str, kind: str) -> dict:
        if kind not in {"demo", "imported"}:
            raise ValueError("Origine della sessione non riconosciuta.")
        if not isinstance(raw, bytes):
            raise TypeError("La fonte deve essere in byte.")
        # A supplied name is a display label; it is never used as a path.
        display_name = str(filename).replace("\\", "/").split("/")[-1][:200]
        display_name = "".join(c for c in display_name if ord(c) >= 32) or "sessione.csv"
        digest = hashlib.sha256(raw).hexdigest()
        ident, created = uuid.uuid4().hex, now_iso()
        record = copy.deepcopy(session)
        record.update(session_id=ident, created_at=created, source_kind=kind,
                      source_filename=display_name, raw_sha256=digest, notes=[])
        # Serializing before writing prevents NaN/unsupported types entering storage.
        payload = json.dumps(record, ensure_ascii=False, allow_nan=False)
        raw_file = self.raw_dir / f"{digest}.csv"
        try:
            with raw_file.open("xb") as stream:
                stream.write(raw)
        except FileExistsError:
            if hashlib.sha256(raw_file.read_bytes()).hexdigest() != digest:
                raise ValueError("La copia sorgente già archiviata non supera la verifica SHA-256.")
        with self._connect() as con:
            con.execute("INSERT INTO sessions VALUES (?,?,?,?,?,?)",
                        (ident, created, display_name, kind, digest, payload))
        return record

    def get(self, ident: str) -> dict:
        ident = validate_id(ident)
        with self._connect() as con:
            row = con.execute("SELECT payload FROM sessions WHERE id=?", (ident,)).fetchone()
            if row is None:
                raise KeyError("Sessione non trovata.")
            record = json.loads(row["payload"])
            record["notes"] = [dict(n) for n in con.execute(
                "SELECT id, created_at, content FROM notes WHERE session_id=? ORDER BY created_at,id",
                (ident,))]
        return record

    def list(self) -> list[dict]:
        with self._connect() as con:
            return [dict(row) for row in con.execute(
                "SELECT id AS session_id, created_at, filename, kind AS source_kind, raw_sha256 "
                "FROM sessions ORDER BY created_at DESC, id DESC LIMIT 1000")]

    def raw(self, ident: str) -> bytes:
        session = self.get(ident)
        digest = session["raw_sha256"]
        if re.fullmatch(r"[a-f0-9]{64}", digest) is None:
            raise ValueError("Hash sorgente non valido nell'archivio.")
        blob = (self.raw_dir / f"{digest}.csv").read_bytes()
        if hashlib.sha256(blob).hexdigest() != digest:
            raise ValueError("Integrità della sorgente compromessa: hash diverso.")
        return blob

    def add_note(self, ident: str, content: str) -> dict:
        self.get(ident)
        if not isinstance(content, str) or not content.strip() or len(content) > 5000:
            raise ValueError("La nota deve contenere da 1 a 5.000 caratteri.")
        note = {"id": uuid.uuid4().hex, "created_at": now_iso(), "content": content.strip()}
        with self._connect() as con:
            con.execute("INSERT INTO notes VALUES (?,?,?,?)",
                        (note["id"], ident, note["created_at"], note["content"]))
        return note
