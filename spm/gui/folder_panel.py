"""Záložka „Složka“: obyčejná složka mimo spolupráci (např. Data) jako strom souborů.

Bez aktivace, zámků a historie – soubory se kopírují, přesouvají, přejmenovávají a mažou (do
Koše) volně jako v Průzkumníku. Schránka a přetahování fungují i s projekty: kopie z projektu
sem, vyjmuté v projektu (moje soubory) se sem přesunou, a naopak.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Callable

from PySide6.QtCore import (
    QDir,
    QMimeData,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import QAction, QColor, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFileSystemModel,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QToolButton,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from .. import folder_ops, recycle, zip_ops
from ..sync import ProjectManager
from ..folder_zones import ProtectedZones, Zone
from . import name_dialog, selection_style
from .project_panel import COLOR_FOUND, SEARCH_EXPAND_DELAY_MS, tree_icon
from .project_tree import MIME_CLIPBOARD, clipboard_info
from .search import wildcard_matcher


def _same_or_inside(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root.resolve())
    except OSError:
        return False


HEADERS = ("Název", "Velikost", "Typ", "Změněno")


LOCK = "🔒"
COLOR_PROTECTED = QColor("#8a8a8a")
SEARCH_DELAY_MS = 300    # hledání v souborech složky až po krátké pauze v psaní
SEARCHING = "Vyhledávám…"
SEARCH_LIMIT = 2000      # víc nalezených se nepodbarvuje (zpřesněte hledání)
EXPAND_LIMIT = 200       # rozbalí se složky nejvýš tolika prvních nalezených položek


def _key(path: str | Path) -> str:
    """Klíč cesty pro porovnání (velikost písmen, lomítka)."""
    return os.path.normcase(os.path.normpath(str(path)))


def find_files(root: Path, match, limit: int = SEARCH_LIMIT,
               cancelled: Callable[[], bool] = lambda: False) -> tuple[list[Path], bool]:
    """Soubory a složky ve složce (i v podsložkách), jejichž název odpovídá match. Vrací
    (nalezené v pořadí stromu – v každé složce nejdřív podsložky, pak soubory; zda se hledání
    zastavilo na limitu). Nečitelné složky přeskočí."""
    found: list[Path] = []
    for dirpath, dirs, names in os.walk(root):
        if cancelled():
            break
        dirs.sort(key=str.lower)
        for name in dirs + sorted(names, key=str.lower):
            if match(name):
                found.append(Path(dirpath) / name)
                if len(found) >= limit:
                    return found, True
    return found, False


class FolderSearch(QObject):
    """Hledání souborů ve složce na pozadí (složka může být velká nebo na síti). Výsledek
    starého hledání (mezitím se psalo dál) se zahodí – podle čísla hledání."""
    done = Signal(int, object, bool)  # číslo hledání, nalezené cesty, zastaveno na limitu

    def __init__(self, parent=None):
        super().__init__(parent)
        self.generation = 0

    def start(self, root: Path, match) -> int:
        self.generation += 1
        generation = self.generation

        def work() -> None:
            found, limited = find_files(root, match, cancelled=lambda: generation != self.generation)
            if generation == self.generation:
                try:
                    self.done.emit(generation, found, limited)
                except RuntimeError:  # panel mezitím zanikl (zavřené okno)
                    pass
        threading.Thread(target=work, daemon=True).start()
        return generation

    def cancel(self) -> None:
        self.generation += 1


class FolderModel(QFileSystemModel):
    """Model souborů s českými názvy sloupců; chráněné oblasti (složky spolupráce) šedě,
    kořen oblasti se zámkem, bez přejmenování."""

    def __init__(self, panel: "FolderPanel"):
        super().__init__(panel)
        self.panel = panel

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):  # noqa: N802
        if (orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole
                and 0 <= section < len(HEADERS)):
            return HEADERS[section]
        return super().headerData(section, orientation, role)

    def _zone(self, index: QModelIndex):
        zones = self.panel.zones()
        return zones.zone_of(Path(self.filePath(index)), self.panel.root) if zones else None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):  # noqa: D401 – Qt
        if role in (Qt.ItemDataRole.BackgroundRole, Qt.ItemDataRole.ForegroundRole) \
                and self.panel.found and _key(self.filePath(index)) in self.panel.found:
            # nalezené hledáním: žlutě s černým textem (čitelné i v tmavém režimu) – jako v projektu
            return COLOR_FOUND if role == Qt.ItemDataRole.BackgroundRole else QColor("black")
        if role in (Qt.ItemDataRole.ForegroundRole, Qt.ItemDataRole.ToolTipRole) or (
                role == Qt.ItemDataRole.DisplayRole and index.column() == 0):
            zone = self._zone(index)
            if zone is not None:
                if role == Qt.ItemDataRole.ForegroundRole:
                    return COLOR_PROTECTED
                if role == Qt.ItemDataRole.ToolTipRole:
                    return (f"Chráněno – {zone.label}.\nZměny jen v záložce projektů; dvojklik na "
                            "soubor přepne do jeho projektu.")
                zones = self.panel.zones()
                if zones._k(self.filePath(index)) == zones._k(zone.root):  # kořen oblasti
                    return f"{super().data(index, role)}  {LOCK}"
        return super().data(index, role)

    def flags(self, index):
        flags = super().flags(index)
        if index.isValid() and self._zone(index) is not None:
            flags &= ~Qt.ItemFlag.ItemIsEditable
        return flags

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):  # noqa: N802
        """Přejmenování přímo ve stromu – ne u chráněných a u složek, které chráněné obsahují."""
        zone = self.panel.modify_blocked(Path(self.filePath(index)))
        if zone is not None:
            self.panel.refuse(zone, "Přejmenovat nelze", Path(self.filePath(index)))
            return False
        if role == Qt.ItemDataRole.EditRole and isinstance(value, str) and not self.isDir(index):
            value = value.strip()
            if not value:
                return False
            value = name_dialog.keep_extension(self.fileName(index), value)  # smazaná koncovka zůstane
        return super().setData(index, value, role)


class RenameDelegate(selection_style.SelectionDelegate):
    """Přejmenování ve stromu (F2): našeptávání podle názvů na stejné úrovni a u souboru
    označený jen název bez koncovky (jako v Průzkumníku). Kreslí se jako ostatní sloupce
    (vzhled výběru)."""

    def createEditor(self, parent, option, index):  # noqa: N802 – Qt
        editor = super().createEditor(parent, option, index)
        model = index.model()
        if isinstance(editor, QLineEdit) and index.column() == 0 and isinstance(model, QFileSystemModel):
            own = model.fileName(index).lower()
            try:
                names = [n for n in os.listdir(Path(model.filePath(index)).parent) if n.lower() != own]
            except OSError:
                names = []
            name_dialog.set_suggestions(editor, names)
        return editor

    def setEditorData(self, editor, index):  # noqa: N802 – Qt
        super().setEditorData(editor, index)
        model = index.model()
        if isinstance(editor, QLineEdit) and isinstance(model, QFileSystemModel):
            name_dialog.select_stem(editor, not model.isDir(index))


class FolderTree(QTreeView):
    """Strom složky s přetahováním: uvnitř stromu přesun, odjinud kopie."""

    def __init__(self, panel: "FolderPanel"):
        super().__init__()
        self.panel = panel
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.CopyAction)
        self.setDropIndicatorShown(False)  # cílovou složku zvýrazní paintEvent
        selection_style.install(self)  # výraznější označení vybraných řádků
        self._drop_index = QPersistentModelIndex()  # složka pod myší při tažení (neplatný = kořen)
        self._drop_active = False

    def drop_index(self, pos) -> QModelIndex:
        """Položka cílové složky pod myší: u souboru jeho složka, mimo položky kořen (neplatný)."""
        index = self.indexAt(pos).siblingAtColumn(0)
        if index.isValid() and not self.model().isDir(index):
            index = index.parent()
        return index if index.isValid() and index != self.rootIndex() else QModelIndex()

    def dragEnterEvent(self, event) -> None:  # noqa: N802 – Qt
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self._drop_active = True
            self._set_drop(self.drop_index(event.position().toPoint()))
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            self._set_drop(self.drop_index(event.position().toPoint()))
            event.setDropAction(Qt.DropAction.MoveAction if event.source() is self
                                else Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._clear_drop()
        event.accept()

    def _set_drop(self, index: QModelIndex) -> None:
        if QModelIndex(self._drop_index) != index:
            self._drop_index = QPersistentModelIndex(index)
            self.viewport().update()

    def _clear_drop(self) -> None:
        self._drop_active = False
        self._drop_index = QPersistentModelIndex()
        self.viewport().update()

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if not self._drop_active:
            return
        painter = QPainter(self.viewport())
        pen = QPen(QColor(self.palette().highlight().color()))
        pen.setWidth(2)
        painter.setPen(pen)
        index = QModelIndex(self._drop_index)
        if index.isValid():
            rect = self.visualRect(index)
            rect.setLeft(0)
            rect.setRight(self.viewport().width() - 1)
        else:  # kořen složky
            rect = self.viewport().rect()
        painter.drawRect(rect.adjusted(1, 1, -1, -1))
        painter.end()

    def dropEvent(self, event) -> None:  # noqa: N802
        self._clear_drop()
        mime = event.mimeData()
        if not mime.hasUrls():
            event.ignore()
            return
        target = self.panel.folder_at(self.indexAt(event.position().toPoint()))
        urls = [Path(u.toLocalFile()) for u in mime.urls() if u.isLocalFile()]
        # uvnitř stromu přesun – chráněné položky (a složky, které je obsahují) jen kopie
        move = event.source() is self and not any(self.panel.modify_blocked(u) for u in urls)
        event.setDropAction(Qt.DropAction.MoveAction if move else Qt.DropAction.CopyAction)
        event.accept()
        # až po skončení tažení (dotaz nesmí blokovat Průzkumník, ze kterého se táhne)
        QTimer.singleShot(0, lambda: self.panel.put(urls, target, move=move))


class FolderPanel(QWidget):
    modified = Signal()  # soubory změněné odsud (i v projektu – vyjmuté a vložené sem)
    # soubor / složka v chráněné oblasti – přepnout do záložky projektu, kam patří
    open_in_project = Signal(object)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.root: Path | None = None
        self.ws_id = ""
        # chráněné oblasti (složky spolupráce) – nastaví okno
        self.zones_get: Callable[[], ProtectedZones | None] = lambda: None
        # ProjectManager záložky (vložení souborů vyjmutých v projektu) – nastaví okno
        self.pm_for: Callable[[str], ProjectManager] | None = None
        self.title = QLabel()
        btn_new = QPushButton("Nová složka")
        btn_new.clicked.connect(lambda: self.create_folder(self.current_folder()))
        btn_explorer = QPushButton("Otevřít v Průzkumníku")
        # v „Tento počítač“ (root=None) otevře souhrn disků (virtuální složka Průzkumníka)
        btn_explorer.clicked.connect(
            lambda: os.startfile(self.root if self.root is not None else "shell:MyComputerFolder"))  # noqa: S606
        # hledání v názvech souborů a složek (i v podsložkách) – jako ve stromu projektu: „obsahuje“,
        # * = cokoliv; nalezené se podbarví žlutě, po pauze se rozbalí jejich složky
        self.found: set[str] = set()       # klíče (_key) nalezených souborů a složek
        self.found_paths: list[Path] = []
        self.search = QLineEdit()
        self.search.setPlaceholderText("Hledat soubor nebo složku…  (* = cokoliv, Esc zruší)")
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(300)
        self.search.textChanged.connect(self._on_search_text)
        self.found_label = QLabel()
        # adresní řádek: ukazuje cestu nakliknuté položky; vložená/napsaná cesta (Enter) strom
        # rozbalí a přesune na ni – typicky cesta zkopírovaná jinde přes „Kopírovat cestu“
        self.address = QLineEdit()
        self.address.setPlaceholderText("Cesta…")
        self.address.returnPressed.connect(self._navigate_address)
        # jako ve stromu projektu (rozbalit vše tu není – složka může být obrovská)
        self.btn_collapse = QToolButton()
        self.btn_collapse.setIcon(tree_icon(expand=False))
        self.btn_collapse.setToolTip("Sbalit všechny složky")
        self.btn_collapse.setAutoRaise(True)
        self.btn_collapse.clicked.connect(lambda: self.tree.collapseAll())
        self._searcher = FolderSearch(self)
        self._searcher.done.connect(self._on_found)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(SEARCH_DELAY_MS)
        self._search_timer.timeout.connect(self.run_search)
        self._expand_timer = QTimer(self)
        self._expand_timer.setSingleShot(True)
        self._expand_timer.setInterval(SEARCH_EXPAND_DELAY_MS)
        self._expand_timer.timeout.connect(self._expand_when_ready)
        self._expand_pending = False
        self._search_ready = True  # výsledek aktuálního hledání je k dispozici
        clear = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        clear.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)  # jen v panelu (pole, strom)
        clear.activated.connect(self.search.clear)
        head = QHBoxLayout()
        head.addWidget(self.title)
        head.addWidget(self.btn_collapse)
        head.addStretch()
        head.addWidget(self.found_label)
        head.addWidget(self.search)
        head.addWidget(btn_new)
        head.addWidget(btn_explorer)
        addr_lay = QHBoxLayout()
        addr_lay.addWidget(QLabel("Cesta:"))
        addr_lay.addWidget(self.address)

        self.model = FolderModel(self)
        self.model.setReadOnly(False)  # přejmenování přímo ve stromu (F2)
        self.model.setFilter(QDir.Filter.AllEntries | QDir.Filter.NoDotAndDotDot | QDir.Filter.Hidden)
        self.tree = FolderTree(self)
        self.tree.setModel(self.model)
        self.tree.selectionModel().selectionChanged.connect(lambda *_a: self._update_address())
        self.tree.selectionModel().currentChanged.connect(lambda *_a: self._update_address())
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setSortingEnabled(True)
        self.tree.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.tree.setEditTriggers(QAbstractItemView.EditTrigger.EditKeyPressed)
        self._rename_delegate = RenameDelegate(self.tree)
        self.tree.setItemDelegateForColumn(0, self._rename_delegate)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.tree.setColumnWidth(0, 360)
        self.tree.doubleClicked.connect(self._open_index)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._context_menu)
        for key, slot in ((QKeySequence.StandardKey.Copy, lambda: self.copy_selected()),
                          (QKeySequence.StandardKey.Cut, lambda: self.copy_selected(cut=True)),
                          (QKeySequence.StandardKey.Paste, lambda: self.paste(self.current_folder())),
                          (QKeySequence(Qt.Key.Key_Delete), lambda: self.delete_selected()),
                          (QKeySequence("Ctrl+Shift+N"), lambda: self.create_folder(self.current_folder()))):
            act = QAction(self.tree)
            act.setShortcut(QKeySequence(key))
            act.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
            act.triggered.connect(slot)
            self.tree.addAction(act)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.addLayout(head)
        layout.addLayout(addr_lay)
        layout.addWidget(self.tree)

    # --- složka ------------------------------------------------------------------

    def set_root(self, path: str, ws_id: str) -> None:
        """path = '' pro systémovou záložku „Tento počítač“ – bez pevného kořene se strom
        zobrazí od disků (všechny lze procházet, hledání je ale jen uvnitř jedné složky, takže
        tady zůstává vypnuté)."""
        self.ws_id = ws_id
        if not path:
            self.root = None
            index = self.model.setRootPath("")
            self.tree.setRootIndex(index)
            self.title.setText("<b>Tento počítač</b> – všechny disky a připojená úložiště")
        else:
            self.root = Path(path)
            index = self.model.setRootPath(str(self.root))
            self.tree.setRootIndex(index)
            exists = self.root.is_dir()
            self.title.setText(f"<b>Složka</b> {self.root}" + ("" if exists else
                               "  <span style='color:#c0392b'>(složka neexistuje)</span>"))
        if self.search.text().strip():
            self.run_search()  # jiná složka – hledat znovu
        self._update_address()

    # --- hledání -----------------------------------------------------------------

    def _on_search_text(self, text: str) -> None:
        self._search_ready = False
        # hned při psaní: informace, že se hledá (výsledek „Nalezeno: N“ přepíše)
        self.found_label.setText(SEARCHING if wildcard_matcher(text) else "")
        self._search_timer.start()   # hledat po krátké pauze v psaní
        self._expand_timer.start()   # rozbalit po delší pauze (jako ve stromu projektu)
        self._expand_pending = False

    def run_search(self) -> None:
        """Spustí hledání podle pole (na pozadí); prázdné pole podbarvení zruší."""
        self._search_timer.stop()
        match = wildcard_matcher(self.search.text())
        if match is None or self.root is None or not self.root.is_dir():
            self._searcher.cancel()
            self._show_found([], False, searched=match is not None)
            return
        self._search_ready = False
        self.found_label.setText(SEARCHING)
        # kořen ve tvaru, v jakém cesty vrací model (dlouhé názvy místo 8.3 – např. ONDREJ~1),
        # aby se nalezené shodovaly s položkami stromu
        self._searcher.start(self._model_root(), match)

    def _model_root(self) -> Path:
        """Kořen složky tak, jak ho vrací model (filePath kořenové položky stromu)."""
        path = self.model.filePath(self.tree.rootIndex())
        return Path(path) if path else self.root

    def _on_found(self, generation: int, found: list, limited: bool) -> None:
        if generation != self._searcher.generation:
            return  # mezitím se hledá něco jiného
        self._show_found(found, limited, searched=True)
        if self._expand_pending:
            self.expand_found()

    def _show_found(self, found: list[Path], limited: bool, searched: bool) -> None:
        self.found_paths = list(found)
        self.found = {_key(p) for p in found}
        self._search_ready = True
        if not searched:
            self.found_label.setText("")
        else:
            self.found_label.setText(f"Nalezeno: {len(found)}" + (" a další – zpřesněte hledání"
                                                                  if limited else ""))
        self.tree.viewport().update()

    def _expand_when_ready(self) -> None:
        if self._search_ready:
            self.expand_found()
        else:
            self._expand_pending = True  # rozbalí se, až hledání doběhne

    def expand_found(self) -> None:
        """Rozbalí složky, ve kterých jsou nalezené soubory a složky (nejvýš EXPAND_LIMIT
        prvních), a posune se na první nalezený; ostatní složky nechá být."""
        self._expand_pending = False
        if self.root is None or not self.found_paths:
            return
        root_key = _key(self._model_root())
        for path in self.found_paths[:EXPAND_LIMIT]:
            folders = []
            parent = path.parent
            while _key(parent) != root_key and parent != parent.parent:
                folders.append(parent)
                parent = parent.parent
            for folder in reversed(folders):
                self.tree.expand(self.model.index(str(folder)))
        self.tree.scrollTo(self.model.index(str(self.found_paths[0])))

    def path_of(self, index: QModelIndex) -> Path:
        return Path(self.model.filePath(index))

    def selected_paths(self) -> list[Path]:
        rows = self.tree.selectionModel().selectedRows(0) if self.tree.selectionModel() else []
        return [self.path_of(i) for i in rows]

    def folder_at(self, index: QModelIndex) -> Path | None:
        """Cílová složka: složka pod myší, u souboru jeho složka, jinak kořen (None v „Tento
        počítač“, když nic není pod myší – tam žádný jednoznačný kořen není)."""
        if not index.isValid():
            return self.root
        path = self.path_of(index)
        return path if path.is_dir() else path.parent

    def current_folder(self) -> Path:
        index = self.tree.currentIndex()
        if not index.isValid() or not self.tree.selectionModel().isSelected(index):
            return self.root
        return self.folder_at(index)

    def _inside(self, path: Path) -> bool:
        """Smí se s cestou v tomto panelu pracovat? V běžné záložce Složka jen uvnitř jejího
        kořene; v „Tento počítač“ (root=None) kdekoliv na disku."""
        return self.root is None or _same_or_inside(path, self.root)

    # --- adresní řádek -----------------------------------------------------------

    def _update_address(self) -> None:
        """Adresní řádek sleduje nakliknutou položku stromu; bez výběru ukazuje kořen."""
        index = self.tree.currentIndex()
        if index.isValid() and self.tree.selectionModel().isSelected(index):
            path = self.path_of(index)
        else:
            path = self.root
        self.address.setText(str(path) if path is not None else "")

    def _navigate_address(self) -> None:
        """Enter v adresním řádku: rozbalí strom a přesune se na vepsanou/vloženou cestu."""
        text = self.address.text().strip().strip('"')
        if not text:
            return
        path = Path(text)
        if not path.exists():
            QMessageBox.warning(self, "Přejít na cestu", f"Cesta neexistuje:\n{path}")
        elif not self._inside(path):
            QMessageBox.warning(self, "Přejít na cestu", f"{path} je mimo tuto záložku.")
        else:
            self.goto(path)
            return
        self._update_address()  # neplatná cesta – vrátit řádek na aktuální výběr

    def goto(self, path: Path) -> None:
        """Rozbalí složky od kořene až po path a vybere ji (bez rozbalení path samotné)."""
        folder = path if path.is_dir() else path.parent
        root_key = _key(self._model_root()) if self.root is not None else None
        folders = []
        while folder != folder.parent and _key(folder) != root_key:
            folders.append(folder)
            folder = folder.parent
        for f in reversed(folders):
            self.tree.expand(self.model.index(str(f)))
        index = self.model.index(str(path))
        if not index.isValid():
            return
        self.tree.setCurrentIndex(index)
        self.tree.selectionModel().select(
            index, self.tree.selectionModel().SelectionFlag.ClearAndSelect
            | self.tree.selectionModel().SelectionFlag.Rows)
        self.tree.scrollTo(index)

    # --- chráněné oblasti ------------------------------------------------------------

    def zones(self) -> ProtectedZones | None:
        return self.zones_get()

    def write_blocked(self, folder: Path) -> Zone | None:
        zones = self.zones()
        return zones.write_blocked(folder, self.root) if zones else None

    def modify_blocked(self, path: Path) -> Zone | None:
        zones = self.zones()
        return zones.modify_blocked(path, self.root) if zones else None

    def refuse(self, zone: Zone, what: str, path: Path | None = None) -> None:
        """Vysvětlení, proč to nejde; u složky záložky nabídne přechod do ní."""
        box = QMessageBox(QMessageBox.Icon.Information, "Chráněná složka",
                          f"{what} – {zone.root} je chráněná ({zone.label}).\n\n"
                          "Soubory projektů se mění jen v záložce projektů (aktivace, odevzdání), "
                          "aby se nic nezměnilo mimo evidenci.", parent=self)
        go = box.addButton(f"Přejít do záložky {zone.ws_name}", QMessageBox.ButtonRole.ActionRole) \
            if zone.ws_id else None
        box.addButton(QMessageBox.StandardButton.Ok)
        box.exec()
        if go is not None and box.clickedButton() is go:
            self.open_in_project.emit(path or zone.root)

    # --- otevření, nová složka, smazání -------------------------------------------------

    def _open_index(self, index: QModelIndex) -> None:
        path = self.path_of(index)
        zones = self.zones()
        if path.is_file() and zones and zones.zone_of(path, self.root) is not None:
            self.open_in_project.emit(path)  # neotevírat – přepnout do projektu
            return
        if path.is_file():
            try:
                os.startfile(path)  # noqa: S606 – výchozí aplikace Windows
            except OSError as e:
                QMessageBox.warning(self, "Otevřít soubor", str(e))

    def create_folder(self, parent: Path | None) -> None:
        if parent is None or not self._inside(parent):
            return
        zone = self.write_blocked(parent)
        if zone is not None:
            self.refuse(zone, "Novou složku sem nelze vytvořit", parent)
            return
        try:  # názvy sousedních složek – nabízejí se při psaní
            siblings = [p.name for p in parent.iterdir() if p.is_dir()]
        except OSError:
            siblings = []
        name, ok = name_dialog.ask_text(self, "Nová složka", f"Název nové složky v {parent}:", "", siblings)
        name = name.strip()
        if not ok or not name:
            return
        try:
            (parent / name).mkdir()
        except OSError as e:
            QMessageBox.critical(self, "Nová složka", str(e))

    def delete_selected(self) -> None:
        paths = [p for p in self.selected_paths() if self._inside(p) and p != self.root]
        if not paths:
            return
        blocked = next(((p, z) for p in paths if (z := self.modify_blocked(p)) is not None), None)
        if blocked is not None:
            self.refuse(blocked[1], f"Smazat {blocked[0].name} nelze", blocked[0])
            return
        shown = "\n".join(p.name for p in paths[:15]) + ("\n…" if len(paths) > 15 else "")
        if QMessageBox.question(self, "Smazat", f"Přesunout do Koše ({len(paths)})?\n\n{shown}") \
                != QMessageBox.StandardButton.Yes:
            return
        try:
            recycle.to_recycle_bin(paths)
        except OSError as e:
            QMessageBox.critical(self, "Smazat", str(e))

    def rename_selected(self) -> None:
        index = self.tree.currentIndex()
        if not index.isValid():
            return
        zone = self.modify_blocked(self.path_of(index))
        if zone is not None:
            self.refuse(zone, "Přejmenovat nelze", self.path_of(index))
            return
        self.tree.edit(index.siblingAtColumn(0))

    # --- schránka --------------------------------------------------------------------

    def copy_selected(self, paths: list[Path] | None = None, cut: bool = False) -> bool:
        paths = self.selected_paths() if paths is None else paths
        if not paths:
            return False
        if cut:  # vyjmout = přesunout – ne chráněné (ani složky, které je obsahují)
            blocked = next(((p, z) for p in paths if (z := self.modify_blocked(p)) is not None), None)
            if blocked is not None:
                self.refuse(blocked[1], f"Vyjmout {blocked[0].name} nelze (kopírovat ano)", blocked[0])
                return False
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
        info = {"ws": self.ws_id, "folder": True, "cut": cut, "paths": [str(p) for p in paths]}
        mime.setData(MIME_CLIPBOARD, json.dumps(info).encode("utf-8"))
        QApplication.clipboard().setMimeData(mime)
        return True

    def can_paste(self) -> bool:
        """Je ve schránce něco k vložení? Konkrétní cílovou složku (a jestli do ní lze zapisovat)
        řeší až místo vložení (viz _context_menu) – v „Tento počítač“ není jeden pevný kořen."""
        mime = QApplication.clipboard().mimeData()
        return mime is not None and mime.hasUrls()

    def paste(self, target: Path | None) -> None:
        mime = QApplication.clipboard().mimeData()
        if target is None or mime is None or not mime.hasUrls():
            return
        urls = [Path(u.toLocalFile()) for u in mime.urls() if u.isLocalFile()]
        info = clipboard_info(mime)
        if info and info.get("cut") and info.get("folder"):        # vyjmuté v záložce Složka
            self.put([Path(p) for p in info["paths"]], target, move=True)
            QApplication.clipboard().clear()
        elif info and info.get("cut") and not info.get("folder"):  # vyjmuté v projektu
            done = self.put(urls, target)
            if done and self._remove_from_project(info, done, target):
                QApplication.clipboard().clear()
                self.modified.emit()  # projekt se změnil – jeho strom v druhém panelu
        else:
            self.put(urls, target)

    def put(self, sources: list[Path], target: Path | None, move: bool = False) -> list[Path] | None:
        """Kopie (nebo přesun) položek do složky target; při shodě názvů se zeptá.
        Vrací zkopírované / přesunuté položky v cíli (None = zrušeno nebo chyba)."""
        if target is None or not self._inside(target) or not sources:
            return None
        zone = self.write_blocked(target)
        if zone is not None:
            self.refuse(zone, "Sem nelze nic vložit", target)
            return None
        if move:
            blocked = next(((p, z) for p in sources if (z := self.modify_blocked(p)) is not None), None)
            if blocked is not None:
                self.refuse(blocked[1], f"Přesunout {blocked[0].name} nelze", blocked[0])
                return None
        title = "Přesunout" if move else "Kopírovat"
        pairs = folder_ops.targets(sources, target)
        overwrite = False
        clashes = folder_ops.conflicts(pairs)
        if clashes:
            box = QMessageBox(QMessageBox.Icon.Question, title,
                              f"V cíli už existuje {len(clashes)} položek se stejným názvem:\n\n"
                              + "\n".join(p.name for p in clashes[:15])
                              + ("\n…" if len(clashes) > 15 else "")
                              + "\n\nPřepsat je, přeskočit, nebo ponechat obě (vložené dostanou "
                                "_copy v názvu)?", parent=self)
            yes = box.addButton("Přepsat", QMessageBox.ButtonRole.YesRole)
            both = box.addButton("Ponechat obě", QMessageBox.ButtonRole.ActionRole)
            no = box.addButton("Přeskočit", QMessageBox.ButtonRole.NoRole)
            box.addButton("Zrušit", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() not in (yes, both, no):
                return None
            overwrite = box.clickedButton() is yes
            if box.clickedButton() is both:
                pairs = folder_ops.keep_both(pairs)
                clashes = []  # nic se nepřeskočí (hlášení přeskočených jen při chybě)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            done, skipped = (folder_ops.move_items if move else folder_ops.copy_items)(pairs, overwrite)
        except OSError as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, title, str(e))
            return None
        QApplication.restoreOverrideCursor()
        if skipped and not (clashes and not overwrite):
            box = QMessageBox(QMessageBox.Icon.Warning, title, f"Přeskočeno: {len(skipped)}", parent=self)
            box.setDetailedText("\n".join(skipped))
            box.exec()
        return done

    def _remove_from_project(self, info: dict, copied: list[Path], target: Path) -> bool:
        """Po vložení vyjmutých souborů projektu: originály v projektu do Koše – jen ty, které
        se skutečně zkopírovaly (přeskočené zůstávají v projektu)."""
        if self.pm_for is None:
            return False
        copied_keys = {os.path.normcase(str(p)) for p in copied}
        done = [rel for rel, out in info["items"]
                if os.path.normcase(str(target / out)) in copied_keys]
        if not done:
            return False
        pm = self.pm_for(info["ws"])
        try:
            if info.get("local_only"):
                pm.delete_local_only(info["project"], done)
            else:
                pm.delete_local(info["project"], done)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Vložit", f"Soubory se zkopírovaly, ale v projektu "
                                                f"{info['project']} se nepodařilo smazat originály:\n{e}")
            return False
        return True

    # --- ZIP -------------------------------------------------------------------------

    def _rel(self, path: Path, root: Path) -> str:
        rel = path.relative_to(root).as_posix()
        return rel + "/" if path.is_dir() else rel

    def zip_paths(self, paths: list[Path]) -> Path | None:
        """Zabalí položky do zipu ve společné nadřazené složce (název viz zip_ops). V „Tento
        počítač“ (root=None, žádný pevný kořen) je tím kořenem společná nadřazená složka
        vybraných položek – výsledek (zip vznikne v této společné složce) je stejný jako
        v běžné záložce Složka."""
        paths = [p for p in paths if self._inside(p) and p != self.root]
        if not paths:
            return None
        if self.root is not None:
            scope_root = self.root
        else:
            try:
                scope_root = Path(os.path.commonpath([str(p.parent) for p in paths]))
            except ValueError:  # položky z různých disků nemají společnou cestu
                QMessageBox.warning(self, "Zabalit do ZIP",
                                    "Vybrané položky jsou na různých discích – nelze je zabalit "
                                    "do jednoho ZIP.")
                return None
        scopes = [self._rel(p, scope_root) for p in paths]
        base = scope_root / zip_ops.zip_base(scopes)
        zone = self.write_blocked(base)
        if zone is not None:
            self.refuse(zone, "Zip sem nelze uložit", base)
            return None
        name = zip_ops.zip_name(scopes, self.root.name if self.root is not None else "") + zip_ops.ZIP_EXT
        dest = base / folder_ops.free_name(name, lambda n: (base / n).exists())
        members = []
        for p in paths:
            files = sorted(f for f in p.rglob("*") if f.is_file()) if p.is_dir() else [p]
            members += [(f, f.relative_to(base).as_posix()) for f in files if f != dest]
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            zip_ops.make_zip(members, dest)
        except (OSError, zip_ops.ZipError) as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "Zabalit do ZIP", str(e))
            return None
        QApplication.restoreOverrideCursor()
        return dest

    def unzip(self, path: Path) -> Path | None:
        """Rozbalí zip do nové složky vedle něj (se stejným názvem jako zip)."""
        if not self._inside(path):
            return None
        zone = self.write_blocked(path.parent)
        if zone is not None:
            self.refuse(zone, "Zip sem nelze rozbalit", path)
            return None
        name = zip_ops.unzip_folder_name(path.name)
        dest = path.parent / folder_ops.free_name(name, lambda n: (path.parent / n).exists(), True)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            zip_ops.extract_zip(path, dest)
        except (OSError, zip_ops.ZipError) as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "Rozbalit ZIP", str(e))
            return None
        QApplication.restoreOverrideCursor()
        return dest

    # --- nabídka ---------------------------------------------------------------------

    def _context_menu(self, pos) -> None:
        index = self.tree.indexAt(pos)
        if index.isValid() and not self.tree.selectionModel().isSelected(index):
            self.tree.selectionModel().select(
                index, self.tree.selectionModel().SelectionFlag.ClearAndSelect
                | self.tree.selectionModel().SelectionFlag.Rows)
            self.tree.setCurrentIndex(index)
        paths = self.selected_paths() if index.isValid() else []
        target = self.folder_at(index)
        many = f" ({len(paths)} označených)" if len(paths) > 1 else ""
        menu = QMenu(self)
        protected = bool(paths) and any(self.modify_blocked(p) for p in paths)
        in_zone = len(paths) == 1 and self.write_blocked(paths[0]) is not None
        act_open = menu.addAction("Přejít do projektu" if in_zone else "Otevřít")
        act_open.setEnabled(len(paths) == 1 and paths[0].is_file())
        menu.addSeparator()
        act_copy = menu.addAction("Kopírovat" + many + "\tCtrl+C")
        act_copy_name = menu.addAction("Kopírovat název" + ("y" if len(paths) > 1 else ""))
        act_copy_name.setEnabled(bool(paths))
        act_cut = menu.addAction("Vyjmout" + many + "\tCtrl+X")
        act_paste = menu.addAction("Vložit\tCtrl+V")
        for act in (act_copy, act_cut):
            act.setEnabled(bool(paths))
        act_paste.setEnabled(target is not None and self.can_paste() and self.write_blocked(target) is None)
        act_cut.setEnabled(bool(paths) and not protected)
        menu.addSeparator()
        act_new = menu.addAction("Nová složka…\tCtrl+Shift+N")
        act_rename = menu.addAction("Přejmenovat\tF2")
        act_rename.setEnabled(len(paths) == 1 and not protected)
        act_delete = menu.addAction("Smazat (do Koše)" + many + "\tDel")
        act_delete.setEnabled(bool(paths) and not protected)
        act_new.setEnabled(target is not None and self.write_blocked(target) is None)
        menu.addSeparator()
        act_zip = menu.addAction("Zabalit do ZIP" + many)
        act_zip.setEnabled(bool(paths))
        act_unzip = None
        if len(paths) == 1 and paths[0].is_file() and zip_ops.is_zip(paths[0].name):
            act_unzip = menu.addAction("Rozbalit ZIP")
        chosen = menu.exec(self.tree.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if chosen is act_open:
            self._open_index(index)
        elif chosen is act_copy:
            self.copy_selected(paths)
        elif chosen is act_copy_name:
            QApplication.clipboard().setText("\n".join(p.name for p in paths))
        elif chosen is act_cut:
            self.copy_selected(paths, cut=True)
        elif chosen is act_paste:
            self.paste(target)
        elif chosen is act_new:
            self.create_folder(target)
        elif chosen is act_rename:
            self.rename_selected()
        elif chosen is act_delete:
            self.delete_selected()
        elif chosen is act_zip:
            self.zip_paths(paths)
        elif chosen is act_unzip:
            self.unzip(paths[0])
