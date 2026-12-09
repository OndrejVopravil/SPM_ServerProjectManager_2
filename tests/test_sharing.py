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


def test_edit_reference_path_without_own_role(space, tmp_path):
    """Referenční cestu (návrh pro nové odběratele) lze změnit i bez vlastní role u položky."""
    source = tmp_path / "zdroj.ini"
    write(source, "v1")
    alice_app, alice = manager(tmp_path, "alice")
    item_id = alice.create_item(alice_app.add_share_space("Šablony", str(space)), source, FILE, "X", "")
    carol_app, carol = manager(tmp_path, "carol")
    carol_space = carol_app.add_share_space("Šablony", str(space))

    carol.edit_item(carol_space, item_id, "X", "", source_hint="  D:/Sablony/x.ini ")

    assert carol.list_items(carol_space)[0].source_hint == "D:/Sablony/x.ini"
    assert carol_app.template_links == []                               # žádná role nevznikla
    carol.edit_item(carol_space, item_id, "X", "")                      # None = referenční beze změny
    assert carol.list_items(carol_space)[0].source_hint == "D:/Sablony/x.ini"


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
    with pytest.raises(TargetExistsError):
        bob.subscribe(bob_space, item_id, target)
    assert (target / "cizi.txt").exists() and bob_app.template_link(bob_space, item_id, DOWNLOAD) is None
    empty = tmp_path / "prazdna"
    empty.mkdir()
    bob.subscribe(bob_space, item_id, empty)                            # prázdná složka – bez dotazu
    assert (empty / "a.txt").exists()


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
