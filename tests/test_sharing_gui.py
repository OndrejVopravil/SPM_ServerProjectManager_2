"""Okno Sdílené šablony (spm/gui/sharing_dialog.py)."""
import os
from pathlib import Path

import pytest


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def setup(qapp, tmp_path):
    from spm.config import AppSettings, Settings
    from spm.sharing import ShareManager
    app = AppSettings.from_settings(Settings(local_root=str(tmp_path / "local")), name="W")
    mgr = ShareManager(app, user="alice", pc="PC-alice")
    return app, mgr, tmp_path


def test_dialog_lists_spaces_items_and_details(setup):
    from spm.gui.sharing_dialog import SharingDialog
    app, mgr, tmp_path = setup
    source = tmp_path / "zdroj.ini"
    write(source, "obsah")
    space_id = app.add_share_space("Šablony", str(tmp_path / "sdileni"))
    item_id = mgr.create_item(space_id, source, "file", "Nastaveni", "popis šablony")

    dlg = SharingDialog(mgr)
    try:
        assert dlg.spaces.count() == 1 and dlg.spaces.item(0).text() == "Šablony"
        assert dlg.items.count() == 1
        assert dlg.items.item(0).text() == "Nastaveni – moje (vydavatel)"
        assert "Nastaveni" in dlg.detail_title.text() and "popis šablony" in dlg.detail_title.text()
        assert dlg.revisions.rowCount() == 1
        assert dlg.revisions.item(0, 2).text() == "alice"
        assert dlg.subscribers.rowCount() == 1
        assert dlg.subscribers.item(0, 1).text() == "Zveřejňuje"
        assert dlg.btn_subscribe.isEnabled() is False            # už jsem vlastník
        assert dlg.btn_unsubscribe.isEnabled() is False
        assert dlg.btn_open.isEnabled() is True
    finally:
        dlg.deleteLater()


def test_add_space_rejects_conflicting_root(setup, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    from spm.gui.sharing_dialog import SharingDialog
    app, mgr, tmp_path = setup
    collab = tmp_path / "O"
    collab.mkdir()
    app.workspace(app.active)["server_root"] = str(collab)  # přímo do záložky (ne jen do view)
    dlg = SharingDialog(mgr)
    try:
        monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **k: str(collab / "pod"))
        shown = []
        monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: shown.append(a[2]))
        dlg.add_space()
        assert shown and "síťové" in shown[0]
        assert dlg.spaces.count() == 0
    finally:
        dlg.deleteLater()


def test_subscribe_and_unsubscribe_through_dialog(setup, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from spm.config import AppSettings, Settings
    from spm.gui.sharing_dialog import SharingDialog, SubscribeDialog
    from spm.sharing import DOWNLOAD, ShareManager
    app, mgr, tmp_path = setup
    source = tmp_path / "zdroj.ini"
    write(source, "obsah")
    space = tmp_path / "sdileni"
    space_id = app.add_share_space("Šablony", str(space))
    mgr.create_item(space_id, source, "file", "Nastaveni", "")

    bob_app = AppSettings.from_settings(Settings(local_root=str(tmp_path / "local_bob")), name="W")
    bob_space_id = bob_app.add_share_space("Šablony", str(space))
    bob_mgr = ShareManager(bob_app, user="bob", pc="PC-bob")
    dlg = SharingDialog(bob_mgr)
    try:
        target = tmp_path / "bob_disk" / "nastaveni.ini"
        monkeypatch.setattr(SubscribeDialog, "exec", lambda self: 1)   # Accepted bez zobrazení
        monkeypatch.setattr(SubscribeDialog, "local_path", lambda self: str(target))
        dlg.subscribe_item()
        assert target.read_text(encoding="utf-8") == "obsah"
        assert dlg.btn_subscribe.isEnabled() is False
        assert dlg.btn_unsubscribe.isEnabled() is True

        monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
        dlg.unsubscribe_item()
        assert bob_app.template_link(bob_space_id, mgr.list_items(space_id)[0].item_id, DOWNLOAD) is None
        assert dlg.btn_subscribe.isEnabled() is True
    finally:
        dlg.deleteLater()
