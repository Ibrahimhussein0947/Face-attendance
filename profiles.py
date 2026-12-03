"""Extra, user-defined fields for people (department, year, phone, ...), stored next to the attendance data."""
import shutil
import sqlite3

from core import DB_PATH, FACES_DIR, slug

MAX_FIELDS, MAX_LABEL, MAX_VALUE = 20, 40, 200


def clean_label(label) -> str:
    if not isinstance(label, str):
        raise ValueError("Field names must be text")
    label = " ".join(label.split())
    if not 1 <= len(label) <= MAX_LABEL:
        raise ValueError(f"Field names must be 1-{MAX_LABEL} characters")
    return label


def clean_details(details) -> dict[str, str]:
    """Validate {field name: value}. Empty values are dropped; field names are unique ignoring case."""
    if not isinstance(details, dict):
        raise ValueError("Details must be a set of field names and values")
    out: dict[str, str] = {}
    seen = set()
    for label, value in details.items():
        label = clean_label(label)
        if not isinstance(value, str):
            raise ValueError(f"The value of {label} must be text")
        value = value.strip()
        if len(value) > MAX_VALUE:
            raise ValueError(f"{label} is longer than {MAX_VALUE} characters")
        if label.lower() in seen:
            raise ValueError(f"The field {label} is listed twice")
        seen.add(label.lower())
        if value:
            out[label] = value
    if len(out) > MAX_FIELDS:
        raise ValueError(f"At most {MAX_FIELDS} extra fields")
    return out


class Profiles:
    def __init__(self, path=DB_PATH):
        # the people table is created by core.Store, which must have been opened on this database first
        self.con = sqlite3.connect(path, check_same_thread=False)
        self.con.execute("PRAGMA foreign_keys = ON")
        self.con.executescript(
            """
            CREATE TABLE IF NOT EXISTS person_details(
                person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
                label TEXT NOT NULL,
                value TEXT NOT NULL,
                PRIMARY KEY(person_id, label));
            CREATE TABLE IF NOT EXISTS saved_fields(
                label TEXT PRIMARY KEY,
                position INTEGER NOT NULL);
            """
        )
        self.con.commit()

    def close(self) -> None:
        self.con.close()

    # --- fields that appear for everyone ---
    def saved_fields(self) -> list[str]:
        return [r[0] for r in self.con.execute("SELECT label FROM saved_fields ORDER BY position")]

    def used_fields(self) -> list[str]:
        return [r[0] for r in self.con.execute("SELECT DISTINCT label FROM person_details ORDER BY label")]

    def set_saved_fields(self, labels: list) -> list[str]:
        cleaned: list[str] = []
        for label in map(clean_label, labels):
            if label.lower() not in (x.lower() for x in cleaned):
                cleaned.append(label)
        if len(cleaned) > MAX_FIELDS:
            raise ValueError(f"At most {MAX_FIELDS} saved fields")
        self.con.execute("DELETE FROM saved_fields")
        self.con.executemany("INSERT INTO saved_fields(label, position) VALUES(?,?)",
                             [(x, i) for i, x in enumerate(cleaned)])
        self.con.commit()
        return cleaned

    # --- per person ---
    def all_details(self) -> dict[int, dict[str, str]]:
        out: dict[int, dict[str, str]] = {}
        for pid, label, value in self.con.execute("SELECT person_id, label, value FROM person_details ORDER BY rowid"):
            out.setdefault(pid, {})[label] = value
        return out

    def details(self, pid: int) -> dict[str, str]:
        return self.all_details().get(pid, {})

    def find(self, name: str, code: str | None) -> int | None:
        """The person that training with this ID (or name, when there is no ID) creates or replaces."""
        row = (self.con.execute("SELECT id FROM people WHERE code=?", (code,)).fetchone() if code else
               self.con.execute("SELECT id FROM people WHERE name=? AND code IS NULL", (name,)).fetchone())
        return row[0] if row else None

    def set_details(self, pid: int, details: dict[str, str], commit: bool = True) -> None:
        self.con.execute("DELETE FROM person_details WHERE person_id=?", (pid,))
        self.con.executemany("INSERT INTO person_details(person_id, label, value) VALUES(?,?,?)",
                             [(pid, k, v) for k, v in details.items()])
        if commit:
            self.con.commit()

    def update_person(self, pid: int, name: str, code: str | None, details: dict[str, str]) -> None:
        """Edit a person's name, ID and fields without retraining. Moves their saved face crops too."""
        row = self.con.execute("SELECT name, code FROM people WHERE id=?", (pid,)).fetchone()
        if not row:
            raise LookupError("Person not found")
        try:
            self.con.execute("UPDATE people SET name=?, code=? WHERE id=?", (name, code or None, pid))
        except sqlite3.IntegrityError:
            self.con.rollback()
            raise ValueError("Another person already has that ID")
        self.set_details(pid, details)
        old, new = FACES_DIR / slug(row[1] or row[0]), FACES_DIR / slug(code or name)
        if old != new and old.exists() and not new.exists():
            shutil.move(str(old), str(new))
