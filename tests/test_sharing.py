"""Sdílené šablony (spm/sharing.py): zveřejnění, odběr, kontrola změn a aktualizací."""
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
