"""Sdílené šablony v hlavním okně: nabídka nahrání revize, upozornění na chybějící zdroj,
tlačítko s aktualizacemi odebíraných šablon (viz spm/sharing.py, spm/gui/sharing_dialog.py)."""
import os
from pathlib import Path

import pytest


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def finish_checks(w) -> None:
    """Kontrola sdílení běží na pozadí – počkat na ni (i na navazující) a doručit výsledky."""
    from PySide6.QtWidgets import QApplication
    for _ in range(3):
        w._sharing_check.wait(5)
        QApplication.processEvents()


@pytest.fixture
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(qapp, tmp_path, monkeypatch):
    from spm import config
    monkeypatch.setattr(config, "APP_DIR", tmp_path / "app")
    from spm.config import AppSettings, Settings
    from spm.gui.main_window import MainWindow
    # bez úvodních kroků (výzva k nastavení, kontroly při startu) – testy zpracovávají události
    monkeypatch.setattr(MainWindow, "_startup", lambda self: None)
    app = AppSettings.from_settings(Settings(local_root=str(tmp_path / "local")), name="W")
    w = MainWindow(app)
    yield w, tmp_path
    if w._name_check:
        w._name_check.wait()
    w.close()
    qapp.processEvents()


def test_offers_revision_comment_for_changed_own_item(window, monkeypatch):
    from PySide6.QtWidgets import QInputDialog

    from spm.sharing import FILE
    w, tmp_path = window
    source = tmp_path / "zdroj.ini"
    write(source, "v1")
    space_id = w.app_settings.add_share_space("Šablony", str(tmp_path / "sdileni"))
    item_id = w.sharing.create_item(space_id, source, FILE, "X", "")
    write(source, "v2")

    monkeypatch.setattr(QInputDialog, "getMultiLineText", lambda *a, **k: ("oprava", True))
    uploads, missing = w.sharing.pending_uploads()
    w._on_sharing_checked((uploads, missing, []))
    (latest, *_rest) = w.sharing.revisions(space_id, item_id)
    assert latest.number == 2 and latest.comment == "oprava"


def test_cancelling_comment_keeps_change_pending_for_next_check(window, monkeypatch):
    from PySide6.QtWidgets import QInputDialog

    from spm.sharing import FILE
    w, tmp_path = window
    source = tmp_path / "zdroj.ini"
    write(source, "v1")
    space_id = w.app_settings.add_share_space("Šablony", str(tmp_path / "sdileni"))
    item_id = w.sharing.create_item(space_id, source, FILE, "X", "")
    write(source, "v2")

    monkeypatch.setattr(QInputDialog, "getMultiLineText", lambda *a, **k: ("", False))
    uploads, missing = w.sharing.pending_uploads()
    w._on_sharing_checked((uploads, missing, []))
    assert w.sharing.list_items(space_id)[0].current_revision == 1   # Storno – nenahráno
    found, _ = w.sharing.pending_uploads()
    assert len(found) == 1 and found[0].item_id == item_id            # zkusí se příště znovu


def test_missing_source_shows_warning(window, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from spm.sharing import FILE
    w, tmp_path = window
    source = tmp_path / "zdroj.ini"
    write(source, "v1")
    space_id = w.app_settings.add_share_space("Šablony", str(tmp_path / "sdileni"))
    w.sharing.create_item(space_id, source, FILE, "Sablona X", "")
    source.unlink()

    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: shown.append(a[2]))
    uploads, missing = w.sharing.pending_uploads()
    w._on_sharing_checked((uploads, missing, []))
    assert shown and "Sablona X" in shown[0]


def test_download_button_shows_and_applies_update(window, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from spm.config import AppSettings, Settings
    from spm.sharing import FILE, ShareManager
    w, tmp_path = window
    space = tmp_path / "sdileni"
    owner_app = AppSettings.from_settings(Settings(local_root=str(tmp_path / "owner")), name="W")
    owner = ShareManager(owner_app, user="alice", pc="PC-alice")
    source = tmp_path / "zdroj.ini"
    write(source, "v1")
    owner_space_id = owner_app.add_share_space("Šablony", str(space))
    item_id = owner.create_item(owner_space_id, source, FILE, "Sablona", "")

    my_space_id = w.app_settings.add_share_space("Šablony", str(space))
    target = tmp_path / "muj_disk" / "x.ini"
    w.sharing.subscribe(my_space_id, item_id, target)
    assert w.btn_share_update.isHidden()

    write(source, "v2")
    found, _ = owner.pending_uploads()
    owner.commit_revision(found[0], "verze 2")

    downloads = w.sharing.pending_downloads()
    w._on_sharing_checked(([], [], downloads))
    assert not w.btn_share_update.isHidden() and "1" in w.btn_share_update.text()
    assert "Sablona" in w.btn_share_update.toolTip()

    monkeypatch.setattr(QMessageBox, "exec", lambda self: 0)
    monkeypatch.setattr(QMessageBox, "clickedButton",
                        lambda self: next(b for b in self.buttons() if b.text() == "Aktualizovat"))
    w.show_share_updates()
    assert target.read_text(encoding="utf-8") == "v2"
    assert w.btn_share_update.isHidden()


def test_publisher_move_is_offered_and_applied(window, monkeypatch):
    """Vydavatel přepnul zdroj na novou verzi programu – odběr na stejné cestě se přesune."""
    from PySide6.QtWidgets import QMessageBox

    from spm.config import AppSettings, Settings
    from spm.sharing import DOWNLOAD, FILE, ShareManager
    w, tmp_path = window
    space = tmp_path / "sdileni"
    owner_app = AppSettings.from_settings(Settings(local_root=str(tmp_path / "owner")), name="W")
    owner = ShareManager(owner_app, user="alice", pc="PC-alice")
    old = tmp_path / "Cimatron" / "2026.0" / "BOM.csv"
    write(old, "v1")
    owner_space_id = owner_app.add_share_space("Šablony", str(space))
    item_id = owner.create_item(owner_space_id, old, FILE, "BOM", "")
    old.unlink()                        # test běží na jednom disku – odběratel si soubor stáhne sám
    my_space_id = w.app_settings.add_share_space("Šablony", str(space))
    w.sharing.subscribe(my_space_id, item_id, old)
    new = tmp_path / "Cimatron" / "2027.0" / "BOM.csv"
    write(new, "v1")
    owner.edit_item(owner_space_id, item_id, "BOM", "", new)
    new.unlink()

    w._on_sharing_checked(([], [], w.sharing.pending_downloads()))
    assert not w.btn_share_update.isHidden()
    texts = []
    monkeypatch.setattr(QMessageBox, "exec", lambda self: texts.append(self.text()) or 0)
    monkeypatch.setattr(QMessageBox, "clickedButton",
                        lambda self: next(b for b in self.buttons() if b.text() == "Aktualizovat"))
    w.show_share_updates()
    assert "přesunul" in texts[0] and str(new) in texts[0] and "Koše" in texts[0]
    assert w.app_settings.template_link(my_space_id, item_id, DOWNLOAD)["local_path"] == str(new)
    assert old.is_file() and w.btn_share_update.isHidden()


def test_remind_later_keeps_update_pending(window, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from spm.config import AppSettings, Settings
    from spm.sharing import FILE, ShareManager
    w, tmp_path = window
    space = tmp_path / "sdileni"
    owner_app = AppSettings.from_settings(Settings(local_root=str(tmp_path / "owner")), name="W")
    owner = ShareManager(owner_app, user="alice", pc="PC-alice")
    source = tmp_path / "zdroj.ini"
    write(source, "v1")
    owner_space_id = owner_app.add_share_space("Šablony", str(space))
    item_id = owner.create_item(owner_space_id, source, FILE, "Sablona", "")
    my_space_id = w.app_settings.add_share_space("Šablony", str(space))
    target = tmp_path / "muj_disk" / "x.ini"
    w.sharing.subscribe(my_space_id, item_id, target)
    write(source, "v2")
    found, _ = owner.pending_uploads()
    owner.commit_revision(found[0], "verze 2")

    w._on_sharing_checked(([], [], w.sharing.pending_downloads()))
    monkeypatch.setattr(QMessageBox, "exec", lambda self: 0)
    monkeypatch.setattr(QMessageBox, "clickedButton",
                        lambda self: next(b for b in self.buttons() if b.text() == "Připomenout později"))
    w.show_share_updates()
    assert target.read_text(encoding="utf-8") == "v1"                # nestaženo
    assert not w.btn_share_update.isHidden()                          # tlačítko zůstává


def test_open_sharing_offers_new_revision_before_dialog(window, monkeypatch):
    """Změněná vlastní šablona se nabídne k nahrání při otevření okna (ne až po zavření)."""
    from PySide6.QtWidgets import QInputDialog

    from spm.gui.sharing_dialog import SharingDialog
    from spm.sharing import FILE
    w, tmp_path = window
    source = tmp_path / "zdroj.ini"
    write(source, "v1")
    space_id = w.app_settings.add_share_space("Šablony", str(tmp_path / "sdileni"))
    item_id = w.sharing.create_item(space_id, source, FILE, "X", "")
    write(source, "v2")

    order = []
    monkeypatch.setattr(QInputDialog, "getMultiLineText",
                        lambda *a, **k: order.append("komentář") or ("oprava", True))
    monkeypatch.setattr(SharingDialog, "exec", lambda self: order.append("okno") or 0)
    w.open_sharing()
    finish_checks(w)
    assert order == ["komentář", "okno"]
    assert w.sharing.revisions(space_id, item_id)[0].number == 2


def test_open_sharing_offers_download_before_dialog(window, monkeypatch):
    """Novější revize odebírané šablony se nabídne ke stažení při otevření okna."""
    from PySide6.QtWidgets import QMessageBox

    from spm.config import AppSettings, Settings
    from spm.gui.sharing_dialog import SharingDialog
    from spm.sharing import FILE, ShareManager
    w, tmp_path = window
    space = tmp_path / "sdileni"
    owner_app = AppSettings.from_settings(Settings(local_root=str(tmp_path / "owner")), name="W")
    owner = ShareManager(owner_app, user="alice", pc="PC-alice")
    source = tmp_path / "zdroj.ini"
    write(source, "v1")
    item_id = owner.create_item(owner_app.add_share_space("Šablony", str(space)), source, FILE, "Sablona", "")
    target = tmp_path / "muj_disk" / "x.ini"
    w.sharing.subscribe(w.app_settings.add_share_space("Šablony", str(space)), item_id, target)
    write(source, "v2")
    found, _ = owner.pending_uploads()
    owner.commit_revision(found[0], "verze 2")

    order = []
    monkeypatch.setattr(QMessageBox, "exec", lambda self: order.append("nabídka") or 0)
    monkeypatch.setattr(QMessageBox, "clickedButton",
                        lambda self: next(b for b in self.buttons() if b.text() == "Aktualizovat"))
    monkeypatch.setattr(SharingDialog, "exec", lambda self: order.append("okno") or 0)
    w.open_sharing()
    finish_checks(w)
    assert order == ["nabídka", "okno"]
    assert target.read_text(encoding="utf-8") == "v2"
    assert w.btn_share_update.isHidden()


def test_background_check_result_dropped_after_cancel(qapp):
    """Výsledek kontroly na pozadí, která běžela při otevření okna, se zahodí – jinak by se
    tatáž revize nabídla k nahrání podruhé."""
    import threading

    from spm.gui.main_window import SharingCheck
    release = threading.Event()

    class SlowManager:
        def pending_uploads(self):
            release.wait(5)
            return [], []

        def pending_downloads(self):
            return []

    check = SharingCheck(None)
    got = []
    check.done.connect(lambda *a: got.append(a))
    check.start(SlowManager())
    check.cancel()
    release.set()
    check.wait(5)
    qapp.processEvents()
    assert got == []


def test_stale_result_already_queued_is_dropped_in_slot(window, monkeypatch):
    """Výsledek odeslaný těsně před začátkem jiné kontroly (už ve frontě událostí) se zahodí."""
    w, _tmp = window
    offered = []
    monkeypatch.setattr(w, "_on_sharing_checked", lambda result: offered.append(result))
    stale = w._sharing_check.generation
    w._sharing_check.cancel()
    w._on_sharing_check_done(stale, "full", ([], [], []))
    assert offered == []


def test_open_sharing_opens_window_even_if_check_fails(window, monkeypatch):
    """Databáze prostoru z jiné verze (nebo chyba sqlite) nesmí zablokovat otevření okna."""
    from spm.gui.sharing_dialog import SharingDialog
    from spm.sharing import DbVersionError
    w, _tmp = window

    def fail():
        raise DbVersionError("jiná verze")
    monkeypatch.setattr(w.sharing, "pending_uploads", fail)
    opened = []
    monkeypatch.setattr(SharingDialog, "exec", lambda self: opened.append(True) or 0)
    w.open_sharing()
    finish_checks(w)
    assert opened == [True]
    assert not w._sharing_opening
