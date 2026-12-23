"""Where recorded gestures live: landmark numbers in SQLite, never video.

One row per frame. The raw landmarks are kept as JSON *alongside* the computed
features, which looks redundant and is not: features change when the feature
set is improved, and keeping the raw points means the whole dataset can be
recomputed instead of re-recorded. ``feature_version`` records which recipe a
row's features came from, so two recipes are never mixed in one training run.

``source`` says where a sample came from, which is what makes the learning
loop auditable:

``recorded``    deliberately captured with the recorder
``correction``  relabelled after the assistant got it wrong
``review``      labelled during a review of low-confidence events
``teach``       captured by teach mode when adding a new gesture
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator

import numpy as np

SOURCES = ("recorded", "correction", "review", "teach")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ts              REAL    NOT NULL,
    session_id      TEXT    NOT NULL,
    label           TEXT    NOT NULL,
    hand            TEXT    NOT NULL,
    raw_landmarks   TEXT    NOT NULL,
    features        BLOB    NOT NULL,
    feature_version INTEGER NOT NULL,
    source          TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS samples_label   ON samples(label);
CREATE INDEX IF NOT EXISTS samples_session ON samples(session_id);
"""


@dataclass(frozen=True)
class Sample:
    id: int
    ts: float
    session_id: str
    label: str
    hand: str
    raw_landmarks: np.ndarray
    features: np.ndarray
    feature_version: int
    source: str


def new_session_id() -> str:
    """A fresh id per recording run, so sessions can be held out whole.

    Splitting frames at random would put near-identical neighbours either side
    of the split and report an accuracy that does not survive contact with a
    live camera. Sessions are the unit that must not be split.
    """
    return uuid.uuid4().hex[:12]


class SampleStore:
    def __init__(self, path: str | Path = "data/gestures.db") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            db.executescript(_SCHEMA)
            db.commit()

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    def add(
        self,
        *,
        session_id: str,
        label: str,
        hand: str,
        raw_landmarks,
        features,
        feature_version: int,
        source: str = "recorded",
        ts: float | None = None,
    ) -> int:
        if source not in SOURCES:
            raise ValueError(f"source must be one of {SOURCES}, got {source!r}")
        raw = np.asarray(raw_landmarks, dtype=np.float64)
        vector = np.asarray(features, dtype=np.float64)
        with closing(self._connect()) as db:
            cursor = db.execute(
                "INSERT INTO samples (ts, session_id, label, hand, raw_landmarks,"
                " features, feature_version, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    time.time() if ts is None else ts,
                    session_id,
                    label,
                    hand,
                    json.dumps(raw.tolist()),
                    vector.tobytes(),
                    int(feature_version),
                    source,
                ),
            )
            db.commit()
            return int(cursor.lastrowid)

    def counts(self) -> dict[str, int]:
        """Samples per label, most plentiful first — the balance check."""
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT label, COUNT(*) AS n FROM samples GROUP BY label ORDER BY n DESC"
            ).fetchall()
        return {row["label"]: row["n"] for row in rows}

    def counts_by_session(self) -> dict[str, dict[str, int]]:
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT session_id, label, COUNT(*) AS n FROM samples"
                " GROUP BY session_id, label"
            ).fetchall()
        out: dict[str, dict[str, int]] = {}
        for row in rows:
            out.setdefault(row["session_id"], {})[row["label"]] = row["n"]
        return out

    def sessions(self) -> list[str]:
        """Session ids, oldest first — the last one is the natural test set."""
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT session_id FROM samples GROUP BY session_id ORDER BY MIN(ts)"
            ).fetchall()
        return [row["session_id"] for row in rows]

    def iter_samples(
        self, *, feature_version: int | None = None, labels: Iterable[str] | None = None
    ) -> Iterator[Sample]:
        query = "SELECT * FROM samples"
        clauses, params = [], []
        if feature_version is not None:
            clauses.append("feature_version = ?")
            params.append(int(feature_version))
        wanted = list(labels) if labels is not None else None
        if wanted:
            clauses.append(f"label IN ({','.join('?' * len(wanted))})")
            params.extend(wanted)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY id"

        with closing(self._connect()) as db:
            for row in db.execute(query, params):
                yield Sample(
                    id=row["id"],
                    ts=row["ts"],
                    session_id=row["session_id"],
                    label=row["label"],
                    hand=row["hand"],
                    raw_landmarks=np.array(json.loads(row["raw_landmarks"])),
                    features=np.frombuffer(row["features"], dtype=np.float64),
                    feature_version=row["feature_version"],
                    source=row["source"],
                )

    def __len__(self) -> int:
        with closing(self._connect()) as db:
            return int(db.execute("SELECT COUNT(*) FROM samples").fetchone()[0])
