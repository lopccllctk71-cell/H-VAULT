# ==============================================================
# H-VAULT  -  HTC Hardware & Software Preservation Platform
# Version 0.1.3  (desktop edition: Archive Manager)
#
# Runs on Python 3.8 (Windows 7 OK). Only uses the standard library.
# Open this file in IDLE and press F5.
#
# The Archive Manager (this version's headline feature):
#   * Register existing files: location, category, device, source URL,
#     notes, size and SHA-256 checksum. One file, many files, or a
#     whole folder at once. The category is guessed from the file name.
#   * List and search every record (name, path, URL, notes, hash, device).
#   * Full details for any record.
#   * Re-verify: recalculate checksums to detect CHANGED or FILE GONE.
#   * Remove a record from the database WITHOUT deleting the real file.
#
# Extras that make it an all-in-one tool:
#   * PLANNED records: paste download links now, download later. The
#     built-in downloader resumes broken downloads, files them into
#     folders by device and category, then hashes and registers them.
#   * Coverage strip per device: which of the 7 core categories you
#     already hold (green), have only a link for (amber), or lack (grey).
#   * Check any file against the vault by its SHA-256 (duplicate finder).
#   * Relink a file you moved. Cancel any long job at any time.
#   * Activity log, database backup, exports (urls.txt, hash list).
#   * Import older H-VAULT databases (0.1.2 and the plain 0.1.3 draft).
#
# Your data lives in hvault.db next to this file.
# ==============================================================

import os
import re
import time
import queue
import sqlite3
import hashlib
import threading
import datetime
import traceback
import urllib.error
import urllib.parse
import urllib.request
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

PROJECT_NAME = "H-VAULT"
VERSION = "0.1.3"
UA = "H-VAULT/0.1.3 (preservation project)"

# Colours (HTC-ish green on dark navy)
NAVY = "#14202b"
PANEL = "#1d2d3b"
GREEN = "#6cc24a"
AMBER = "#f0b429"
WHITE = "#f2f5f7"
GREY = "#8da0ae"

# The 7 "core" categories every device should ideally have, then two extras.
CORE_CATEGORIES = [
    "Firmware",
    "Kernel Source",
    "Recovery",
    "Unlock Token / Key",
    "Nandroid Backup",
    "SDK or Sample Code",
    "Documentation",
]
CATEGORIES = CORE_CATEGORIES + ["Driver or Tool", "Other"]
SHORT_NAMES = {
    "Firmware": "Firmware", "Kernel Source": "Kernel", "Recovery": "Recovery",
    "Unlock Token / Key": "Unlock", "Nandroid Backup": "Nandroid",
    "SDK or Sample Code": "SDK", "Documentation": "Docs",
}
AUTO = "(auto-detect from file name)"

# Starter catalogue (model, series, year, notes). Add more with File > Add device.
DEFAULT_DEVICES = [
    ("HTC Sensation", "HTC Sensation", "2011", "Classic dual-core HTC Android phone."),
    ("HTC One (M7)", "HTC One", "2013", "Start of the HTC One flagship generation."),
    ("HTC One (M8)", "HTC One", "2014", "Successor to the HTC One M7."),
    ("HTC One (M9)", "HTC One", "2015", "Successor to the HTC One M8."),
    ("HTC Desire 820", "HTC Desire", "2014", "Member of the HTC Desire family."),
    ("HTC Butterfly S", "HTC Butterfly", "2014", "Member of the HTC Butterfly family."),
    ("HTC 10", "HTC Flagship", "2016", "HTC flagship smartphone."),
    ("HTC U11", "HTC U", "2017", "Member of the HTC U series."),
    ("HTC U12+", "HTC U", "2018", "Member of the HTC U series."),
]

# Used when upgrading a 0.1.2 database (it had 8 fixed "slots" per device).
KIND_TO_CATEGORY = {
    "Unlock token / key file": "Unlock Token / Key",
    "Kernel source": "Kernel Source",
    "Stock firmware (RUU)": "Firmware",
    "Stock recovery": "Recovery",
    "Custom recovery": "Recovery",
    "Nandroid backup": "Nandroid Backup",
    "SDK / developer tools": "SDK or Sample Code",
    "Guides / documentation": "Documentation",
}


# ---------------------------------------------------------------
# Small helper functions (no window code, no database code)
# ---------------------------------------------------------------
class Cancelled(Exception):
    """Raised inside a background job when the user pressed Cancel."""


def app_folder():
    try:
        return os.path.dirname(os.path.abspath(__file__))
    except NameError:                       # happens in some shells
        return os.getcwd()


def now_text():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M")


def human_size(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024.0


def valid_url(url):
    return url.lower().startswith(("http://", "https://", "ftp://"))


def safe_name(text):
    """Make text safe to use as a Windows file or folder name."""
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", text).strip(" .")
    return text or "unnamed"


def name_from_url(url):
    path = urllib.parse.unquote(urllib.parse.urlparse(url).path)
    last = path.rstrip("/").split("/")[-1]
    return safe_name(last) if last else ""


def guess_category(filename):
    """Guess the category of a file from its name. Only a helpful default."""
    n = filename.lower()
    ext = os.path.splitext(n)[1]
    if "unlock" in n and ("token" in n or "code" in n or ext == ".bin"):
        return "Unlock Token / Key"
    if "nandroid" in n or "backup" in n:
        return "Nandroid Backup"
    if "recovery" in n or "twrp" in n or "cwm" in n or "clockwork" in n:
        return "Recovery"
    if "kernel" in n:
        return "Kernel Source"
    if "sdk" in n or "opensense" in n or "sample" in n:
        return "SDK or Sample Code"
    if "ruu" in n or "firmware" in n or "rom" in n or "update" in n or ext in (".nbh", ".ruu"):
        return "Firmware"
    if ext in (".pdf", ".txt", ".html", ".htm", ".md", ".doc", ".docx", ".chm", ".rtf"):
        return "Documentation"
    if ext in (".exe", ".msi", ".inf", ".apk") or "driver" in n or "adb" in n or "fastboot" in n:
        return "Driver or Tool"
    return "Other"


def sha256_of(path, on_progress=None, cancel=None):
    """Return (hex digest, size). Reads in 1 MB pieces so huge files are fine.
    Raises OSError if the file changed while it was being read."""
    size_before = os.path.getsize(path)
    h = hashlib.sha256()
    done = 0
    with open(path, "rb") as f:
        while True:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
            done += len(chunk)
            if on_progress:
                on_progress(100.0 * done / max(size_before, 1))
    if os.path.getsize(path) != size_before:
        raise OSError("the file changed while it was being read")
    return h.hexdigest(), size_before


def archive_status(r):
    """r is one row of the archives table. Returns the status word."""
    if not r["file_path"] and not r["sha256"]:
        return "PLANNED"
    if r["check_state"] in ("CHANGED", "FILE GONE"):
        return r["check_state"]
    return "VERIFIED"


def unique_path(folder, name):
    base, ext = os.path.splitext(name)
    candidate = os.path.join(folder, name)
    n = 1
    while os.path.exists(candidate):
        candidate = os.path.join(folder, "%s (%d)%s" % (base, n, ext))
        n += 1
    return candidate


def download_file(url, folder, on_progress, cancel):
    """Download url into folder. Resumes a half-finished download. Returns the final path."""
    os.makedirs(folder, exist_ok=True)
    dest = unique_path(folder, name_from_url(url) or "download.bin")
    part = dest + ".part"
    last_err = None
    for attempt in range(1, 4):
        try:
            have = os.path.getsize(part) if os.path.exists(part) else 0
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            if have:
                req.add_header("Range", "bytes=%d-" % have)
            with urllib.request.urlopen(req, timeout=30) as resp:
                resumed = bool(have) and resp.status == 206
                if not resumed:
                    have = 0
                length = resp.headers.get("Content-Length")
                total = (int(length) + have) if (length and length.isdigit()) else 0
                done = have
                with open(part, "ab" if resumed else "wb") as f:
                    while True:
                        if cancel.is_set():
                            raise Cancelled()
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)
                        done += len(chunk)
                        if total:
                            on_progress(100.0 * done / total)
            os.replace(part, dest)
            return dest
        except urllib.error.HTTPError as err:
            if err.code == 416 and os.path.exists(part):     # we already had it all
                os.replace(part, dest)
                return dest
            if err.code in (400, 401, 403, 404, 410):
                raise
            last_err = err
        except (Cancelled, ValueError):
            raise
        except (urllib.error.URLError, OSError) as err:
            last_err = err
        time.sleep(min(2 * attempt, 6))
    raise last_err


# ---------------------------------------------------------------
# The database layer. No window code in here at all.
# ---------------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    id     INTEGER PRIMARY KEY,
    model  TEXT NOT NULL UNIQUE,
    series TEXT NOT NULL DEFAULT '',
    year   TEXT NOT NULL DEFAULT '',
    notes  TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS archives (
    id          INTEGER PRIMARY KEY,
    device_id   INTEGER REFERENCES devices(id) ON DELETE SET NULL,
    category    TEXT NOT NULL DEFAULT 'Other',
    filename    TEXT NOT NULL DEFAULT '',
    file_path   TEXT NOT NULL DEFAULT '',
    source_url  TEXT NOT NULL DEFAULT '',
    notes       TEXT NOT NULL DEFAULT '',
    file_size   INTEGER NOT NULL DEFAULT 0,
    sha256      TEXT NOT NULL DEFAULT '',
    added_at    TEXT NOT NULL DEFAULT '',
    checked     TEXT NOT NULL DEFAULT '',
    check_state TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_archives_path
    ON archives(file_path COLLATE NOCASE) WHERE file_path != '';
CREATE INDEX IF NOT EXISTS idx_archives_sha ON archives(sha256);
CREATE INDEX IF NOT EXISTS idx_archives_device ON archives(device_id);
CREATE TABLE IF NOT EXISTS events (
    id     INTEGER PRIMARY KEY,
    ts     TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

# Is a record "verified"? It has a hash and is not known to be changed.
HASHED_OK = "(a.sha256 != '' AND a.check_state != 'CHANGED')"
STATUS_SQL = {
    "PLANNED": "(a.file_path = '' AND a.sha256 = '')",
    "VERIFIED": "(a.sha256 != '' AND a.check_state NOT IN ('CHANGED', 'FILE GONE'))",
    "CHANGED": "(a.sha256 != '' AND a.check_state = 'CHANGED')",
    "FILE GONE": "(a.sha256 != '' AND a.check_state = 'FILE GONE')",
}
OLD_RESOURCE_SQL = (
    "SELECT d.model, d.series, d.year, r.kind, r.url, r.file, r.sha256, r.size, "
    "r.checked, r.check_state FROM resources r JOIN devices d ON d.id = r.device_id")


class Vault:
    def __init__(self, path=None):
        self.path = path or os.path.join(app_folder(), "hvault.db")
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row          # lets us write row["model"]
        self.conn.execute("PRAGMA foreign_keys = ON")
        had_old_slots = self.table_exists("resources")   # a 0.1.2 database?
        self.conn.executescript(SCHEMA)
        if had_old_slots:
            self.upgrade_from_012()
        elif self.conn.execute("SELECT COUNT(*) FROM devices").fetchone()[0] == 0:
            for model, series, year, notes in DEFAULT_DEVICES:
                self.add_device(model, series, year, notes)
            self.log("start", "New vault created")

    def close(self):
        self.conn.close()

    def table_exists(self, name):
        return self.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                                 (name,)).fetchone() is not None

    # --- settings ---
    def get_setting(self, key, default=""):
        row = self.conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def set_setting(self, key, value):
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?,?)",
                              (key, value))

    # --- devices ---
    def add_device(self, model, series, year, notes):
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO devices (model, series, year, notes) VALUES (?,?,?,?)",
                (model, series, year, notes))
        return cur.lastrowid

    def update_device(self, dev_id, model, series, year, notes):
        with self.conn:
            self.conn.execute("UPDATE devices SET model=?, series=?, year=?, notes=? WHERE id=?",
                              (model, series, year, notes, dev_id))

    def delete_device(self, dev_id):
        with self.conn:     # its archive records stay, as "unassigned" (ON DELETE SET NULL)
            self.conn.execute("DELETE FROM devices WHERE id=?", (dev_id,))

    def get_device(self, dev_id):
        return self.conn.execute("SELECT * FROM devices WHERE id=?", (dev_id,)).fetchone()

    def device_id_by_model(self, model):
        row = self.conn.execute("SELECT id FROM devices WHERE model = ? COLLATE NOCASE",
                                (model,)).fetchone()
        return row[0] if row else None

    def all_models(self):
        return self.conn.execute("SELECT id, model FROM devices ORDER BY year, model").fetchall()

    def list_devices(self, word=""):
        marks = ",".join("?" * len(CORE_CATEGORIES))
        sql = ("SELECT d.id, d.model, d.series, d.year, d.notes, COUNT(a.id) AS files, "
               "COUNT(DISTINCT CASE WHEN a.sha256 != '' AND a.check_state != 'CHANGED' "
               "AND a.category IN (" + marks + ") THEN a.category END) AS covered "
               "FROM devices d LEFT JOIN archives a ON a.device_id = d.id ")
        params = list(CORE_CATEGORIES)
        if word:
            sql += "WHERE lower(d.model || ' ' || d.series || ' ' || d.year) LIKE ? "
            params.append("%" + word.lower() + "%")
        sql += "GROUP BY d.id ORDER BY d.year, d.model"
        return self.conn.execute(sql, params).fetchall()

    def coverage(self, dev_id):
        """Returns {category: 'VERIFIED' | 'PLANNED' | 'MISSING'} for the core categories."""
        result = {c: "MISSING" for c in CORE_CATEGORIES}
        for r in self.conn.execute("SELECT category, file_path, sha256, check_state "
                                   "FROM archives WHERE device_id=?", (dev_id,)):
            c = r["category"]
            if c not in result:
                continue
            if r["sha256"] and r["check_state"] != "CHANGED":
                result[c] = "VERIFIED"
            elif not r["sha256"] and not r["file_path"] and result[c] == "MISSING":
                result[c] = "PLANNED"
        return result

    # --- archives ---
    def add_archive(self, device_id, category, file_path, source_url, notes, size, digest,
                    check_state="OK", added_at=None, checked=None, filename=None):
        """Register a real file (file_path + digest). Raises IntegrityError if the path exists."""
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO archives (device_id, category, filename, file_path, source_url, "
                "notes, file_size, sha256, added_at, checked, check_state) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (device_id, category, filename or os.path.basename(file_path), file_path, source_url, notes,
                 size, digest, added_at or now_text(), checked or now_text(), check_state))
        return cur.lastrowid

    def add_planned(self, device_id, category, url, notes=""):
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO archives (device_id, category, filename, source_url, notes, added_at) "
                "VALUES (?,?,?,?,?,?)",
                (device_id, category, name_from_url(url), url, notes, now_text()))
        return cur.lastrowid

    def planned_exists(self, device_id, category, url):
        return self.conn.execute(
            "SELECT 1 FROM archives WHERE device_id IS ? AND category=? AND source_url=? "
            "AND file_path=''", (device_id, category, url)).fetchone() is not None

    def get_archive(self, arch_id):
        return self.conn.execute(
            "SELECT a.*, d.model AS model FROM archives a LEFT JOIN devices d "
            "ON d.id = a.device_id WHERE a.id=?", (arch_id,)).fetchone()

    def list_archives(self, scope, word="", category="", status=""):
        sql = ("SELECT a.*, d.model AS model FROM archives a "
               "LEFT JOIN devices d ON d.id = a.device_id")
        where, params = [], []
        if scope[0] == "dev":
            where.append("a.device_id = ?")
            params.append(scope[1])
        elif scope[0] == "none":
            where.append("a.device_id IS NULL")
        if word:
            like = "%" + word.lower() + "%"
            where.append("(lower(a.filename) LIKE ? OR lower(a.file_path) LIKE ? OR "
                         "lower(a.source_url) LIKE ? OR lower(a.notes) LIKE ? OR a.sha256 LIKE ? "
                         "OR lower(a.category) LIKE ? OR lower(COALESCE(d.model, '')) LIKE ?)")
            params += [like] * 7
        if category:
            where.append("a.category = ?")
            params.append(category)
        if status:
            where.append(STATUS_SQL[status])
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY a.category, a.filename COLLATE NOCASE, a.id"
        return self.conn.execute(sql, params).fetchall()

    def update_meta(self, arch_id, device_id, category, url, notes):
        with self.conn:
            self.conn.execute("UPDATE archives SET device_id=?, category=?, source_url=?, notes=? "
                              "WHERE id=?", (device_id, category, url, notes, arch_id))

    def set_file(self, arch_id, path, digest, size):
        """Attach a real file to a record (used by download, attach and relink)."""
        with self.conn:
            self.conn.execute(
                "UPDATE archives SET file_path=?, filename=?, sha256=?, file_size=?, checked=?, "
                "check_state='OK' WHERE id=?",
                (path, os.path.basename(path), digest, size, now_text(), arch_id))

    def set_check(self, arch_id, state):
        with self.conn:
            self.conn.execute("UPDATE archives SET check_state=?, checked=? WHERE id=?",
                              (state, now_text(), arch_id))

    def delete_archive(self, arch_id):
        with self.conn:     # database record only - the real file is never touched
            self.conn.execute("DELETE FROM archives WHERE id=?", (arch_id,))

    def find_by_hash(self, digest):
        return self.conn.execute(
            "SELECT a.id, a.category, a.filename, a.file_path, a.file_size, d.model AS model "
            "FROM archives a LEFT JOIN devices d ON d.id = a.device_id "
            "WHERE a.sha256 = ?", (digest,)).fetchall()

    def files_to_check(self):
        return self.conn.execute(
            "SELECT id, file_path, sha256 FROM archives WHERE sha256 != ''").fetchall()

    def counts(self):
        row = self.conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(CASE WHEN device_id IS NULL THEN 1 ELSE 0 END), 0) "
            "FROM archives").fetchone()
        return row[0], row[1]

    def stats(self):
        q = self.conn.execute
        devices = q("SELECT COUNT(*) FROM devices").fetchone()[0]
        row = q("SELECT COUNT(*), "
                "COALESCE(SUM(CASE WHEN sha256 != '' AND check_state != 'CHANGED' THEN 1 ELSE 0 END), 0), "
                "COALESCE(SUM(CASE WHEN file_path = '' AND sha256 = '' THEN 1 ELSE 0 END), 0), "
                "COALESCE(SUM(CASE WHEN sha256 != '' THEN file_size ELSE 0 END), 0) "
                "FROM archives").fetchone()
        marks = ",".join("?" * len(CORE_CATEGORIES))
        covered = q("SELECT COUNT(*) FROM (SELECT DISTINCT device_id, category FROM archives "
                    "WHERE device_id IS NOT NULL AND sha256 != '' AND check_state != 'CHANGED' "
                    "AND category IN (" + marks + "))", CORE_CATEGORIES).fetchone()[0]
        return {"devices": devices, "archives": row[0], "verified": row[1], "planned": row[2],
                "bytes": row[3], "covered": covered, "cells": devices * len(CORE_CATEGORIES)}

    # --- exports ---
    def urls_for_export(self):
        return self.conn.execute(
            "SELECT COALESCE(d.model, 'Unassigned') AS model, a.category, a.source_url "
            "FROM archives a LEFT JOIN devices d ON d.id = a.device_id "
            "WHERE a.source_url != '' ORDER BY model, a.category, a.id").fetchall()

    def hashes_for_export(self):
        return self.conn.execute(
            "SELECT COALESCE(d.model, 'Unassigned') AS model, a.category, a.filename, "
            "a.file_size, a.sha256 FROM archives a LEFT JOIN devices d ON d.id = a.device_id "
            "WHERE a.sha256 != '' ORDER BY model, a.category, a.filename").fetchall()

    # --- upgrading and importing older databases ---
    def upgrade_from_012(self):
        rows = self.conn.execute(OLD_RESOURCE_SQL).fetchall()
        added, skipped = self.convert_slots(rows)
        with self.conn:
            self.conn.execute("ALTER TABLE resources RENAME TO resources_012_backup")
        self.log("upgrade", "Upgraded 0.1.2 database: %d records converted, %d skipped "
                 "(old table kept as resources_012_backup)" % (added, skipped))

    def convert_slots(self, rows):
        added = skipped = 0
        for r in rows:
            if not (r["url"] or r["file"] or r["sha256"]):
                continue                                   # an empty slot
            dev_id = self.device_id_by_model(r["model"])
            if dev_id is None:
                dev_id = self.add_device(r["model"], r["series"], r["year"], "")
            category = KIND_TO_CATEGORY.get(r["kind"], "Other")
            note = ("From slot: " + r["kind"]) if r["kind"] in ("Stock recovery", "Custom recovery") else ""
            try:
                if r["sha256"]:
                    self.add_archive(dev_id, category, r["file"], r["url"], note, r["size"],
                                     r["sha256"], r["check_state"] or "OK", r["checked"] or None,
                                     r["checked"] or None)
                elif not self.planned_exists(dev_id, category, r["url"]):
                    self.add_planned(dev_id, category, r["url"], note)
                else:
                    skipped += 1
                    continue
                added += 1
            except sqlite3.IntegrityError:
                skipped += 1
        return added, skipped

    def import_legacy_db(self, path):
        """Import records from another H-VAULT database file. Returns (added, skipped)."""
        if os.path.abspath(path) == os.path.abspath(self.path):
            raise ValueError("That is the database H-VAULT is already using.")
        src = sqlite3.connect(path)
        src.row_factory = sqlite3.Row
        try:
            tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "resources" in tables and "devices" in tables:               # a 0.1.2 database
                added, skipped = self.convert_slots(src.execute(OLD_RESOURCE_SQL).fetchall())
            elif "archives" in tables:                                       # plain 0.1.3 draft or newer
                added, skipped = self.import_archives(src, tables)
            else:
                raise ValueError("This file is not an H-VAULT database.")
        finally:
            src.close()
        self.log("import", "%s: %d added, %d skipped" % (os.path.basename(path), added, skipped))
        return added, skipped

    def import_archives(self, src, tables):
        def get(row, key, default=""):
            return row[key] if key in row.keys() else default
        if "devices" in tables:
            for d in src.execute("SELECT * FROM devices"):
                if self.device_id_by_model(d["model"]) is None:
                    self.add_device(d["model"], get(d, "series"), get(d, "year"), get(d, "notes"))
        cols = [c[1] for c in src.execute("PRAGMA table_info(archives)")]
        if "device_id" in cols and "devices" in tables:
            sql = ("SELECT a.*, d.model AS dmodel FROM archives a "
                   "LEFT JOIN devices d ON d.id = a.device_id")
        else:
            sql = "SELECT a.* FROM archives a"
        added = skipped = 0
        for a in src.execute(sql):
            category = a["category"] if a["category"] in CATEGORIES else "Other"
            model = get(a, "dmodel", "")
            dev_id = self.device_id_by_model(model) if model else None
            path, digest = get(a, "file_path"), get(a, "sha256")
            try:
                if digest:
                    self.add_archive(dev_id, category, path, get(a, "source_url"), get(a, "notes"),
                                     get(a, "file_size", 0), digest, get(a, "check_state") or "OK",
                                     get(a, "added_at") or None, get(a, "checked") or None,
                                     get(a, "filename") or None)
                elif get(a, "source_url") and not self.planned_exists(dev_id, category, a["source_url"]):
                    self.add_planned(dev_id, category, a["source_url"], get(a, "notes"))
                else:
                    skipped += 1
                    continue
                added += 1
            except sqlite3.IntegrityError:
                skipped += 1
        return added, skipped

    # --- log and backup ---
    def log(self, action, detail):
        with self.conn:
            self.conn.execute("INSERT INTO events (ts, action, detail) VALUES (?,?,?)",
                              (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                               action, detail))

    def recent_events(self, n=500):
        return self.conn.execute("SELECT ts, action, detail FROM events "
                                 "ORDER BY id DESC LIMIT ?", (n,)).fetchall()

    def backup(self, dest_path):
        dest = sqlite3.connect(dest_path)
        try:
            self.conn.backup(dest)                     # safe even while the app is running
        finally:
            dest.close()


# ---------------------------------------------------------------
# A small reusable pop-up form
# ---------------------------------------------------------------
class FormDialog:
    """fields: list of (key, label, kind, options, initial).
    kind is 'text', 'multiline', 'choice' or 'readonly'. .result is a dict, or None if cancelled."""

    def __init__(self, parent, title, fields, ok_text="OK"):
        self.result = None
        self.win = win = tk.Toplevel(parent)
        win.title(title)
        win.transient(parent)
        win.resizable(False, False)
        body = tk.Frame(win, padx=16, pady=12)
        body.pack()
        self.vars = {}
        self.texts = {}
        first = None
        for row, (key, label, kind, options, initial) in enumerate(fields):
            tk.Label(body, text=label, anchor="w", justify="left").grid(
                row=row, column=0, sticky="nw", pady=4, padx=(0, 12))
            if kind == "multiline":
                widget = tk.Text(body, width=52, height=7, font=("Consolas", 9), wrap="none")
                widget.insert("1.0", initial)
                self.texts[key] = widget
            else:
                var = tk.StringVar(value=initial)
                self.vars[key] = var
                if kind == "choice":
                    widget = ttk.Combobox(body, textvariable=var, values=options,
                                          state="readonly", width=50)
                elif kind == "readonly":
                    widget = ttk.Entry(body, textvariable=var, state="readonly", width=53)
                else:
                    widget = ttk.Entry(body, textvariable=var, width=53)
            widget.grid(row=row, column=1, pady=4, sticky="w")
            if first is None and kind in ("text", "multiline"):
                first = widget
        buttons = tk.Frame(win, pady=10)
        buttons.pack()
        ttk.Button(buttons, text=ok_text, command=self.ok).pack(side="left", padx=6)
        ttk.Button(buttons, text="Cancel", command=win.destroy).pack(side="left", padx=6)
        win.bind("<Escape>", lambda e: win.destroy())
        if first is not None:
            first.focus_set()
        win.grab_set()
        parent.wait_window(win)

    def ok(self):
        result = {key: var.get().strip() for key, var in self.vars.items()}
        for key, widget in self.texts.items():
            result[key] = widget.get("1.0", "end").strip()
        self.result = result
        self.win.destroy()


# ---------------------------------------------------------------
# The main window
# ---------------------------------------------------------------
class HVault:
    def __init__(self, root):
        self.root = root
        self.vault = Vault()
        self.scope = ("all",)       # ("all",) or ("none",) or ("dev", device_id)
        self.scopes = []            # what each row of the left list stands for
        self.jobs = queue.Queue()   # messages from background threads
        self.cancel = threading.Event()
        self.busy = False
        self.batch = {}
        self.after_id = None

        root.title("%s %s - Archive Manager" % (PROJECT_NAME, VERSION))
        root.geometry("1180x740")
        root.minsize(1000, 600)

        self.setup_style()
        self.build_menu()
        self.build_header()
        self.build_statusbar()
        self.build_body()

        root.protocol("WM_DELETE_WINDOW", self.quit_app)
        root.bind("<Control-f>", lambda e: self.file_search_box.focus_set())
        self.refresh_devices()
        self.refresh_scope()
        self.refresh_header()
        self.poll_jobs()

    # ===== building the window =====
    def setup_style(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Green.Horizontal.TProgressbar", troughcolor=PANEL, background=GREEN,
                        bordercolor=PANEL, lightcolor=GREEN, darkcolor=GREEN)
        style.configure("Treeview", rowheight=25, font=("Segoe UI", 10))
        style.configure("Treeview.Heading", font=("Segoe UI", 10, "bold"))

    def build_menu(self):
        bar = tk.Menu(self.root)
        m = tk.Menu(bar, tearoff=0)
        m.add_command(label="Register files...", command=self.register_files)
        m.add_command(label="Register all files in a folder...", command=self.register_folder)
        m.add_command(label="Add planned download links...", command=self.add_planned)
        m.add_separator()
        m.add_command(label="Add device...", command=self.add_device)
        m.add_command(label="Edit selected device...", command=self.edit_device)
        m.add_command(label="Remove selected device...", command=self.remove_device)
        m.add_separator()
        m.add_command(label="Export urls.txt (for hvault_mirror.py)...", command=self.export_urls)
        m.add_command(label="Export hash list...", command=self.export_hashes)
        m.add_command(label="Backup database...", command=self.backup_db)
        m.add_command(label="Import an older H-VAULT database...", command=self.import_old_db)
        m.add_command(label="Choose download folder...", command=self.choose_download_dir)
        m.add_separator()
        m.add_command(label="Exit", command=self.quit_app)
        bar.add_cascade(label="File", menu=m)

        t = tk.Menu(bar, tearoff=0)
        t.add_command(label="Check a file against the vault...", command=self.lookup_file)
        t.add_command(label="Download all planned (current view)", command=self.download_all)
        t.add_command(label="Re-verify all registered files", command=self.recheck_all)
        t.add_separator()
        t.add_command(label="Activity log...", command=self.show_log)
        bar.add_cascade(label="Tools", menu=t)

        h = tk.Menu(bar, tearoff=0)
        h.add_command(label="About H-VAULT", command=self.show_about)
        bar.add_cascade(label="Help", menu=h)
        self.root.config(menu=bar)

    def build_header(self):
        head = tk.Frame(self.root, bg=NAVY)
        head.pack(fill="x")
        left = tk.Frame(head, bg=NAVY)
        left.pack(side="left", padx=18, pady=10)
        tk.Label(left, text="H-VAULT", bg=NAVY, fg=GREEN, font=("Segoe UI", 22, "bold")).pack(anchor="w")
        tk.Label(left, text="HTC Hardware & Software Preservation Platform", bg=NAVY, fg=GREY,
                 font=("Segoe UI", 9)).pack(anchor="w")
        right = tk.Frame(head, bg=NAVY)
        right.pack(side="right", padx=18, pady=10)
        self.overall_title = tk.Label(right, text="", bg=NAVY, fg=AMBER, font=("Segoe UI", 13, "bold"))
        self.overall_title.pack(anchor="e")
        self.overall_label = tk.Label(right, text="", bg=NAVY, fg=WHITE, font=("Segoe UI", 9))
        self.overall_label.pack(anchor="e")
        self.overall_bar = ttk.Progressbar(right, length=380, maximum=100,
                                           style="Green.Horizontal.TProgressbar")
        self.overall_bar.pack(anchor="e", pady=(4, 0))

    def build_statusbar(self):
        bar = tk.Frame(self.root, bg=PANEL)
        bar.pack(fill="x", side="bottom")
        self.status = tk.Label(bar, text="Ready.", bg=PANEL, fg=WHITE, anchor="w", font=("Segoe UI", 9))
        self.status.pack(side="left", padx=10, pady=3)
        self.cancel_btn = ttk.Button(bar, text="Cancel job", command=self.cancel_job, state="disabled")
        self.cancel_btn.pack(side="right", padx=(0, 10), pady=2)
        self.job_bar = ttk.Progressbar(bar, length=200, maximum=100, style="Green.Horizontal.TProgressbar")
        self.job_bar.pack(side="right", padx=10)

    def build_body(self):
        body = ttk.PanedWindow(self.root, orient="horizontal")
        body.pack(fill="both", expand=True)

        # --- left: find a device ---
        left = tk.Frame(body, padx=8, pady=8)
        body.add(left, weight=1)
        tk.Label(left, text="Find a device", font=("Segoe UI", 9)).pack(anchor="w")
        self.dev_search_var = tk.StringVar()
        self.dev_search_var.trace_add("write", lambda *a: self.refresh_devices())
        ttk.Entry(left, textvariable=self.dev_search_var).pack(fill="x", pady=(0, 6))
        holder = tk.Frame(left)
        holder.pack(fill="both", expand=True)
        self.device_list = tk.Listbox(holder, font=("Segoe UI", 10), activestyle="none",
                                      exportselection=False, selectbackground=GREEN,
                                      selectforeground=NAVY, borderwidth=1)
        scroll = ttk.Scrollbar(holder, command=self.device_list.yview)
        self.device_list.config(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.device_list.pack(side="left", fill="both", expand=True)
        self.device_list.bind("<<ListboxSelect>>", lambda e: self.on_pick_scope())
        tk.Label(left, text="[n/7] = core categories you hold", fg="#666",
                 font=("Segoe UI", 8)).pack(anchor="w", pady=(4, 0))

        # --- right: records ---
        right = tk.Frame(body, padx=12, pady=8)
        body.add(right, weight=4)
        self.title_label = tk.Label(right, text="", font=("Segoe UI", 16, "bold"), anchor="w")
        self.title_label.pack(fill="x")
        self.sub_label = tk.Label(right, text="", fg="#555", anchor="w", font=("Segoe UI", 9))
        self.sub_label.pack(fill="x")
        self.notes_label = tk.Label(right, text="", anchor="w", justify="left", wraplength=800,
                                    font=("Segoe UI", 10))
        self.notes_label.pack(fill="x", pady=(2, 4))
        self.cover = tk.Frame(right)
        self.cover.pack(fill="x", pady=(0, 6))

        filters = tk.Frame(right)
        filters.pack(fill="x", pady=(0, 6))
        tk.Label(filters, text="Search records (Ctrl+F):", font=("Segoe UI", 9)).pack(side="left")
        self.file_search_var = tk.StringVar()
        self.file_search_var.trace_add("write", lambda *a: self.refresh_table())
        self.file_search_box = ttk.Entry(filters, textvariable=self.file_search_var, width=26)
        self.file_search_box.pack(side="left", padx=6)
        self.cat_var = tk.StringVar(value="All categories")
        self.cat_var.trace_add("write", lambda *a: self.refresh_table())
        ttk.Combobox(filters, textvariable=self.cat_var, state="readonly", width=20,
                     values=["All categories"] + CATEGORIES).pack(side="left", padx=4)
        self.status_var = tk.StringVar(value="All statuses")
        self.status_var.trace_add("write", lambda *a: self.refresh_table())
        ttk.Combobox(filters, textvariable=self.status_var, state="readonly", width=14,
                     values=["All statuses", "VERIFIED", "PLANNED", "CHANGED", "FILE GONE"]
                     ).pack(side="left", padx=4)
        self.count_label = tk.Label(filters, text="", fg="#555", font=("Segoe UI", 9))
        self.count_label.pack(side="right")

        # The button area is packed BEFORE the table so it can never be pushed off the window.
        bottom = tk.Frame(right)
        bottom.pack(fill="x", side="bottom")
        holder2 = tk.Frame(right)
        holder2.pack(fill="both", expand=True)
        cols = ("file", "device", "category", "status", "size", "checked")
        self.tree = ttk.Treeview(holder2, columns=cols, show="headings", height=8, selectmode="browse")
        for col, text, width in (("file", "File / link name", 250), ("device", "Device", 130),
                                 ("category", "Category", 140), ("status", "Status", 90),
                                 ("size", "Size", 80), ("checked", "Last check", 130)):
            self.tree.heading(col, text=text)
            self.tree.column(col, width=width, anchor="w", stretch=(col == "file"))
        self.tree.tag_configure("VERIFIED", background="#dff3d4")
        self.tree.tag_configure("PLANNED", background="#fdf0cc")
        self.tree.tag_configure("CHANGED", background="#f8d4d4")
        self.tree.tag_configure("FILE GONE", background="#f8e1c8")
        tscroll = ttk.Scrollbar(holder2, command=self.tree.yview)
        self.tree.config(yscrollcommand=tscroll.set)
        tscroll.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self.show_detail())
        self.tree.bind("<Double-1>", lambda e: self.edit_archive())

        row1 = tk.Frame(bottom)
        row1.pack(fill="x", pady=(8, 2))
        for text, cmd in (("Register files...", self.register_files),
                          ("Add planned links...", self.add_planned),
                          ("Download selected", self.download_selected),
                          ("Attach / relink file...", self.attach_file)):
            ttk.Button(row1, text=text, command=cmd).pack(side="left", padx=(0, 6))
        row2 = tk.Frame(bottom)
        row2.pack(fill="x", pady=(2, 6))
        for text, cmd in (("Re-verify", self.recheck_selected), ("Edit details...", self.edit_archive),
                          ("Show in folder", self.show_in_folder), ("Copy hash", self.copy_hash),
                          ("Remove record...", self.remove_record)):
            ttk.Button(row2, text=text, command=cmd).pack(side="left", padx=(0, 6))
        self.detail_label = tk.Label(bottom, text="", anchor="w", justify="left", wraplength=830,
                                     fg="#333", font=("Segoe UI", 9))
        self.detail_label.pack(fill="x")
        tk.Label(bottom, text="SHA-256 (select and Ctrl+C to copy):", anchor="w",
                 font=("Segoe UI", 9)).pack(fill="x", pady=(4, 0))
        self.hash_var = tk.StringVar()
        ttk.Entry(bottom, textvariable=self.hash_var, state="readonly",
                  font=("Consolas", 9)).pack(fill="x")

    # ===== refreshing what is on screen =====
    def say(self, text):
        self.status.config(text=text)

    def refresh_header(self):
        s = self.vault.stats()
        pct = (100.0 * s["covered"] / s["cells"]) if s["cells"] else 0
        self.overall_title.config(text="Coverage: %d of %d (%.0f%%)" % (s["covered"], s["cells"], pct))
        self.overall_bar["value"] = pct
        self.overall_label.config(text="%d records  |  %d verified  |  %d planned  |  %s stored" % (
            s["archives"], s["verified"], s["planned"], human_size(s["bytes"])))

    def refresh_devices(self):
        rows = self.vault.list_devices(self.dev_search_var.get().strip())
        total, unassigned = self.vault.counts()
        self.scopes = [("all",), ("none",)] + [("dev", r["id"]) for r in rows]
        self.device_list.delete(0, "end")
        self.device_list.insert("end", "ALL RECORDS   [%d]" % total)
        self.device_list.insert("end", "UNASSIGNED   [%d]" % unassigned)
        for r in rows:
            self.device_list.insert("end", "%s   [%d/%d]" % (r["model"], r["covered"], len(CORE_CATEGORIES)))
        if self.scope in self.scopes:
            self.device_list.selection_set(self.scopes.index(self.scope))
        else:
            self.scope = ("all",)
            self.device_list.selection_set(0)

    def on_pick_scope(self):
        sel = self.device_list.curselection()
        if sel:
            self.scope = self.scopes[sel[0]]
            self.refresh_scope()

    def refresh_scope(self):
        if self.scope[0] == "dev":
            dev = self.vault.get_device(self.scope[1])
            self.title_label.config(text=dev["model"])
            self.sub_label.config(text="%s  |  %s" % (dev["series"], dev["year"]))
            self.notes_label.config(text=dev["notes"])
        elif self.scope[0] == "none":
            self.title_label.config(text="Unassigned records")
            self.sub_label.config(text="Files and links that are not linked to a device yet")
            self.notes_label.config(text="Double-click a record and choose a device to assign it.")
        else:
            self.title_label.config(text="All records")
            self.sub_label.config(text="Every registered file and planned download")
            self.notes_label.config(text="")
        self.refresh_cover()
        self.refresh_table()

    def refresh_cover(self):
        for w in self.cover.winfo_children():
            w.destroy()
        if self.scope[0] != "dev":
            return
        colors = {"VERIFIED": GREEN, "PLANNED": AMBER, "MISSING": "#c9d1d8"}
        for cat, state in self.vault.coverage(self.scope[1]).items():
            tk.Label(self.cover, text=SHORT_NAMES[cat], bg=colors[state], fg=NAVY, padx=9, pady=2,
                     font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 4))
        tk.Label(self.cover, text="green = file held   amber = link only   grey = missing",
                 fg="#666", font=("Segoe UI", 8)).pack(side="left", padx=8)

    def refresh_table(self):
        keep = self.selected_id()
        cat = self.cat_var.get()
        status = self.status_var.get()
        rows = self.vault.list_archives(self.scope, self.file_search_var.get().strip(),
                                        "" if cat.startswith("All") else cat,
                                        "" if status.startswith("All") else status)
        self.tree.delete(*self.tree.get_children())
        for r in rows:
            st = archive_status(r)
            name = r["filename"] or "(link without a file name)"
            size = human_size(r["file_size"]) if r["sha256"] else ""
            self.tree.insert("", "end", iid=str(r["id"]), tags=(st,),
                             values=(name, r["model"] or "", r["category"], st, size, r["checked"]))
        self.tree.config(displaycolumns=("file", "category", "status", "size", "checked")
                         if self.scope[0] == "dev" else
                         ("file", "device", "category", "status", "size", "checked"))
        self.count_label.config(text="%d record(s) shown" % len(rows))
        if keep is not None and self.tree.exists(str(keep)):
            self.tree.selection_set(str(keep))
        self.show_detail()

    def refresh_all(self, message=None):
        self.refresh_devices()
        self.refresh_scope()
        self.refresh_header()
        if message:
            self.say(message)

    def selected_id(self):
        sel = self.tree.selection()
        return int(sel[0]) if sel else None

    def selected_row(self, quiet=False):
        arch_id = self.selected_id()
        row = self.vault.get_archive(arch_id) if arch_id is not None else None
        if row is None and not quiet:
            self.say("Pick a record in the table first.")
        return row

    def show_detail(self):
        r = self.selected_row(quiet=True)
        if r is None:
            self.detail_label.config(text="")
            self.hash_var.set("")
            return
        st = archive_status(r)
        lines = ["%s  -  %s  -  %s" % (r["filename"] or "(no file name)", r["category"], st),
                 "Device: " + (r["model"] or "Unassigned"),
                 "Path: " + (r["file_path"] or "(not downloaded yet)")]
        if r["source_url"]:
            lines.append("Source: " + r["source_url"])
        if r["notes"]:
            lines.append("Notes: " + r["notes"])
        lines.append("Added: %s    Last check: %s%s" % (
            r["added_at"], r["checked"] or "never", ("    Size: " + human_size(r["file_size"])) if r["sha256"] else ""))
        self.detail_label.config(text="\n".join(lines))
        self.hash_var.set(r["sha256"])

    # ===== forms =====
    def ask_form(self, title, fields, ok_text="OK"):
        return FormDialog(self.root, title, fields, ok_text).result

    def device_choices(self):
        names = ["(none)"]
        ids = {"(none)": None}
        for r in self.vault.all_models():
            names.append(r["model"])
            ids[r["model"]] = r["id"]
        return names, ids

    def current_model(self):
        if self.scope[0] == "dev":
            return self.vault.get_device(self.scope[1])["model"]
        return "(none)"

    # ===== devices =====
    def device_form(self, title, dev=None):
        return self.ask_form(title, [
            ("model", "Model name", "text", None, dev["model"] if dev else ""),
            ("series", "Series (e.g. HTC Desire)", "text", None, dev["series"] if dev else ""),
            ("year", "Release year", "text", None, dev["year"] if dev else ""),
            ("notes", "Notes", "text", None, dev["notes"] if dev else "")], "Save")

    def add_device(self):
        f = self.device_form("Add device")
        if not f or not f["model"]:
            return
        try:
            new_id = self.vault.add_device(f["model"], f["series"] or "Other", f["year"] or "?", f["notes"])
        except sqlite3.IntegrityError:
            messagebox.showwarning(PROJECT_NAME, "'%s' is already in the catalogue." % f["model"])
            return
        self.vault.log("add_device", f["model"])
        self.dev_search_var.set("")
        self.scope = ("dev", new_id)
        self.refresh_all("Added %s." % f["model"])

    def edit_device(self):
        if self.scope[0] != "dev":
            self.say("Select a device in the left list first.")
            return
        dev = self.vault.get_device(self.scope[1])
        f = self.device_form("Edit device", dev)
        if not f or not f["model"]:
            return
        try:
            self.vault.update_device(dev["id"], f["model"], f["series"], f["year"], f["notes"])
        except sqlite3.IntegrityError:
            messagebox.showwarning(PROJECT_NAME, "Another device already uses that model name.")
            return
        self.vault.log("edit_device", "%s -> %s" % (dev["model"], f["model"]))
        self.refresh_all("Device updated.")

    def remove_device(self):
        if self.scope[0] != "dev":
            self.say("Select a device in the left list first.")
            return
        dev = self.vault.get_device(self.scope[1])
        if messagebox.askyesno(PROJECT_NAME, "Remove the device '%s'?\n\nIts records are kept and become "
                               "UNASSIGNED. No files are deleted." % dev["model"]):
            self.vault.delete_device(dev["id"])
            self.vault.log("remove_device", dev["model"])
            self.scope = ("none",)
            self.refresh_all("Removed %s." % dev["model"])

    # ===== registering files =====
    def register_files(self):
        paths = filedialog.askopenfilenames(title="Choose the files to register")
        if paths:
            self.begin_registration(list(paths))

    def register_folder(self):
        folder = filedialog.askdirectory(title="Register every file inside this folder")
        if not folder:
            return
        paths = []
        for dirpath, _dirs, names in os.walk(folder):
            for n in sorted(names):
                if not n.lower().endswith(".part"):
                    paths.append(os.path.join(dirpath, n))
        if not paths:
            self.say("That folder has no files.")
            return
        if len(paths) > 40 and not messagebox.askyesno(
                PROJECT_NAME, "Register %d files from this folder?" % len(paths)):
            return
        self.begin_registration(paths)

    def begin_registration(self, paths):
        if self.busy:
            self.say("Still busy with the previous job, please wait.")
            return
        paths = [os.path.abspath(os.path.normpath(p)) for p in paths]
        names, ids = self.device_choices()
        fields = [("count", "Files", "readonly", None, "%d file(s)" % len(paths)),
                  ("device", "Device", "choice", names, self.current_model()),
                  ("category", "Category", "choice", [AUTO] + CATEGORIES, AUTO)]
        if len(paths) == 1:
            fields.append(("url", "Source URL (optional)", "text", None, ""))
        fields.append(("notes", "Notes (optional)", "text", None, ""))
        f = self.ask_form("Register %d file(s)" % len(paths), fields, "Register")
        if f is None:
            return
        url = f.get("url", "")
        if url and not valid_url(url):
            messagebox.showwarning(PROJECT_NAME, "A link must start with http://, https:// or ftp://")
            return
        self.batch = {"added": 0, "dup_path": 0, "failed": [], "twins": []}
        self.start_job(self.register_worker, (paths, ids.get(f["device"]), f["category"], url, f["notes"]),
                       "Registering %d file(s) ..." % len(paths))

    def register_worker(self, paths, dev_id, category, url, notes):
        # Background thread: it only HASHES. It never touches the database or the window.
        count = len(paths)
        try:
            for i, path in enumerate(paths):
                if self.cancel.is_set():
                    raise Cancelled()
                try:
                    digest, size = sha256_of(
                        path, lambda p, i=i: self.jobs.put(("progress", (100.0 * i + p) / count)),
                        self.cancel)
                    cat = guess_category(os.path.basename(path)) if category == AUTO else category
                    self.jobs.put(("reg_file", path, digest, size, dev_id, cat, url, notes))
                except Cancelled:
                    raise
                except OSError as err:
                    self.jobs.put(("reg_fail", path, str(err)))
            self.jobs.put(("reg_done",))
        except Cancelled:
            self.jobs.put(("cancelled",))

    # ===== planned links and downloading =====
    def add_planned(self):
        names, ids = self.device_choices()
        f = self.ask_form("Add planned download links", [
            ("device", "Device", "choice", names, self.current_model()),
            ("category", "Category", "choice", [AUTO] + CATEGORIES, AUTO),
            ("urls", "Links\n(one per line)", "multiline", None, ""),
            ("notes", "Notes (optional)", "text", None, "")], "Add")
        if f is None:
            return
        dev_id = ids.get(f["device"])
        added = dupes = bad = 0
        for line in f["urls"].splitlines():
            url = line.strip()
            if not url:
                continue
            if not valid_url(url):
                bad += 1
                continue
            cat = guess_category(name_from_url(url)) if f["category"] == AUTO else f["category"]
            if self.vault.planned_exists(dev_id, cat, url):
                dupes += 1
                continue
            self.vault.add_planned(dev_id, cat, url, f["notes"])
            added += 1
        if added:
            self.vault.log("plan", "%d link(s) added for %s" % (added, f["device"]))
        msg = "%d link(s) added" % added
        if dupes:
            msg += ", %d already planned" % dupes
        if bad:
            msg += ", %d ignored (not http/https/ftp)" % bad
        self.refresh_all(msg + ".")

    def download_dir(self):
        return self.vault.get_setting("download_dir") or os.path.join(app_folder(), "archives")

    def choose_download_dir(self):
        folder = filedialog.askdirectory(title="Where should downloads be saved?",
                                         initialdir=self.download_dir())
        if folder:
            self.vault.set_setting("download_dir", os.path.abspath(folder))
            self.say("Downloads will be saved in: " + os.path.abspath(folder))

    def download_tasks(self, rows):
        return [(r["id"], r["source_url"], r["model"] or "Unassigned", r["category"])
                for r in rows if archive_status(r) == "PLANNED" and r["source_url"]]

    def download_selected(self):
        r = self.selected_row()
        if r is None:
            return
        tasks = self.download_tasks([r])
        if not tasks:
            self.say("Only PLANNED records (links without a file) can be downloaded.")
            return
        self.start_job(self.download_worker, (tasks, self.download_dir()), "Downloading ...")

    def download_all(self):
        cat = self.cat_var.get()
        rows = self.vault.list_archives(self.scope, self.file_search_var.get().strip(),
                                        "" if cat.startswith("All") else cat, "PLANNED")
        tasks = self.download_tasks(rows)
        if not tasks:
            self.say("No planned downloads in the current view.")
            return
        if not messagebox.askyesno(PROJECT_NAME, "Download %d planned file(s) into:\n%s" % (
                len(tasks), self.download_dir())):
            return
        self.batch = {"ok": 0, "failed": [], "twins": []}
        self.start_job(self.download_worker, (tasks, self.download_dir()),
                       "Downloading %d file(s) ..." % len(tasks))

    def download_worker(self, tasks, root_dir):
        ok = fail = 0
        count = len(tasks)
        try:
            for i, (arch_id, url, model, category) in enumerate(tasks):
                if self.cancel.is_set():
                    raise Cancelled()

                def progress(p, i=i):
                    self.jobs.put(("progress", (100.0 * i + p) / count))
                try:
                    folder = os.path.join(root_dir, safe_name(model), safe_name(category))
                    path = download_file(url, folder, progress, self.cancel)
                    digest, size = sha256_of(path, None, self.cancel)
                    self.jobs.put(("dl_file", arch_id, path, digest, size))
                    ok += 1
                except Cancelled:
                    raise
                except Exception as err:        # network errors, bad URLs, disk full ...
                    fail += 1
                    self.jobs.put(("dl_fail", arch_id, url, str(err)))
            self.jobs.put(("dl_done", ok, fail))
        except Cancelled:
            self.jobs.put(("cancelled",))

    # ===== attach / relink / verify =====
    def attach_file(self):
        r = self.selected_row()
        if r is None:
            return
        path = filedialog.askopenfilename(title="Choose the file for this record")
        if path:
            self.start_job(self.attach_worker, (r["id"], os.path.abspath(os.path.normpath(path))),
                           "Hashing %s ..." % os.path.basename(path))

    def attach_worker(self, arch_id, path):
        try:
            digest, size = sha256_of(path, lambda p: self.jobs.put(("progress", p)), self.cancel)
            self.jobs.put(("attached", arch_id, path, digest, size))
        except Cancelled:
            self.jobs.put(("cancelled",))
        except OSError as err:
            self.jobs.put(("error", str(err)))

    def recheck_selected(self):
        r = self.selected_row()
        if r is None:
            return
        if not r["sha256"]:
            self.say("Nothing to re-verify: this record has no file yet.")
            return
        self.start_job(self.recheck_worker, ([(r["id"], r["file_path"], r["sha256"])],),
                       "Re-verifying %s ..." % r["filename"])

    def recheck_all(self):
        tasks = [(r["id"], r["file_path"], r["sha256"]) for r in self.vault.files_to_check()]
        if not tasks:
            self.say("No registered files to re-verify yet.")
            return
        self.start_job(self.recheck_worker, (tasks,), "Re-verifying %d file(s) ..." % len(tasks))

    def recheck_worker(self, tasks):
        ok = changed = gone = 0
        count = len(tasks)
        try:
            for i, (arch_id, path, expected) in enumerate(tasks):
                if self.cancel.is_set():
                    raise Cancelled()
                state = "FILE GONE"
                if path and os.path.isfile(path):
                    try:
                        digest, _ = sha256_of(
                            path, lambda p, i=i: self.jobs.put(("progress", (100.0 * i + p) / count)),
                            self.cancel)
                        state = "OK" if digest == expected else "CHANGED"
                    except Cancelled:
                        raise
                    except OSError:
                        state = "FILE GONE"
                ok += state == "OK"
                changed += state == "CHANGED"
                gone += state == "FILE GONE"
                self.jobs.put(("rechecked", arch_id, state))
            self.jobs.put(("recheck_done", ok, changed, gone))
        except Cancelled:
            self.jobs.put(("cancelled",))

    def lookup_file(self):
        path = filedialog.askopenfilename(title="Pick any file to look up in the vault")
        if path:
            self.start_job(self.lookup_worker, (path,), "Hashing %s ..." % os.path.basename(path))

    def lookup_worker(self, path):
        try:
            digest, size = sha256_of(path, lambda p: self.jobs.put(("progress", p)), self.cancel)
            self.jobs.put(("lookup", path, digest, size))
        except Cancelled:
            self.jobs.put(("cancelled",))
        except OSError as err:
            self.jobs.put(("error", str(err)))

    # ===== editing and removing records =====
    def edit_archive(self):
        r = self.selected_row()
        if r is None:
            return
        names, ids = self.device_choices()
        f = self.ask_form("Edit record details", [
            ("file", "File", "readonly", None, r["file_path"] or "(not downloaded yet)"),
            ("device", "Device", "choice", names, r["model"] or "(none)"),
            ("category", "Category", "choice", CATEGORIES, r["category"]),
            ("url", "Source URL", "text", None, r["source_url"]),
            ("notes", "Notes", "text", None, r["notes"])], "Save")
        if f is None:
            return
        if f["url"] and not valid_url(f["url"]):
            messagebox.showwarning(PROJECT_NAME, "A link must start with http://, https:// or ftp://")
            return
        self.vault.update_meta(r["id"], ids.get(f["device"]), f["category"], f["url"], f["notes"])
        self.vault.log("edit", "%s -> %s / %s" % (r["filename"], f["device"], f["category"]))
        self.refresh_all("Details saved.")

    def remove_record(self):
        r = self.selected_row()
        if r is None:
            return
        if messagebox.askyesno(PROJECT_NAME, "Remove the record for:\n%s\n\nThis removes the database record "
                               "only.\nThe actual file will NOT be deleted." % (r["filename"] or r["source_url"])):
            self.vault.delete_archive(r["id"])
            self.vault.log("remove", "%s (%s)" % (r["filename"] or r["source_url"], r["sha256"] or "no hash"))
            self.refresh_all("Record removed. The file on disk was not touched.")

    def copy_hash(self):
        r = self.selected_row()
        if r is None or not r["sha256"]:
            self.say("This record has no hash yet.")
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(r["sha256"])
        self.say("SHA-256 copied to the clipboard.")

    def show_in_folder(self):
        r = self.selected_row()
        if r is None:
            return
        if not r["file_path"]:
            self.say("This record has no file yet.")
        elif not os.path.isfile(r["file_path"]):
            self.say("File not found: " + r["file_path"])
        elif hasattr(os, "startfile"):                   # Windows only
            os.startfile(os.path.dirname(r["file_path"]))
        else:
            self.say("Folder: " + os.path.dirname(r["file_path"]))

    # ===== background job plumbing =====
    def start_job(self, worker, args, message):
        if self.busy:
            self.say("Still busy with the previous job, please wait.")
            return
        self.busy = True
        self.cancel.clear()
        self.cancel_btn.config(state="normal")
        self.job_bar["value"] = 0
        self.say(message)
        threading.Thread(target=worker, args=args, daemon=True).start()

    def cancel_job(self):
        if self.busy:
            self.cancel.set()
            self.say("Cancelling ...")

    def finish_job(self):
        self.busy = False
        self.cancel_btn.config(state="disabled")
        self.job_bar["value"] = 0

    def poll_jobs(self):
        # Runs on the window thread every 100 ms and reads messages from the background threads.
        try:
            while True:
                msg = self.jobs.get_nowait()
                try:
                    getattr(self, "on_" + msg[0])(*msg[1:])
                except Exception:
                    traceback.print_exc()           # shows in IDLE; the app keeps running
                    self.finish_job()
                    self.say("Something went wrong (details in the IDLE window).")
        except queue.Empty:
            pass
        self.after_id = self.root.after(100, self.poll_jobs)

    def on_progress(self, pct):
        self.job_bar["value"] = pct

    def on_error(self, text):
        self.finish_job()
        messagebox.showerror(PROJECT_NAME, "Could not read the file:\n" + text)
        self.say("Failed.")

    def on_cancelled(self):
        self.finish_job()
        self.vault.log("cancel", "A job was cancelled")
        self.refresh_all("Cancelled. Everything finished before that was kept.")

    def on_reg_file(self, path, digest, size, dev_id, category, url, notes):
        twins = self.vault.find_by_hash(digest)
        try:
            self.vault.add_archive(dev_id, category, path, url, notes, size, digest)
        except sqlite3.IntegrityError:
            self.batch["dup_path"] += 1
            return
        self.batch["added"] += 1
        self.vault.log("register", "%s [%s] %s (%s) %s" % (os.path.basename(path), category,
                       path, human_size(size), digest))
        if twins:
            self.batch["twins"].append("%s = %s / %s" % (os.path.basename(path),
                                       twins[0]["model"] or "Unassigned", twins[0]["category"]))

    def on_reg_fail(self, path, reason):
        self.batch["failed"].append("%s: %s" % (os.path.basename(path), reason))

    def on_reg_done(self):
        self.finish_job()
        b = self.batch
        self.refresh_all("Registered %d file(s)." % b["added"])
        notes = []
        if b["dup_path"]:
            notes.append("%d file(s) were already registered (skipped)." % b["dup_path"])
        if b["twins"]:
            notes.append("Same content already stored under another record:\n  " + "\n  ".join(b["twins"][:6]))
        if b["failed"]:
            notes.append("Could not read:\n  " + "\n  ".join(b["failed"][:6]))
        if notes:
            messagebox.showinfo(PROJECT_NAME, "Registered %d file(s).\n\n%s" % (b["added"], "\n\n".join(notes)))

    def on_attached(self, arch_id, path, digest, size):
        self.finish_job()
        r = self.vault.get_archive(arch_id)
        if r is None:
            return
        if r["sha256"] and r["sha256"] != digest:
            messagebox.showwarning(PROJECT_NAME, "This file does NOT match the saved hash, so the record "
                                   "was not changed.\n\nSaved:\n%s\n\nThis file:\n%s\n\nUse 'Register "
                                   "files' if it is a different file worth keeping." % (r["sha256"], digest))
            self.say("Mismatch - record unchanged.")
            return
        twins = [t for t in self.vault.find_by_hash(digest) if t["id"] != arch_id]
        try:
            self.vault.set_file(arch_id, path, digest, size)
        except sqlite3.IntegrityError:
            messagebox.showwarning(PROJECT_NAME, "Another record already uses that file path.")
            return
        self.vault.log("attach", "%s -> %s %s" % (r["filename"] or r["source_url"], path, digest))
        msg = "VERIFIED: %s (%s)" % (os.path.basename(path), human_size(size))
        if twins:
            msg += "  |  same content as %s / %s" % (twins[0]["model"] or "Unassigned", twins[0]["category"])
        self.refresh_all(msg)

    def on_lookup(self, path, digest, size):
        self.finish_job()
        matches = self.vault.find_by_hash(digest)
        name = os.path.basename(path)
        self.vault.log("lookup", "%s -> %s" % (name, "match" if matches else "not in vault"))
        if matches:
            lines = ["MATCH - this exact content is in the vault:", ""]
            for m in matches:
                lines.append("%s / %s / %s" % (m["model"] or "Unassigned", m["category"], m["filename"]))
            messagebox.showinfo(PROJECT_NAME, "\n".join(lines) + "\n\nSHA-256:\n" + digest)
        else:
            messagebox.showinfo(PROJECT_NAME, "Not in the vault.\n\n%s (%s)\nSHA-256:\n%s\n\nIt is a different "
                                "version, a damaged copy, or a new file worth preserving."
                                % (name, human_size(size), digest))
        self.say("Lookup finished.")

    def on_rechecked(self, arch_id, state):
        self.vault.set_check(arch_id, state)

    def on_recheck_done(self, ok, changed, gone):
        self.finish_job()
        self.vault.log("recheck", "%d OK, %d changed, %d file gone" % (ok, changed, gone))
        self.refresh_all("Re-verify: %d OK, %d CHANGED, %d FILE GONE" % (ok, changed, gone))

    def on_dl_file(self, arch_id, path, digest, size):
        r = self.vault.get_archive(arch_id)
        if r is None:                       # the record was removed during the download
            return
        twins = [t for t in self.vault.find_by_hash(digest) if t["id"] != arch_id]
        self.vault.set_file(arch_id, path, digest, size)
        self.vault.log("download", "%s -> %s (%s) %s" % (r["source_url"], path, human_size(size), digest))
        self.batch.setdefault("ok", 0)
        self.batch["ok"] += 1
        if twins:
            self.batch.setdefault("twins", []).append("%s = %s / %s" % (
                os.path.basename(path), twins[0]["model"] or "Unassigned", twins[0]["category"]))
        self.refresh_all("Downloaded %s (%s)" % (os.path.basename(path), human_size(size)))

    def on_dl_fail(self, arch_id, url, reason):
        self.vault.log("download_failed", "%s: %s" % (url, reason))
        self.batch.setdefault("failed", []).append("%s\n    %s" % (url, reason))

    def on_dl_done(self, ok, fail):
        self.finish_job()
        self.refresh_all("Downloads finished: %d OK, %d failed." % (ok, fail))
        extra = []
        if self.batch.get("failed"):
            extra.append("Failed (they stay PLANNED, so you can retry):\n  " + "\n  ".join(self.batch["failed"][:5]))
        if self.batch.get("twins"):
            extra.append("Same content already stored elsewhere:\n  " + "\n  ".join(self.batch["twins"][:5]))
        if extra:
            messagebox.showinfo(PROJECT_NAME, "%d downloaded, %d failed.\n\n%s" % (ok, fail, "\n\n".join(extra)))
        self.batch = {}

    # ===== export, backup, import, log, about =====
    def export_urls(self):
        path = filedialog.asksaveasfilename(defaultextension=".txt", initialfile="urls.txt", title="Save URL list")
        if not path:
            return
        rows = self.vault.urls_for_export()
        with open(path, "w", encoding="utf-8") as f:
            for r in rows:
                f.write("# %s - %s\n%s\n" % (r["model"], r["category"], r["source_url"]))
        self.vault.log("export", "urls.txt (%d links)" % len(rows))
        messagebox.showinfo(PROJECT_NAME, "%d link(s) saved.\n\nRun:\npython hvault_mirror.py urls.txt -o vault" % len(rows))

    def export_hashes(self):
        path = filedialog.asksaveasfilename(defaultextension=".txt", initialfile="hvault_hashes.txt",
                                            title="Save hash list")
        if not path:
            return
        rows = self.vault.hashes_for_export()
        with open(path, "w", encoding="utf-8") as f:
            f.write("# H-VAULT hash list - SHA-256, size in bytes, device / category, file name\n")
            for r in rows:
                f.write("%s  %d  %s / %s  %s\n" % (r["sha256"], r["file_size"], r["model"], r["category"], r["filename"]))
        self.vault.log("export", "hash list (%d files)" % len(rows))
        messagebox.showinfo(PROJECT_NAME, "%d file(s) listed." % len(rows))

    def backup_db(self):
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M")
        path = filedialog.asksaveasfilename(defaultextension=".db", title="Backup database",
                                            initialfile="hvault-backup-%s.db" % stamp)
        if not path:
            return
        try:
            self.vault.backup(path)
        except (OSError, sqlite3.Error) as err:
            messagebox.showerror(PROJECT_NAME, "Backup failed:\n" + str(err))
            return
        self.vault.log("backup", path)
        self.say("Backup saved: " + path)

    def import_old_db(self):
        path = filedialog.askopenfilename(title="Choose an older H-VAULT database (.db)",
                                          filetypes=[("SQLite database", "*.db *.sqlite *.sqlite3"), ("All files", "*.*")])
        if not path:
            return
        try:
            added, skipped = self.vault.import_legacy_db(path)
        except (ValueError, sqlite3.Error, OSError) as err:
            messagebox.showerror(PROJECT_NAME, "Could not import:\n" + str(err))
            return
        self.refresh_all("Imported %d record(s), %d skipped." % (added, skipped))
        messagebox.showinfo(PROJECT_NAME, "Imported %d record(s).\n%d skipped (duplicates)." % (added, skipped))

    def show_log(self):
        win = tk.Toplevel(self.root)
        win.title("H-VAULT activity log")
        win.geometry("960x440")
        tree = ttk.Treeview(win, columns=("ts", "action", "detail"), show="headings")
        for col, text, width in (("ts", "When", 140), ("action", "Action", 110), ("detail", "Details", 690)):
            tree.heading(col, text=text)
            tree.column(col, width=width, anchor="w")
        scroll = ttk.Scrollbar(win, command=tree.yview)
        tree.config(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        tree.pack(fill="both", expand=True)
        for e in self.vault.recent_events():
            tree.insert("", "end", values=(e["ts"], e["action"], e["detail"]))

    def show_about(self):
        s = self.vault.stats()
        messagebox.showinfo("About H-VAULT",
                            "H-VAULT %s - Archive Manager\n\nPreserving HTC firmware, tools and knowledge.\n\n"
                            "%d devices, %d records (%d verified, %d planned)\nCoverage: %d of %d\n"
                            "Database: %s\nDownloads: %s\n\nVERIFIED = a real file is registered and its "
                            "SHA-256 is recorded." % (VERSION, s["devices"], s["archives"], s["verified"],
                                                      s["planned"], s["covered"], s["cells"],
                                                      self.vault.path, self.download_dir()))

    def quit_app(self):
        self.cancel.set()
        if self.after_id:
            self.root.after_cancel(self.after_id)
        self.vault.close()
        self.root.destroy()


def main():
    root = tk.Tk()
    HVault(root)
    root.mainloop()


if __name__ == "__main__":
    main()
