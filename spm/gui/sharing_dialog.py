"""Okno Sdílené šablony – správa sdílených prostorů, zveřejňování a odběr položek (viz
spm/sharing.py). Otevírá se z hlavního okna, nezávisle na záložkách projektů."""

from __future__ import annotations

import os
import sqlite3
from html import escape
from pathlib import Path

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPalette, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..scanner import list_files
from ..sharing import (
    DOWNLOAD,
    FILE,
    FILTER_ALL,
    FILTER_EXCLUDE,
    FILTER_INCLUDE,
    FOLDER,
    UPLOAD,
    ShareError,
    ShareItem,
    TargetExistsError,
    file_selected,
    filter_label,
    format_exts,
    normalize_filter,
    parse_extensions,
    same_path,
    split_exts,
)
from .tab_bar import is_dark
from .timeline_style import date_time


def role_color(widget: QWidget, role: str | None) -> QColor:
    """Barva role položky v seznamu: zveřejňuji = zelená, odebírám = modrá, bez role = šedá –
    čitelná, ne bledá jako zakázaná položka (podle světlého / tmavého vzhledu)."""
    dark = is_dark(widget)
    if role == UPLOAD:
        return QColor("#3ee089" if dark else "#1e8a4c")
    if role == DOWNLOAD:
        return QColor("#2bb3ff" if dark else "#1f6fc0")
    return QColor("#9a9a9a" if dark else "#6e6e6e")


def role_icon(color: QColor, role: str | None, size: int = 16) -> QIcon:
    """Šipka nahoru (zveřejňuji – nahrávám) / dolů (odebírám – stahuji); bez role prázdná
    ikona stejné velikosti, aby názvy v seznamu lícovaly."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    if role in (UPLOAD, DOWNLOAD):
        s = size / 16
        up = [(8, 1), (14.5, 8), (10.5, 8), (10.5, 15), (5.5, 15), (5.5, 8), (1.5, 8)]
        points = up if role == UPLOAD else [(x, 16 - y) for x, y in up]
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPolygon(QPolygonF([QPointF(x * s, y * s) for x, y in points]))
        painter.end()
    return QIcon(pixmap)


def file_target_fixed(parent: QWidget, edit: QLineEdit, item: ShareItem) -> bool:
    """U šablony typu soubor musí cesta vést na soubor včetně názvu. Je-li zadaná cesta
    existující složka, doplní do pole název souboru (podle zdroje zakladatele) a vrátí True –
    uživatel cestu zkontroluje a potvrdí znovu."""
    path = edit.text().strip()
    if item.kind != FILE or not os.path.isdir(path):
        return False
    name = Path(item.source_hint).name if item.source_hint else item.name
    edit.setText(os.path.join(os.path.normpath(path), name))
    QMessageBox.information(parent, parent.windowTitle(),
                            "Zadaná cesta je složka – šablona se stahuje jako soubor, proto jsem doplnil "
                            f"jeho název:\n\n{edit.text()}\n\nZkontrolujte cestu a potvrďte znovu.")
    return True


def confirm_replace(parent: QWidget, error: TargetExistsError) -> bool:
    return QMessageBox.question(
        parent, parent.windowTitle(),
        f"{error}\n\nPůvodní verze se přesunou do Koše. Pokračovat?",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes


REVISION_COLUMNS = ["Revize", "Kdy", "Kdo", "Komentář"]
SUBSCRIBER_COLUMNS = ["Kdo", "Role", "Má revizi", "Aktuální", "Naposledy"]


FILTER_CHOICES = [(FILTER_ALL, "Všechny soubory"),
                  (FILTER_EXCLUDE, "Všechny kromě přípon"),
                  (FILTER_INCLUDE, "Jen soubory s příponami")]


class NewItemDialog(QDialog):
    """Název a popis nové sdílené položky; u složky navíc filtr přípon (s náhledem počtu
    sdílených souborů, je-li známa místní složka source)."""

    def __init__(self, title: str, parent: QWidget | None = None, kind: str = FILE,
                 source: Path | None = None, filter_mode: str = FILTER_ALL, filter_exts: str = ""):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(460, 300)
        self.name = QLineEdit()
        self.description = QPlainTextEdit()
        self.description.setPlaceholderText("Popis (nepovinný) – k čemu šablona slouží")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Název:"))
        layout.addWidget(self.name)
        layout.addWidget(QLabel("Popis:"))
        layout.addWidget(self.description, 1)
        self.filter_mode: QComboBox | None = None
        self.filter_exts: QLineEdit | None = None
        self._source = Path(source) if source else None
        self._source_names: list[str] | None = None  # názvy souborů zdroje (načtou se jednou)
        if kind == FOLDER:
            self._filter_rows(layout, filter_mode, filter_exts)
        layout.addWidget(buttons)
        self.name.setFocus()

    def _filter_rows(self, layout: QVBoxLayout, mode: str, exts: str) -> None:
        layout.addWidget(QLabel("Které soubory ze složky sdílet:"))
        self.filter_mode = QComboBox()
        for value, text in FILTER_CHOICES:
            self.filter_mode.addItem(text, value)
        self.filter_mode.setCurrentIndex(max(0, self.filter_mode.findData(mode)))
        self.filter_exts = QLineEdit(format_exts(split_exts(exts)))
        self.filter_exts.setPlaceholderText("přípony, např.: pdf; ini")
        row = QHBoxLayout()
        row.addWidget(self.filter_mode)
        row.addWidget(self.filter_exts, 1)
        layout.addLayout(row)
        self.filter_preview = QLabel()
        self.filter_preview.setWordWrap(True)
        layout.addWidget(self.filter_preview)
        self.filter_mode.currentIndexChanged.connect(self._update_filter)
        self.filter_exts.textChanged.connect(self._update_filter)
        self._update_filter()

    def filter_values(self) -> tuple[str, str]:
        """(režim, text přípon) – u souboru (FILTER_ALL, "")."""
        if self.filter_mode is None:
            return FILTER_ALL, ""
        return self.filter_mode.currentData(), self.filter_exts.text().strip()

    def _selected_count(self) -> tuple[int, int] | None:
        """(vybráno, celkem) souborů zdroje podle filtru; None = zdroj tu není nebo filtr je neplatný."""
        if self._source is None or not self._source.is_dir():
            return None
        if self._source_names is None:
            try:
                self._source_names = [p.name for p in list_files(self._source)]
            except OSError:
                self._source_names = []
        mode, text = self.filter_values()
        try:
            exts = parse_extensions(text)
        except ShareError:
            return None
        chosen = sum(1 for n in self._source_names if file_selected(n, mode, exts))
        return chosen, len(self._source_names)

    def _update_filter(self) -> None:
        mode, text = self.filter_values()
        self.filter_exts.setEnabled(mode != FILTER_ALL)
        notes = ["Systémové soubory (desktop.ini, Thumbs.db, ~$…, *.tmp) se nesdílejí nikdy."]
        try:
            parse_extensions(text)
        except ShareError as e:
            notes.insert(0, str(e))
        count = self._selected_count()
        if count is not None:
            notes.insert(0, f"Sdílet se bude {count[0]} z {count[1]} souborů složky.")
        self.filter_preview.setText("\n".join(notes))

    def _accept(self) -> None:
        if not self.name.text().strip():
            QMessageBox.warning(self, self.windowTitle(), "Zadejte název.")
            return
        if self.filter_mode is not None:
            mode, text = self.filter_values()
            try:
                normalize_filter(FOLDER, mode, text)
            except ShareError as e:
                QMessageBox.warning(self, self.windowTitle(), str(e))
                return
            count = self._selected_count()
            if count is not None and count[0] == 0:
                QMessageBox.warning(self, self.windowTitle(),
                                    "Filtru neodpovídá ve složce žádný soubor – zkontrolujte přípony.")
                return
        self.accept()

    def values(self) -> tuple[str, str]:
        return self.name.text().strip(), self.description.toPlainText().strip()


class EditItemDialog(NewItemDialog):
    """Úprava položky: název, popis a moje místní cesta – odkud se šablona nahrává, nebo kam se
    stahuje (jen tento počítač). U zveřejňované je zdroj zároveň referenční cestou (mění ji jen
    vydavatel); ostatním se referenční cesta jen ukáže. U odběru volba sledovat cestu
    vydavatele."""

    def __init__(self, item: ShareItem, link: dict | None, parent: QWidget | None = None):
        source = Path(link["local_path"]) if link and link["role"] == UPLOAD else None
        super().__init__(f"Upravit – {item.name}", parent, kind=item.kind, source=source,
                         filter_mode=item.filter_mode, filter_exts=item.filter_exts)
        self.resize(560, 460 if item.kind == FOLDER else 400)
        self.kind = item.kind
        self.role = link["role"] if link else None
        self.name.setText(item.name)
        self.description.setPlainText(item.description)
        what = "soubor" if item.kind == FILE else "složka"
        self.path: QLineEdit | None = None
        self.follow: QCheckBox | None = None
        self.item = item
        if self.role == UPLOAD:
            self.path = self._path_row(
                f"Odkud se nahrává ({what} na tomto počítači) – změny v něm se nabídnou jako nová "
                "revize; zároveň referenční cesta pro odběratele. Při změně se odběratelům, kteří "
                "mají šablonu na stejné cestě, nabídne přesun odběru:", link["local_path"], must_exist=True)
            return
        self._add_note(f"Referenční cesta (mění ji jen vydavatel): {item.source_hint or '–'}")
        if self.role == DOWNLOAD:
            self.path = self._path_row(
                f"Kam se stahuje ({what} na tomto počítači) – při změně se sem rovnou stáhne aktuální "
                "revize:", link["local_path"], must_exist=False)
            self.follow = QCheckBox("Sledovat cestu vydavatele – když šablonu přesune (např. do složky "
                                    "nové verze programu), nabídne se přesun odběru")
            # odběr ze starší verze (bez „follow“): výchozí – sleduje, má-li cestu vydavatele
            self._link = link
            self.follow.setChecked(link.get("follow", same_path(link["local_path"], item.source_hint)))
            self._initial_follow = self.follow.isChecked()
            self.layout().insertWidget(self.layout().count() - 1, self.follow)
            self.path.textChanged.connect(self._update_follow)
            self._update_follow()
        else:
            self._add_note("Tento počítač položku nezveřejňuje ani neodebírá – místní cesta se nastaví "
                           "až tlačítkem Odebírat… nebo Zveřejňovat odtud….")

    def _add_note(self, text: str) -> None:
        note = QLabel(text)
        note.setWordWrap(True)
        note.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.layout().insertWidget(self.layout().count() - 1, note)

    def _update_follow(self) -> None:
        """Sledovat lze jen odběr na stejné cestě, jakou má vydavatel (nebo měl – odběr čekající
        na přesun). Nově zadaná cesta vydavatele sledování zapne, jako v okně Odebírat."""
        path = self.path.text().strip()
        same = same_path(path, self.item.source_hint)
        allowed = same or same_path(path, self._link.get("hint", ""))
        if same and not self.follow.isEnabled():
            self.follow.setChecked(True)
        self.follow.setEnabled(allowed)
        self.follow.setToolTip("" if allowed else "Jen když je cesta odběru shodná s referenční cestou "
                                                  "vydavatele.")

    def follow_value(self) -> bool | None:
        """Sledovat cestu vydavatele (None = beze změny: volba tu není – nejde o odběr –, nebo ji
        uživatel ani cestu nezměnil)."""
        if self.follow is None:
            return None
        value = self.follow.isChecked() and self.follow.isEnabled()
        if value == self._initial_follow and same_path(self.local_path(), self._link["local_path"]):
            return None
        return value

    def _path_row(self, text: str, value: str, must_exist: bool) -> QLineEdit:
        label = QLabel(text)
        label.setWordWrap(True)
        edit = QLineEdit(value)
        browse = QPushButton("Procházet…")
        browse.clicked.connect(lambda: self._browse(edit, must_exist))
        row = QHBoxLayout()
        row.addWidget(edit, 1)
        row.addWidget(browse)
        layout = self.layout()
        layout.insertWidget(layout.count() - 1, label)
        layout.insertLayout(layout.count() - 1, row)
        return edit

    def _browse(self, edit: QLineEdit, must_exist: bool) -> None:
        current = edit.text().strip()
        if self.kind == FOLDER:
            path = QFileDialog.getExistingDirectory(self, self.windowTitle(), current)
        elif must_exist:
            path, _ = QFileDialog.getOpenFileName(self, self.windowTitle(), current)
        else:
            path, _ = QFileDialog.getSaveFileName(self, self.windowTitle(), current)
        if path:
            edit.setText(os.path.normpath(path))

    def _accept(self) -> None:
        if self.path is not None and not self.path.text().strip():
            QMessageBox.warning(self, self.windowTitle(), "Zadejte cestu.")
            return
        if self.path is not None and not os.path.isabs(self.path.text().strip()):
            QMessageBox.warning(self, self.windowTitle(), "Zadejte úplnou cestu (včetně disku).")
            return
        if self.role == DOWNLOAD and file_target_fixed(self, self.path, self.item):
            return
        super()._accept()

    def local_path(self) -> str | None:
        return self.path.text().strip() if self.path is not None else None


class SubscribeDialog(QDialog):
    """Kam odebíranou položku stahovat – výchozí návrh podle cesty zakladatele (item.source_hint),
    uživatel si ji může nastavit kamkoliv."""

    def __init__(self, item: ShareItem, parent: QWidget | None = None):
        super().__init__(parent)
        self.kind = item.kind
        self.item = item
        self.setWindowTitle(f"Odebírat – {item.name}")
        self.resize(560, 140)
        if item.kind == FILE:
            text = ("Celá cesta k souboru <b>včetně jeho názvu</b>, kam se má šablona stahovat (soubor "
                    "se při každé aktualizaci nahradí). Návrh podle toho, odkud ji zveřejnil zakladatel "
                    "– upravte podle svého disku:")
        else:
            text = (f"Složka, kam se má šablona stahovat (soubory: {escape(item.filter_label)}). Při "
                    "aktualizaci se v ní přepíší jen soubory šablony, vaše ostatní soubory zůstanou. "
                    "Návrh podle toho, odkud ji zveřejnil zakladatel – upravte podle svého disku:")
        hint = QLabel(text)
        hint.setWordWrap(True)
        self.path = QLineEdit(item.source_hint)
        browse = QPushButton("Procházet…")
        browse.clicked.connect(self._browse)
        row = QHBoxLayout()
        row.addWidget(self.path, 1)
        row.addWidget(browse)
        self.follow_note = QLabel()
        self.follow_note.setWordWrap(True)
        self.path.textChanged.connect(self._update_follow_note)
        self._update_follow_note()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Odebírat")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(hint)
        layout.addLayout(row)
        layout.addWidget(self.follow_note)
        layout.addStretch()
        layout.addWidget(buttons)

    def _update_follow_note(self) -> None:
        if same_path(self.path.text().strip(), self.item.source_hint):
            self.follow_note.setText("Stejná cesta jako u vydavatele – když šablonu přesune (např. do "
                                     "složky nové verze programu), nabídne se přesun odběru.")
        else:
            self.follow_note.setText("Jiná cesta než u vydavatele – odběr zůstane na této cestě, i když "
                                     "vydavatel šablonu přesune.")

    def _browse(self) -> None:
        if self.kind == FILE:
            start = str(Path(self.path.text()).parent) if self.path.text() else ""
            path, _ = QFileDialog.getSaveFileName(self, "Kam stahovat", start)
        else:
            path = QFileDialog.getExistingDirectory(self, "Kam stahovat", self.path.text())
        if path:
            self.path.setText(os.path.normpath(path))

    def _accept(self) -> None:
        if not self.path.text().strip():
            QMessageBox.warning(self, self.windowTitle(), "Zadejte cestu.")
            return
        if not os.path.isabs(self.path.text().strip()):
            QMessageBox.warning(self, self.windowTitle(), "Zadejte úplnou cestu (včetně disku).")
            return
        if file_target_fixed(self, self.path, self.item):
            return
        self.accept()

    def local_path(self) -> str:
        return self.path.text().strip()


class SharingDialog(QDialog):
    def __init__(self, manager, parent: QWidget | None = None):
        super().__init__(parent)
        self.manager = manager
        self.setWindowTitle("Sdílené šablony")
        self.resize(1150, 680)

        # --- prostory ---
        spaces_box = QWidget()
        slay = QVBoxLayout(spaces_box)
        slay.setContentsMargins(0, 0, 0, 0)
        slay.addWidget(QLabel("<b>Sdílené prostory</b>"))
        self.spaces = QListWidget()
        self.spaces.currentItemChanged.connect(lambda *_: self.reload_items())
        slay.addWidget(self.spaces, 1)
        row = QHBoxLayout()
        btn_add_space = QPushButton("Přidat prostor…")
        btn_add_space.clicked.connect(self.add_space)
        btn_remove_space = QPushButton("Odebrat…")
        btn_remove_space.clicked.connect(self.remove_space)
        row.addWidget(btn_add_space)
        row.addWidget(btn_remove_space)
        slay.addLayout(row)

        # --- položky ---
        items_box = QWidget()
        ilay = QVBoxLayout(items_box)
        ilay.setContentsMargins(0, 0, 0, 0)
        ilay.addWidget(QLabel("<b>Položky</b>"))
        self.items = QListWidget()
        self.items.currentItemChanged.connect(lambda *_: self.reload_details())
        self.items.itemDoubleClicked.connect(lambda *_: self.edit_item())
        ilay.addWidget(self.items, 1)
        up, down, none = (role_color(self, r).name() for r in (UPLOAD, DOWNLOAD, None))
        self.items_legend = QLabel(
            f'<span style="color:{up}"><b>↑</b> zveřejňuji</span> &nbsp; '
            f'<span style="color:{down}"><b>↓</b> odebírám</span> &nbsp; '
            f'<span style="color:{none}">šedě – jen k dispozici</span>')
        ilay.addWidget(self.items_legend)
        row = QHBoxLayout()
        btn_add_file = QPushButton("Přidat soubor…")
        btn_add_file.clicked.connect(lambda: self.add_item(FILE))
        btn_add_folder = QPushButton("Přidat složku…")
        btn_add_folder.clicked.connect(lambda: self.add_item(FOLDER))
        row.addWidget(btn_add_file)
        row.addWidget(btn_add_folder)
        ilay.addLayout(row)
        self.btn_edit_item = QPushButton("Upravit…")
        self.btn_edit_item.setToolTip("Název a popis položky, místní cesta – odkud se nahrává / kam se stahuje")
        self.btn_edit_item.clicked.connect(self.edit_item)
        self.btn_remove_item = QPushButton("Smazat položku…")
        self.btn_remove_item.clicked.connect(self.remove_item)
        row = QHBoxLayout()
        row.addWidget(self.btn_edit_item)
        row.addWidget(self.btn_remove_item)
        ilay.addLayout(row)

        # --- detail ---
        detail_box = QWidget()
        dlay = QVBoxLayout(detail_box)
        dlay.setContentsMargins(6, 0, 0, 0)
        self.detail_title = QLabel()
        self.detail_title.setWordWrap(True)
        dlay.addWidget(self.detail_title)
        row = QHBoxLayout()
        self.btn_subscribe = QPushButton("Odebírat…")
        self.btn_subscribe.clicked.connect(self.subscribe_item)
        self.btn_unsubscribe = QPushButton("Zrušit odběr…")
        self.btn_unsubscribe.clicked.connect(self.unsubscribe_item)
        self.btn_adopt = QPushButton("Zveřejňovat odtud…")
        self.btn_adopt.setToolTip("Tento počítač bude k položce nahrávat nové revize – např. po ztrátě "
                                  "nastavení u zakladatele nebo při práci z jiného počítače")
        self.btn_adopt.clicked.connect(self.adopt_item)
        self.btn_open = QPushButton("Otevřít umístění")
        self.btn_open.clicked.connect(self.open_location)
        row.addWidget(self.btn_subscribe)
        row.addWidget(self.btn_unsubscribe)
        row.addWidget(self.btn_adopt)
        row.addWidget(self.btn_open)
        row.addStretch()
        dlay.addLayout(row)
        dlay.addWidget(QLabel("Revize:"))
        self.revisions = QTableWidget(0, len(REVISION_COLUMNS))
        self.revisions.setHorizontalHeaderLabels(REVISION_COLUMNS)
        self._prep_table(self.revisions)
        self.revisions.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        dlay.addWidget(self.revisions, 2)
        dlay.addWidget(QLabel("Kdo odebírá:"))
        self.subscribers = QTableWidget(0, len(SUBSCRIBER_COLUMNS))
        self.subscribers.setHorizontalHeaderLabels(SUBSCRIBER_COLUMNS)
        self._prep_table(self.subscribers)
        dlay.addWidget(self.subscribers, 2)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(spaces_box)
        split.addWidget(items_box)
        split.addWidget(detail_box)
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 2)
        split.setStretchFactor(2, 3)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)

        layout = QVBoxLayout(self)
        layout.addWidget(split, 1)
        layout.addWidget(buttons)

        self.reload_spaces()

    @staticmethod
    def _prep_table(table: QTableWidget) -> None:
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.verticalHeader().setVisible(False)

    # --- prostory ---------------------------------------------------------------------

    def reload_spaces(self, select: str | None = None) -> None:
        select = select or self._current_space_id()
        self.spaces.blockSignals(True)
        self.spaces.clear()
        for space in self.manager.app_settings.share_spaces:
            item = QListWidgetItem(space["name"])
            item.setData(Qt.ItemDataRole.UserRole, space["id"])
            item.setToolTip(space["root"])
            self.spaces.addItem(item)
        self.spaces.blockSignals(False)
        for i in range(self.spaces.count()):
            if self.spaces.item(i).data(Qt.ItemDataRole.UserRole) == select:
                self.spaces.setCurrentRow(i)
                return
        if self.spaces.count():
            self.spaces.setCurrentRow(0)
        else:
            self.reload_items()

    def _current_space_id(self) -> str | None:
        item = self.spaces.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def add_space(self) -> None:
        root = QFileDialog.getExistingDirectory(self, "Síťová složka sdíleného prostoru")
        if not root:
            return
        error = self.manager.app_settings.share_space_conflict(root)
        if error:
            QMessageBox.warning(self, "Přidat prostor", error)
            return
        name, ok = QInputDialog.getText(self, "Přidat prostor", "Název prostoru:",
                                        QLineEdit.EchoMode.Normal, Path(root).name)
        name = name.strip()
        if not ok or not name:
            return
        space_id = self.manager.app_settings.add_share_space(name, root)
        self.manager.app_settings.save()
        self.reload_spaces(select=space_id)

    def remove_space(self) -> None:
        space_id = self._current_space_id()
        if space_id is None:
            return
        space = self.manager.app_settings.share_space(space_id)
        if QMessageBox.question(
                self, "Odebrat prostor",
                f"Odebrat prostor „{space['name']}“ ze seznamu?\n\nNa síti ({space['root']}) nic "
                "nezmizí, jen přestanete vidět jeho položky a zruší se vaše odběry a zveřejnění "
                "z tohoto počítače.") != QMessageBox.StandardButton.Yes:
            return
        self.manager.app_settings.remove_share_space(space_id)
        self.manager.app_settings.save()
        self.reload_spaces()

    # --- položky -----------------------------------------------------------------------

    def reload_items(self, select: str | None = None) -> None:
        select = select or self._current_item_id()
        self.items.clear()
        space_id = self._current_space_id()
        if space_id is None:
            self.reload_details()
            return
        for it in self.manager.list_items(space_id):
            link = self.manager.app_settings.template_link(space_id, it.item_id, UPLOAD) \
                or self.manager.app_settings.template_link(space_id, it.item_id, DOWNLOAD)
            role = link["role"] if link else None
            # trvalý štítek role (ne průběh akce) – proto podstatné jméno, ne 1. osoba slovesa
            label = {UPLOAD: " – moje (vydavatel)", DOWNLOAD: " – cizí (odběr)"}.get(role, "")
            color = role_color(self, role)
            item = QListWidgetItem(role_icon(color, role), it.name + label)
            item.setForeground(color)
            item.setToolTip({
                UPLOAD: f"Zveřejňuji z tohoto počítače – změny se nahrávají jako nové revize.\n"
                        f"Zdroj: {link['local_path'] if link else ''}",
                DOWNLOAD: f"Odebírám – nové revize se stahují do:\n{link['local_path'] if link else ''}"
                          + ("\nSleduje cestu vydavatele – když šablonu přesune, nabídne se přesun odběru."
                             if link and link.get("follow") else ""),
            }.get(role, "Tento počítač s položkou nic nedělá – lze ji odebírat (Odebírat…)."))
            item.setData(Qt.ItemDataRole.UserRole, it.item_id)
            self.items.addItem(item)
        for i in range(self.items.count()):
            if self.items.item(i).data(Qt.ItemDataRole.UserRole) == select:
                self.items.setCurrentRow(i)
                self.reload_details()
                return
        if self.items.count():
            self.items.setCurrentRow(0)
        self.reload_details()

    def _current_item_id(self) -> str | None:
        item = self.items.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _selected(self) -> tuple[str, ShareItem] | tuple[None, None]:
        space_id, item_id = self._current_space_id(), self._current_item_id()
        if space_id is None or item_id is None:
            return None, None
        share_item = next((it for it in self.manager.list_items(space_id) if it.item_id == item_id), None)
        return space_id, share_item

    def add_item(self, kind: str) -> None:
        space_id = self._current_space_id()
        if space_id is None:
            QMessageBox.information(self, "Přidat položku", "Nejdřív vyberte (nebo přidejte) prostor.")
            return
        if kind == FILE:
            source, _ = QFileDialog.getOpenFileName(self, "Soubor k zveřejnění")
        else:
            source = QFileDialog.getExistingDirectory(self, "Složka k zveřejnění")
        if not source:
            return
        dlg = NewItemDialog("Přidat soubor" if kind == FILE else "Přidat složku", self, kind=kind,
                            source=Path(source))
        dlg.name.setText(Path(source).stem if kind == FILE else Path(source).name)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        name, description = dlg.values()
        try:
            item_id = self.manager.create_item(space_id, Path(source), kind, name, description,
                                               *dlg.filter_values())
        except ShareError as e:
            QMessageBox.critical(self, "Přidat položku", str(e))
            return
        self.reload_items(select=item_id)

    def edit_item(self) -> None:
        space_id, item = self._selected()
        if item is None:
            return
        link = self.manager.app_settings.template_link(space_id, item.item_id, UPLOAD) \
            or self.manager.app_settings.template_link(space_id, item.item_id, DOWNLOAD)
        dlg = EditItemDialog(item, link, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        name, description = dlg.values()
        path = dlg.local_path()
        new_filter = self._changed_filter(item, dlg)
        if new_filter is not None and not self._confirm_filter_change(item, new_filter):
            return
        mode, exts = new_filter if new_filter is not None else (None, "")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)  # u odběru se stahuje
        error = None
        args = (space_id, item.item_id, name, description, Path(path) if path else None)
        try:
            try:
                self.manager.edit_item(*args, filter_mode=mode, filter_exts=exts,
                                       follow=dlg.follow_value())
            except TargetExistsError as e:
                QApplication.restoreOverrideCursor()
                replace = confirm_replace(self, e)
                QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
                if not replace:
                    return  # finally obnoví kurzor
                self.manager.edit_item(*args, replace=True, filter_mode=mode, filter_exts=exts,
                                       follow=dlg.follow_value())
        except (ShareError, OSError, sqlite3.Error) as e:
            error = str(e)
        finally:
            QApplication.restoreOverrideCursor()
        if error is not None:
            QMessageBox.critical(self, "Upravit položku", error)
            return
        self.reload_items(select=item.item_id)

    @staticmethod
    def _changed_filter(item: ShareItem, dlg: EditItemDialog) -> tuple[str, str] | None:
        """Nový filtr (režim, text přípon), liší-li se od uloženého; jinak None."""
        if item.kind != FOLDER:
            return None
        mode, text = dlg.filter_values()
        try:
            new = normalize_filter(FOLDER, mode, text)
        except ShareError:
            return mode, text  # chybu ohlásí edit_item
        return None if new == (item.filter_mode, item.filter_exts) else (mode, text)

    def _confirm_filter_change(self, item: ShareItem, new_filter: tuple[str, str]) -> bool:
        mode, text = new_filter
        try:
            label = filter_label(*normalize_filter(FOLDER, mode, text))
        except ShareError:
            return True  # neplatný filtr – edit_item ho odmítne
        return QMessageBox.question(
            self, "Změna filtru",
            f"Změnit, které soubory šablona „{item.name}“ obsahuje?\n\n"
            f"Nyní: {item.filter_label}\nNově: {label}\n\n"
            "• Na počítači, odkud se šablona zveřejňuje, se při příští kontrole nabídne nová revize.\n"
            "• Soubory, které do šablony přestanou patřit, se odběratelům při aktualizaci přesunou do "
            "Koše; nově zahrnuté přepíší jejich stejnojmenné soubory (původní do Koše).\n"
            "• Ostatní soubory odběratelů ve složce zůstanou.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes

    def remove_item(self) -> None:
        space_id, item = self._selected()
        if item is None:
            return
        if QMessageBox.question(
                self, "Smazat položku",
                f"Zrušit sdílenou položku „{item.name}“?\n\nStarší revize na síti zůstanou, jen se "
                "položka přestane nabízet; vaše vlastní odběry/zveřejnění k ní se zruší.") \
                != QMessageBox.StandardButton.Yes:
            return
        try:
            self.manager.delete_item(space_id, item.item_id)
        except (ShareError, OSError, sqlite3.Error) as e:
            QMessageBox.critical(self, "Smazat položku", str(e))
            return
        self.reload_items()

    # --- detail, odběr -------------------------------------------------------------------

    def reload_details(self) -> None:
        space_id, item = self._selected()
        self.revisions.setRowCount(0)
        self.subscribers.setRowCount(0)
        if item is None:
            self.detail_title.setText("")
            for b in (self.btn_subscribe, self.btn_unsubscribe, self.btn_adopt, self.btn_open,
                      self.btn_edit_item, self.btn_remove_item):
                b.setEnabled(False)
            return
        self.btn_edit_item.setEnabled(True)
        self.btn_remove_item.setEnabled(True)
        what = "Soubor" if item.kind == FILE else "Složka"
        self.detail_title.setText(
            f"<b>{escape(item.name)}</b> ({what}, revize {item.current_revision})"
            + (f"<br>{escape(item.description)}" if item.description else "")
            + (f"<br><small>Soubory: {escape(item.filter_label)}</small>" if item.kind == FOLDER else "")
            + (f"<br><small>Referenční cesta: {escape(item.source_hint)}</small>" if item.source_hint else ""))
        upload_link = self.manager.app_settings.template_link(space_id, item.item_id, UPLOAD)
        download_link = self.manager.app_settings.template_link(space_id, item.item_id, DOWNLOAD)
        self.btn_subscribe.setEnabled(upload_link is None and download_link is None)
        self.btn_unsubscribe.setEnabled(download_link is not None)
        self.btn_adopt.setEnabled(upload_link is None)
        self.btn_open.setEnabled(upload_link is not None or download_link is not None)

        for rev in self.manager.revisions(space_id, item.item_id):
            r = self.revisions.rowCount()
            self.revisions.insertRow(r)
            values = [str(rev.number), date_time(rev.created_at), rev.user, rev.comment]
            for c, v in enumerate(values):
                self.revisions.setItem(r, c, QTableWidgetItem(v))
        self.revisions.resizeColumnsToContents()

        for sub in self.manager.subscribers(space_id, item.item_id):
            r = self.subscribers.rowCount()
            self.subscribers.insertRow(r)
            role = "Zveřejňuje" if sub.role == UPLOAD else "Odebírá"
            current = "ano" if sub.synced_revision >= item.current_revision else "ne"
            values = [sub.label, role, str(sub.synced_revision), current,
                     date_time(sub.synced_at) if sub.synced_at else ""]
            for c, v in enumerate(values):
                self.subscribers.setItem(r, c, QTableWidgetItem(v))
            role_cell = self.subscribers.item(r, 1)  # stejná šipka a barva jako v seznamu položek
            color = role_color(self, sub.role)
            role_cell.setIcon(role_icon(color, sub.role))
            role_cell.setForeground(color)
        self.subscribers.resizeColumnsToContents()

    def subscribe_item(self) -> None:
        space_id, item = self._selected()
        if item is None:
            return
        dlg = SubscribeDialog(item, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        target = Path(dlg.local_path())
        try:
            try:
                self.manager.subscribe(space_id, item.item_id, target)
            except TargetExistsError as e:
                if not confirm_replace(self, e):
                    return
                self.manager.subscribe(space_id, item.item_id, target, replace=True)
        except (ShareError, OSError, sqlite3.Error) as e:
            QMessageBox.critical(self, "Odebírat", str(e))
            return
        self.reload_items(select=item.item_id)  # štítek a šipka role v seznamu, ne jen detail

    def unsubscribe_item(self) -> None:
        space_id, item = self._selected()
        if item is None:
            return
        if QMessageBox.question(self, "Zrušit odběr", f"Zrušit odběr „{item.name}“? Místní stažená "
                                "kopie zůstane, jen se dál nebude nabízet aktualizace.") \
                != QMessageBox.StandardButton.Yes:
            return
        try:
            self.manager.unsubscribe(space_id, item.item_id)
        except (ShareError, OSError, sqlite3.Error) as e:
            QMessageBox.critical(self, "Zrušit odběr", str(e))
            return
        self.reload_items(select=item.item_id)

    def adopt_item(self) -> None:
        """Zveřejňovat existující položku z tohoto počítače – po výběru zdroje a potvrzení."""
        space_id, item = self._selected()
        if item is None:
            return
        start = item.source_hint
        if item.kind == FILE:
            source, _ = QFileDialog.getOpenFileName(self, f"Zdroj šablony „{item.name}“", start)
        else:
            source = QFileDialog.getExistingDirectory(self, f"Zdroj šablony „{item.name}“", start)
        if not source:
            return
        source = os.path.normpath(source)
        try:
            ok, update_hint = self._confirm_adopt(space_id, item, source)
            if not ok:
                return
            self.manager.adopt_upload(space_id, item.item_id, Path(source), update_hint=update_hint)
        except (ShareError, OSError, sqlite3.Error) as e:
            QMessageBox.critical(self, "Zveřejňovat odtud", str(e))
            return
        self.reload_items(select=item.item_id)

    def _confirm_adopt(self, space_id: str, item: ShareItem, source: str) -> tuple[bool, bool]:
        """(zveřejňovat, změnit referenční cestu). Liší-li se zdroj od referenční cesty, zeptá se
        zaškrtávátkem – její změna nabídne odběratelům na stejné cestě přesun odběru."""
        others = [s.label for s in self.manager.subscribers(space_id, item.item_id)
                  if s.role == UPLOAD and not s.is_mine(self.manager.user, self.manager.pc)]
        subscribed = self.manager.app_settings.template_link(space_id, item.item_id, DOWNLOAD) is not None
        points = [
            "Změny v tomto zdroji se budou nahrávat jako nové revize – dostanou je všichni odběratelé.",
            f"Liší-li se zdroj od poslední revize ({item.current_revision}), nabídne se jeho nahrání "
            "při příští kontrole (otevření tohoto okna nebo spuštění SPM).",
        ]
        hint_differs = bool(item.source_hint) and not same_path(source, item.source_hint)
        if not hint_differs:
            points.append("Referenční cesta pro nové odběratele bude tento zdroj.")
        if others:
            points.append("Položku už zveřejňuje: " + ", ".join(others)
                          + " – revize nahrané odtud i odtamtud se budou navzájem přepisovat.")
        if subscribed:
            points.append("Odběr této položky na tomto počítači se zruší (stažená kopie zůstane).")
        box = QMessageBox(QMessageBox.Icon.Warning, "Zveřejňovat odtud",
                          f"Opravdu zveřejňovat „{item.name}“ z tohoto počítače?\n\nZdroj: {source}\n\n"
                          + "\n".join(f"• {p}" for p in points), parent=self)
        change_hint = None
        if hint_differs:
            change_hint = QCheckBox(f"Změnit referenční cestu ({item.source_hint}) na tento zdroj – "
                                    "odběratelům, kteří mají šablonu na referenční cestě, se nabídne "
                                    "přesun odběru")
            change_hint.setChecked(not others)  # při více vydavatelích by se přesouvali tam a zpět
            box.setCheckBox(change_hint)
        yes = box.addButton("Zveřejňovat odtud", QMessageBox.ButtonRole.AcceptRole)
        cancel = box.addButton("Zrušit", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel)
        box.exec()
        return box.clickedButton() is yes, change_hint is None or change_hint.isChecked()

    def open_location(self) -> None:
        space_id, item = self._selected()
        if item is None:
            return
        link = self.manager.app_settings.template_link(space_id, item.item_id, UPLOAD) \
            or self.manager.app_settings.template_link(space_id, item.item_id, DOWNLOAD)
        if link is None:
            return
        path = Path(link["local_path"])
        target = path if path.is_dir() else path.parent
        try:
            os.startfile(target)  # noqa: S606
        except OSError as e:
            QMessageBox.warning(self, "Otevřít umístění", str(e))
