"""Sdílené šablony – jednosměrné publikování souboru nebo složky (nastavení, šablony…) jedním
uživatelem ostatním, bez zamykání a bez spolupráce na jednom souboru více lidmi najednou.

Síťová složka (sdílený prostor) se na rozdíl od záložky projektů v rozhraní nezobrazuje jako
záložka – jen v okně Sdílené šablony. V ní je:

    <sdílený prostor>/.spm_sdilet/sdilet.db       – databáze (SQLite, stejný princip jako u
                                                     projektu: zámek zápisu, viz lock.WriteLock)
    <sdílený prostor>/.spm_sdilet/items/<item_id>/rev_0001.zip, rev_0002.zip, …

Položka (ShareItem) = jeden soubor nebo jedna složka. Revize = jeden zip celého obsahu v daném
okamžiku (ne po jednotlivých souborech jako u projektu – tady nejde o spolupráci na souboru,
jen o rozeslání hotové verze). Kdo položku zveřejňuje i kdo ji odebírá, je v databázi prostoru
veden stejně – jako „odběr“ (Subscription) s rolí upload / download; díky tomu je v databázi
vidět, kdo má šablonu aktuální a kdo ne (subscriptions.synced_revision).

Místní cesta (kam se u mě soubor stahuje, nebo odkud se nahrává) je soukromá věc tohoto
počítače – v databázi na síti není, žije jen v místním nastavení (Settings.app.template_links).

Složka může mít filtr přípon (items.filter_mode / filter_exts): všechny soubory, všechny kromě
vybraných přípon, nebo jen vybrané přípony. Filtr platí pro hash (kontrola změn) i balení
revize. U odběratele se revize složky do cílové složky SLUČUJE (_merge_folder): přepíší se jen
soubory šablony, smažou (do Koše) jen ty, které byly v předchozí stažené revizi a v nové už
nejsou; ostatní soubory odběratele ve složce zůstanou.

Sledování cesty vydavatele: má-li odběratel šablonu na stejné absolutní cestě jako vydavatel
(items.source_hint – referenční cestu mění jen vydavatel), zapamatuje si to v místním odkazu
(template_links: follow, hint). Když vydavatel zdroj přesune (např. Cimatron 2026.0 -> 2027.0),
nabídne se odběrateli přesun odběru na novou cestu – jakmile na ní existuje nadřazená složka
(nová verze je nainstalovaná). Na staré cestě soubor zůstane.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import sqlite3
import tempfile
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from . import recycle
from .identity import current_full_name, current_pc, current_user
from .lock import LockError, WriteLock, now_iso
from .scanner import ScanError, file_hash, is_ignored, is_open_elsewhere, list_files, to_abs, to_rel
from .zip_ops import ZipError, extract_zip, make_zip, zip_file_names

SHARE_DIR = ".spm_sdilet"
DB_NAME = "sdilet.db"
SCHEMA_VERSION = 2
FILE, FOLDER = "file", "folder"
UPLOAD, DOWNLOAD = "upload", "download"
# filtr souborů složky: všechny / všechny kromě přípon / jen přípony
FILTER_ALL, FILTER_EXCLUDE, FILTER_INCLUDE = "all", "exclude", "include"
# systémové a dočasné soubory se nesdílejí nikdy (desktop.ini by jinak přepisoval vzhled složky)
ALWAYS_SKIP = ("desktop.ini", "thumbs.db", "~$*", "*.tmp")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS items (
    item_id          TEXT PRIMARY KEY,
    name             TEXT NOT NULL,
    description      TEXT NOT NULL DEFAULT '',
    kind             TEXT NOT NULL,
    created_by       TEXT NOT NULL,
    created_pc       TEXT NOT NULL,
    created_at       TEXT NOT NULL,
    current_revision INTEGER NOT NULL DEFAULT 0,
    deleted          INTEGER NOT NULL DEFAULT 0,
    -- místní cesta zakladatele v okamžiku založení – jen informativní návrh výchozí cesty při
    -- odběru (jinde se místní cesty neukládají, viz docstring modulu); u jiného PC nemusí dávat
    -- smysl (jiné písmeno disku), proto se dál neaktualizuje
    source_hint      TEXT NOT NULL DEFAULT '',
    filter_mode      TEXT NOT NULL DEFAULT 'all',  -- FILTER_* (jen u složky)
    filter_exts      TEXT NOT NULL DEFAULT ''      -- přípony bez tečky oddělené „;“ (pdf;ini)
);

CREATE TABLE IF NOT EXISTS revisions (
    item_id    TEXT NOT NULL REFERENCES items(item_id),
    number     INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    user       TEXT NOT NULL,
    pc         TEXT NOT NULL,
    comment    TEXT NOT NULL DEFAULT '',
    sha256     TEXT NOT NULL,
    size       INTEGER NOT NULL,
    zip_name   TEXT NOT NULL,
    PRIMARY KEY (item_id, number)
);

CREATE TABLE IF NOT EXISTS subscriptions (
    item_id         TEXT NOT NULL REFERENCES items(item_id),
    user            TEXT NOT NULL,
    pc              TEXT NOT NULL,
    display_name    TEXT NOT NULL DEFAULT '',
    role            TEXT NOT NULL,
    synced_revision INTEGER NOT NULL DEFAULT 0,
    synced_at       TEXT,
    PRIMARY KEY (item_id, user, pc)
);
"""


class ShareError(Exception):
    pass


class DbVersionError(ShareError):
    pass


class TargetExistsError(ShareError):
    """Cíl stahování už existuje – jeho obsah by se přesunul do Koše. GUI se zeptá a zavolá
    subscribe znovu s replace=True."""


def db_path(space_root: Path) -> Path:
    return space_root / SHARE_DIR / DB_NAME


def items_dir(space_root: Path, item_id: str) -> Path:
    return space_root / SHARE_DIR / "items" / item_id


# --- hash celé položky (soubor, nebo celý obsah složky) -------------------------------------

def parse_extensions(text: str) -> list[str]:
    """„*.pdf; .ini, txt“ -> ['pdf', 'ini', 'txt'] (malá písmena, bez tečky, bez duplicit)."""
    result: list[str] = []
    for part in re.split(r"[;,\s]+", text.strip()):
        if not part:
            continue
        ext = part.lower()
        if ext.startswith("*."):
            ext = ext[2:]
        elif ext.startswith("."):
            ext = ext[1:]
        if not re.fullmatch(r"[\w\-+~]+(\.[\w\-+~]+)*", ext):
            raise ShareError(f"Neplatná přípona „{part}“ – zadávejte jen přípony, např.: pdf; ini")
        if ext not in result:
            result.append(ext)
    return result


def split_exts(stored: str) -> list[str]:
    """Přípony uložené v databázi („pdf;ini“) jako seznam."""
    return [e for e in stored.split(";") if e]


def format_exts(exts) -> str:
    return "; ".join(f"*.{e}" for e in exts)


def filter_label(mode: str, stored_exts: str) -> str:
    exts = format_exts(split_exts(stored_exts))
    if mode == FILTER_EXCLUDE:
        return f"všechny kromě {exts}"
    if mode == FILTER_INCLUDE:
        return f"jen {exts}"
    return "všechny"


def normalize_filter(kind: str, mode: str, exts_text: str) -> tuple[str, str]:
    """Kontrola a uložitelný tvar filtru (režim, „pdf;ini“). U souboru filtr nedává smysl."""
    if kind == FILE or mode == FILTER_ALL:
        return FILTER_ALL, ""
    if mode not in (FILTER_EXCLUDE, FILTER_INCLUDE):
        raise ShareError(f"Neznámý režim filtru: {mode}")
    exts = parse_extensions(exts_text)
    if not exts:
        raise ShareError("Zadejte alespoň jednu příponu (např. pdf; ini).")
    return mode, ";".join(exts)


def file_selected(name: str, mode: str, exts) -> bool:
    """Patří soubor (podle názvu) do sdílené složky při daném filtru?"""
    if is_ignored(name, ALWAYS_SKIP):
        return False
    if mode == FILTER_ALL:
        return True
    lname = name.lower()
    match = any(lname.endswith("." + e) for e in exts)
    return match if mode == FILTER_INCLUDE else not match


def select_files(root: Path, mode: str = FILTER_ALL, exts=()) -> list[Path]:
    """Soubory složky, které se sdílejí (filtr přípon + vždy vynechané systémové soubory)."""
    exts = list(exts)
    return [p for p in list_files(root) if file_selected(p.name, mode, exts)]


def _tree_hash(root: Path, files: list[Path]) -> str:
    h = hashlib.sha256()
    for rel, full in sorted((to_rel(root, f), f) for f in files):
        try:
            sha = file_hash(full)
        except PermissionError:
            raise ScanError(
                f"Soubor nelze přečíst – je pravděpodobně otevřen v jiné aplikaci:\n{full}") from None
        h.update(f"{rel}:{sha}:{full.stat().st_size}\n".encode("utf-8"))
    return h.hexdigest()


def file_tree_hash(root: Path, mode: str = FILTER_ALL, exts=()) -> str:
    """Jeden hash obsahu složky (citlivý na obsah i názvy/cesty souborů uvnitř, jen soubory
    podle filtru) – podle něj se pozná, že se položka od poslední revize nějak změnila."""
    return _tree_hash(root, select_files(root, mode, exts))


def source_hash(source: Path, kind: str, mode: str = FILTER_ALL, exts=()) -> str:
    if kind == FILE:
        return file_hash(source)
    return file_tree_hash(source, mode, exts)


# --- datové třídy ----------------------------------------------------------------------------

@dataclass(frozen=True)
class ShareItem:
    item_id: str
    name: str
    description: str
    kind: str                    # FILE / FOLDER
    created_by: str
    created_pc: str
    created_at: str
    current_revision: int
    source_hint: str = ""        # cesta zakladatele při založení – jen návrh výchozí cesty odběru
    filter_mode: str = FILTER_ALL  # jen u složky: FILTER_ALL / FILTER_EXCLUDE / FILTER_INCLUDE
    filter_exts: str = ""          # přípony oddělené „;“ (viz split_exts)

    @property
    def filter_label(self) -> str:
        return filter_label(self.filter_mode, self.filter_exts)


@dataclass(frozen=True)
class Revision:
    item_id: str
    number: int
    created_at: str
    user: str
    pc: str
    comment: str
    sha256: str
    size: int
    zip_name: str


@dataclass(frozen=True)
class Subscription:
    item_id: str
    user: str
    pc: str
    display_name: str
    role: str                    # UPLOAD / DOWNLOAD
    synced_revision: int
    synced_at: str | None

    def is_mine(self, user: str, pc: str) -> bool:
        return self.user.lower() == user.lower() and self.pc.lower() == pc.lower()

    @property
    def label(self) -> str:
        return f"{self.display_name or self.user} ({self.pc})"


def _item(row: sqlite3.Row) -> ShareItem:
    return ShareItem(row["item_id"], row["name"], row["description"], row["kind"],
                     row["created_by"], row["created_pc"], row["created_at"], row["current_revision"],
                     row["source_hint"], row["filter_mode"], row["filter_exts"])


def _revision(row: sqlite3.Row) -> Revision:
    return Revision(row["item_id"], row["number"], row["created_at"], row["user"], row["pc"],
                    row["comment"], row["sha256"], row["size"], row["zip_name"])


def _subscription(row: sqlite3.Row) -> Subscription:
    return Subscription(row["item_id"], row["user"], row["pc"], row["display_name"], row["role"],
                        row["synced_revision"], row["synced_at"])


# --- databáze prostoru ------------------------------------------------------------------------

class ShareDB:
    """Databáze jednoho sdíleného prostoru (síťová složka), .spm_sdilet/sdilet.db – otevírá se
    stejně jako project.db, zapisuje se jen při držení WriteLock (viz _write níže)."""

    def __init__(self, path: Path, create: bool = False):
        if not create and not path.exists():
            raise FileNotFoundError(f"Databáze sdíleného prostoru neexistuje: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(str(path), timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=DELETE")
        self._check_version()
        if create:
            with self.conn:
                self.conn.executescript(SCHEMA)
                self.conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)",
                                  (str(SCHEMA_VERSION),))

    def _check_version(self) -> None:
        try:
            row = self.conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        except sqlite3.OperationalError:
            return  # nová (prázdná) databáze
        if row and row[0] == "1":
            self._migrate_from_1()
            return
        if row and row[0] != str(SCHEMA_VERSION):
            self.conn.close()
            raise DbVersionError(
                f"Databáze sdíleného prostoru je z jiné verze aplikace (verze {row[0]}, "
                f"potřebná {SCHEMA_VERSION}):\n{self.path}")

    def _migrate_from_1(self) -> None:
        """Verze 1 -> 2: filtr přípon u položek. Starší SPM pak prostor přeskočí (jiná verze) –
        musí, jinak by filtrovanou revizi rozbalil postaru (náhradou celé složky)."""
        with self.conn:
            columns = {r["name"] for r in self.conn.execute("PRAGMA table_info(items)")}
            if "filter_mode" not in columns:
                self.conn.execute("ALTER TABLE items ADD COLUMN filter_mode TEXT NOT NULL DEFAULT 'all'")
            if "filter_exts" not in columns:
                self.conn.execute("ALTER TABLE items ADD COLUMN filter_exts TEXT NOT NULL DEFAULT ''")
            self.conn.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION),))

    @classmethod
    def for_space(cls, space_root: Path, create: bool = False) -> "ShareDB":
        return cls(db_path(space_root), create=create)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "ShareDB":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # --- položky ---

    def items(self, include_deleted: bool = False) -> list[ShareItem]:
        sql = "SELECT * FROM items"
        if not include_deleted:
            sql += " WHERE deleted = 0"
        sql += " ORDER BY name COLLATE NOCASE"
        return [_item(r) for r in self.conn.execute(sql)]

    def item(self, item_id: str, include_deleted: bool = True) -> ShareItem | None:
        row = self.conn.execute("SELECT * FROM items WHERE item_id = ?", (item_id,)).fetchone()
        if row is None or (row["deleted"] and not include_deleted):
            return None
        return _item(row)

    def add_item(self, name: str, description: str, kind: str, user: str, pc: str,
                source_hint: str = "", filter_mode: str = FILTER_ALL, filter_exts: str = "") -> str:
        item_id = uuid.uuid4().hex[:12]
        self.conn.execute(
            "INSERT INTO items(item_id, name, description, kind, created_by, created_pc, created_at, "
            "current_revision, source_hint, filter_mode, filter_exts) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)",
            (item_id, name, description, kind, user, pc, now_iso(), source_hint, filter_mode, filter_exts))
        return item_id

    def set_item_filter(self, item_id: str, filter_mode: str, filter_exts: str) -> None:
        self.conn.execute("UPDATE items SET filter_mode = ?, filter_exts = ? WHERE item_id = ?",
                          (filter_mode, filter_exts, item_id))

    def set_item_text(self, item_id: str, name: str, description: str) -> None:
        self.conn.execute("UPDATE items SET name = ?, description = ? WHERE item_id = ?",
                          (name, description, item_id))

    def set_source_hint(self, item_id: str, source_hint: str) -> None:
        self.conn.execute("UPDATE items SET source_hint = ? WHERE item_id = ?", (source_hint, item_id))

    def delete_item(self, item_id: str) -> None:
        self.conn.execute("UPDATE items SET deleted = 1 WHERE item_id = ?", (item_id,))

    # --- revize ---

    def revisions(self, item_id: str) -> list[Revision]:
        rows = self.conn.execute("SELECT * FROM revisions WHERE item_id = ? ORDER BY number DESC",
                                 (item_id,))
        return [_revision(r) for r in rows]

    def revision(self, item_id: str, number: int) -> Revision | None:
        row = self.conn.execute("SELECT * FROM revisions WHERE item_id = ? AND number = ?",
                                (item_id, number)).fetchone()
        return _revision(row) if row else None

    def latest_revision(self, item_id: str) -> Revision | None:
        row = self.conn.execute("SELECT * FROM revisions WHERE item_id = ? ORDER BY number DESC LIMIT 1",
                                (item_id,)).fetchone()
        return _revision(row) if row else None

    def next_revision_number(self, item_id: str) -> int:
        """Číslo, které bude mít DALŠÍ revize – volá se pod zámkem zápisu před zabalením
        revize do souboru, aby se znal jeho název (rev_%04d.zip) dřív, než se zapíše do DB."""
        row = self.conn.execute("SELECT COALESCE(MAX(number), 0) FROM revisions WHERE item_id = ?",
                                (item_id,)).fetchone()
        return row[0] + 1

    def add_revision(self, item_id: str, number: int, user: str, pc: str, comment: str, sha256: str,
                     size: int, zip_name: str) -> None:
        self.conn.execute(
            "INSERT INTO revisions(item_id, number, created_at, user, pc, comment, sha256, size, zip_name) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (item_id, number, now_iso(), user, pc, comment, sha256, size, zip_name))
        self.conn.execute("UPDATE items SET current_revision = ? WHERE item_id = ?", (number, item_id))

    # --- odběry (uživatel + počítač; vlastník je odběr s rolí upload) ---

    def subscriptions(self, item_id: str) -> list[Subscription]:
        rows = self.conn.execute(
            "SELECT * FROM subscriptions WHERE item_id = ? ORDER BY role, display_name COLLATE NOCASE",
            (item_id,))
        return [_subscription(r) for r in rows]

    def subscription(self, item_id: str, user: str, pc: str) -> Subscription | None:
        row = self.conn.execute(
            "SELECT * FROM subscriptions WHERE item_id = ? AND user = ? AND pc = ?",
            (item_id, user, pc)).fetchone()
        return _subscription(row) if row else None

    def set_subscription(self, item_id: str, user: str, pc: str, display_name: str, role: str,
                         synced_revision: int) -> None:
        self.conn.execute(
            "INSERT INTO subscriptions(item_id, user, pc, display_name, role, synced_revision, synced_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(item_id, user, pc) DO UPDATE SET "
            "display_name = excluded.display_name, role = excluded.role, "
            "synced_revision = excluded.synced_revision, synced_at = excluded.synced_at",
            (item_id, user, pc, display_name, role, synced_revision, now_iso()))

    def remove_subscription(self, item_id: str, user: str, pc: str) -> None:
        self.conn.execute("DELETE FROM subscriptions WHERE item_id = ? AND user = ? AND pc = ?",
                          (item_id, user, pc))


# --- vstup/výstup položky (zip <-> disk) ------------------------------------------------------

def _zip_members(source: Path, kind: str) -> list[tuple[Path, str]]:
    if kind == FILE:
        return [(source, source.name)]
    return [(source / rel, rel) for rel in (to_rel(source, p) for p in list_files(source))]


def pack_revision(source: Path, kind: str, dest_zip: Path, mode: str = FILTER_ALL,
                  exts=()) -> tuple[str, int]:
    """Zabalí aktuální obsah source (soubor nebo složku – jen soubory podle filtru) do dest_zip.
    Vrací (sha256, velikost zipu) – sha256 je z OBSAHU (source_hash), ne ze souboru zipu, aby
    šel porovnat přímo s příští kontrolou disku."""
    if kind == FILE:
        sha = file_hash(source)
        members = _zip_members(source, kind)
    else:
        files = select_files(source, mode, exts)
        if not files:
            raise ShareError(f"Ve složce nejsou žádné soubory ke sdílení (filtr: "
                             f"{filter_label(mode, ';'.join(exts))}): {source}")
        sha = _tree_hash(source, files)
        members = [(f, to_rel(source, f)) for f in files]
    make_zip(members, dest_zip)
    return sha, dest_zip.stat().st_size


def unpack_revision(zip_path: Path, target: Path, kind: str, previous_zip: Path | None = None) -> None:
    """Rozbalí revizi na target. Soubor se nahradí (předchozí do Koše); do složky se revize
    sloučí (viz _merge_folder) – previous_zip je zip předchozí stažené revize (podle něj se
    pozná, co ze šablony mezitím zmizelo), None = nic nemazat."""
    if kind == FILE:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_dir = target.parent / f".{target.name}.spm_sdilet_tmp"
        if tmp_dir.exists():
            recycle.to_recycle_bin([tmp_dir])
        extract_zip(zip_path, tmp_dir)
        extracted = next((p for p in tmp_dir.rglob("*") if p.is_file()), None)
        if extracted is None:
            raise ShareError(f"Revize neobsahuje žádný soubor: {zip_path}")
        if target.exists():
            recycle.to_recycle_bin([target])
        os.replace(extracted, target)
        recycle.to_recycle_bin([tmp_dir])
    else:
        _merge_folder(zip_path, target, previous_zip)


def _merge_folder(zip_path: Path, target: Path, previous_zip: Path | None) -> None:
    """Sloučí revizi složky do target: soubory šablony se nahradí (jen změněné; původní verze do
    Koše), soubory, které byly v předchozí stažené revizi a v nové už nejsou, jdou do Koše.
    Ostatní soubory ve složce (vlastní soubory odběratele, vyloučené filtrem) zůstanou. Zamčené
    soubory se zjistí předem – pak se nezmění nic."""
    target.mkdir(parents=True, exist_ok=True)
    tmp_dir = target.parent / f".{target.name}.spm_sdilet_tmp"
    if tmp_dir.exists():
        recycle.to_recycle_bin([tmp_dir])
    try:
        extract_zip(zip_path, tmp_dir)
        new = {to_rel(tmp_dir, f): f for f in tmp_dir.rglob("*") if f.is_file()}
        new_keys = {rel.lower() for rel in new}
        old = zip_file_names(previous_zip) if previous_zip is not None and previous_zip.is_file() else []
        removed = [to_abs(target, rel) for rel in old
                   if rel.lower() not in new_keys and to_abs(target, rel).is_file()]
        changed, conflicts = [], []
        for rel, src in new.items():
            dst = to_abs(target, rel)
            if dst.is_dir():
                conflicts.append(rel)
            elif not dst.exists():
                changed.append(rel)
            elif dst.stat().st_size != src.stat().st_size or file_hash(dst) != file_hash(src):
                changed.append(rel)
        if conflicts:
            raise ShareError("V cílové složce je místo souboru šablony složka se stejným názvem:\n"
                             + "\n".join(conflicts[:15]))
        replaced = [to_abs(target, rel) for rel in changed if to_abs(target, rel).exists()]
        locked = [str(f) for f in replaced + removed if is_open_elsewhere(f)]
        if locked:
            raise ShareError("Tyto soubory má otevřené jiná aplikace – zavřete je a aktualizujte znovu:\n"
                             + "\n".join(locked[:15]))
        if replaced or removed:
            recycle.to_recycle_bin(replaced + removed)
        for rel in changed:
            dst = to_abs(target, rel)
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.replace(new[rel], dst)
        for f in removed:  # složky, které tím zůstaly prázdné
            parent = f.parent
            while parent != target and target in parent.parents:
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent
    finally:
        # zbytek jsou jen kopie nezměněných souborů rozbalené z revize – smazat napřímo
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _protected_dirs() -> set[str]:
    """Složky, které stahovaná šablona nesmí nikdy nahradit: domovská složka uživatele, její
    podsložky (Plocha, Dokumenty, Stažené…) a skutečné umístění Plochy a Dokumentů (bývají
    přesměrované jinam, např. na D:)."""
    dirs = []
    home = Path.home()
    dirs.append(home)
    dirs.extend(home / n for n in ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos",
                                   "OneDrive", "AppData"))
    try:
        dirs.extend(p for p in home.iterdir() if p.is_dir())
    except OSError:
        pass
    if os.name == "nt":
        import ctypes
        for csidl in (0x0010, 0x0005, 0x0027, 0x000E, 0x001A, 0x001C):  # Plocha, Dokumenty, Obrázky, Videa, AppData…
            buf = ctypes.create_unicode_buffer(260)
            if ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buf) == 0 and buf.value:
                dirs.append(Path(buf.value))
    return {_same_path_key(d) for d in dirs}


def check_download_target(target: Path, kind: str, replace: bool = False, members=()) -> None:
    """Pojistka před prvním stažením odebírané šablony na target (při změně cesty také).
    Soubor se nahrazuje celý, takže cesta musí vést přímo na soubor (včetně názvu); do složky
    se revize slučuje – dotaz (TargetExistsError) jen když v ní už jsou soubory se stejným
    názvem jako v šabloně (members = relativní cesty souborů revize)."""
    target = Path(target)
    if not target.is_absolute():
        raise ShareError(f"Zadejte úplnou cestu (včetně disku): {target}")
    key = _same_path_key(target)
    protected = _protected_dirs()
    if target.parent == target or key in protected             or any(p.startswith(key.rstrip(os.sep) + os.sep) for p in protected):
        raise ShareError(f"Do „{target}“ nelze stahovat – stažení by celou složku nahradilo šablonou. "
                         f"Zvolte cestu uvnitř, např. {target / 'Sablona'}.")
    if kind == FILE and target.is_dir():
        raise ShareError(f"„{target}“ je složka. U šablony typu soubor zadejte celou cestu k souboru "
                         f"včetně názvu, např. {target / 'sablona.txt'}.")
    if kind == FOLDER and target.is_file():
        raise ShareError(f"„{target}“ je soubor – zadejte cestu ke složce.")
    if replace or not target.exists():
        return
    if kind == FILE:
        raise TargetExistsError(f"Soubor „{target}“ už existuje.")
    clash = [rel for rel in members if to_abs(target, rel).is_file()]
    if clash:
        raise TargetExistsError(
            f"Ve složce „{target}“ už jsou soubory se stejným názvem jako v šabloně ({len(clash)}, "
            f"např. {', '.join(clash[:3])}) – nahradí je verze ze šablony. Ostatní soubory ve "
            "složce zůstanou.")


def same_path(a, b) -> bool:
    """Jsou to tytéž absolutní cesty (velikost písmen, lomítka, koncové lomítko)?"""
    return bool(a) and bool(b) and _same_path_key(a) == _same_path_key(b)


def followed_move(link: dict, item: ShareItem) -> tuple[str, bool]:
    """Sleduje-li můj odběr cestu vydavatele a ten šablonu přesunul: (nová cesta, připraveno =
    na novém místě existuje nadřazená složka – nová verze programu je nainstalovaná).
    Jinak ("", False)."""
    hint = item.source_hint
    if not link.get("follow") or not hint or same_path(hint, link.get("hint", "")) \
            or same_path(hint, link["local_path"]):
        return "", False
    return hint, Path(hint).parent.is_dir()


def _same_path_key(path) -> str:
    """Klíč pro porovnání cest (velikost písmen, lomítka, koncové lomítko, „.“ a „..“)."""
    return os.path.normcase(os.path.normpath(os.path.abspath(str(path))))


# --- správce: propojuje síťovou databázi prostoru a místní nastavení (template_links) ---------

@dataclass(frozen=True)
class PendingUpload:
    """Vlastní položka (role upload), jejíž zdroj se od poslední nahrané revize změnil."""
    space_id: str
    space_name: str
    item_id: str
    item_name: str
    kind: str
    source: str          # místní cesta ke zdroji (soubor / složka)
    sha256: str          # hash aktuálního obsahu zdroje
    filter_mode: str = FILTER_ALL
    filter_exts: str = ""


@dataclass(frozen=True)
class MissingSource:
    """Zdroj vlastní položky (role upload) na disku chybí – nejspíš přesunutý/smazaný soubor."""
    space_name: str
    item_name: str
    source: str


@dataclass(frozen=True)
class PendingDownload:
    """Odebíraná položka (role download), u které je na síti novější revize, než mám staženou,
    nebo kterou vydavatel přesunul a můj odběr jeho cestu sleduje (new_path)."""
    space_id: str
    space_name: str
    item_id: str
    item_name: str
    kind: str
    local_path: str
    local_revision: int
    server_revision: int
    comment: str          # komentář nejnovější revize (do upozornění)
    new_path: str = ""    # vydavatel šablonu přesunul – stáhnout sem a odběr přepnout ("" = ne)


class ShareManager:
    """Sdílené šablony – API nad AppSettings.share_spaces / template_links a síťovými databázemi
    jednotlivých prostorů. Místní cesta (kam/odkud) je vždy jen v template_links – v síťové
    databázi prostoru (subscriptions) je u ní jen uživatel, počítač, role a poslední stažená /
    nahraná revize, aby bylo vidět, kdo má šablonu aktuální."""

    def __init__(self, app_settings, user: str | None = None, pc: str | None = None):
        self.app_settings = app_settings
        self.user = user or current_user()
        self.pc = pc or current_pc()
        self._full_name: str | None = None
        # sledování cesty u odběrů ze starší verze SPM: {id odkazu: (sledovat, referenční cesta)};
        # zjistí je pending_downloads (i na pozadí), do nastavení je zapíše hlavní vlákno
        # (save_follow_defaults)
        self._follow_defaults: dict[str, tuple[bool, str]] = {}

    @property
    def display_name(self) -> str:
        """Jak uživatele vidí ostatní – stejné pravidlo jako u projektů (přezdívka, jinak jméno
        z Windows, jinak login)."""
        nickname = self.app_settings.base.nickname.strip()
        if nickname:
            return nickname
        if self._full_name is None:
            self._full_name = current_full_name()
        return self._full_name or self.user

    def space_root(self, space_id: str) -> Path:
        return Path(self.app_settings.share_space(space_id)["root"])

    @contextmanager
    def _write(self, space_root: Path, create: bool = False) -> Iterator[ShareDB]:
        try:
            with WriteLock(space_root, self.user, self.pc, subdir=SHARE_DIR):
                with ShareDB.for_space(space_root, create=create) as db:
                    with db.conn:
                        yield db
        except LockError as e:
            raise ShareError(str(e)) from None

    def _read(self, space_root: Path) -> ShareDB | None:
        """Databáze k jen ke čtení; prostor bez jediné položky ji ještě nemusí mít."""
        try:
            return ShareDB.for_space(space_root)
        except FileNotFoundError:
            return None

    # --- položky ---------------------------------------------------------------------

    def list_items(self, space_id: str) -> list[ShareItem]:
        db = self._read(self.space_root(space_id))
        if db is None:
            return []
        with db:
            return db.items()

    def revisions(self, space_id: str, item_id: str) -> list[Revision]:
        db = self._read(self.space_root(space_id))
        if db is None:
            return []
        with db:
            return db.revisions(item_id)

    def subscribers(self, space_id: str, item_id: str) -> list[Subscription]:
        db = self._read(self.space_root(space_id))
        if db is None:
            return []
        with db:
            return db.subscriptions(item_id)

    def create_item(self, space_id: str, source: Path, kind: str, name: str, description: str,
                    filter_mode: str = FILTER_ALL, filter_exts: str = "") -> str:
        """Nová položka – zabalí aktuální obsah jako revizi 1 a zaregistruje mě jako vlastníka
        (odběr s rolí upload). Lze ji založit kdokoliv s přístupem do síťové složky prostoru."""
        source = Path(source)
        if kind == FILE and not source.is_file():
            raise ShareError(f"Soubor neexistuje: {source}")
        if kind == FOLDER and not source.is_dir():
            raise ShareError(f"Složka neexistuje: {source}")
        name = name.strip()
        if not name:
            raise ShareError("Zadejte název šablony.")
        filter_mode, filter_exts = normalize_filter(kind, filter_mode, filter_exts)
        space_root = self.space_root(space_id)
        with tempfile.TemporaryDirectory(prefix="spm_sdilet_") as tmp:
            tmp_zip = Path(tmp) / "rev.zip"
            try:
                sha, size = pack_revision(source, kind, tmp_zip, filter_mode, split_exts(filter_exts))
            except (ScanError, ZipError, OSError) as e:
                raise ShareError(f"Šablonu se nepodařilo zabalit: {e}") from None
            with self._write(space_root, create=True) as db:
                item_id = db.add_item(name, description.strip(), kind, self.user, self.pc, str(source),
                                      filter_mode, filter_exts)
                zip_name = "rev_0001.zip"
                dest = items_dir(space_root, item_id) / zip_name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(tmp_zip, dest)
                db.add_revision(item_id, 1, self.user, self.pc, "Založení šablony", sha, size, zip_name)
                db.set_subscription(item_id, self.user, self.pc, self.display_name, UPLOAD, 1)
        self.app_settings.add_template_link(space_id, item_id, name, kind, UPLOAD, str(source))
        self.app_settings.save()
        return item_id

    def edit_item(self, space_id: str, item_id: str, name: str, description: str,
                  local_path: Path | None = None, source_hint: str | None = None,
                  replace: bool = False, filter_mode: str | None = None, filter_exts: str = "",
                  follow: bool | None = None) -> None:
        """Úprava položky: název, popis a referenční cesta source_hint (síťová databáze – uvidí
        všichni; None = beze změny; mění ji jen vydavatel) a moje místní cesta (jen tento
        počítač). Nový zdroj zveřejňované šablony se s poslední revizí porovná při příští
        kontrole a stane se i referenční cestou (odběratelům, kteří ji sledují, se nabídne
        přesun); do nové cesty odebírané se rovnou stáhne aktuální revize.
        follow: u odběru sledovat cestu vydavatele (None = beze změny)."""
        name = name.strip()
        if not name:
            raise ShareError("Zadejte název šablony.")
        if filter_mode is not None:  # None = filtr beze změny
            filter_mode, filter_exts = normalize_filter(FOLDER, filter_mode, filter_exts)
        upload = self.app_settings.template_link(space_id, item_id, UPLOAD)
        download = self.app_settings.template_link(space_id, item_id, DOWNLOAD)
        link = upload or download
        if source_hint is not None and upload is None:
            raise ShareError("Referenční cestu může měnit jen vydavatel (počítač, odkud se šablona "
                             "zveřejňuje).")
        if local_path is not None and link is not None and not Path(local_path).is_absolute():
            raise ShareError(f"Zadejte úplnou cestu (včetně disku): {local_path}")
        moved = (local_path is not None and link is not None
                 and _same_path_key(local_path) != _same_path_key(link["local_path"]))
        if moved and upload is not None:
            local_path = Path(local_path)
            if link["kind"] == FILE and not local_path.is_file():
                raise ShareError(f"Soubor neexistuje: {local_path}")
            if link["kind"] == FOLDER and not local_path.is_dir():
                raise ShareError(f"Složka neexistuje: {local_path}")
        if moved and download is not None:
            # nejdřív stáhnout – při chybě beze změn
            self.subscribe(space_id, item_id, Path(local_path), replace=replace)
        with self._write(self.space_root(space_id)) as db:
            item = db.item(item_id, include_deleted=False)
            if item is None:
                raise ShareError("Položka v prostoru už neexistuje.")
            db.set_item_text(item_id, name, description.strip())
            if filter_mode is not None and item.kind == FOLDER:
                db.set_item_filter(item_id, filter_mode, filter_exts)
            if moved and upload is not None:
                db.set_source_hint(item_id, str(local_path))  # návrh cesty pro nové odběratele
            elif source_hint is not None:
                db.set_source_hint(item_id, source_hint.strip())
        if moved and upload is not None:
            self.app_settings.add_template_link(space_id, item_id, name, item.kind, UPLOAD, str(local_path))
        mine = self.app_settings.template_link(space_id, item_id, DOWNLOAD)
        if follow is not None and mine is not None:
            if follow and same_path(mine["local_path"], mine.get("hint", "")) \
                    and not same_path(mine["local_path"], item.source_hint):
                mine["follow"] = True  # čeká na přesun za vydavatelem – původní cesta zůstává
            else:
                mine["follow"] = follow and same_path(mine["local_path"], item.source_hint)
                mine["hint"] = item.source_hint
        for l in self.app_settings.template_links_for(space_id=space_id, item_id=item_id):
            l["item_name"] = name
        self.app_settings.save()

    def adopt_upload(self, space_id: str, item_id: str, source: Path, update_hint: bool = True) -> None:
        """Zveřejňovat existující položku z tohoto počítače: zdroj source se stane místem, odkud
        se nahrávají nové revize (a referenční cestou pro nové odběratele). Případný můj odběr
        téže položky se tím ruší (stažená kopie zůstane). Liší-li se zdroj od poslední revize,
        nabídne se jeho nahrání při příští kontrole (pending_uploads).
        update_hint=False: referenční cesta zůstane (jiný vydavatel s jinou cestou – jinak by se
        odběratelům sledujícím cestu nabízel přesun tam a zpátky); prázdná se nastaví vždy."""
        source = Path(source)
        upload = self.app_settings.template_link(space_id, item_id, UPLOAD)
        if upload is not None:
            raise ShareError("Tento počítač už položku zveřejňuje – cestu zdroje změňte v Upravit….")
        with self._write(self.space_root(space_id)) as db:
            item = db.item(item_id, include_deleted=False)
            if item is None:
                raise ShareError("Položka v prostoru už neexistuje.")
            if item.kind == FILE and not source.is_file():
                raise ShareError(f"Soubor neexistuje: {source}")
            if item.kind == FOLDER and not source.is_dir():
                raise ShareError(f"Složka neexistuje: {source}")
            db.set_subscription(item_id, self.user, self.pc, self.display_name, UPLOAD, item.current_revision)
            if update_hint or not item.source_hint:
                db.set_source_hint(item_id, str(source))
        download = self.app_settings.template_link(space_id, item_id, DOWNLOAD)
        if download is not None:
            self.app_settings.remove_template_link(download["id"])
        self.app_settings.add_template_link(space_id, item_id, item.name, item.kind, UPLOAD, str(source))
        self.app_settings.save()

    def delete_item(self, space_id: str, item_id: str) -> None:
        """Zruší položku (jen se označí – zip revizí na síti zůstávají). Kdokoliv s přístupem
        do prostoru (bez vlastního systému oprávnění, viz spm_config.json archivers)."""
        with self._write(self.space_root(space_id)) as db:
            db.delete_item(item_id)
        for link in self.app_settings.template_links_for(space_id=space_id, item_id=item_id):
            self.app_settings.remove_template_link(link["id"])
        self.app_settings.save()

    # --- odběr (download) -------------------------------------------------------------

    def subscribe(self, space_id: str, item_id: str, local_path: Path, replace: bool = False,
                  follow: bool = True) -> None:
        """Nastaví položku jako odběr (download) a rovnou stáhne aktuální revizi na local_path.
        Existující cíl se nahradí (do Koše) jen s replace=True – jinak TargetExistsError.
        follow: sledovat cestu vydavatele – platí jen, je-li local_path shodná s referenční."""
        space_root = self.space_root(space_id)
        db = self._read(space_root)
        if db is None:
            raise ShareError("Sdílený prostor na síti není dostupný.")
        with db:
            item = db.item(item_id, include_deleted=False)
            if item is None:
                raise ShareError("Položka v prostoru už neexistuje.")
            revision = db.latest_revision(item_id)
        if revision is None:
            raise ShareError(f"Šablona „{item.name}“ zatím nemá žádnou revizi.")
        local_path = Path(local_path)
        zip_path = items_dir(space_root, item_id) / revision.zip_name
        try:
            members = zip_file_names(zip_path) if item.kind == FOLDER else []
        except ZipError as e:
            raise ShareError(f"Šablonu se nepodařilo stáhnout: {e}") from None
        check_download_target(local_path, item.kind, replace, members)
        try:
            unpack_revision(zip_path, local_path, item.kind)
        except (ZipError, OSError) as e:
            raise ShareError(f"Šablonu se nepodařilo stáhnout: {e}") from None
        with self._write(space_root) as db:
            db.set_subscription(item_id, self.user, self.pc, self.display_name, DOWNLOAD, revision.number)
        self.app_settings.add_template_link(space_id, item_id, item.name, item.kind, DOWNLOAD, str(local_path))
        link = self.app_settings.template_link(space_id, item_id, DOWNLOAD)
        link["follow"] = follow and same_path(local_path, item.source_hint)
        link["hint"] = item.source_hint
        self.app_settings.save()

    def unsubscribe(self, space_id: str, item_id: str) -> None:
        """Zruší odběr (ne pro vlastníka – ten položku zruší přes delete_item)."""
        with self._write(self.space_root(space_id)) as db:
            db.remove_subscription(item_id, self.user, self.pc)
        for link in self.app_settings.template_links_for(space_id=space_id, item_id=item_id):
            if link["role"] == DOWNLOAD:
                self.app_settings.remove_template_link(link["id"])
        self.app_settings.save()

    # --- kontrola při startu / ručně ---------------------------------------------------

    def pending_uploads(self) -> tuple[list[PendingUpload], list[MissingSource]]:
        """Vlastní položky (role upload), jejichž zdroj na disku se od poslední nahrané revize
        liší. Prostor, který není dostupný (síť), se potichu přeskočí."""
        found, missing = [], []
        for link in self.app_settings.template_links:
            if link["role"] != UPLOAD:
                continue
            space = self.app_settings.share_space(link["space_id"])
            if space is None:
                continue
            source = Path(link["local_path"])
            exists = source.is_file() if link["kind"] == FILE else source.is_dir()
            if not exists:
                missing.append(MissingSource(space["name"], link["item_name"], str(source)))
                continue
            try:
                db = self._read(Path(space["root"]))
            except (OSError, sqlite3.Error, DbVersionError):
                continue  # síť nedostupná / databáze z jiné verze – zkusí se příště
            if db is None:
                continue
            with db:
                item = db.item(link["item_id"], include_deleted=False)
                revision = db.latest_revision(link["item_id"])
            if item is None or revision is None:
                continue
            try:
                sha = source_hash(source, link["kind"], item.filter_mode, split_exts(item.filter_exts))
            except (ScanError, OSError):
                continue
            if sha != revision.sha256:
                found.append(PendingUpload(link["space_id"], space["name"], link["item_id"],
                                           item.name, link["kind"], str(source), sha,
                                           item.filter_mode, item.filter_exts))
        return found, missing

    def commit_revision(self, pending: PendingUpload, comment: str) -> int:
        """Nahraje novou revizi podle PendingUpload (z pending_uploads()). Vrací její číslo."""
        space_root = self.space_root(pending.space_id)
        with tempfile.TemporaryDirectory(prefix="spm_sdilet_") as tmp:
            tmp_zip = Path(tmp) / "rev.zip"
            try:
                sha, size = pack_revision(Path(pending.source), pending.kind, tmp_zip,
                                          pending.filter_mode, split_exts(pending.filter_exts))
            except (ScanError, ZipError, OSError) as e:
                raise ShareError(f"Šablonu se nepodařilo zabalit: {e}") from None
            with self._write(space_root) as db:
                number = db.next_revision_number(pending.item_id)
                zip_name = f"rev_{number:04d}.zip"
                dest = items_dir(space_root, pending.item_id) / zip_name
                try:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(tmp_zip, dest)
                except OSError as e:
                    raise ShareError(f"Revizi se nepodařilo uložit do sdíleného prostoru: {e}") from None
                db.add_revision(pending.item_id, number, self.user, self.pc, comment.strip(), sha, size,
                                zip_name)
                db.set_subscription(pending.item_id, self.user, self.pc, self.display_name, UPLOAD, number)
        return number

    def pending_downloads(self) -> list[PendingDownload]:
        """Odebírané položky (role download), u kterých je na síti novější revize, nebo které
        vydavatel přesunul a odběr jeho cestu sleduje (a na nové cestě je nadřazená složka).
        Nastavení nemění (může běžet na pozadí) – viz save_follow_defaults."""
        found = []
        defaults: dict[str, tuple[bool, str]] = {}
        by_space: dict[str, list[dict]] = {}
        for link in self.app_settings.template_links:
            if link["role"] == DOWNLOAD:
                by_space.setdefault(link["space_id"], []).append(link)
        for space_id, links in by_space.items():
            space = self.app_settings.share_space(space_id)
            if space is None:
                continue
            try:
                db = self._read(Path(space["root"]))
            except (OSError, sqlite3.Error, DbVersionError):
                continue
            if db is None:
                continue
            with db:
                for link in links:
                    item = db.item(link["item_id"])
                    if item is None or item.current_revision <= 0:
                        continue
                    if "follow" not in link:  # odběr z verze bez sledování cesty – výchozí hodnoty
                        defaults[link["id"]] = (same_path(link["local_path"], item.source_hint),
                                                item.source_hint)
                        link = {**link, "follow": defaults[link["id"]][0], "hint": item.source_hint}
                    sub = db.subscription(link["item_id"], self.user, self.pc)
                    known = sub.synced_revision if sub else 0
                    new_path, ready = followed_move(link, item)
                    if item.current_revision > known or (new_path and ready):
                        latest = db.latest_revision(link["item_id"])
                        found.append(PendingDownload(space_id, space["name"], item.item_id, item.name,
                                                      item.kind, link["local_path"], known,
                                                      item.current_revision,
                                                      latest.comment if latest else "",
                                                      new_path if ready else ""))
        self._follow_defaults = {**self._follow_defaults, **defaults}
        return found

    def save_follow_defaults(self) -> None:
        """Zapíše do nastavení výchozí sledování cesty u odběrů ze starší verze SPM, které
        zjistila pending_downloads (sledují, mají-li stejnou cestu jako vydavatel). Volat
        z hlavního vlákna."""
        defaults, self._follow_defaults = self._follow_defaults, {}
        changed = False
        for link in self.app_settings.template_links:
            if link["id"] in defaults and "follow" not in link:
                link["follow"], link["hint"] = defaults[link["id"]]
                changed = True
        if changed:
            self.app_settings.save()

    def apply_download(self, pending: PendingDownload) -> None:
        """Stáhne nejnovější revizi podle PendingDownload (z pending_downloads()). Přesun za
        vydavatelem (new_path): stáhne se na novou cestu (existující soubory tam do Koše – uživatel
        to v nabídce potvrdil) a odběr se přepne; na staré cestě soubor zůstane."""
        self.save_follow_defaults()
        if pending.new_path:
            try:
                self.subscribe(pending.space_id, pending.item_id, Path(pending.new_path), replace=True)
            except ShareError as e:  # jinak by se nepovedený přesun nabízel stále dokola
                raise ShareError(f"{e} Přesun lze vypnout v okně Sdílené šablony: Upravit… – zrušit "
                                 "„Sledovat cestu vydavatele“.") from None
            return
        space_root = self.space_root(pending.space_id)
        db = self._read(space_root)
        if db is None:
            raise ShareError("Sdílený prostor na síti není dostupný.")
        with db:
            revision = db.latest_revision(pending.item_id)
            previous = db.revision(pending.item_id, pending.local_revision) if pending.local_revision else None
        if revision is None:
            raise ShareError("Revize mezitím zmizela.")
        zip_path = items_dir(space_root, pending.item_id) / revision.zip_name
        previous_zip = items_dir(space_root, pending.item_id) / previous.zip_name if previous else None
        try:
            unpack_revision(zip_path, Path(pending.local_path), pending.kind, previous_zip)
        except (ZipError, OSError) as e:
            raise ShareError(f"Aktualizaci se nepodařilo stáhnout: {e}") from None
        with self._write(space_root) as db:
            db.set_subscription(pending.item_id, self.user, self.pc, self.display_name, DOWNLOAD,
                                revision.number)
