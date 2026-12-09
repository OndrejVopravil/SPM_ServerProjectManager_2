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


def test_edit_item_through_dialog(setup, monkeypatch):
    from spm.gui.sharing_dialog import EditItemDialog, SharingDialog
    from spm.sharing import UPLOAD
    app, mgr, tmp_path = setup
    source = tmp_path / "zdroj.ini"
    write(source, "obsah")
    space_id = app.add_share_space("Šablony", str(tmp_path / "sdileni"))
    item_id = mgr.create_item(space_id, source, "file", "Nastaveni", "")
    moved = tmp_path / "jinde" / "zdroj.ini"
    write(moved, "obsah")

    dlg = SharingDialog(mgr)
    try:
        assert dlg.btn_edit_item.isEnabled()
        item = mgr.list_items(space_id)[0]
        form = EditItemDialog(item, app.template_link(space_id, item_id, UPLOAD))
        assert form.name.text() == "Nastaveni" and form.local_path() == str(source)  # předvyplněno
        assert "nahrává" in form.findChildren(type(dlg.detail_title))[-1].text()
        form.deleteLater()

        monkeypatch.setattr(EditItemDialog, "exec", lambda self: 1)
        monkeypatch.setattr(EditItemDialog, "values", lambda self: ("Nastavení CNC", "popis"))
        monkeypatch.setattr(EditItemDialog, "local_path", lambda self: str(moved))
        dlg.edit_item()
        assert dlg.items.item(0).text() == "Nastavení CNC – moje (vydavatel)"
        assert "popis" in dlg.detail_title.text()
        assert app.template_link(space_id, item_id, UPLOAD)["local_path"] == str(moved)
    finally:
        dlg.deleteLater()


def test_edit_dialog_fields_by_role(setup):
    """Bez role: referenční cesta, bez místní; odběr: obojí; zveřejňování: jen zdroj."""
    from spm.gui.sharing_dialog import EditItemDialog
    from spm.sharing import DOWNLOAD, UPLOAD, ShareItem
    item = ShareItem("i1", "X", "", "file", "alice", "PC", "", 1, "D:/Sablony/x.ini")
    dialogs = []
    try:
        none = EditItemDialog(item, None)
        dialogs.append(none)
        assert none.hint.text() == "D:/Sablony/x.ini" and none.local_path() is None
        down = EditItemDialog(item, {"role": DOWNLOAD, "local_path": "C:/moje/x.ini"})
        dialogs.append(down)
        assert down.hint.text() == "D:/Sablony/x.ini" and down.local_path() == "C:/moje/x.ini"
        up = EditItemDialog(item, {"role": UPLOAD, "local_path": "C:/zdroj/x.ini"})
        dialogs.append(up)
        assert up.hint is None and up.source_hint() is None and up.local_path() == "C:/zdroj/x.ini"
    finally:
        for d in dialogs:
            d.deleteLater()


def test_adopt_through_dialog_asks_for_confirmation(setup, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    from spm.config import AppSettings, Settings
    from spm.gui.sharing_dialog import SharingDialog
    from spm.sharing import UPLOAD, ShareManager
    app, mgr, tmp_path = setup
    source = tmp_path / "zdroj.ini"
    write(source, "obsah")
    space = tmp_path / "sdileni"
    item_id = mgr.create_item(app.add_share_space("Šablony", str(space)), source, "file", "Nastaveni", "")
    bob_app = AppSettings.from_settings(Settings(local_root=str(tmp_path / "local_bob")), name="W")
    bob_space = bob_app.add_share_space("Šablony", str(space))
    bob_source = tmp_path / "bob" / "nastaveni.ini"
    write(bob_source, "obsah")
    dlg = SharingDialog(ShareManager(bob_app, user="bob", pc="PC-bob"))
    try:
        assert dlg.btn_adopt.isEnabled()
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(bob_source), ""))
        shown = []
        monkeypatch.setattr(QMessageBox, "exec", lambda self: shown.append(self.text()) or 0)
        monkeypatch.setattr(QMessageBox, "clickedButton",
                            lambda self: next(b for b in self.buttons() if b.text() == "Zrušit"))
        dlg.adopt_item()                                                # zrušeno – nic se nestane
        assert "Opravdu" in shown[0] and "alice" in shown[0]            # upozorní na dalšího vydavatele
        assert bob_app.template_link(bob_space, item_id, UPLOAD) is None

        monkeypatch.setattr(QMessageBox, "clickedButton",
                            lambda self: next(b for b in self.buttons() if b.text() == "Zveřejňovat odtud"))
        dlg.adopt_item()
        assert bob_app.template_link(bob_space, item_id, UPLOAD)["local_path"] == str(bob_source)
        assert dlg.items.item(0).text() == "Nastaveni – moje (vydavatel)"
        assert not dlg.btn_adopt.isEnabled()
    finally:
        dlg.deleteLater()


def test_edit_dialog_unchanged_reference_path_is_not_written(setup):
    from spm.gui.sharing_dialog import EditItemDialog
    from spm.sharing import ShareItem
    item = ShareItem("i1", "X", "", "file", "alice", "PC", "", 1, "D:/Sablony/x.ini")
    dlg = EditItemDialog(item, None)
    try:
        assert dlg.source_hint() is None                                # beze změny
        dlg.hint.setText("D:/Jinde/x.ini")
        assert dlg.source_hint() == "D:/Jinde/x.ini"
    finally:
        dlg.deleteLater()


def test_subscribe_dialog_appends_file_name_to_folder(setup, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from spm.gui.sharing_dialog import SubscribeDialog
    from spm.sharing import ShareItem
    _app, _mgr, tmp_path = setup
    folder = tmp_path / "Plocha"
    folder.mkdir()
    item = ShareItem("i1", "X", "", "file", "alice", "PC", "", 1, "D:/Sablony/test.txt")
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    dlg = SubscribeDialog(item)
    try:
        dlg.path.setText(str(folder))
        dlg._accept()
        assert dlg.result() != dlg.DialogCode.Accepted                 # nejdřív jen doplní název
        assert dlg.local_path() == str(folder / "test.txt")
        dlg._accept()
        assert dlg.result() == dlg.DialogCode.Accepted
    finally:
        dlg.deleteLater()


def test_new_folder_dialog_filter_preview_and_validation(setup, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from spm.gui.sharing_dialog import NewItemDialog
    from spm.sharing import FILTER_ALL, FILTER_INCLUDE
    _app, _mgr, tmp_path = setup
    source = tmp_path / "slozka"
    for name in ("a.pdf", "b.pdf", "c.ini", "d.txt", "desktop.ini"):
        write(source / name, "x")
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warnings.append(a[2]))
    dlg = NewItemDialog("Přidat složku", kind="folder", source=source)
    try:
        dlg.name.setText("X")
        assert dlg.filter_values() == (FILTER_ALL, "") and not dlg.filter_exts.isEnabled()
        assert "4 z 5" in dlg.filter_preview.text()                     # desktop.ini se nesdílí
        dlg.filter_mode.setCurrentIndex(dlg.filter_mode.findData(FILTER_INCLUDE))
        dlg.filter_exts.setText("pdf")
        assert "2 z 5" in dlg.filter_preview.text()
        dlg.filter_exts.setText("docx")
        dlg._accept()
        assert warnings and "žádný soubor" in warnings[-1]
        dlg.filter_exts.setText("Vykresy/*.pdf")
        dlg._accept()
        assert "Neplatná přípona" in warnings[-1]
        dlg.filter_exts.setText("*.pdf; ini")
        dlg._accept()
        assert dlg.result() == dlg.DialogCode.Accepted
        assert dlg.filter_values() == (FILTER_INCLUDE, "*.pdf; ini")
    finally:
        dlg.deleteLater()


def test_file_dialog_has_no_filter(setup):
    from spm.gui.sharing_dialog import NewItemDialog
    dlg = NewItemDialog("Přidat soubor", kind="file")
    try:
        assert dlg.filter_mode is None and dlg.filter_values() == ("all", "")
    finally:
        dlg.deleteLater()


def test_filter_change_through_dialog_asks_first(setup, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from spm.gui.sharing_dialog import EditItemDialog, SharingDialog
    from spm.sharing import FILTER_INCLUDE
    app, mgr, tmp_path = setup
    source = tmp_path / "slozka"
    write(source / "a.pdf", "x")
    write(source / "b.ini", "x")
    space_id = app.add_share_space("Šablony", str(tmp_path / "sdileni"))
    mgr.create_item(space_id, source, "folder", "Vykresy", "")
    dlg = SharingDialog(mgr)
    try:
        assert "Soubory: všechny" in dlg.detail_title.text()
        monkeypatch.setattr(EditItemDialog, "exec", lambda self: 1)
        monkeypatch.setattr(EditItemDialog, "filter_values", lambda self: (FILTER_INCLUDE, "pdf"))
        asked = []
        answer = [QMessageBox.StandardButton.No]
        monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or answer[0])
        dlg.edit_item()                                                 # Ne – filtr beze změny
        assert asked and "jen *.pdf" in asked[0]
        assert mgr.list_items(space_id)[0].filter_mode == "all"
        answer[0] = QMessageBox.StandardButton.Yes
        dlg.edit_item()
        item = mgr.list_items(space_id)[0]
        assert (item.filter_mode, item.filter_exts) == (FILTER_INCLUDE, "pdf")
        assert "Soubory: jen *.pdf" in dlg.detail_title.text()
        asked.clear()
        dlg.edit_item()                                                 # stejný filtr – bez dotazu
        assert asked == []
    finally:
        dlg.deleteLater()
