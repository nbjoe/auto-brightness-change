"""Single-worker SQLite store. Only named scalar fields cross the disk boundary."""
import json
import os
from pathlib import Path
import sqlite3

from .contracts import (
    Adjustment, Feedback, Interval, Mode, Preference, Profile, Reading,
    SCHEMA_VERSION, Source, Update,
)


def default_path() -> Path:
    return Path(os.environ["LOCALAPPDATA"]) / "AutoBrightness" / "preferences.sqlite3"


def _key(p: Profile) -> str:
    # IR replacement must not discard the RGB history.
    return json.dumps([p.profile_id, p.display_key, p.rgb_key,
                       p.feature_version, p.curve_version], separators=(",", ":"))


_SCHEMA = """
CREATE TABLE profiles (
    config TEXT PRIMARY KEY, anchor TEXT NOT NULL REFERENCES feedback(event_id),
    auto INTEGER NOT NULL DEFAULT 1, learning INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE feedback (
    event_id TEXT PRIMARY KEY, config TEXT NOT NULL,
    anchor TEXT NOT NULL REFERENCES feedback(event_id),
    session TEXT NOT NULL, changed INTEGER NOT NULL, first_seen INTEGER, stable INTEGER,
    before REAL NOT NULL, after REAL NOT NULL,
    source TEXT NOT NULL CHECK(source IN ('USER_MANUAL','USER_CORRECTION','USER_CALIBRATION')),
    reasons TEXT NOT NULL, parent TEXT, utc INTEGER NOT NULL,
    lo REAL NOT NULL, hi REAL NOT NULL CHECK(0<=lo AND lo<=hi AND hi<=100),
    revoked INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX history ON feedback(config, anchor, revoked, utc);
CREATE TABLE samples (
    event_id TEXT PRIMARY KEY REFERENCES feedback(event_id) ON DELETE CASCADE,
    ir_key TEXT, measured INTEGER NOT NULL, rgb REAL NOT NULL, ir REAL, quality REAL NOT NULL,
    skew INTEGER, flags TEXT NOT NULL
);
CREATE TABLE predictions (
    event_id TEXT PRIMARY KEY REFERENCES feedback(event_id) ON DELETE CASCADE,
    prediction_id TEXT NOT NULL, mode TEXT NOT NULL, lo REAL NOT NULL, hi REAL NOT NULL,
    confidence REAL NOT NULL, reasons TEXT NOT NULL
);
"""


class SQLiteStore:
    def __init__(self, path: str | Path | None = None):
        if path is None:
            path = default_path()
            path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=2)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA foreign_keys=ON")
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                if self.db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                    raise ValueError("Unrecognized database")
                self.db.executescript(f"BEGIN;{_SCHEMA}PRAGMA user_version={SCHEMA_VERSION};COMMIT;")
            elif version != SCHEMA_VERSION:
                raise ValueError("Unsupported database version")
            for table in ("profiles", "feedback", "samples", "predictions"):
                self.db.execute(f"SELECT 1 FROM {table} LIMIT 0")
            if self.db.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Broken reference")
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        self.db.close()

    def contains(self, event_id: str) -> bool:
        return self.db.execute("SELECT 1 FROM feedback WHERE event_id=?", (event_id,)).fetchone() is not None

    def settings(self, profile: Profile) -> tuple[bool, bool]:
        row = self.db.execute("SELECT auto,learning FROM profiles WHERE config=?",
                              (_key(profile),)).fetchone()
        return (bool(row[0]), bool(row[1])) if row else (False, False)

    def set_enabled(self, profile: Profile, auto: bool, learning: bool) -> None:
        with self.db:
            if not self.db.execute("UPDATE profiles SET auto=?,learning=? WHERE config=?",
                                   (auto, learning, _key(profile))).rowcount:
                raise ValueError("Calibration required")

    def record_feedback(self, event: Feedback, previous: Preference | None,
                        *, reset: bool = False) -> Update:
        e, r, label = event.event, event.reading, event.label
        key = _key(r.profile)
        calibration = e.source == Source.CALIBRATION
        if reset and not calibration:
            raise ValueError("Reset needs calibration")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.contains(e.event_id):
                return Update(e.event_id, False, "DUPLICATE")
            row = self.db.execute("SELECT anchor FROM profiles WHERE config=?", (key,)).fetchone()
            if not row and not calibration:
                return Update(e.event_id, False, "UNCALIBRATED")
            anchor = e.event_id if reset or not row else row[0]
            self.db.execute("""INSERT INTO feedback
                (event_id,config,anchor,session,changed,first_seen,stable,before,after,
                 source,reasons,parent,utc,lo,hi) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (e.event_id, key, anchor, e.session_id, e.t_ms, e.first_observed_ms,
                 e.stabilized_ms, e.before, e.after, e.source.value, json.dumps(e.reasons),
                 e.parent_prediction_id, event.utc_ms, label.lower, label.upper))
            self.db.execute("INSERT INTO samples VALUES (?,?,?,?,?,?,?,?)",
                            (e.event_id, r.profile.ir_key, r.t_ms, r.rgb, r.ir, r.quality,
                             r.skew_ms, json.dumps(r.reasons)))
            if previous:
                self.db.execute("INSERT INTO predictions VALUES (?,?,?,?,?,?,?)",
                                (e.event_id, previous.prediction_id, previous.mode.value,
                                 previous.interval.lower, previous.interval.upper,
                                 previous.confidence, json.dumps(previous.reasons)))
            if anchor == e.event_id:
                self.db.execute("""INSERT INTO profiles(config,anchor) VALUES (?,?)
                    ON CONFLICT(config) DO UPDATE SET anchor=excluded.anchor""", (key, anchor))
            return Update(e.event_id, True, "ANCHOR" if anchor == e.event_id else "STORED")

    def previous(self, event_id: str) -> Preference | None:
        row = self.db.execute("SELECT * FROM predictions WHERE event_id=?", (event_id,)).fetchone()
        if row:
            return Preference(row["prediction_id"], Mode(row["mode"]), Interval(row["lo"], row["hi"]),
                              row["confidence"], tuple(json.loads(row["reasons"])))
        return None

    def revoke(self, profile: Profile, event_id: str) -> bool:
        with self.db:
            return bool(self.db.execute("""UPDATE feedback SET revoked=1
                WHERE config=? AND event_id=? AND revoked=0 AND event_id<>anchor
                AND anchor=(SELECT anchor FROM profiles WHERE config=?)""",
                (_key(profile), event_id, _key(profile))).rowcount)

    def load(self, profile: Profile) -> tuple[Feedback, list[Feedback]] | None:
        key = _key(profile)
        current = self.db.execute("SELECT anchor FROM profiles WHERE config=?", (key,)).fetchone()
        if not current:
            return None
        rows = self.db.execute("""SELECT f.*,s.* FROM profiles p
            JOIN feedback f ON f.config=p.config AND f.anchor=p.anchor
            LEFT JOIN samples s USING(event_id)
            WHERE p.config=? AND f.revoked=0
            ORDER BY f.event_id=p.anchor DESC, f.utc, f.rowid""", (key,))
        records = []
        for row in rows:
            p = Profile(profile.profile_id, profile.display_key, profile.rgb_key, row["ir_key"],
                        profile.feature_version, profile.curve_version)
            e = Adjustment(row["event_id"], row["session"], p.display_key, row["changed"],
                           row["before"], row["after"], Source(row["source"]),
                           tuple(json.loads(row["reasons"])), row["parent"],
                           row["first_seen"], row["stable"])
            r = Reading(p, row["measured"], row["rgb"], row["ir"], row["quality"],
                        row["skew"], tuple(json.loads(row["flags"])))
            records.append(Feedback(e, r, Interval(row["lo"], row["hi"]), row["utc"]))
        if (not records or records[0].event.source != Source.CALIBRATION
                or records[0].event.event_id != current[0]):
            raise ValueError("Invalid anchor")
        return records[0], records[1:]
