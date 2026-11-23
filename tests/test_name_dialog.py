"""Zadání názvu nové složky s našeptáváním podle sousedních složek; Kopírovat název."""
import os

import pytest


@pytest.fixture
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_child_folders():
    from spm.gui.name_dialog import child_folders
    paths = ["sestava/elektrody/E01.elt", "sestava/elektrody/E02.elt", "sestava/sestava.elt",
             "sestava/Vykresy/", "dily/deska.elt", "koren.txt", "Sestava/pod/x.txt"]
    assert child_folders(paths, "") == ["dily", "sestava"]               # bez souborů, bez duplicit
    assert child_folders(paths, "sestava/") == ["elektrody", "pod", "Vykresy"]
    assert child_folders(paths, "sestava/elektrody/") == []


def test_child_names_and_keep_extension():
    from spm.gui.name_dialog import child_names, keep_extension
    paths = ["sestava/elektrody/E01.elt", "sestava/sestava.elt", "sestava/Vykresy/", "dily/deska.elt",
             "koren.txt"]
    assert child_names(paths, "") == ["dily", "koren.txt", "sestava"]      # soubory i složky
    assert child_names(paths, "sestava/") == ["elektrody", "sestava.elt", "Vykresy"]
    assert keep_extension("vykres.pdf", "vykres_v2") == "vykres_v2.pdf"    # smazaná koncovka zůstane
    assert keep_extension("vykres.pdf", "vykres_v2.") == "vykres_v2.pdf"
    assert keep_extension("vykres.pdf", "vykres.dwg") == "vykres.dwg"      # jiná napsaná koncovka
    assert keep_extension("README", "CTIMNE") == "CTIMNE"                  # bez koncovky


def test_file_rename_dialog_selects_name_without_extension(qapp, monkeypatch):
    from PySide6.QtWidgets import QApplication, QInputDialog, QLineEdit

    from spm.gui import name_dialog
    seen = {}

    def exec_(dlg):
        QApplication.processEvents()                                  # odložené označení
        edit = dlg.findChild(QLineEdit)
        seen["selected"] = edit.selectedText()
        return QInputDialog.DialogCode.Accepted
    monkeypatch.setattr(QInputDialog, "exec", exec_)
    name_dialog.real_ask_text(None, "Přejmenovat soubor", "Název:", "deska.v2.pdf", ["a.pdf"], file_name=True)
    assert seen["selected"] == "deska.v2"


def test_dialog_offers_sibling_names(qapp, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QInputDialog, QLineEdit

    from spm.gui import name_dialog
    seen = {}

    def exec_(dlg):
        edit = dlg.findChild(QLineEdit)
        completer = edit.completer()
        completer.setCompletionPrefix("e0")                          # část názvu, malými
        seen["matches"] = [completer.completionModel().index(i, 0).data()
                           for i in range(completer.completionCount())]
        seen["case"] = completer.caseSensitivity()
        dlg.setTextValue("E03")
        return QInputDialog.DialogCode.Accepted
    monkeypatch.setattr(QInputDialog, "exec", exec_)
    assert name_dialog.real_ask_text(None, "Nová složka", "Název:", "", ["E02", "E01", "Vykresy", "E01"]) \
        == ("E03", True)
    assert seen["matches"] == ["E01", "E02"] and seen["case"] == Qt.CaseSensitivity.CaseInsensitive
    monkeypatch.setattr(QInputDialog, "exec", lambda dlg: QInputDialog.DialogCode.Rejected)
    assert name_dialog.real_ask_text(None, "Nová složka", "Název:")[1] is False


def test_project_panel_suggests_and_copies_names(qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication

    from conftest import settle_panel
    from spm.config import Settings
    from spm.gui import name_dialog
    from spm.gui.project_panel import ProjectPanel
    from spm.sync import ProjectManager
    server = tmp_path / "server" / "Forma"
    for f in ("sestava/elektrody/E01.elt", "sestava/elektrody/E02.elt", "dily/deska.elt"):
        (server / f).parent.mkdir(parents=True, exist_ok=True)
        (server / f).write_text("x", encoding="utf-8")
    pm = ProjectManager(Settings(server_root=str(tmp_path / "server"), local_root=str(tmp_path / "local")),
                        user="alice", pc="PC")
    pm.activate("Forma", lock_paths=["sestava/elektrody/E01.elt", "dily/deska.elt"])
    pm.create_local_folder("Forma", "sestava/", "Prazdna")              # prázdná místní složka
    panel = ProjectPanel(pm)
    panel.can_activate = lambda: True
    panel.show_project(pm.project_status("Forma"))
    settle_panel(panel)
    assert panel.folder_names("") == ["dily", "sestava"]
    assert panel.folder_names("sestava/") == ["elektrody", "Prazdna"]
    offered = []
    monkeypatch.setattr(name_dialog, "ask_text",
                        lambda *a, **k: offered.append(list(a[4])) or ("E03", True))
    panel.create_folder("sestava/elektrody/")
    assert offered == [[]] and (pm.local_dir("Forma") / "sestava/elektrody/E03").is_dir()
    panel.create_folder("sestava/")
    assert offered[-1] == ["elektrody", "Prazdna"]
    # přejmenování souboru: nabízejí se soubory i složky na stejné úrovni, koncovka zůstane
    offered.clear()
    settle_panel(panel)                                                # strom i s novou složkou E03
    monkeypatch.setattr(name_dialog, "ask_text",
                        lambda *a, **k: offered.append((list(a[4]), k.get("file_name"))) or ("E05", True))
    panel._rename("sestava/elektrody/E01.elt")
    assert offered == [(["E02.elt", "E03"], True)]
    assert (pm.local_dir("Forma") / "sestava/elektrody/E05.elt").is_file()
    settle_panel(panel)
    panel._rename("dily/")                                           # složka: sousedé v kořeni
    assert offered[-1] == (["sestava"], None)
    # Kopírovat název – jen názvy, bez cesty
    assert panel.copy_names(["sestava/elektrody/E01.elt"]) == "E01.elt"
    assert QApplication.clipboard().text() == "E01.elt"
    assert panel.copy_names(["sestava/elektrody/", "dily/deska.elt"]) == "elektrody\ndeska.elt"
    # Kopírovat cestu – jen u aktivovaného / vlastního nového souboru nebo celé složky
    local = pm.local_dir("Forma")
    assert panel.context_actions("dily/deska.elt")["copy_path"] is True        # mám zamčený
    assert panel.copy_path("dily/deska.elt") == str(local / "dily" / "deska.elt")
    assert QApplication.clipboard().text() == str(local / "dily" / "deska.elt")
    assert panel.context_actions("dily/")["copy_path"] is True                 # jen moje soubory
    assert panel.copy_path("dily/") == str(local / "dily")
    assert panel.context_actions("sestava/elektrody/E02.elt")["copy_path"] is False   # volný soubor
    assert panel.context_actions("sestava/elektrody/")["copy_path"] is False    # obsahuje i E02 (volný)
    assert panel.context_actions("sestava/elektrody/E03/")["copy_path"] is True  # prázdná, vlastní
    assert panel.copy_path("sestava/elektrody/E03/") == str(local / "sestava" / "elektrody" / "E03")


def test_copy_project_name_and_suggest_project_names(qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication

    from spm import config
    from spm.config import Settings
    from spm.gui import name_dialog
    from spm.gui.main_window import MainWindow
    monkeypatch.setattr(config, "APP_DIR", tmp_path / "app")
    for name in ("058768", "058769"):
        (tmp_path / "server" / name).mkdir(parents=True)
    w = MainWindow(Settings(server_root=str(tmp_path / "server"), local_root=str(tmp_path / "local")))
    try:
        w.refresh(check_names=False)
        w.table.selectRow(0)
        assert w.copy_project_name() == "058768" and QApplication.clipboard().text() == "058768"
        offered = []
        monkeypatch.setattr(name_dialog, "ask_text",
                            lambda *a, **k: offered.append(list(a[4])) or ("058770", True))
        w.create_project()
        assert offered == [["058768", "058769"]] and (tmp_path / "local" / "058770").is_dir()
    finally:
        if w._name_check:
            w._name_check.wait()
        w._messages_check.wait()
        w.close()
        qapp.processEvents()
