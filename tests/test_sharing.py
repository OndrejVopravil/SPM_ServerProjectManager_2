"""Sdílené šablony (spm/sharing.py): zveřejnění, odběr, kontrola změn a aktualizací."""
import os
from pathlib import Path

import pytest

from spm.config import AppSettings, Settings
from spm.sharing import FILE, FOLDER, DOWNLOAD, UPLOAD, ShareError, ShareManager


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def space(tmp_path):
    return tmp_path / "sdileni"


def manager(tmp_path, user: str) -> tuple[AppSettings, ShareManager]:
    """Jeden „počítač“ – vlastní AppSettings (template_links), ale sdílí stejný síťový prostor."""
    app = AppSettings.from_settings(Settings(local_root=str(tmp_path / f"local_{user}")), name="W")
    return app, ShareManager(app, user=user, pc=f"PC-{user}")


# --- založení položky, nahrávání dalších revizí ---------------------------------------------

def test_create_file_item_registers_owner_as_upload(space, tmp_path):
    source = tmp_path / "zdroj" / "sablona.ini"
    write(source, "verze 1")
    app, mgr = manager(tmp_path, "alice")
    space_id = app.add_share_space("Šablony", str(space))

    item_id = mgr.create_item(space_id, source, FILE, "Šablona NC", "popis")

    (item,) = mgr.list_items(space_id)
    assert item.name == "Šablona NC" and item.kind == FILE and item.current_revision == 1
    assert item.source_hint == str(source)                      # návrh výchozí cesty pro odběr
    (rev,) = mgr.revisions(space_id, item_id)
    assert rev.number == 1 and rev.user == "alice" and rev.comment == "Založení šablony"
    (sub,) = mgr.subscribers(space_id, item_id)
    assert sub.role == UPLOAD and sub.user == "alice" and sub.synced_revision == 1
    link = app.template_link(space_id, item_id, UPLOAD)
    assert link and link["local_path"] == str(source) and link["kind"] == FILE


def test_create_folder_item_and_change_detection(space, tmp_path):
    source = tmp_path / "zdroj" / "Sablony_CAM"
    write(source / "a.h", "a")
    write(source / "pod" / "b.h", "b")
    app, mgr = manager(tmp_path, "alice")
    space_id = app.add_share_space("Šablony", str(space))
    item_id = mgr.create_item(space_id, source, FOLDER, "CAM", "")

    found, missing = mgr.pending_uploads()
    assert found == [] and missing == []                       # beze změny

    write(source / "pod" / "b.h", "b upraveno")
    found, missing = mgr.pending_uploads()
    assert len(found) == 1 and found[0].item_id == item_id and not missing
    number = mgr.commit_revision(found[0], "oprava b.h")
    assert number == 2
    assert [r.number for r in mgr.revisions(space_id, item_id)] == [2, 1]
    assert mgr.list_items(space_id)[0].current_revision == 2
    (sub,) = mgr.subscribers(space_id, item_id)
    assert sub.synced_revision == 2

    found, missing = mgr.pending_uploads()
    assert found == []                                          # po nahrání už beze změny


def test_pending_uploads_reports_missing_source(space, tmp_path):
    source = tmp_path / "zdroj.ini"
    write(source, "x")
    app, mgr = manager(tmp_path, "alice")
    space_id = app.add_share_space("Šablony", str(space))
    mgr.create_item(space_id, source, FILE, "X", "")

    source.unlink()
    found, missing = mgr.pending_uploads()
    assert found == []
    assert len(missing) == 1 and missing[0].item_name == "X" and missing[0].source == str(source)


def test_create_item_rejects_missing_source(space, tmp_path):
    app, mgr = manager(tmp_path, "alice")
    space_id = app.add_share_space("Šablony", str(space))
    with pytest.raises(ShareError, match="neexistuje"):
        mgr.create_item(space_id, tmp_path / "neni.ini", FILE, "X", "")


# --- odběr, aktualizace u jiného uživatele ---------------------------------------------------

def test_subscribe_downloads_now_and_tracks_updates(space, tmp_path):
    source = tmp_path / "zdroj.ini"
    write(source, "verze 1")
    owner_app, owner = manager(tmp_path, "alice")
    space_id = owner_app.add_share_space("Šablony", str(space))
    item_id = owner.create_item(space_id, source, FILE, "Nastaveni", "")

    bob_app, bob = manager(tmp_path, "bob")
    bob_space_id = bob_app.add_share_space("Šablony", str(space))
    assert bob_space_id != space_id                             # každý PC má vlastní id prostoru
    target = tmp_path / "bob_disk" / "nastaveni.ini"
    bob.subscribe(bob_space_id, item_id, target)
    assert target.read_text(encoding="utf-8") == "verze 1"
    (sub,) = [s for s in owner.subscribers(space_id, item_id) if s.role == DOWNLOAD]
    assert sub.user == "bob" and sub.synced_revision == 1

    assert bob.pending_downloads() == []                        # hned po stažení nic nečeká

    write(source, "verze 2")
    found, _ = owner.pending_uploads()
    owner.commit_revision(found[0], "verze 2")

    (update,) = bob.pending_downloads()
    assert update.item_name == "Nastaveni" and update.server_revision == 2 and update.local_revision == 1
    assert update.comment == "verze 2"
    bob.apply_download(update)
    assert target.read_text(encoding="utf-8") == "verze 2"
    assert bob.pending_downloads() == []
    (sub,) = [s for s in owner.subscribers(space_id, item_id) if s.role == DOWNLOAD]
    assert sub.synced_revision == 2                              # vlastník vidí, že bob má aktuálně


def test_unsubscribe_removes_link_and_subscription(space, tmp_path):
    source = tmp_path / "zdroj.ini"
    write(source, "x")
    owner_app, owner = manager(tmp_path, "alice")
    space_id = owner_app.add_share_space("Šablony", str(space))
    item_id = owner.create_item(space_id, source, FILE, "X", "")

    bob_app, bob = manager(tmp_path, "bob")
    bob_space_id = bob_app.add_share_space("Šablony", str(space))
    bob.subscribe(bob_space_id, item_id, tmp_path / "bob" / "x.ini")
    assert bob_app.template_link(bob_space_id, item_id, DOWNLOAD) is not None

    bob.unsubscribe(bob_space_id, item_id)
    assert bob_app.template_link(bob_space_id, item_id, DOWNLOAD) is None
    assert [s for s in owner.subscribers(space_id, item_id) if s.role == DOWNLOAD] == []


def test_delete_item_hides_it_but_keeps_revisions_on_disk(space, tmp_path):
    source = tmp_path / "zdroj.ini"
    write(source, "x")
    app, mgr = manager(tmp_path, "alice")
    space_id = app.add_share_space("Šablony", str(space))
    item_id = mgr.create_item(space_id, source, FILE, "X", "")
    zip_path = space / ".spm_sdilet" / "items" / item_id / "rev_0001.zip"
    assert zip_path.is_file()

    mgr.delete_item(space_id, item_id)
    assert mgr.list_items(space_id) == []
    assert zip_path.is_file()                                   # nic se nemaže, jen se skryje
    assert app.template_link(space_id, item_id, UPLOAD) is None


# --- AppSettings: konflikty umístění prostoru ------------------------------------------------

def test_share_space_conflict_detection(tmp_path):
    app = AppSettings.from_settings(Settings(server_root=str(tmp_path / "O"), local_root=str(tmp_path / "lO")),
                                    name="W")
    (tmp_path / "O").mkdir()
    assert app.share_space_conflict(str(tmp_path / "O" / "pod")) is not None   # uvnitř síťové
    ok_root = tmp_path / "sdileni"
    assert app.share_space_conflict(str(ok_root)) is None
    sid = app.add_share_space("Šablony", str(ok_root))
    assert app.share_space_conflict(str(ok_root / "pod")) is not None          # uvnitř jiného prostoru
    assert app.share_space_conflict(str(ok_root), exclude_id=sid) is None      # sám sobě nevadí


# --- úprava položky ------------------------------------------------------------------------

def test_edit_item_text_is_visible_to_others(space, tmp_path):
    source = tmp_path / "zdroj.ini"
    write(source, "v1")
    alice_app, alice = manager(tmp_path, "alice")
    item_id = alice.create_item(alice_app.add_share_space("Šablony", str(space)), source, FILE, "Stará", "")
    bob_app, bob = manager(tmp_path, "bob")
    bob_space = bob_app.add_share_space("Šablony", str(space))
    bob.subscribe(bob_space, item_id, tmp_path / "bob" / "x.ini")

    bob.edit_item(bob_space, item_id, "  Nová  ", "nový popis")       # kdokoliv s přístupem

    (item,) = alice.list_items(alice_app.share_spaces[0]["id"])
    assert item.name == "Nová" and item.description == "nový popis"
    assert bob_app.template_link(bob_space, item_id, DOWNLOAD)["item_name"] == "Nová"
    write(source, "v2")                                                 # zakladatel vidí nový název
    (pending,), _ = alice.pending_uploads()
    assert pending.item_name == "Nová"


def test_edit_upload_source_path(space, tmp_path):
    """Zveřejňovaná šablona se přesunula: nová cesta zdroje se jen zapíše; změna obsahu se
    porovná s poslední revizí při další kontrole."""
    old = tmp_path / "stary" / "sablona.ini"
    write(old, "v1")
    app, mgr = manager(tmp_path, "alice")
    space_id = app.add_share_space("Šablony", str(space))
    item_id = mgr.create_item(space_id, old, FILE, "Šablona", "")
    new = tmp_path / "novy" / "sablona.ini"
    write(new, "v1")

    with pytest.raises(ShareError):                                     # neexistující zdroj
        mgr.edit_item(space_id, item_id, "Šablona", "", tmp_path / "nikde.ini")
    assert app.template_link(space_id, item_id, UPLOAD)["local_path"] == str(old)

    mgr.edit_item(space_id, item_id, "Šablona", "", new)
    assert app.template_link(space_id, item_id, UPLOAD)["local_path"] == str(new)
    assert mgr.list_items(space_id)[0].source_hint == str(new)         # návrh pro nové odběratele
    assert mgr.pending_uploads() == ([], [])                            # stejný obsah – nic k nahrání
    write(new, "v2")
    (pending,), _ = mgr.pending_uploads()
    assert pending.source == str(new)


def test_edit_download_target_downloads_to_new_path(space, tmp_path):
    source = tmp_path / "zdroj"
    write(source / "a.txt", "a")
    alice_app, alice = manager(tmp_path, "alice")
    item_id = alice.create_item(alice_app.add_share_space("Šablony", str(space)), source, FOLDER, "Sada", "")
    bob_app, bob = manager(tmp_path, "bob")
    bob_space = bob_app.add_share_space("Šablony", str(space))
    old = tmp_path / "bob" / "stara"
    bob.subscribe(bob_space, item_id, old)
    new = tmp_path / "bob" / "nova"

    bob.edit_item(bob_space, item_id, "Sada", "", new)

    assert (new / "a.txt").read_text(encoding="utf-8") == "a"           # stažena aktuální revize
    assert (old / "a.txt").is_file()                                    # stará kopie zůstává
    assert bob_app.template_link(bob_space, item_id, DOWNLOAD)["local_path"] == str(new)


def test_edit_deleted_item_fails(space, tmp_path):
    source = tmp_path / "zdroj.ini"
    write(source, "v1")
    app, mgr = manager(tmp_path, "alice")
    space_id = app.add_share_space("Šablony", str(space))
    item_id = mgr.create_item(space_id, source, FILE, "X", "")
    mgr.delete_item(space_id, item_id)
    with pytest.raises(ShareError):
        mgr.edit_item(space_id, item_id, "Y", "")
    with pytest.raises(ShareError):
        mgr.edit_item(space_id, item_id, "   ", "")


def test_reference_path_only_by_publisher(space, tmp_path):
    """Referenční cestu mění jen vydavatel (změnou zdroje) – jinak by přesouvala odběratele."""
    source = tmp_path / "zdroj.ini"
    write(source, "v1")
    alice_app, alice = manager(tmp_path, "alice")
    item_id = alice.create_item(alice_app.add_share_space("Šablony", str(space)), source, FILE, "X", "")
    carol_app, carol = manager(tmp_path, "carol")
    carol_space = carol_app.add_share_space("Šablony", str(space))

    with pytest.raises(ShareError, match="jen vydavatel"):
        carol.edit_item(carol_space, item_id, "X", "", source_hint="D:/Sablony/x.ini")
    carol.subscribe(carol_space, item_id, tmp_path / "carol" / "x.ini")
    with pytest.raises(ShareError, match="jen vydavatel"):                # ani odběratel
        carol.edit_item(carol_space, item_id, "X", "", source_hint="D:/Sablony/x.ini")
    assert carol.list_items(carol_space)[0].source_hint == str(source)
    carol.edit_item(carol_space, item_id, "Y", "")                      # None = beze změny – lze
    assert carol.list_items(carol_space)[0].name == "Y"


# --- zveřejňovat z tohoto počítače -----------------------------------------------------------

def test_adopt_upload_on_other_computer(space, tmp_path):
    """Zakladatel přišel o nastavení (nebo pracuje odjinud): připojí se k položce jako
    zveřejňující; odběr na tomto počítači se tím ruší, změny zdroje se nabídnou k nahrání."""
    source = tmp_path / "zdroj.ini"
    write(source, "v1")
    alice_app, alice = manager(tmp_path, "alice")
    item_id = alice.create_item(alice_app.add_share_space("Šablony", str(space)), source, FILE, "X", "")
    bob_app, bob = manager(tmp_path, "bob")
    bob_space = bob_app.add_share_space("Šablony", str(space))
    bob.subscribe(bob_space, item_id, tmp_path / "bob" / "x.ini")
    bob_source = tmp_path / "bob_zdroj.ini"
    write(bob_source, "v1")

    with pytest.raises(ShareError):                                     # neexistující zdroj
        bob.adopt_upload(bob_space, item_id, tmp_path / "nikde.ini")
    bob.adopt_upload(bob_space, item_id, bob_source)

    assert bob_app.template_link(bob_space, item_id, DOWNLOAD) is None
    assert bob_app.template_link(bob_space, item_id, UPLOAD)["local_path"] == str(bob_source)
    roles = {s.user: s.role for s in bob.subscribers(bob_space, item_id)}
    assert roles == {"alice": UPLOAD, "bob": UPLOAD}
    assert bob.list_items(bob_space)[0].source_hint == str(bob_source)
    assert bob.pending_uploads() == ([], [])                            # stejný obsah
    write(bob_source, "v2")
    (pending,), _ = bob.pending_uploads()
    assert bob.commit_revision(pending, "od Boba") == 2
    with pytest.raises(ShareError):                                     # podruhé nejde
        bob.adopt_upload(bob_space, item_id, bob_source)


def test_edit_download_same_path_variant_does_not_redownload(space, tmp_path):
    """Koncové lomítko / jiný zápis téže cesty není přesun – místní kopie se nepřepíše."""
    source = tmp_path / "zdroj"
    write(source / "a.txt", "v1")
    alice_app, alice = manager(tmp_path, "alice")
    item_id = alice.create_item(alice_app.add_share_space("Šablony", str(space)), source, FOLDER, "X", "")
    bob_app, bob = manager(tmp_path, "bob")
    bob_space = bob_app.add_share_space("Šablony", str(space))
    target = tmp_path / "bob" / "sablony"
    bob.subscribe(bob_space, item_id, target)
    write(target / "a.txt", "místní úprava")
    bob.edit_item(bob_space, item_id, "X", "", Path(str(target) + os.sep))
    assert (target / "a.txt").read_text(encoding="utf-8") == "místní úprava"
    with pytest.raises(ShareError):                                     # relativní cesta
        bob.edit_item(bob_space, item_id, "X", "", Path("relativni"))


def test_edit_download_path_of_deleted_item_changes_nothing(space, tmp_path):
    source = tmp_path / "zdroj.ini"
    write(source, "v1")
    alice_app, alice = manager(tmp_path, "alice")
    alice_space = alice_app.add_share_space("Šablony", str(space))
    item_id = alice.create_item(alice_space, source, FILE, "X", "")
    bob_app, bob = manager(tmp_path, "bob")
    bob_space = bob_app.add_share_space("Šablony", str(space))
    old = tmp_path / "bob" / "x.ini"
    bob.subscribe(bob_space, item_id, old)
    alice.delete_item(alice_space, item_id)
    new = tmp_path / "bob" / "jinde" / "x.ini"
    with pytest.raises(ShareError):
        bob.edit_item(bob_space, item_id, "X", "", new)
    assert not new.exists()
    assert bob_app.template_link(bob_space, item_id, DOWNLOAD)["local_path"] == str(old)


def test_commit_revision_write_error_is_share_error(space, tmp_path, monkeypatch):
    import shutil
    source = tmp_path / "zdroj.ini"
    write(source, "v1")
    app, mgr = manager(tmp_path, "alice")
    space_id = app.add_share_space("Šablony", str(space))
    item_id = mgr.create_item(space_id, source, FILE, "X", "")
    write(source, "v2")
    (pending,), _ = mgr.pending_uploads()

    def full(*a, **k):
        raise OSError("disk je plný")
    monkeypatch.setattr(shutil, "copy2", full)
    with pytest.raises(ShareError):
        mgr.commit_revision(pending, "x")
    assert mgr.list_items(space_id)[0].current_revision == 1            # bez záznamu revize


# --- pojistky cíle stahování (soubor do složky nesmí nahradit celou složku) --------------------

def _shared_item(space, tmp_path, kind):
    if kind == FILE:
        source = tmp_path / "zdroj" / "test.txt"
        write(source, "šablona")
    else:
        source = tmp_path / "zdroj"
        write(source / "a.txt", "šablona")
    alice_app, alice = manager(tmp_path, "alice")
    item_id = alice.create_item(alice_app.add_share_space("Šablony", str(space)), source, kind, "X", "")
    bob_app, bob = manager(tmp_path, "bob")
    return bob_app, bob, bob_app.add_share_space("Šablony", str(space)), item_id


def test_file_item_into_existing_folder_is_refused(space, tmp_path):
    """Hlášený případ: soubor odebíraný „na Plochu“ (cesta ke složce bez názvu souboru)."""
    bob_app, bob, bob_space, item_id = _shared_item(space, tmp_path, FILE)
    plocha = tmp_path / "Plocha"
    write(plocha / "dulezity.docx", "nesmí zmizet")
    with pytest.raises(ShareError, match="včetně názvu"):
        bob.subscribe(bob_space, item_id, plocha, replace=True)
    assert (plocha / "dulezity.docx").read_text(encoding="utf-8") == "nesmí zmizet"
    assert bob_app.template_link(bob_space, item_id, DOWNLOAD) is None
    bob.subscribe(bob_space, item_id, plocha / "test.txt")             # správně: včetně názvu
    assert (plocha / "test.txt").read_text(encoding="utf-8") == "šablona"
    assert (plocha / "dulezity.docx").exists()


def test_existing_target_needs_replace(space, tmp_path):
    from spm.sharing import TargetExistsError
    bob_app, bob, bob_space, item_id = _shared_item(space, tmp_path, FOLDER)
    target = tmp_path / "moje"
    write(target / "cizi.txt", "moje data")
    write(target / "a.txt", "můj a.txt")                                # stejný název jako v šabloně
    with pytest.raises(TargetExistsError, match="a.txt"):
        bob.subscribe(bob_space, item_id, target)
    assert (target / "a.txt").read_text(encoding="utf-8") == "můj a.txt"
    assert bob_app.template_link(bob_space, item_id, DOWNLOAD) is None
    bob.subscribe(bob_space, item_id, target, replace=True)
    assert (target / "a.txt").read_text(encoding="utf-8") == "šablona"
    assert (target / "cizi.txt").read_text(encoding="utf-8") == "moje data"   # sloučení
    other = tmp_path / "jina"
    write(other / "cizi.txt", "moje data")
    bob.edit_item(bob_space, item_id, "X", "", other)                   # bez shody názvů – bez dotazu
    assert (other / "a.txt").exists() and (other / "cizi.txt").exists()


def test_protected_folders_are_refused_by_check():
    """Jen kontrola (nic nemaže): domovská složka, Plocha, kořen disku i jejich nadřazené složky."""
    from spm.sharing import check_download_target
    for target in (Path.home(), Path.home() / "Desktop", Path(Path.home().anchor), Path.home().parent):
        with pytest.raises(ShareError, match="nelze stahovat"):
            check_download_target(target, FOLDER, replace=True)


def test_protected_folder_is_kept_on_subscribe(space, tmp_path, monkeypatch):
    """Chráněná složka (zde podvržená dočasná) se při odběru nenahradí ani s replace=True."""
    from spm import sharing
    bob_app, bob, bob_space, item_id = _shared_item(space, tmp_path, FOLDER)
    fake_desktop = tmp_path / "Plocha"
    write(fake_desktop / "dulezity.docx", "nesmí zmizet")
    monkeypatch.setattr(sharing, "_protected_dirs", lambda: {sharing._same_path_key(fake_desktop)})
    with pytest.raises(ShareError, match="nelze stahovat"):
        bob.subscribe(bob_space, item_id, fake_desktop, replace=True)
    assert (fake_desktop / "dulezity.docx").exists()


# --- filtr přípon a slučování složky ----------------------------------------------------------

def _folder_with(tmp_path, files: dict[str, str]) -> Path:
    root = tmp_path / "zdroj"
    for rel, text in files.items():
        write(root / rel, text)
    return root


def test_parse_extensions_and_filter():
    from spm.sharing import FILTER_EXCLUDE, FILTER_INCLUDE, file_selected, normalize_filter, parse_extensions
    assert parse_extensions("*.PDF; .ini, txt  pdf") == ["pdf", "ini", "txt"]
    with pytest.raises(ShareError):
        parse_extensions("Vykresy/*.pdf")
    with pytest.raises(ShareError):
        normalize_filter(FOLDER, FILTER_INCLUDE, " ; ")                 # režim bez přípon
    assert normalize_filter(FILE, FILTER_INCLUDE, "pdf") == ("all", "")  # u souboru filtr není
    assert file_selected("Vykres.PDF", FILTER_INCLUDE, ["pdf"])
    assert not file_selected("a.ini", FILTER_INCLUDE, ["pdf"])
    assert not file_selected("a.pdf", FILTER_EXCLUDE, ["pdf"])
    assert not file_selected("desktop.ini", FILTER_INCLUDE, ["ini"])    # systémové nikdy
    assert not file_selected("~$Sestava.docx", "all", [])


def test_include_filter_packs_only_matching_and_ignores_other_changes(space, tmp_path):
    from spm.sharing import FILTER_INCLUDE
    source = _folder_with(tmp_path, {"a.pdf": "1", "sub/b.ini": "2", "c.txt": "3", "desktop.ini": "x"})
    alice_app, alice = manager(tmp_path, "alice")
    space_id = alice_app.add_share_space("Šablony", str(space))
    item_id = alice.create_item(space_id, source, FOLDER, "X", "", FILTER_INCLUDE, "pdf; *.ini")
    item = alice.list_items(space_id)[0]
    assert (item.filter_mode, item.filter_exts, item.filter_label) == ("include", "pdf;ini", "jen *.pdf; *.ini")

    bob_app, bob = manager(tmp_path, "bob")
    bob_space = bob_app.add_share_space("Šablony", str(space))
    target = tmp_path / "bob" / "sablona"
    bob.subscribe(bob_space, item_id, target)
    assert sorted(p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()) \
        == ["a.pdf", "sub/b.ini"]

    write(source / "c.txt", "změna mimo filtr")                         # nesdílený soubor
    assert alice.pending_uploads() == ([], [])
    write(source / "a.pdf", "změna")
    (pending,), _ = alice.pending_uploads()
    assert alice.commit_revision(pending, "") == 2


def test_exclude_filter_and_empty_selection_refused(space, tmp_path):
    from spm.sharing import FILTER_EXCLUDE, FILTER_INCLUDE
    source = _folder_with(tmp_path, {"a.pdf": "1", "b.ini": "2"})
    app, mgr = manager(tmp_path, "alice")
    space_id = app.add_share_space("Šablony", str(space))
    with pytest.raises(ShareError, match="žádné soubory"):
        mgr.create_item(space_id, source, FOLDER, "X", "", FILTER_INCLUDE, "docx")
    item_id = mgr.create_item(space_id, source, FOLDER, "X", "", FILTER_EXCLUDE, "ini")
    bob_app, bob = manager(tmp_path, "bob")
    target = tmp_path / "bob" / "s"
    bob.subscribe(bob_app.add_share_space("Šablony", str(space)), item_id, target)
    assert [p.name for p in target.iterdir()] == ["a.pdf"]


def test_update_merges_keeps_own_files_and_removes_dropped(space, tmp_path):
    """Aktualizace složky: přepíše jen soubory šablony, smaže ty, co ze šablony zmizely,
    vlastní soubory odběratele (i vyloučené filtrem) nechá."""
    source = _folder_with(tmp_path, {"a.txt": "a1", "sub/b.txt": "b1", "c.txt": "c1"})
    alice_app, alice = manager(tmp_path, "alice")
    space_id = alice_app.add_share_space("Šablony", str(space))
    item_id = alice.create_item(space_id, source, FOLDER, "X", "")
    bob_app, bob = manager(tmp_path, "bob")
    bob_space = bob_app.add_share_space("Šablony", str(space))
    target = tmp_path / "bob" / "s"
    bob.subscribe(bob_space, item_id, target)
    write(target / "moje.ini", "moje nastavení")

    write(source / "a.txt", "a2")
    (source / "sub" / "b.txt").unlink()
    (source / "sub").rmdir()
    (pending,), _ = alice.pending_uploads()
    alice.commit_revision(pending, "")
    (download,) = bob.pending_downloads()
    bob.apply_download(download)

    assert (target / "a.txt").read_text(encoding="utf-8") == "a2"
    assert not (target / "sub").exists()                                # zmizelo ze šablony + prázdná složka
    assert (target / "c.txt").read_text(encoding="utf-8") == "c1"
    assert (target / "moje.ini").read_text(encoding="utf-8") == "moje nastavení"
    assert not list(target.parent.glob(".*spm_sdilet_tmp"))             # bez zbytků


def test_filter_change_removes_no_longer_shared_files_at_subscriber(space, tmp_path):
    from spm.sharing import FILTER_INCLUDE
    source = _folder_with(tmp_path, {"a.pdf": "1", "b.ini": "2"})
    alice_app, alice = manager(tmp_path, "alice")
    space_id = alice_app.add_share_space("Šablony", str(space))
    item_id = alice.create_item(space_id, source, FOLDER, "X", "", FILTER_INCLUDE, "pdf")
    bob_app, bob = manager(tmp_path, "bob")
    target = tmp_path / "bob" / "s"
    bob.subscribe(bob_app.add_share_space("Šablony", str(space)), item_id, target)
    alice.edit_item(space_id, item_id, "X", "", filter_mode=FILTER_INCLUDE, filter_exts="ini")
    (pending,), _ = alice.pending_uploads()                             # filtr změnil obsah
    alice.commit_revision(pending, "jen ini")
    (download,) = bob.pending_downloads()
    bob.apply_download(download)
    assert [p.name for p in target.iterdir()] == ["b.ini"]


def test_update_with_locked_file_changes_nothing(space, tmp_path, monkeypatch):
    from spm import sharing
    source = _folder_with(tmp_path, {"a.txt": "a1", "b.txt": "b1"})
    alice_app, alice = manager(tmp_path, "alice")
    space_id = alice_app.add_share_space("Šablony", str(space))
    item_id = alice.create_item(space_id, source, FOLDER, "X", "")
    bob_app, bob = manager(tmp_path, "bob")
    target = tmp_path / "bob" / "s"
    bob.subscribe(bob_app.add_share_space("Šablony", str(space)), item_id, target)
    write(source / "a.txt", "a2")
    write(source / "b.txt", "b2")
    (pending,), _ = alice.pending_uploads()
    alice.commit_revision(pending, "")
    monkeypatch.setattr(sharing, "is_open_elsewhere", lambda p: p.name == "b.txt")
    (download,) = bob.pending_downloads()
    with pytest.raises(ShareError, match="otevřené"):
        bob.apply_download(download)
    assert (target / "a.txt").read_text(encoding="utf-8") == "a1"       # nic napůl
    assert len(bob.pending_downloads()) == 1                            # zkusí se znovu


def test_database_version_1_is_migrated(space, tmp_path):
    import sqlite3

    from spm.sharing import SCHEMA_VERSION, ShareDB, db_path
    source = tmp_path / "zdroj.ini"
    write(source, "v1")
    app, mgr = manager(tmp_path, "alice")
    space_id = app.add_share_space("Šablony", str(space))
    mgr.create_item(space_id, source, FILE, "X", "")
    conn = sqlite3.connect(str(db_path(space)))                          # vyrobit databázi verze 1
    with conn:
        conn.execute("ALTER TABLE items DROP COLUMN filter_mode")
        conn.execute("ALTER TABLE items DROP COLUMN filter_exts")
        conn.execute("UPDATE meta SET value = '1' WHERE key = 'schema_version'")
    conn.close()
    (item,) = mgr.list_items(space_id)
    assert item.filter_mode == "all" and item.filter_exts == ""
    with ShareDB.for_space(space) as db:
        assert db.conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] \
            == str(SCHEMA_VERSION)


# --- sledování cesty vydavatele (např. nová verze Cimatronu) -----------------------------------

def _versioned(tmp_path, version: str, text: str = "v1") -> Path:
    path = tmp_path / "ProgramData" / "Cimatron" / version / "Data" / "Resource" / "BOM_Template.csv"
    write(path, text)
    return path


def _follow_setup(space, tmp_path):
    """Alice zveřejňuje z 2026.0, Bob odebírá na stejné cestě (sleduje vydavatele)."""
    old = _versioned(tmp_path, "2026.0")
    alice_app, alice = manager(tmp_path, "alice")
    space_id = alice_app.add_share_space("Šablony", str(space))
    item_id = alice.create_item(space_id, old, FILE, "BOM", "")
    old.unlink()                        # testy běží na jednom disku – Bob si soubor stáhne sám
    bob_app, bob = manager(tmp_path, "bob")
    bob_space = bob_app.add_share_space("Šablony", str(space))
    bob.subscribe(bob_space, item_id, old)
    return old, (alice_app, alice, space_id), (bob_app, bob, bob_space), item_id


def test_subscriber_follows_publisher_move(space, tmp_path):
    old, (_a_app, alice, space_id), (bob_app, bob, bob_space), item_id = _follow_setup(space, tmp_path)
    link = bob_app.template_link(bob_space, item_id, DOWNLOAD)
    assert link["follow"] is True and link["hint"] == str(old)
    assert bob.pending_downloads() == []

    new = _versioned(tmp_path, "2027.0")                                # nová verze nainstalovaná
    alice.edit_item(space_id, item_id, "BOM", "", new)                  # vydavatel přepnul zdroj
    new.unlink()                                                        # (jeden disk – viz výše)

    (pending,) = bob.pending_downloads()
    assert pending.new_path == str(new) and pending.local_path == str(old)
    bob.apply_download(pending)
    link = bob_app.template_link(bob_space, item_id, DOWNLOAD)
    assert link["local_path"] == str(new) and link["follow"] is True and link["hint"] == str(new)
    assert old.is_file()                                                # stará cesta zůstane
    assert bob.pending_downloads() == []


def test_move_waits_until_new_location_exists(space, tmp_path):
    old, (_a_app, alice, space_id), (bob_app, bob, bob_space), item_id = _follow_setup(space, tmp_path)
    new = tmp_path / "ProgramData" / "Cimatron" / "2027.0" / "Data" / "Resource" / "BOM_Template.csv"
    with alice._write(space) as db:                                    # u vydavatele už je 2027
        db.set_source_hint(item_id, str(new))

    assert bob.pending_downloads() == []                                # Bob 2027 ještě nemá
    new.parent.mkdir(parents=True)                                      # nainstaloval
    (pending,) = bob.pending_downloads()
    assert pending.new_path == str(new)


def test_new_revision_before_move_is_ready_goes_to_old_path(space, tmp_path):
    old, (_a_app, alice, space_id), (_b_app, bob, _b_space), item_id = _follow_setup(space, tmp_path)
    write(old, "v2")
    (upload,), _ = alice.pending_uploads()
    alice.commit_revision(upload, "")
    with alice._write(space) as db:
        db.set_source_hint(item_id, str(tmp_path / "nikde" / "BOM_Template.csv"))
    (pending,) = bob.pending_downloads()
    assert pending.new_path == ""                                       # normální aktualizace


def test_different_path_or_disabled_follow_does_not_move(space, tmp_path):
    old, (_a_app, alice, space_id), (bob_app, bob, bob_space), item_id = _follow_setup(space, tmp_path)
    carol_app, carol = manager(tmp_path, "carol")
    carol_space = carol_app.add_share_space("Šablony", str(space))
    carol.subscribe(carol_space, item_id, tmp_path / "carol" / "BOM_Template.csv")
    assert carol_app.template_link(carol_space, item_id, DOWNLOAD)["follow"] is False
    bob.edit_item(bob_space, item_id, "BOM", "", old, follow=False)     # Bob sledování vypnul
    assert bob_app.template_link(bob_space, item_id, DOWNLOAD)["follow"] is False

    new = _versioned(tmp_path, "2027.0")
    alice.edit_item(space_id, item_id, "BOM", "", new)
    assert bob.pending_downloads() == [] and carol.pending_downloads() == []


def test_follow_cannot_be_enabled_on_other_path(space, tmp_path):
    _old, _alice, (bob_app, bob, bob_space), item_id = _follow_setup(space, tmp_path)
    other = tmp_path / "bob" / "BOM_Template.csv"
    bob.edit_item(bob_space, item_id, "BOM", "", other, follow=True)
    assert bob_app.template_link(bob_space, item_id, DOWNLOAD)["follow"] is False


def test_subscription_from_older_version_gets_follow_default(space, tmp_path):
    """Odběr založený starší verzí SPM (bez follow/hint) sleduje, má-li stejnou cestu; kontrola
    (i na pozadí) nastavení nemění, zapíše ho až save_follow_defaults."""
    old, (_a_app, alice, space_id), (bob_app, bob, bob_space), item_id = _follow_setup(space, tmp_path)
    link = bob_app.template_link(bob_space, item_id, DOWNLOAD)
    del link["follow"], link["hint"]

    assert bob.pending_downloads() == []
    assert "follow" not in bob_app.template_link(bob_space, item_id, DOWNLOAD)
    bob.save_follow_defaults()
    link = bob_app.template_link(bob_space, item_id, DOWNLOAD)
    assert link["follow"] is True and link["hint"] == str(old)

    alice.edit_item(space_id, item_id, "BOM", "", _versioned(tmp_path, "2027.0"))
    (pending,) = bob.pending_downloads()
    assert pending.new_path


def test_adopt_upload_can_keep_reference_path(space, tmp_path):
    old, _alice, _bob, item_id = _follow_setup(space, tmp_path)
    carol_app, carol = manager(tmp_path, "carol")
    carol_space = carol_app.add_share_space("Šablony", str(space))
    carol_source = tmp_path / "carol" / "BOM_Template.csv"
    write(carol_source, "v1")
    carol.adopt_upload(carol_space, item_id, carol_source, update_hint=False)
    assert carol.list_items(carol_space)[0].source_hint == str(old)


def test_edit_while_waiting_for_move_keeps_following(space, tmp_path):
    old, (_a_app, alice, space_id), (bob_app, bob, bob_space), item_id = _follow_setup(space, tmp_path)
    new = tmp_path / "ProgramData" / "Cimatron" / "2027.0" / "Data" / "Resource" / "BOM_Template.csv"
    with alice._write(space) as db:
        db.set_source_hint(item_id, str(new))
    bob.edit_item(bob_space, item_id, "BOM nový", "", old, follow=True)    # přejmenování
    link = bob_app.template_link(bob_space, item_id, DOWNLOAD)
    assert link["follow"] is True and link["hint"] == str(old)
    new.parent.mkdir(parents=True)
    (pending,) = bob.pending_downloads()
    assert pending.new_path == str(new)


def test_failed_move_tells_how_to_stop_it(space, tmp_path):
    _old, (_a_app, alice, space_id), (_b_app, bob, _b_space), item_id = _follow_setup(space, tmp_path)
    new = tmp_path / "ProgramData" / "Cimatron" / "2027.0" / "BOM_Template.csv"
    new.mkdir(parents=True)                                             # u Boba je tam složka
    with alice._write(space) as db:
        db.set_source_hint(item_id, str(new))
    (pending,) = bob.pending_downloads()
    with pytest.raises(ShareError, match="Sledovat cestu vydavatele"):
        bob.apply_download(pending)
