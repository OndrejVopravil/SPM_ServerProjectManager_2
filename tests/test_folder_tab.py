"""Záložka „Složka“: obyčejná složka mimo spolupráci – kontrola překrytí, operace se soubory,
schránka mezi složkou a projektem, přepnutí v hlavním okně."""
import os
import stat
from pathlib import Path

import pytest
from conftest import settle_panel
from test_drag_drop import env, panel, write, writable  # noqa: F401 – fixtures

from spm import config, folder_ops, recycle
from spm.config import AppSettings, Settings


@pytest.fixture
def recycled(monkeypatch):
    removed = []

    def fake(paths):
        import shutil
        for p in paths:
            p = Path(p)
            removed.append(p)
            if p.is_dir():
                shutil.rmtree(p)
            else:
                os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
                p.unlink()
    monkeypatch.setattr(recycle, "to_recycle_bin", fake)
    return removed


@pytest.fixture
def clip(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication

    from spm.gui import project_panel
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(project_panel, "CLIPBOARD_ROOT", tmp_path / "clip")
    QApplication.clipboard().clear()
    return QApplication.clipboard()


@pytest.fixture
def folder(tmp_path):
    from spm.gui.folder_panel import FolderPanel
    data = tmp_path / "data"
    write(data / "vykres.dwg", "vykres")
    write(data / "podklady" / "a.pdf", "a")
    p = FolderPanel()
    p.set_root(str(data), "ws-data")
    yield p, data
    # okno bez rodiče smazat hned (ne až sběrem paměti uprostřed jiného testu)
    import shiboken6
    p.close()
    shiboken6.delete(p)


# --- nastavení ---------------------------------------------------------------------

def test_folder_tab_must_not_start_inside_collaboration(tmp_path):
    for d in ("server", "local", "data", "jinde"):
        (tmp_path / d).mkdir()
    ws = AppSettings.new_workspace("Projekty", Settings(server_root=str(tmp_path / "server"),
                                                       local_root=str(tmp_path / "local")))
    app = AppSettings(Settings(), [ws], ws["id"])
    assert app.folder_tab_conflict("", str(tmp_path / "data")) is None
    assert "uvnitř místní složky" in app.folder_tab_conflict("", str(tmp_path / "local"))
    assert "uvnitř místní složky" in app.folder_tab_conflict("", str(tmp_path / "local" / "Forma"))
    assert "uvnitř síťové složky" in app.folder_tab_conflict("", str(tmp_path / "server" / "Data"))
    # složka, která spolupráci obsahuje, je v pořádku (spolupráce v ní bude chráněná)
    assert app.folder_tab_conflict("", str(tmp_path)) is None
    assert len(app.contained_collaboration(str(tmp_path))) == 2
    # projekt SPM (servisní složka .spm), který není v žádné záložce
    (tmp_path / "jinde" / "Projekt" / ".spm").mkdir(parents=True)
    assert app.folder_tab_conflict("", str(tmp_path / "jinde")) is None                       # obsahuje
    assert "součástí projektu" in app.folder_tab_conflict("", str(tmp_path / "jinde" / "Projekt" / "x"))
    # opačně: záložka Složka nesmí skončit uvnitř složky záložky projektů
    folder_ws = AppSettings.new_workspace("Data")
    folder_ws["folder_root"] = str(tmp_path / "data")
    app.workspaces.append(folder_ws)
    assert "by ležela uvnitř" in app.folder_conflict(ws["id"], str(tmp_path / "server"), str(tmp_path))
    assert app.folder_conflict(ws["id"], str(tmp_path / "server"), str(tmp_path / "data" / "x")) is None
    assert app.view(folder_ws["id"]).is_folder and not app.view(folder_ws["id"]).is_complete()


# --- operace se soubory --------------------------------------------------------------

def test_copy_and_move_items(tmp_path):
    src = tmp_path / "src"
    write(src / "f.txt", "f")
    (src / "f.txt").chmod(stat.S_IREAD)                                  # jen pro čtení
    write(src / "dir" / "a.txt", "a")
    (src / "dir" / "prazdna").mkdir()
    dest = tmp_path / "dest"
    write(dest / "f.txt", "puvodni")
    pairs = folder_ops.targets([src / "f.txt", src / "dir"], dest)
    assert folder_ops.conflicts(pairs) == [dest / "f.txt"]
    done, skipped = folder_ops.copy_items(pairs)                         # bez přepsání
    assert (dest / "f.txt").read_text() == "puvodni" and len(skipped) == 1
    assert (dest / "dir" / "a.txt").exists() and (dest / "dir" / "prazdna").is_dir()
    done, _ = folder_ops.copy_items(pairs, overwrite=True)
    assert (dest / "f.txt").read_text() == "f" and writable(dest / "f.txt")
    # přesun: sloučení do existující složky
    write(src / "dir" / "b.txt", "b")
    done, skipped = folder_ops.move_items(folder_ops.targets([src / "dir"], dest), overwrite=False)
    assert (dest / "dir" / "b.txt").exists() and (src / "dir" / "a.txt").exists()   # a.txt přeskočen
    assert any("a.txt" in s for s in skipped)
    _, skipped = folder_ops.copy_items(folder_ops.targets([dest / "dir"], dest / "dir" / "sub"))
    assert "do sebe sama" in skipped[0]


# --- schránka mezi projektem a složkou ---------------------------------------------------

def test_copy_from_project_to_folder(panel, env, clip, folder):
    fp, data = folder
    assert panel.copy_selected(["sestava/elektrody/", "dily/deska.elt"])
    fp.paste(data / "podklady")
    assert (data / "podklady" / "elektrody" / "E01.elt").exists()
    assert writable(data / "podklady" / "deska.elt")                         # bez „jen pro čtení“
    assert (env[0].local_dir("Forma") / "dily" / "deska.elt").exists()       # originál zůstává


def test_cut_from_project_moves_to_folder(panel, env, clip, folder, recycled):
    alice = env[0]
    fp, data = folder
    fp.pm_for = lambda ws: alice
    assert panel.copy_selected(["sestava/elektrody/E02.elt"], cut=True)
    fp.paste(data)
    assert (data / "E02.elt").read_text(encoding="utf-8") == "sestava/elektrody/E02.elt"
    assert not (alice.local_dir("Forma") / "sestava/elektrody/E02.elt").exists()
    assert clip.mimeData() is None or not clip.mimeData().hasUrls()


def test_cut_from_project_skipped_file_stays(panel, env, clip, folder, recycled, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    alice = env[0]
    fp, data = folder
    fp.pm_for = lambda ws: alice
    write(data / "E02.elt", "jiny")                                         # stejný název v cíli
    monkeypatch.setattr(QMessageBox, "exec", lambda box: 0)
    monkeypatch.setattr(QMessageBox, "clickedButton",
                        lambda box: next(b for b in box.buttons() if b.text() == "Přeskočit"))
    assert panel.copy_selected(["sestava/elektrody/E02.elt"], cut=True)
    fp.paste(data)
    assert (data / "E02.elt").read_text(encoding="utf-8") == "jiny"
    assert (alice.local_dir("Forma") / "sestava/elektrody/E02.elt").exists()   # nic se nesmazalo


def test_cut_from_folder_into_project(panel, env, clip, folder, recycled):
    alice = env[0]
    fp, data = folder
    assert fp.copy_selected([data / "podklady", data / "vykres.dwg"], cut=True)
    panel.paste_into("dily/")
    settle_panel(panel)
    local = alice.local_dir("Forma")
    assert (local / "dily/podklady/a.pdf").exists() and (local / "dily/vykres.dwg").exists()
    assert not (data / "vykres.dwg").exists() and not (data / "podklady").exists()


def test_copy_and_move_inside_folder(folder, clip):
    fp, data = folder
    (data / "cil").mkdir()
    fp.copy_selected([data / "vykres.dwg"])
    fp.paste(data / "cil")
    assert (data / "cil" / "vykres.dwg").exists() and (data / "vykres.dwg").exists()
    fp.copy_selected([data / "podklady"], cut=True)
    fp.paste(data / "cil")
    assert (data / "cil" / "podklady" / "a.pdf").exists() and not (data / "podklady").exists()
    # mimo složku záložky nic
    assert fp.put([data / "vykres.dwg"], data.parent) is None


# --- hlavní okno ------------------------------------------------------------------------

def test_folder_tab_in_main_window(tmp_path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog

    from spm.gui.main_window import MainWindow
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(config, "APP_DIR", tmp_path / "app")
    write(tmp_path / "server" / "Forma" / "a.txt", "a")
    write(tmp_path / "data" / "x.txt", "x")
    w = MainWindow(Settings(server_root=str(tmp_path / "server"), local_root=str(tmp_path / "local")))
    try:
        w.refresh(check_names=False)
        projects_ws = w.settings.workspace_id
        monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **k: str(tmp_path / "data"))
        monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("Data", True))
        w.add_folder_workspace()
        assert w.settings.is_folder and w.pages.currentWidget() is w.folder_panel
        assert w.folder_panel.root == tmp_path / "data" and "Složka:" in w.statusBar().currentMessage()
        assert [t.name for t in w.tab_infos()] == [w.app_settings.workspace(projects_ws)["name"]]
        w.refresh()                                                       # nic nenačítá ze sítě
        assert w.status_label.text().startswith("Aktualizováno")
        w.switch_workspace(projects_ws)
        assert w.pages.currentWidget() is w.projects_page and [p.name for p in w.projects] == ["Forma"]
        # překrytí se složkou projektů se odmítne
        warnings = []
        from PySide6.QtWidgets import QMessageBox
        monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warnings.append(a[2]))
        answers = iter([str(tmp_path / "local"), ""])
        monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **k: next(answers))
        assert w.choose_folder("") is None and "uvnitř místní složky" in warnings[0]
    finally:
        w.close()
        app.processEvents()


def test_copy_from_folder_into_project(panel, env, clip, folder):
    alice = env[0]
    fp, data = folder
    assert fp.copy_selected([data / "vykres.dwg"])
    panel.paste_into("dily/")
    settle_panel(panel)
    assert (alice.local_dir("Forma") / "dily/vykres.dwg").exists() and (data / "vykres.dwg").exists()


def test_paste_in_same_place_duplicates_in_folder(folder, clip):
    fp, data = folder
    fp.copy_selected([data / "vykres.dwg", data / "podklady"])
    fp.paste(data)
    assert (data / "vykres_copy.dwg").read_text() == "vykres" and (data / "podklady_copy" / "a.pdf").exists()
    fp.paste(data)
    assert (data / "vykres_copy2.dwg").exists() and (data / "podklady_copy2" / "a.pdf").exists()


def test_keep_both_on_name_clash(folder, clip, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    fp, data = folder
    other = tmp_path / "jinde"
    write(other / "vykres.dwg", "novy")
    write(other / "podklady" / "a.pdf", "novy a")
    monkeypatch.setattr(QMessageBox, "exec", lambda box: 0)
    monkeypatch.setattr(QMessageBox, "clickedButton",
                        lambda box: next(b for b in box.buttons() if b.text() == "Ponechat obě"))
    done = fp.put([other / "vykres.dwg", other / "podklady"], data)
    assert (data / "vykres.dwg").read_text() == "vykres"                  # původní beze změny
    assert (data / "vykres_copy.dwg").read_text() == "novy"
    assert (data / "podklady" / "a.pdf").read_text() == "a"               # složka se nesloučila
    assert (data / "podklady_copy" / "a.pdf").read_text() == "novy a"
    assert done


def test_drag_over_folder_highlights_target(panel, env, folder):
    """Tažení do záložky Složka (z projektu i odjinud): označí se složka pod myší, nad souborem
    jeho složka, mimo položky kořen. Soubory projektu se kvůli tomu nepřipravují."""
    import time

    from PySide6.QtCore import QModelIndex, Qt
    from PySide6.QtGui import QDragEnterEvent, QDragLeaveEvent, QDragMoveEvent
    from PySide6.QtWidgets import QApplication
    p, data = folder
    tree = p.tree
    p.resize(500, 300)
    p.show()
    deadline = time.time() + 5
    while tree.model().rowCount(tree.rootIndex()) < 2 and time.time() < deadline:
        QApplication.processEvents()
    mime = panel.drag_mime(["dily/deska.elt"])

    def drag_at(path):
        pos = tree.visualRect(p.model.index(str(path))).center() if path else tree.viewport().rect().bottomLeft()
        enter = QDragEnterEvent(pos, Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
                                Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(tree.viewport(), enter)
        move = QDragMoveEvent(pos, Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
                              Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(tree.viewport(), move)
        assert enter.isAccepted() and move.isAccepted() and tree._drop_active
        index = QModelIndex(tree._drop_index)
        return p.path_of(index) if index.isValid() else None

    assert drag_at(data / "podklady") == data / "podklady"         # složka pod myší
    assert drag_at(data / "vykres.dwg") is None                     # soubor v kořeni -> kořen
    assert drag_at(None) is None                                    # prázdné místo -> kořen
    QApplication.sendEvent(tree.viewport(), QDragLeaveEvent())
    assert not tree._drop_active
    assert not mime.rendered()                                      # nic se nepřipravilo


def _wait(cond, timeout=5.0):
    import time

    from PySide6.QtWidgets import QApplication
    deadline = time.time() + timeout
    while not cond() and time.time() < deadline:
        QApplication.processEvents()
    return cond()


def test_rename_in_folder_keeps_extension_and_suggests(folder):
    """F2 ve Složce: našeptávání podle názvů na stejné úrovni, označený název bez koncovky,
    smazaná koncovka se zachová."""
    from PySide6.QtWidgets import QApplication, QLineEdit, QStyleOptionViewItem

    p, data = folder
    write(data / "vykres_b.dwg", "b")
    p.resize(600, 400)
    p.show()
    index = p.model.index(str(data / "vykres.dwg"))
    assert _wait(lambda: p.model.rowCount(p.model.index(str(data))) == 3)
    delegate = p.tree.itemDelegateForColumn(0)
    editor = delegate.createEditor(p.tree.viewport(), QStyleOptionViewItem(), index)
    assert isinstance(editor, QLineEdit)
    names = editor.completer().model().stringList()
    assert sorted(names) == ["podklady", "vykres_b.dwg"]                 # bez sebe sama
    delegate.setEditorData(editor, index)
    assert editor.selectedText() == "vykres"
    assert p.model.setData(index, "vykres_A")                            # koncovka smazaná
    assert _wait(lambda: (data / "vykres_A.dwg").is_file())
    assert not (data / "vykres_A").exists()
    folder_index = p.model.index(str(data / "podklady"))
    assert p.model.setData(folder_index, "podklady.old")                 # složka beze změny pravidla
    assert _wait(lambda: (data / "podklady.old").is_dir())
    editor.deleteLater()
    QApplication.processEvents()


def test_search_in_folder(folder):
    """Hledání v záložce Složka (jako ve stromu projektu): „obsahuje“, * = cokoliv, bez
    ohledu na velikost písmen a diakritiku, i v podsložkách; nalezené žlutě, jejich složky se
    rozbalí; Esc hledání zruší."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QShortcut

    from spm.gui.folder_panel import _key, find_files
    from spm.gui.project_panel import COLOR_FOUND
    from spm.gui.search import wildcard_matcher
    p, data = folder
    write(data / "podklady" / "hluboko" / "Výkres_A.PDF", "x")
    found, limited = find_files(data, wildcard_matcher("*.pdf"))
    assert [f.relative_to(data).as_posix() for f in found] == ["podklady/a.pdf", "podklady/hluboko/Výkres_A.PDF"]
    assert not limited and find_files(data, wildcard_matcher("pdf"), limit=1)[1]

    p.resize(600, 400)
    p.show()
    p.search.setText("vykres_a")                                      # bez diakritiky
    p.run_search()
    assert _wait(lambda: p.found_label.text() == "Nalezeno: 1")
    target = data / "podklady" / "hluboko" / "Výkres_A.PDF"
    assert p.found == {_key(target)}
    index = p.model.index(str(target))
    assert p.model.data(index, Qt.ItemDataRole.BackgroundRole) == COLOR_FOUND
    assert p.model.data(p.model.index(str(data / "vykres.dwg")), Qt.ItemDataRole.BackgroundRole) != COLOR_FOUND
    p.expand_found()
    assert p.tree.isExpanded(p.model.index(str(data / "podklady")))
    assert p.tree.isExpanded(p.model.index(str(data / "podklady" / "hluboko")))
    shortcut = next(s for s in p.findChildren(QShortcut) if s.key().toString() == "Esc")
    shortcut.activated.emit()
    p.run_search()
    assert p.search.text() == "" and p.found == set() and p.found_label.text() == ""


def test_search_while_typing_expands_found(folder):
    """Po dopsání (pauza) se hledá na pozadí a pak se rozbalí složky s nalezenými soubory."""
    p, data = folder
    p.resize(600, 400)
    p.show()
    p.search.setText("a.p")
    p.search.setText("a.pdf")                                         # psaní dál – staré se zahodí
    assert p.found_label.text() == "Vyhledávám…"                      # hned při psaní
    assert _wait(lambda: p.tree.isExpanded(p.model.index(str(data / "podklady"))), timeout=8)
    assert p.found_label.text() == "Nalezeno: 1"


def test_collapse_all_folders(folder):
    """Tlačítko Sbalit všechny složky (jako ve stromu projektu)."""
    p, data = folder
    p.show()
    index = p.model.index(str(data / "podklady"))
    p.tree.expand(index)
    assert p.tree.isExpanded(index)
    p.btn_collapse.click()
    assert not p.tree.isExpanded(index) and p.btn_collapse.toolTip() == "Sbalit všechny složky"


def test_search_in_folder_finds_folders(folder):
    """Hledání v záložce Složka najde i složky (rozbalí cestu k nim)."""
    p, data = folder
    write(data / "podklady" / "Hluboko" / "x.txt", "x")
    p.show()
    p.search.setText("hlub")
    p.run_search()
    assert _wait(lambda: p.found_label.text() == "Nalezeno: 1")
    p.expand_found()
    assert p.tree.isExpanded(p.model.index(str(data / "podklady")))
    from PySide6.QtCore import Qt

    from spm.gui.project_panel import COLOR_FOUND
    index = p.model.index(str(data / "podklady" / "Hluboko"))
    assert p.model.data(index, Qt.ItemDataRole.BackgroundRole) == COLOR_FOUND


# --- systémová záložka „Tento počítač“ (root = None, libovolné úložiště) -------------------

def test_system_tab_root_is_none_and_title_says_computer(tmp_path):
    from PySide6.QtCore import QModelIndex

    from spm.gui.folder_panel import FolderPanel
    import shiboken6
    p = FolderPanel()
    p.set_root("", "sys")
    try:
        assert p.root is None and p.ws_id == "sys"
        assert "Tento počítač" in p.title.text()
        assert p.folder_at(QModelIndex()) is None               # nic pod myší – žádný jednoznačný kořen
        assert p.current_folder() is None
        assert p.can_paste() is False                            # schránka prázdná
    finally:
        p.close()
        shiboken6.delete(p)


def test_system_tab_operations_work_on_any_real_folder(tmp_path, monkeypatch):
    """Bez pevného kořene (root=None) lze přesto pracovat s libovolnou skutečnou složkou – jako
    by to byl jiný disk: nová složka, vložení ze schránky, zip podle společné nadřazené složky."""
    import zipfile

    from PySide6.QtCore import QMimeData, QUrl
    from PySide6.QtWidgets import QApplication, QInputDialog

    from spm.gui.folder_panel import FolderPanel
    import shiboken6

    drive = tmp_path / "D"          # simuluje jiný disk – není to žádný nakonfigurovaný kořen
    write(drive / "projekty" / "a.txt", "a")
    write(drive / "projekty" / "b.txt", "b")
    p = FolderPanel()
    p.set_root("", "sys")
    try:
        target = drive / "projekty"
        assert p._inside(target) is True and p._inside(tmp_path) is True  # kdekoliv na disku

        monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("nova", True))
        p.create_folder(target)
        assert (target / "nova").is_dir()

        # vložení ze schránky do konkrétní (reálné) cílové složky funguje i bez self.root
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(target / "a.txt"))])
        QApplication.clipboard().setMimeData(mime)
        assert p.can_paste() is True
        dest_folder = drive / "umisteni"
        dest_folder.mkdir()
        p.paste(dest_folder)
        assert (dest_folder / "a.txt").is_file()

        # ZIP dvou souborů bez self.root: kořenem je jejich společná nadřazená složka
        dest = p.zip_paths([target / "a.txt", target / "b.txt"])
        assert dest is not None and dest.parent == target and dest.suffix == ".zip"
        with zipfile.ZipFile(dest) as zf:
            assert sorted(zf.namelist()) == ["a.txt", "b.txt"]
    finally:
        p.close()
        shiboken6.delete(p)


# --- adresní řádek nad stromem -------------------------------------------------------------

def test_address_bar_follows_selection(folder):
    """Adresní řádek ukazuje cestu nakliknuté položky; bez výběru kořen složky."""
    p, data = folder
    p.show()
    assert _wait(lambda: p.model.rowCount(p.model.index(str(data))) == 2)
    assert p.address.text() == str(data)                              # bez výběru: kořen
    index = p.model.index(str(data / "podklady"))
    p.tree.setCurrentIndex(index)
    p.tree.selectionModel().select(index, p.tree.selectionModel().SelectionFlag.ClearAndSelect
                                   | p.tree.selectionModel().SelectionFlag.Rows)
    assert p.address.text() == str(data / "podklady")
    p.tree.selectionModel().clearSelection()
    assert p.address.text() == str(data)                              # výběr zrušen: zpět na kořen


def test_address_bar_navigates_to_pasted_path(folder):
    """Enter v adresním řádku: rozbalí strom a vybere vepsanou/vloženou cestu (typicky
    zkopírovanou jinde přes „Kopírovat cestu“)."""
    p, data = folder
    write(data / "podklady" / "hluboko" / "x.txt", "x")
    p.show()
    assert _wait(lambda: p.model.rowCount(p.model.index(str(data))) == 2)
    target = data / "podklady" / "hluboko"
    p.address.setText(str(target))
    p.address.returnPressed.emit()
    assert p.tree.isExpanded(p.model.index(str(data / "podklady")))
    index = p.model.index(str(target))
    assert p.tree.selectionModel().isSelected(index) and p.tree.currentIndex() == index


def test_address_bar_rejects_missing_path(folder, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    p, data = folder
    p.show()
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: shown.append(a[2]))
    p.address.setText(str(data / "neexistuje"))
    p.address.returnPressed.emit()
    assert shown and "neexistuje" in shown[0]
    assert p.address.text() == str(data)                              # vráceno na (nevybraný) kořen


def test_address_bar_rejects_path_outside_tab(folder, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    p, data = folder
    other = tmp_path / "jinde"
    other.mkdir()
    p.show()
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: shown.append(a[2]))
    p.address.setText(str(other))
    p.address.returnPressed.emit()
    assert shown and "mimo tuto záložku" in shown[0]


def test_address_bar_navigates_anywhere_in_system_tab(tmp_path):
    """V „Tento počítač“ (root=None) jde adresním řádkem najet na libovolnou cestu na disku."""
    from spm.gui.folder_panel import FolderPanel
    import shiboken6
    write(tmp_path / "D" / "projekty" / "a.txt", "a")
    p = FolderPanel()
    p.set_root("", "sys")
    try:
        p.show()
        target = tmp_path / "D" / "projekty"
        p.address.setText(str(target))
        p.address.returnPressed.emit()
        index = p.model.index(str(target))
        assert _wait(lambda: p.tree.selectionModel().isSelected(index))
    finally:
        p.close()
        shiboken6.delete(p)


def test_system_tab_zip_refuses_items_from_different_drives(tmp_path, monkeypatch):
    from spm.gui.folder_panel import FolderPanel
    from PySide6.QtWidgets import QMessageBox
    import shiboken6

    write(tmp_path / "a" / "x.txt", "x")
    write(tmp_path / "b" / "y.txt", "y")
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: shown.append(a[2]))

    def fake_commonpath(_paths):
        raise ValueError("no common path")
    monkeypatch.setattr("os.path.commonpath", fake_commonpath)
    p = FolderPanel()
    p.set_root("", "sys")
    try:
        dest = p.zip_paths([tmp_path / "a" / "x.txt", tmp_path / "b" / "y.txt"])
        assert dest is None and shown and "různých discích" in shown[0]
    finally:
        p.close()
        shiboken6.delete(p)
