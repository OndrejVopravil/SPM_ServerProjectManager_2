from PySide6.QtGui import QPalette
import os

import pytest
from conftest import settle_panel

from spm.config import Settings
from spm.gui.main_window import COL_STATE, COL_USERS
from spm.sync import ProjectManager, new_key


@pytest.fixture(scope="module")
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def pms(tmp_path):
    proj = tmp_path / "server" / "Forma"
    for f in ("sestava/sestava.elt", "sestava/elektrody/E01.elt", "sestava/elektrody/E02.elt",
              "dily/deska.elt"):
        (proj / f).parent.mkdir(parents=True, exist_ok=True)
        (proj / f).write_text(f)

    def pm(user):
        s = Settings(server_root=str(tmp_path / "server"), local_root=str(tmp_path / f"local_{user}"))
        return ProjectManager(s, user=user, pc="PC-" + user)

    return pm("alice"), pm("bob")


def find(tree, path):
    from spm.gui.check_tree import all_items
    for item in all_items(tree):
        names, parent = [item.text(0)], item.parent()
        while parent:
            names.insert(0, parent.text(0))
            parent = parent.parent()
        if "/".join(names) == path:
            return item
    raise KeyError(path)


def test_select_folder_and_uncheck_subfolder(app, pms):
    from PySide6.QtCore import Qt

    from spm.gui.file_select_dialog import FileSelectDialog

    alice, _ = pms
    dlg = FileSelectDialog("t", "", alice.file_entries("Forma"), "OK")
    find(dlg.tree, "sestava").setCheckState(0, Qt.CheckState.Checked)
    find(dlg.tree, "sestava/elektrody").setCheckState(0, Qt.CheckState.Unchecked)
    assert dlg.selected_paths() == ["sestava/sestava.elt"]
    assert find(dlg.tree, "sestava").checkState(0) == Qt.CheckState.PartiallyChecked


def test_files_held_by_others_cannot_be_selected(app, pms):
    from PySide6.QtCore import Qt

    from spm.gui.file_select_dialog import FileSelectDialog

    alice, bob = pms
    alice.activate("Forma", lock_paths=["sestava/sestava.elt"])
    dlg = FileSelectDialog("t", "", bob.file_entries("Forma"), "OK")
    dlg._set_all(Qt.CheckState.Checked)
    assert "sestava/sestava.elt" not in dlg.selected_paths()
    assert len(dlg.selected_paths()) == 3
    assert find(dlg.tree, "sestava/sestava.elt").text(1) == "alice (PC-alice)"


def test_upload_dialog_selection(app, pms):
    from PySide6.QtCore import Qt

    from spm.gui.upload_dialog import UploadDialog

    alice, _ = pms
    alice.activate("Forma", lock_paths=["sestava/sestava.elt"])
    local = alice.local_dir("Forma")
    (local / "sestava" / "elektrody" / "E03.elt").write_text("nova elektroda")
    (local / "sestava" / "elektrody" / "E04.elt").write_text("rozpracovana")
    plan = alice.plan_upload("Forma")

    dlg = UploadDialog(plan, end_session=False)
    ok = dlg.buttons.buttons()[0]
    assert not ok.isEnabled()                      # nic nevybráno
    find(dlg.tree_new, "sestava/elektrody/E03.elt").setCheckState(0, Qt.CheckState.Checked)
    assert dlg.selected_keys() == {new_key("sestava/elektrody/E03.elt")}
    # zaškrtnutí se přenese do záložky „Vše“
    assert find(dlg.tree_all, "sestava/elektrody/E03.elt").checkState(0) == Qt.CheckState.Checked
    assert not ok.isEnabled()                      # chybí komentář
    dlg.comment.setPlainText("E03")
    assert ok.isEnabled()

    deact = UploadDialog(plan, end_session=True)
    assert deact.selected_keys() is None           # deaktivace = vše
    assert not deact.tree_all.checkable


def test_upload_dialog_whole_folder_in_one_click(app, pms):
    from PySide6.QtCore import Qt

    from spm.gui.upload_dialog import UploadDialog

    alice, _ = pms
    alice.activate("Forma")  # zamkne vše
    local = alice.local_dir("Forma")
    (local / "sestava" / "elektrody" / "E01.elt").write_text("upravena")   # upravený
    (local / "sestava" / "elektrody" / "E02.elt").unlink()                  # smazaný
    (local / "sestava" / "elektrody" / "E03.elt").write_text("nova")       # nový
    (local / "dily" / "deska.elt").write_text("jina slozka")                # mimo složku
    plan = alice.plan_upload("Forma")
    dlg = UploadDialog(plan, end_session=False)
    ids = {bf.path: bf.file_id for bf in plan.missing + [m[0] for m in plan.modified]}
    # E02/E03 mají podobné názvy -> aplikace navrhne přejmenování; tady jde o smazání + nový
    dlg.combos[ids["sestava/elektrody/E02.elt"]].setCurrentIndex(0)

    find(dlg.tree_all, "sestava/elektrody").setCheckState(0, Qt.CheckState.Checked)
    assert dlg.selected_keys() == {ids["sestava/elektrody/E01.elt"], ids["sestava/elektrody/E02.elt"],
                                   new_key("sestava/elektrody/E03.elt")}
    assert find(dlg.tree_all, "sestava").checkState(0) == Qt.CheckState.PartiallyChecked

    dlg.comment.setPlainText("elektrody")
    res = alice.upload(plan, dlg.assignments(), dlg.comment_text(), dlg.selected_keys())
    assert (res.modified, res.deleted, res.added) == (1, 1, 1)


def test_project_panel_shows_locks_only_for_active_projects(app, pms, tmp_path, monkeypatch):
    from spm import config
    from spm.gui.main_window import MainWindow

    monkeypatch.setattr(config, "APP_DIR", tmp_path / "app")
    alice, bob = pms
    (tmp_path / "server" / "Volny").mkdir()
    alice.activate("Forma", lock_paths=["sestava/sestava.elt"])
    bob.activate("Forma", lock_paths=["dily/deska.elt"])

    w = MainWindow(bob.settings)
    w.pm = bob
    w.panel.pm = bob
    w.refresh()
    names = [p.name for p in w.projects]

    # strom se zobrazí i u volného projektu
    w.table.selectRow(names.index("Volny"))
    assert not w.panel.isHidden() and "Stav projektu Volny" in w.panel.title.text()
    settle_panel(w.panel)
    app.processEvents()
    assert "nikdo (projekt je volný)" in w.panel.summary.text()

    w.table.selectRow(names.index("Forma"))
    assert not w.panel.isHidden()
    settle_panel(w.panel)
    app.processEvents()
    owners = {e.path: (e.owner.user if e.owner else None, e.mine) for e in w.panel.entries}
    assert owners["sestava/sestava.elt"] == ("alice", False)
    assert owners["dily/deska.elt"] == ("bob", True)
    assert owners["sestava/elektrody/E01.elt"] == (None, False)
    assert "alice (PC-alice): <b>1</b>" in w.panel.summary.text()
    assert find(w.panel.tree, "sestava/sestava.elt").text(1) == "alice (PC-alice)"

    w.panel.only_locked.setChecked(True)
    assert sorted(i.data(0, 256 + 1) for i in w.panel.tree.leaf_items()) == ["dily/deska.elt", "sestava/sestava.elt"]
    w._name_check and w._name_check.wait()
    w.close()


def test_click_refreshes_row_without_full_refresh(app, pms, tmp_path, monkeypatch):
    from spm import config
    from spm.gui.main_window import MainWindow

    monkeypatch.setattr(config, "APP_DIR", tmp_path / "app")
    alice, bob = pms
    (tmp_path / "server" / "Volny").mkdir()
    w = MainWindow(bob.settings)
    w.pm = w.panel.pm = bob
    w.refresh(check_names=False)
    names = [p.name for p in w.projects]
    w.table.selectRow(names.index("Volny"))
    assert w.table.item(names.index("Forma"), COL_STATE).text() == "Volný"

    alice.activate("Forma", lock_paths=[])   # mezitím, bez obnovení seznamu
    w.table.selectRow(names.index("Forma"))  # klepnutí na projekt
    row = names.index("Forma")
    assert w.table.item(row, COL_STATE).text() == "Pracují jiní"
    assert w.table.item(row, COL_USERS).text() == "alice"
    assert not w.panel.isHidden()
    settle_panel(w.panel)
    w.close()


def test_f3_take_or_submit(app, pms, tmp_path, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QKeySequence

    from spm import config
    from spm.gui.main_window import MainWindow

    monkeypatch.setattr(config, "APP_DIR", tmp_path / "app")
    alice, bob = pms
    (tmp_path / "server" / "Moje").mkdir()
    bob.activate("Moje")
    w = MainWindow(bob.settings)
    w.pm = w.panel.pm = bob
    calls = []
    monkeypatch.setattr(w, "activate", lambda: calls.append("activate"))
    monkeypatch.setattr(w, "submit", lambda: calls.append("submit"))
    w.refresh(check_names=False)
    names = [p.name for p in w.projects]

    keys = {a.shortcut().toString() for a in w.actions() + w.findChildren(type(w.act_refresh))}
    assert {"F3", "F5"} <= keys

    w.table.selectRow(names.index("Forma"))   # volný -> převzít (aktivovat)
    w.toggle_work()
    w.table.selectRow(names.index("Moje"))    # pracuji na něm -> odevzdat
    w.toggle_work()
    w.table.clearSelection()                  # nic vybráno -> nic
    w.toggle_work()
    assert calls == ["activate", "submit"]
    w.panel._thread and settle_panel(w.panel)
    w.close()


def test_panel_double_click_opens_files_in_local_copy(app, pms, tmp_path, monkeypatch):
    from pathlib import Path

    from spm import config
    from spm.gui import project_panel
    from spm.gui.main_window import MainWindow

    monkeypatch.setattr(config, "APP_DIR", tmp_path / "app")
    opened = []
    monkeypatch.setattr(project_panel.os, "startfile", lambda p: opened.append(Path(p)), raising=False)
    alice, bob = pms
    alice.activate("Forma", lock_paths=["sestava/sestava.elt"])
    bob.activate("Forma", lock_paths=["dily/deska.elt"])
    w = MainWindow(bob.settings)
    w.pm = w.panel.pm = bob
    w.refresh(check_names=False)
    w.table.selectRow([p.name for p in w.projects].index("Forma"))
    settle_panel(w.panel)
    app.processEvents()

    for path in ("sestava/sestava.elt", "sestava/elektrody/E01.elt", "dily/deska.elt"):
        w.panel._on_double_click(find(w.panel.tree, path), 0)
    # otevřít jde vše, co je v místní kopii – i cizí (sestava) a volné (E01), jen pro čtení
    assert opened == [bob.local_dir("Forma") / p for p in
                      ("sestava/sestava.elt", "sestava/elektrody/E01.elt", "dily/deska.elt")]
    assert "Dvojklikem" in find(w.panel.tree, "dily/deska.elt").toolTip(0)
    assert "jen pro čtení" in find(w.panel.tree, "sestava/sestava.elt").toolTip(0)
    w.close()


def test_panel_context_actions_and_preselection(app, pms, tmp_path, monkeypatch):
    from spm import config
    from spm.gui.file_select_dialog import FileSelectDialog
    from spm.gui.main_window import MainWindow
    from spm.gui.upload_dialog import UploadDialog

    monkeypatch.setattr(config, "APP_DIR", tmp_path / "app")
    alice, bob = pms
    alice.activate("Forma", lock_paths=["sestava/sestava.elt"])
    bob.activate("Forma", lock_paths=["sestava/elektrody/E01.elt", "sestava/elektrody/E02.elt"])
    w = MainWindow(bob.settings)
    w.pm = w.panel.pm = bob
    w.refresh(check_names=False)
    w.table.selectRow([p.name for p in w.projects].index("Forma"))
    settle_panel(w.panel)
    app.processEvents()

    ca = w.panel.context_actions
    assert ca("sestava/elektrody/E01.elt") == {"activate": False, "open": True, "submit": True, "take": False, "publish": False, "delete": True, "rename": True, "copy_path": True, "new_folder": True, "release_mirror": False, "zip": True, "unzip": False, "history": True}
    assert ca("sestava/sestava.elt") == {"activate": False, "open": True, "submit": False, "take": False, "publish": False, "delete": False, "rename": False, "copy_path": False, "new_folder": True, "release_mirror": False, "zip": True, "unzip": False, "history": True}  # drží alice, jen pro čtení
    assert ca("dily/deska.elt") == {"activate": False, "open": True, "submit": False, "take": True, "publish": False, "delete": False, "rename": False, "copy_path": False, "new_folder": True, "release_mirror": False, "zip": True, "unzip": False, "history": True}  # volný, jen pro čtení
    assert ca("sestava/") == {"activate": False, "open": False, "submit": True, "take": False, "publish": False, "delete": True, "rename": False, "copy_path": False, "new_folder": True, "release_mirror": False, "zip": True, "unzip": False, "history": False}

    # menu panelu -> dialogy hlavního okna s předvýběrem
    got = []
    monkeypatch.setattr(w, "submit", lambda scope=None: got.append(("submit", scope)))
    monkeypatch.setattr(w, "take", lambda scope=None: got.append(("take", scope)))
    w.panel.submit_requested.disconnect()
    w.panel.take_requested.disconnect()
    w.panel.submit_requested.connect(w.submit)
    w.panel.take_requested.connect(w.take)
    w.panel.submit_requested.emit("sestava/elektrody/")
    w.panel.take_requested.emit("dily/")
    assert got == [("submit", "sestava/elektrody/"), ("take", "dily/")]

    # odevzdání: předvybrána změněná elektroda ve složce, ne soubor mimo ni
    local = bob.local_dir("Forma")
    (local / "sestava" / "elektrody" / "E01.elt").write_text("zmena")
    (local / "sestava" / "elektrody" / "E01_NC.nc").write_text("nc")
    (local / "jinde.txt").write_text("x")
    plan = bob.plan_upload("Forma")
    dlg = UploadDialog(plan, end_session=False, preselect="sestava/elektrody/")
    e01 = next(bf.file_id for bf, _ in plan.modified)
    e02 = next(bf.file_id for bf in plan.locked_unchanged)
    assert dlg.selected_keys() == {e01, e02, new_key("sestava/elektrody/E01_NC.nc")}

    # převzetí: předvybrány jen volné soubory ve složce
    sel = FileSelectDialog("t", "", bob.file_entries("Forma"), "OK", preselect="sestava/")
    assert sel.selected_paths() == []            # ve složce sestava nic volného není
    sel = FileSelectDialog("t", "", bob.file_entries("Forma"), "OK", preselect="dily/deska.elt")
    assert sel.selected_paths() == ["dily/deska.elt"]
    w.close()


def test_panel_colors_file_names_by_owner(app, pms, tmp_path, monkeypatch):
    from spm import config
    from spm.gui.main_window import MainWindow
    from spm.gui.project_panel import COLOR_MINE, COLOR_OTHER

    monkeypatch.setattr(config, "APP_DIR", tmp_path / "app")
    alice, bob = pms
    alice.activate("Forma", lock_paths=["sestava/sestava.elt"])
    bob.activate("Forma", lock_paths=["dily/deska.elt"])
    w = MainWindow(bob.settings)
    w.pm = w.panel.pm = bob
    w.refresh(check_names=False)
    w.table.selectRow([p.name for p in w.projects].index("Forma"))
    settle_panel(w.panel)
    app.processEvents()
    tree = w.panel.tree
    assert find(tree, "dily/deska.elt").foreground(0).color() == COLOR_MINE
    assert find(tree, "sestava/sestava.elt").foreground(0).color() == COLOR_OTHER
    free = find(tree, "sestava/elektrody/E01.elt").foreground(0)
    assert free.color() not in (COLOR_MINE, COLOR_OTHER)
    w.close()


def test_panel_shows_new_local_files(app, pms, tmp_path, monkeypatch):
    from pathlib import Path

    from spm import config
    from spm.gui import project_panel
    from spm.gui.main_window import MainWindow

    monkeypatch.setattr(config, "APP_DIR", tmp_path / "app")
    opened = []
    monkeypatch.setattr(project_panel.os, "startfile", lambda p: opened.append(Path(p)), raising=False)
    alice, bob = pms
    alice.activate("Forma", lock_paths=[])
    bob.activate("Forma", lock_paths=["dily/deska.elt"])
    local = bob.local_dir("Forma")
    (local / "sestava" / "elektrody" / "E03.elt").write_text("nova")
    (local / "nc" / "E01_NC.nc").parent.mkdir()
    (local / "nc" / "E01_NC.nc").write_text("nc")
    (alice.local_dir("Forma") / "cizi_novy.txt").write_text("alice")   # cizí místní – nevidím

    w = MainWindow(bob.settings)
    w.pm = w.panel.pm = bob
    w.refresh(check_names=False)
    w.table.selectRow([p.name for p in w.projects].index("Forma"))
    settle_panel(w.panel)
    app.processEvents()

    new = sorted(e.path for e in w.panel.entries if e.local_new)
    assert new == ["nc/E01_NC.nc", "sestava/elektrody/E03.elt"]
    item = find(w.panel.tree, "sestava/elektrody/E03.elt")
    assert item.text(1) == "nový – neodevzdaný"
    assert item.foreground(0).color() == w.panel.palette().color(QPalette.ColorRole.PlaceholderText)
    assert w.panel.context_actions("sestava/elektrody/E03.elt") == {"activate": False, "open": True, "submit": True, "take": False, "publish": False, "delete": True, "rename": True, "copy_path": True, "new_folder": True, "release_mirror": False, "zip": True, "unzip": False, "history": False}
    assert w.panel.context_actions("nc/") == {"activate": False, "open": False, "submit": True, "take": False, "publish": False, "delete": True, "rename": True, "copy_path": True, "new_folder": True, "release_mirror": False, "zip": True, "unzip": False, "history": False}  # jen moje nové soubory
    assert "nové neodevzdané: <b>2</b>" in w.panel.summary.text()

    w.panel._on_double_click(item, 0)
    assert opened == [local / "sestava" / "elektrody" / "E03.elt"]

    w.panel.only_locked.setChecked(True)   # nové soubory zůstanou vidět
    assert sorted(i.data(0, 256 + 1) for i in w.panel.tree.leaf_items()) == \
        ["dily/deska.elt", "nc/E01_NC.nc", "sestava/elektrody/E03.elt"]
    w.close()


def test_upload_dialog_announces_auto_deactivation(app, pms):
    from spm.gui.upload_dialog import UploadDialog

    alice, _ = pms
    alice.activate("Forma", lock_paths=["dily/deska.elt"])
    (alice.local_dir("Forma") / "dily" / "deska.elt").write_text("zmena")
    plan = alice.plan_upload("Forma")
    dlg = UploadDialog(plan, end_session=False)
    assert dlg.auto_info.isHidden()
    dlg._check_all(True)
    assert not dlg.auto_info.isHidden() and "deaktivuje" in dlg.auto_info.text()
    dlg._check_all(False)
    assert dlg.auto_info.isHidden()


def test_panel_delete_to_recycle_bin(app, pms, tmp_path, monkeypatch):
    import shutil

    from PySide6.QtWidgets import QMessageBox

    from spm import config, recycle
    from spm.gui.main_window import MainWindow

    monkeypatch.setattr(config, "APP_DIR", tmp_path / "app")
    kos = tmp_path / "kos"
    kos.mkdir()
    monkeypatch.setattr(recycle, "to_recycle_bin",
                        lambda paths: [shutil.move(str(p), str(kos / p.name)) for p in paths])
    questions = []
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: questions.append(a[2]) or QMessageBox.StandardButton.Yes)
    alice, bob = pms
    alice.activate("Forma", lock_paths=["sestava/sestava.elt"])
    bob.activate("Forma", lock_paths=["sestava/elektrody/E01.elt"])
    (bob.local_dir("Forma") / "sestava" / "elektrody" / "E09.elt").write_text("nova")
    w = MainWindow(bob.settings)
    w.pm = w.panel.pm = bob
    w.refresh(check_names=False)
    w.table.selectRow([p.name for p in w.projects].index("Forma"))
    settle_panel(w.panel)
    app.processEvents()

    assert sorted(w.panel.deletable("sestava/")) == ["sestava/elektrody/E01.elt", "sestava/elektrody/E09.elt"]
    w.panel._delete("sestava/")
    assert "2 dalších označených souborů nemáte zamčených" in questions[0]   # sestava.elt + E02
    assert sorted(p.name for p in kos.iterdir()) == ["E01.elt", "E09.elt"]
    settle_panel(w.panel)
    app.processEvents()

    e01 = next(e for e in w.panel.entries if e.path == "sestava/elektrody/E01.elt")
    assert e01.local_deleted
    with pytest.raises(KeyError):                                       # ve stromu není
        find(w.panel.tree, "sestava/elektrody/E01.elt")
    assert "smazané neodevzdané: <b>1</b>" in w.panel.summary.text()
    assert not any(e.path.endswith("E09.elt") for e in w.panel.entries)   # nový smazán úplně
    assert w.panel.context_actions("sestava/elektrody/E01.elt")["open"] is False
    assert w.panel.context_actions("sestava/elektrody/E01.elt")["delete"] is False
    w.close()


def test_activation_dialog_skip_option(app, pms):
    from spm.gui.file_select_dialog import FileSelectDialog

    alice, _ = pms
    entries = alice.file_entries("Forma")
    plain = FileSelectDialog("t", "", entries, "OK")                       # převzetí: bez volby
    assert plain.skip.isHidden() and not plain.skip_unlocked()
    off = FileSelectDialog("t", "", entries, "OK", skip_option=False)
    assert not off.skip.isHidden() and not off.skip_unlocked()
    assert "celý projekt" in off.count.text()
    on = FileSelectDialog("t", "", entries, "OK", skip_option=True)        # výchozí z nastavení
    assert on.skip_unlocked() and "stáhne se jen" in on.count.text()
    on.skip.setChecked(False)                                               # lze změnit v dialogu
    assert not on.skip_unlocked()


def test_panel_open_for_files_not_in_local_copy(app, pms, tmp_path, monkeypatch):
    """Nestažený soubor jde otevřít, pokud je volný (převezme se); cizí nestažený ne."""
    from spm import config
    from spm.gui.main_window import MainWindow

    monkeypatch.setattr(config, "APP_DIR", tmp_path / "app")
    _, bob = pms
    bob.activate("Forma", lock_paths=["dily/deska.elt"], only_locked=True)   # jen deska.elt
    w = MainWindow(bob.settings)
    w.pm = w.panel.pm = bob
    w.refresh(check_names=False)
    w.table.selectRow([p.name for p in w.projects].index("Forma"))
    settle_panel(w.panel)
    app.processEvents()
    assert w.panel.context_actions("dily/deska.elt")["open"] is True
    assert w.panel.context_actions("sestava/sestava.elt")["open"] is True    # nestaženo, převezme se
    w.panel.open_taking = None                                               # bez hlavního okna
    assert w.panel.context_actions("sestava/sestava.elt")["open"] is False   # jen otevřít – nejde
    assert find(w.panel.tree, "sestava/sestava.elt").toolTip(0) == ""
    w.close()


def test_panel_for_local_only_folder(app, pms, tmp_path, monkeypatch):
    from pathlib import Path

    from spm import config
    from spm.gui import project_panel
    from spm.gui.main_window import MainWindow
    from spm.gui.publish_dialog import PublishDialog

    monkeypatch.setattr(config, "APP_DIR", tmp_path / "app")
    opened = []
    monkeypatch.setattr(project_panel.os, "startfile", lambda p: opened.append(Path(p)), raising=False)
    _, bob = pms
    novy = bob.local_dir("NovaForma")
    (novy / "dily").mkdir(parents=True)
    (novy / "dily" / "deska.elt").write_text("d")
    (novy / "dily" / "kolik.elt").write_text("k")
    (novy / "poznamky.txt").write_text("p")
    w = MainWindow(bob.settings)
    w.pm = w.panel.pm = bob
    w.refresh(check_names=False)
    w.table.selectRow([p.name for p in w.projects].index("NovaForma"))
    assert not w.panel.isHidden() and "jen místně" in w.panel.title.text()
    settle_panel(w.panel)
    app.processEvents()
    assert sorted(e.path for e in w.panel.entries) == ["dily/deska.elt", "dily/kolik.elt", "poznamky.txt"]
    assert w.panel.context_actions("dily/") == {"activate": False, "open": False, "submit": False, "take": False,
                                                "publish": True, "delete": True, "rename": True, "copy_path": True,
                                                "new_folder": True, "release_mirror": False, "zip": True, "unzip": False, "history": False}
    assert w.panel.context_actions("poznamky.txt")["open"] is True
    w.panel._on_double_click(find(w.panel.tree, "poznamky.txt"), 0)
    assert opened == [novy / "poznamky.txt"]

    # Publikovat… nad složkou -> dialog s předvybranou složkou
    files = bob.local_files("NovaForma")
    dlg = PublishDialog("NovaForma", bob.server_dir("NovaForma"), novy, files, set(), preselect="dily/")
    assert sorted(dlg.selected_paths()) == ["dily/deska.elt", "dily/kolik.elt"]
    assert not dlg.buttons.buttons()[0].isEnabled()          # chybí komentář
    dlg.comment.setPlainText("dily")
    assert dlg.buttons.buttons()[0].isEnabled()
    bad = PublishDialog("NovaForma", bob.server_dir("NovaForma"), novy, files, {"poznamky.txt"})
    assert "poznamky.txt" not in bad.selected_paths()          # vadný název nejde vybrat
    w.close()


def test_refresh_when_app_becomes_active(app, pms, tmp_path, monkeypatch):
    from PySide6.QtCore import Qt

    from spm import config
    from spm.gui import main_window
    from spm.gui.main_window import MainWindow

    monkeypatch.setattr(config, "APP_DIR", tmp_path / "app")
    alice, bob = pms
    w = MainWindow(bob.settings)
    w.pm = w.panel.pm = bob
    w.refresh(check_names=False)
    calls = []
    real = w.refresh
    monkeypatch.setattr(w, "refresh", lambda **kw: (calls.append(kw), real(**kw)))

    active = Qt.ApplicationState.ApplicationActive
    w._on_app_state(active)
    assert calls == []                                   # před chvílí obnoveno – nic
    w._last_refresh -= main_window.FOCUS_REFRESH_MIN_GAP + 1
    alice.activate("Forma", lock_paths=[])               # mezitím v jiné aplikaci / jinde
    w._on_app_state(Qt.ApplicationState.ApplicationInactive)
    assert calls == []                                   # odchod z aplikace – nic
    w._on_app_state(active)
    assert calls == [{"silent": True, "check_names": False, "background": True,
                     "propagate": False}]
    w._bg_refresh.wait()                                 # seznam se načítá na pozadí
    app.processEvents()
    assert w.table.item([p.name for p in w.projects].index("Forma"), COL_USERS).text() == "alice"
    w._on_app_state(active)
    assert len([c for c in calls if c.get("background")]) == 1   # hned znovu – nic
    w.panel._thread and settle_panel(w.panel)
    w.close()


def test_panel_rename_with_f2(app, pms, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QInputDialog

    from spm import config
    from spm.gui.main_window import MainWindow

    monkeypatch.setattr(config, "APP_DIR", tmp_path / "app")
    _, bob = pms
    bob.activate("Forma", lock_paths=["dily/deska.elt"])
    w = MainWindow(bob.settings)
    w.pm = w.panel.pm = bob
    w.refresh(check_names=False)
    w.table.selectRow([p.name for p in w.projects].index("Forma"))
    settle_panel(w.panel)
    app.processEvents()
    assert w.panel.context_actions("dily/deska.elt")["rename"] is True
    assert w.panel.context_actions("sestava/sestava.elt")["rename"] is False   # volný – nejdřív převzít

    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("deska_pevna.elt", True))
    w.panel.tree.setCurrentItem(find(w.panel.tree, "dily/deska.elt"))
    w.panel.rename_selected()                                                  # = F2
    settle_panel(w.panel)
    app.processEvents()
    assert (bob.local_dir("Forma") / "dily" / "deska_pevna.elt").exists()
    item = find(w.panel.tree, "dily/deska_pevna.elt")
    assert item.text(1) == "přejmenován" and "Původně: dily/deska.elt" in item.toolTip(1)
    from spm.gui.project_panel import COLOR_MINE
    assert item.foreground(0).color() == COLOR_MINE                            # název zelený – držím ho
    assert item.foreground(1).color() != COLOR_MINE                            # stav šedě
    assert not any(e.path == "dily/deska.elt" for e in w.panel.entries)        # ne „smazán“
    keys = {a.shortcut().toString() for a in w.panel.tree.actions()}
    assert "F2" in keys
    w.close()


def test_panel_rename_folder_with_f2(app, pms, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QInputDialog, QMessageBox

    alice, bob = pms
    alice.activate("Forma", lock_paths=["sestava/elektrody/E01.elt"])  # E02 drží alice? ne – volný
    bob.activate("Forma", lock_paths=["sestava/sestava.elt", "sestava/elektrody/E02.elt", "dily/deska.elt"])
    w = _window(app, bob, tmp_path, monkeypatch)
    acts = w.panel.context_actions
    assert acts("dily/")["rename"] is True                       # vše uvnitř aktivované
    assert acts("sestava/")["rename"] is False                   # E01 drží alice
    assert acts("sestava/elektrody/")["rename"] is False
    write = (bob.local_dir("Forma") / "dily" / "novy.elt")
    write.write_text("novy")                                     # můj nový soubor – nevadí
    w.panel.reload()
    settle_panel(w.panel)
    assert acts("dily/")["rename"] is True

    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: shown.append(a[2]))
    answers = iter([("díly 2", True), ("dily2", True)])          # nejdřív nepovolené znaky
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: next(answers))
    w.panel.tree.setCurrentItem(find(w.panel.tree, "dily"))
    w.panel.rename_selected()                                    # = F2
    settle_panel(w.panel)
    app.processEvents()
    assert shown and "nepovolené znaky" in shown[0]
    local = bob.local_dir("Forma")
    assert (local / "dily2" / "deska.elt").exists() and not (local / "dily").exists()
    item = find(w.panel.tree, "dily2/deska.elt")
    from spm.gui.project_panel import COLOR_MINE
    assert item.text(1) == "cesta přejmenována" and item.foreground(0).color() == COLOR_MINE
    novy = find(w.panel.tree, "dily2/novy.elt")                  # nový (nedržený) zůstává šedý
    assert novy.foreground(0).color() != COLOR_MINE
    w.close()


def _window(app, pm, tmp_path, monkeypatch):
    from spm import config
    from spm.gui.main_window import MainWindow
    monkeypatch.setattr(config, "APP_DIR", tmp_path / "app")
    w = MainWindow(pm.settings)
    w.pm = w.panel.pm = pm
    w.refresh(check_names=False)
    w.table.selectRow([p.name for p in w.projects].index("Forma"))
    settle_panel(w.panel)
    app.processEvents()
    return w


def select(tree, *paths):
    from PySide6.QtWidgets import QAbstractItemView
    assert tree.selectionMode() == QAbstractItemView.SelectionMode.ExtendedSelection
    tree.clearSelection()
    for p in paths:
        find(tree, p).setSelected(True)


def test_panel_multi_select_actions(app, pms, tmp_path, monkeypatch):
    alice, bob = pms
    bob.activate("Forma", lock_paths=["sestava/elektrody/E01.elt", "dily/deska.elt"])
    w = _window(app, bob, tmp_path, monkeypatch)
    select(w.panel.tree, "sestava/elektrody/E01.elt", "dily/deska.elt")
    scopes = w.panel.selected_scopes()
    assert sorted(scopes) == ["dily/deska.elt", "sestava/elektrody/E01.elt"]
    actions = w.panel.context_actions(scopes)
    assert actions["submit"] and actions["delete"] and actions["open"]
    assert not actions["rename"]                                  # přejmenovat jen jeden soubor
    assert not actions["take"]                                    # oba už držím
    select(w.panel.tree, "sestava/elektrody/E02.elt", "sestava/sestava.elt")
    assert w.panel.context_actions(w.panel.selected_scopes())["take"]
    w.close()


def test_panel_multi_select_preselects_in_dialogs(app, pms, tmp_path, monkeypatch):
    from spm.gui import main_window
    alice, bob = pms
    bob.activate("Forma", lock_paths=["dily/deska.elt"])
    w = _window(app, bob, tmp_path, monkeypatch)
    seen = {}

    class FakeDialog:
        def __init__(self, title, intro, entries, ok, parent, **kw):
            from spm.gui.check_tree import in_scope
            seen["checked"] = sorted(e.path for e in entries if e.free and in_scope(e.path, kw["preselect"]))
        def selected_paths(self):
            return []
        def skip_unlocked(self):
            return False
        def deleteLater(self):
            pass
    monkeypatch.setattr(main_window, "FileSelectDialog", FakeDialog)
    monkeypatch.setattr(w, "_exec_dialog", lambda dlg, key: False)
    w.panel.take_requested.emit(["sestava/elektrody/E02.elt", "sestava/sestava.elt"])
    assert seen["checked"] == ["sestava/elektrody/E02.elt", "sestava/sestava.elt"]
    w.close()


def test_panel_activate_with_selection_on_inactive_project(app, pms, tmp_path, monkeypatch):
    from spm.gui import main_window
    alice, bob = pms
    w = _window(app, bob, tmp_path, monkeypatch)
    select(w.panel.tree, "sestava/elektrody/E01.elt", "dily")
    actions = w.panel.context_actions(w.panel.selected_scopes())
    assert actions["activate"] and not actions["submit"] and not actions["take"]
    seen = {}

    class FakeDialog:
        def __init__(self, title, intro, entries, ok, parent, **kw):
            seen["preselect"] = kw["preselect"]
        def selected_paths(self):
            return []
        def skip_unlocked(self):
            return False
        def deleteLater(self):
            pass
    monkeypatch.setattr(main_window, "FileSelectDialog", FakeDialog)
    monkeypatch.setattr(w, "_exec_dialog", lambda dlg, key: False)
    w.panel.activate_requested.emit(w.panel.selected_scopes())
    assert sorted(seen["preselect"]) == ["dily/", "sestava/elektrody/E01.elt"]
    w.close()


def test_panel_delete_key_deletes_selection(app, pms, tmp_path, monkeypatch):
    import shutil

    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QMessageBox

    from spm import recycle
    kos = tmp_path / "kos"
    kos.mkdir()
    monkeypatch.setattr(recycle, "to_recycle_bin",
                        lambda paths: [shutil.move(str(p), str(kos / p.name)) for p in paths])
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    alice, bob = pms
    bob.activate("Forma", lock_paths=["sestava/elektrody/E01.elt", "dily/deska.elt"])
    w = _window(app, bob, tmp_path, monkeypatch)
    select(w.panel.tree, "sestava/elektrody/E01.elt", "dily/deska.elt", "sestava/sestava.elt")
    delete = next(a for a in w.panel.tree.actions() if a.shortcut().toString() == "Del")
    delete.trigger()
    assert sorted(p.name for p in kos.iterdir()) == ["E01.elt", "deska.elt"]    # cizí/volný zůstal
    w.close()


def test_take_and_submit_route_by_project_state(app, pms, tmp_path, monkeypatch):
    """Dvě akce místo pěti: Převzít u projektu, na kterém nepracuji, aktivuje (s upozorněním
    na odsunutí existující místní složky); Odevzdat u složky „Jen místně“ publikuje."""
    from spm import config
    from spm.gui import main_window
    from spm.gui.main_window import MainWindow
    from spm.gui.project_panel import moved_aside_warning

    monkeypatch.setattr(config, "APP_DIR", tmp_path / "app")
    alice, bob = pms
    (bob.local_dir("Lokalni") / "a.txt").parent.mkdir(parents=True)
    (bob.local_dir("Lokalni") / "a.txt").write_text("a")
    w = MainWindow(bob.settings)
    w.pm = w.panel.pm = bob
    calls = []
    monkeypatch.setattr(w, "activate", lambda pre=None: calls.append("activate"))
    monkeypatch.setattr(w, "publish", lambda pre=None: calls.append("publish"))
    monkeypatch.setattr(w, "_start_upload", lambda **k: calls.append("upload"))
    try:
        w.refresh(check_names=False)
        names = [p.name for p in w.projects]
        w.table.selectRow(names.index("Forma"))
        assert w.act_take.isEnabled() and not w.act_submit.isEnabled()
        w.take()
        w.table.selectRow(names.index("Lokalni"))
        assert w.act_submit.isEnabled() and not w.act_take.isEnabled()
        assert "nový projekt na serveru" in w.act_submit.toolTip()
        w.submit()
        assert calls == ["activate", "publish"]
        # upozornění na odsunutí do _puvodni_ jen u existující místní složky
        assert moved_aside_warning(bob, "Forma") == ""
        bob.local_dir("Forma").mkdir(parents=True)
        assert "Forma_puvodni_" in moved_aside_warning(bob, "Forma")
        assert main_window.moved_aside_warning is moved_aside_warning
    finally:
        w.panel._thread and settle_panel(w.panel)
        w.close()


def test_submit_with_nothing_ends_work(app, pms, tmp_path, monkeypatch):
    """Odevzdat, když nic nedržím a nemám nic k odevzdání (aktivace kvůli nové složce):
    nabídne ukončit práci – projekt se deaktivuje."""
    from PySide6.QtWidgets import QMessageBox

    from spm import config
    from spm.gui import main_window
    from spm.gui.main_window import MainWindow
    from spm.lock import active_users

    monkeypatch.setattr(config, "APP_DIR", tmp_path / "app")
    alice, bob = pms
    bob.activate("Forma", lock_paths=[], only_locked=True)

    def run_now(parent, title, fn, *args, on_done=None, on_error=None, status_text=None, **kwargs):
        res = fn(*args, progress=None, **kwargs)
        if on_done:
            on_done(res)
    monkeypatch.setattr(main_window, "run_task", run_now)
    asked, shown = [], []
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: asked.append(a[2]) or QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: shown.append(a[2]))
    w = MainWindow(bob.settings)
    w.pm = w.panel.pm = bob
    try:
        w.refresh(check_names=False)
        w.table.selectRow([p.name for p in w.projects].index("Forma"))
        w.submit()
        assert asked and "Ukončit práci" in asked[0]
        assert "bob" not in [u.user for u in active_users(bob.server_dir("Forma"))]
        assert shown and "skončila" in shown[-1]
    finally:
        w.panel._thread and settle_panel(w.panel)
        w.close()


@pytest.fixture
def bob_window(app, pms, tmp_path, monkeypatch):
    """Okno uživatele bob s okamžitými úlohami (bez vlákna) a zachycenými hláškami."""
    from PySide6.QtWidgets import QMessageBox

    from spm import config
    from spm.gui import main_window
    from spm.gui.main_window import MainWindow

    monkeypatch.setattr(config, "APP_DIR", tmp_path / "app")

    def run_now(parent, title, fn, *args, on_done=None, on_error=None, status_text=None, **kwargs):
        res = fn(*args, progress=None, **kwargs)
        if on_done:
            on_done(res)
    monkeypatch.setattr(main_window, "run_task", run_now)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    opened = []
    monkeypatch.setattr(os, "startfile", lambda p: opened.append(str(p)), raising=False)
    alice, bob = pms
    w = MainWindow(bob.settings)
    w.pm = w.panel.pm = bob
    w.opened = opened
    w.refresh(check_names=False)
    w.table.selectRow([p.name for p in w.projects].index("Forma"))
    settle_panel(w.panel)
    yield w
    w.panel._thread and settle_panel(w.panel)
    w.close()


def test_open_takes_free_file_in_inactive_project(bob_window, pms):
    """Otevřít volný soubor projektu, na kterém nepracuji: projekt se na pozadí aktivuje se
    zámkem na soubor a soubor se otevře (zapisovatelný). Cizí soubor zůstane neaktivní."""
    from spm.lock import active_users
    w = bob_window
    alice, bob = pms
    alice.activate("Forma", lock_paths=["dily/deska.elt"])
    w.refresh(check_names=False)
    w.table.selectRow([p.name for p in w.projects].index("Forma"))
    settle_panel(w.panel)
    assert w.panel.context_actions(["sestava/sestava.elt"])["open"]      # i když není stažený
    assert not w.panel.context_actions(["dily/deska.elt"])["open"]       # drží alice, není místně
    w.panel.open_files(["sestava/sestava.elt"])
    local = bob.local_dir("Forma") / "sestava" / "sestava.elt"
    assert w.opened == [str(local)] and os.access(local, os.W_OK)
    assert "bob" in [u.user for u in active_users(bob.server_dir("Forma"))]
    entries = {e.path: e for e in bob.file_entries("Forma")}
    assert entries["sestava/sestava.elt"].mine


def test_open_takes_free_file_in_my_project(bob_window, pms):
    """Projekt, na kterém pracuji: Otevřít volný (jen pro čtení) soubor ho převezme; můj
    soubor jen otevře."""
    w = bob_window
    alice, bob = pms
    bob.activate("Forma", lock_paths=["dily/deska.elt"])
    w.refresh(check_names=False)
    w.table.selectRow([p.name for p in w.projects].index("Forma"))
    settle_panel(w.panel)
    w.panel.open_files(["dily/deska.elt"])                              # už můj – jen otevřít
    assert len(w.opened) == 1
    w.panel.open_files(["sestava/sestava.elt"])
    local = bob.local_dir("Forma") / "sestava" / "sestava.elt"
    assert w.opened[-1] == str(local) and os.access(local, os.W_OK)
    assert {e.path: e for e in bob.file_entries("Forma")}["sestava/sestava.elt"].mine


def test_submit_on_project_selects_everything(bob_window, pms):
    """Odevzdat na projektu (lišta, pravé tlačítko, F3): předem zaškrtnuté vše – převzaté
    i nové soubory; ze stromu jen předvybrané."""
    w = bob_window
    alice, bob = pms
    bob.activate("Forma", lock_paths=["dily/deska.elt", "sestava/sestava.elt"])
    local = bob.local_dir("Forma")
    (local / "dily" / "deska.elt").write_text("zmena")
    (local / "novy.txt").write_text("novy")
    w.refresh(check_names=False)
    w.table.selectRow([p.name for p in w.projects].index("Forma"))
    seen = {}

    def capture(dlg, key):
        seen.setdefault("checked", set(dlg.checked))
        seen.setdefault("all", {e.key for _, e in dlg._entries()})
        return False
    w._exec_dialog = capture
    w.submit()
    assert seen["checked"] == seen["all"] and len(seen["all"]) == 3   # změna, beze změny, nový
    seen.clear()
    w.submit(preselect="novy.txt")
    assert len(seen["checked"]) == 1


def test_take_dialog_requires_a_file(bob_window):
    """Převzít u projektu, na kterém nepracuji: bez vybraného souboru nejde potvrdit
    (aktivace bez zámků jen přes novou složku / vložení souborů)."""
    from PySide6.QtWidgets import QDialogButtonBox
    w = bob_window
    seen = []

    def capture(dlg, key):
        ok = dlg.buttons.button(QDialogButtonBox.StandardButton.Ok)
        seen.append(ok.isEnabled())
        dlg.tree.set_all(True)
        dlg._update_count()
        seen.append(ok.isEnabled())
        return False
    w._exec_dialog = capture
    w.take()
    assert seen == [False, True]
