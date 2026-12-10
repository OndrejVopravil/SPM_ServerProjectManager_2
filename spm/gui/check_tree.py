"""Strom složek a souborů se zaškrtávátky (výběr při aktivaci, převzetí a odevzdání).

Zaškrtnutí složky vybere celý její obsah, podsložku pak lze odškrtnout (tristate).
Položky mají klíč; strom hlásí změnu výběru signálem toggled(klíč, zaškrtnuto).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from PySide6.QtCore import QItemSelectionModel, QPoint, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QIcon, QImage, QPixmap
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTreeWidget, QTreeWidgetItem, QWidget

from . import icons, selection_style

KEY_ROLE = Qt.ItemDataRole.UserRole
PATH_ROLE = Qt.ItemDataRole.UserRole + 1
SAVED_FOREGROUND_ROLE = Qt.ItemDataRole.UserRole + 2  # barvy textu před podbarvením hledáním


def all_items(tree: QTreeWidget) -> list[QTreeWidgetItem]:
    """Všechny položky stromu shora dolů (jako QTreeWidgetItemIterator).

    QTreeWidgetItemIterator se z Pythonu nepoužívá: registruje se u modelu stromu a ten ho
    při mazání položek přepočítává – iterátor, který z Pythonu zůstal viset (nedokončený
    generátor), pak při QTreeWidget.clear() sáhl do uvolněné paměti a shodil proces."""
    result: list[QTreeWidgetItem] = []
    stack = [tree.topLevelItem(i) for i in range(tree.topLevelItemCount() - 1, -1, -1)]
    while stack:
        item = stack.pop()
        result.append(item)
        stack.extend(item.child(i) for i in range(item.childCount() - 1, -1, -1))
    return result


def in_scope(path: str, scope: str | list[str] | tuple[str, ...] | None) -> bool:
    """Patří soubor do předvýběru? scope = cesta souboru, nebo složky zakončená '/',
    případně seznam takových (víc označených položek ve stromu)."""
    if not scope:
        return False
    if not isinstance(scope, str):
        return any(in_scope(path, s) for s in scope)
    return path.startswith(scope) if scope.endswith("/") else path == scope


@dataclass
class TreeEntry:
    path: str                               # relativní cesta s '/'
    key: str                                # klíč pro výběr
    columns: list[str] = field(default_factory=list)  # text dalších sloupců
    enabled: bool = True                    # False = nelze vybrat (např. drží jiný uživatel)
    color: QColor | None = None             # barva textu dalších sloupců
    color_name: bool = False                # obarvit barvou i název souboru
    name_color: QColor | None = None        # vlastní barva názvu (přednost před color_name)
    file_path: str | None = None            # skutečný soubor na disku – pro jeho vlastní ikonu
    tooltip: str = ""
    folder: bool = False                    # položka je (prázdná) složka – path končí '/' 


class CheckTree(QTreeWidget):
    toggled = Signal(str, bool)

    def __init__(self, headers: list[str], checkable: bool = True, parent: QWidget | None = None):
        super().__init__(parent)
        self.checkable = checkable
        self.default_expanded = True  # složky, o kterých strom ještě neví, rozbalit?
        self.setHeaderLabels(headers)
        self.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for i in range(1, len(headers)):
            self.header().setSectionResizeMode(i, QHeaderView.ResizeMode.ResizeToContents)
        self._items: dict[str, QTreeWidgetItem] = {}
        self._by_file: dict[str, QTreeWidgetItem] = {}  # soubor na disku -> položka (pro ikonu)
        self.itemChanged.connect(self._on_changed)
        selection_style.install(self)  # výraznější označení vybraných řádků
        self._shell_icons = icons.shell_icons_available()
        if self._shell_icons:
            icons.loader().loaded.connect(self._on_icon)
        # pohled (horní položka, aktuální a vybrané), který se po naplnění nepodařilo obnovit,
        # protože položka v obsahu dočasně chyběla (neúplné načtení) – zkusí se při dalším
        # naplnění; zapomene se, jakmile uživatel sám posune strom nebo změní aktuální položku
        self._pending_view: dict | None = None
        # rozbalení složek podle cest – přežije i prázdné nebo neúplné mezinačtení
        self._expanded: dict[str, bool] = {}
        self.verticalScrollBar().actionTriggered.connect(self._forget_pending_view)
        self.currentItemChanged.connect(self._forget_pending_view)

    # --- zachování pohledu při novém naplnění ------------------------------

    def _forget_pending_view(self, *_args) -> None:
        self._pending_view = None

    def _capture_view(self) -> dict | None:
        """Co uživatel ve stromu vidí: cesta horní viditelné položky, aktuální a vybrané
        položky a vodorovný posun. Prázdný strom nemá co zachovat (None)."""
        if self.topLevelItemCount() == 0:
            return None
        top = self.itemAt(QPoint(1, 1))
        current = self.currentItem()
        return {"top": top.data(0, PATH_ROLE) if top is not None else None,
                "current": current.data(0, PATH_ROLE) if current is not None else None,
                "selected": [item.data(0, PATH_ROLE) for item in self.selectedItems()],
                "h": self.horizontalScrollBar().value()}

    def _restore_view(self, view: dict) -> bool:
        """Obnoví pohled podle cest. Vrací True, když se našla horní položka (jinak se strom
        aspoň posune na její nejbližší existující nadřazenou složku)."""
        by_path = {item.data(0, PATH_ROLE): item for item in all_items(self)}
        current = by_path.get(view["current"])
        if current is not None:
            self.setCurrentItem(current, 0, QItemSelectionModel.SelectionFlag.NoUpdate)
        for path in view["selected"]:
            if path in by_path:
                by_path[path].setSelected(True)
        top_path = view["top"]
        if top_path is None:
            return True
        top, exact = by_path.get(top_path), True
        if top is None:  # položka (zatím) chybí – aspoň její nejbližší složka
            exact = False
            parts = top_path.rstrip("/").split("/")[:-1]
            while parts and top is None:
                top = by_path.get("/".join(parts) + "/")
                parts.pop()
        if top is not None:
            self.scrollToItem(top, QAbstractItemView.ScrollHint.PositionAtTop)
            self.horizontalScrollBar().setValue(view["h"])
        return exact

    # --- naplnění --------------------------------------------------------

    def set_entries(self, entries: list[TreeEntry], checked: set[str] = frozenset(),
                    keep_view: bool = True) -> None:
        # sbalené / rozbalené složky zůstanou po novém naplnění tak, jak je uživatel nechal
        # (obnovení stromu stejného projektu); nové složky podle default_expanded.
        # keep_view: zachovat i posun, aktuální a vybrané položky (podle cest) – False při
        # zobrazení jiného obsahu (jiný projekt), ten začíná nahoře
        current = {item.data(0, PATH_ROLE): item.isExpanded() for item in self._folder_items()}
        if keep_view:
            view = self._pending_view or self._capture_view()
            self._expanded.update(current)
        else:
            view = self._pending_view = None
            self._expanded = {}
        previous = self._expanded
        self.blockSignals(True)
        self.clear()
        self._items.clear()
        self._by_file.clear()
        folders: dict[str, QTreeWidgetItem] = {}
        extra = self.columnCount() - 1
        dir_icon = icons.folder_icon()
        bold = QFont(self.font())
        bold.setBold(True)
        to_load: list[str] = []

        def folder(path: str) -> QTreeWidgetItem | None:
            if not path:
                return None
            if path not in folders:
                parent_path, _, name = path.rpartition("/")
                parent = folder(parent_path)
                item = QTreeWidgetItem([name] + [""] * extra)
                item.setData(0, PATH_ROLE, path + "/")
                if dir_icon.isNull():
                    item.setFont(0, bold)  # ikony nejsou k dispozici – složky aspoň tučně
                else:
                    item.setIcon(0, dir_icon)
                if self.checkable:
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsAutoTristate)
                    item.setCheckState(0, Qt.CheckState.Unchecked)
                (parent.addChild(item) if parent else self.addTopLevelItem(item))
                folders[path] = item
            return folders[path]

        for e in sorted(entries, key=lambda e: e.path.lower()):
            if e.folder:  # složka bez souborů (např. nově vytvořená)
                item = folder(e.path.rstrip("/"))
                for i, text in enumerate(e.columns[:extra]):
                    item.setText(i + 1, text)
                    if e.color is not None:
                        item.setForeground(i + 1, e.color)
                if e.tooltip:
                    for c in range(extra + 1):
                        item.setToolTip(c, e.tooltip)
                continue
            parent_path, _, name = e.path.rpartition("/")
            parent = folder(parent_path)
            item = QTreeWidgetItem([name] + (e.columns + [""] * extra)[:extra])
            item.setData(0, KEY_ROLE, e.key)
            item.setData(0, PATH_ROLE, e.path)
            if e.tooltip:
                item.setToolTip(0, e.tooltip)
            for i, text in enumerate(e.columns[:extra]):  # úzký sloupec: celý text v bublině
                if text:
                    item.setToolTip(i + 1, e.tooltip or text)
            icon = None
            if e.file_path and self._shell_icons and icons.has_per_file_icon(name):
                icon = icons.loader().cached(e.file_path)
                if icon is None:
                    self._by_file[e.file_path] = item
                    to_load.append(e.file_path)
            item.setIcon(0, icon or icons.extension_icon(name))
            if e.color is not None:
                for c in range(0 if e.color_name else 1, extra + 1):
                    item.setForeground(c, e.color)
            if e.name_color is not None:
                item.setForeground(0, e.name_color)
            if not e.enabled:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled & ~Qt.ItemFlag.ItemIsUserCheckable)
            elif self.checkable:
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(0, Qt.CheckState.Checked if e.key in checked else Qt.CheckState.Unchecked)
            (parent.addChild(item) if parent else self.addTopLevelItem(item))
            self._items[e.key] = item
        self.sortItems(0, Qt.SortOrder.AscendingOrder)
        for item in folders.values():
            item.setExpanded(previous.get(item.data(0, PATH_ROLE), self.default_expanded))
        if view is not None:  # se zablokovanými signály – výběr se z pohledu okna nezměnil
            self._pending_view = None if self._restore_view(view) else view
        self.blockSignals(False)
        if to_load:
            icons.loader().request(to_load)

    def set_column_texts(self, column: int, texts: dict[str, tuple],
                         color: QColor | None = None) -> None:
        """Doplní text (a tooltip) sloupce podle cesty – soubor 'a/b.nc', složka 'a/'.
        Hodnota (text, tooltip) nebo (text, tooltip, barva) – barva místo výchozí color."""
        self.blockSignals(True)
        for item in all_items(self):
            text, tip, *own = texts.get(item.data(0, PATH_ROLE), ("", ""))
            item.setText(column, text)
            item.setToolTip(column, tip or text)
            use = own[0] if own and own[0] is not None else color
            if use is not None and text:
                item.setForeground(column, use)
        self.blockSignals(False)

    def highlight(self, match, color: QColor) -> list[QTreeWidgetItem]:
        """Podbarví soubory i složky, jejichž název odpovídá match(název) (None = zrušit
        podbarvení).
        Text podbarvených je černý (čitelný na světlém pozadí i v tmavém motivu); po zrušení
        se vrátí původní barva textu. Vrací podbarvené položky."""
        found = []
        empty = QBrush()
        black = QBrush(QColor("black"))
        columns = range(self.columnCount())
        self.blockSignals(True)
        for item in all_items(self):
            hit = match is not None and match(item.text(0))
            saved = item.data(0, SAVED_FOREGROUND_ROLE)
            if hit:
                if saved is None:  # původní barvy textu – jen poprvé
                    item.setData(0, SAVED_FOREGROUND_ROLE, [item.foreground(c) for c in columns])
                for c in columns:
                    item.setBackground(c, QBrush(color))
                    item.setForeground(c, black)
                found.append(item)
            else:
                for c in columns:
                    item.setBackground(c, empty)
                if saved is not None:
                    for c, brush in zip(columns, saved):
                        item.setForeground(c, brush)
                    item.setData(0, SAVED_FOREGROUND_ROLE, None)
        self.blockSignals(False)
        return found

    def _on_icon(self, path: str, image: QImage) -> None:
        """Doručena skutečná ikona souboru z vlákna na pozadí."""
        item = self._by_file.pop(path, None)
        if item is not None:
            self.blockSignals(True)
            item.setIcon(0, QIcon(QPixmap.fromImage(image)))
            self.blockSignals(False)

    # --- výběr -----------------------------------------------------------

    def _folder_items(self) -> list[QTreeWidgetItem]:
        return [item for item in all_items(self) if not item.data(0, KEY_ROLE)]

    def find_folder(self, path: str) -> QTreeWidgetItem | None:
        """Položka složky podle cesty ('a/b/')."""
        return next((item for item in self._folder_items() if item.data(0, PATH_ROLE) == path), None)

    def leaf_items(self) -> list[QTreeWidgetItem]:
        return [item for item in all_items(self) if item.data(0, KEY_ROLE)]

    def _selectable(self, item: QTreeWidgetItem) -> bool:
        return bool(item.flags() & Qt.ItemFlag.ItemIsUserCheckable)

    def checked_keys(self) -> list[str]:
        return [i.data(0, KEY_ROLE) for i in self.leaf_items()
                if self._selectable(i) and i.checkState(0) == Qt.CheckState.Checked]

    def set_all(self, on: bool) -> None:
        """Zaškrtne / odškrtne všechny vybratelné soubory (a nahlásí změny)."""
        state = Qt.CheckState.Checked if on else Qt.CheckState.Unchecked
        for item in self.leaf_items():
            if self._selectable(item):
                item.setCheckState(0, state)

    def set_key_checked(self, key: str, on: bool) -> None:
        """Nastaví stav položky bez hlášení (synchronizace s jiným stromem)."""
        item = self._items.get(key)
        if item is None or not self._selectable(item):
            return
        self.blockSignals(True)
        item.setCheckState(0, Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        self.blockSignals(False)
        self.viewport().update()

    def _on_changed(self, item: QTreeWidgetItem, column: int) -> None:
        key = item.data(0, KEY_ROLE)
        if key and column == 0 and self._selectable(item):
            self.toggled.emit(key, item.checkState(0) == Qt.CheckState.Checked)
