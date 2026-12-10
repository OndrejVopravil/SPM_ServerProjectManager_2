"""Strom souborů (CheckTree) po novém naplnění (obnovení seznamu, návrat do aplikace) zůstane
tam, kde ho uživatel nechal: posun, aktuální a vybrané položky – i když se mezitím načetl
prázdný nebo neúplný obsah."""
import os

import pytest


@pytest.fixture
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def tree(qapp):
    from spm.gui.check_tree import CheckTree
    t = CheckTree(["Název", "Drží"], checkable=False)
    t.resize(400, 300)
    t.show()
    yield t
    t.close()
    t.deleteLater()


def entries(count: int = 400, skip: set[int] = frozenset()):
    from spm.gui.check_tree import TreeEntry
    return [TreeEntry(f"slozka{i // 20:02d}/soubor{i:03d}.txt", f"k{i}", [""])
            for i in range(count) if i not in skip]


def top_path(tree) -> str:
    from PySide6.QtCore import QPoint

    from spm.gui.check_tree import PATH_ROLE
    return tree.itemAt(QPoint(1, 1)).data(0, PATH_ROLE)


def scroll_to_end_and_select(tree, qapp, path: str):
    from spm.gui.check_tree import PATH_ROLE, all_items
    item = next(i for i in all_items(tree) if i.data(0, PATH_ROLE) == path)
    tree.setCurrentItem(item)
    bar = tree.verticalScrollBar()
    bar.setValue(bar.maximum())
    qapp.processEvents()
    return top_path(tree)


def current_path(tree):
    from spm.gui.check_tree import PATH_ROLE
    return tree.currentItem().data(0, PATH_ROLE) if tree.currentItem() else None


def test_refresh_keeps_scroll_and_selection(tree, qapp):
    tree.set_entries(entries())
    qapp.processEvents()
    top = scroll_to_end_and_select(tree, qapp, "slozka19/soubor399.txt")
    tree.set_entries(entries())
    qapp.processEvents()
    assert top_path(tree) == top
    assert current_path(tree) == "slozka19/soubor399.txt"
    assert [i.isSelected() for i in [tree.currentItem()]] == [True]


def test_empty_or_partial_load_in_between_does_not_jump_to_top(tree, qapp):
    """Hlášená chyba: po návratu do aplikace (obnovení, síť chvíli neodpovídá) strom skočil
    úplně nahoru."""
    tree.set_entries(entries())
    qapp.processEvents()
    top = scroll_to_end_and_select(tree, qapp, "slozka19/soubor399.txt")
    tree.set_entries([])                          # nic se nenačetlo
    qapp.processEvents()
    tree.set_entries(entries(40))                 # neúplné načtení
    qapp.processEvents()
    tree.set_entries(entries())                   # a zase celé
    qapp.processEvents()
    assert top_path(tree) == top
    assert current_path(tree) == "slozka19/soubor399.txt"


def test_other_content_starts_at_top(tree, qapp):
    tree.set_entries(entries())
    qapp.processEvents()
    scroll_to_end_and_select(tree, qapp, "slozka19/soubor399.txt")
    tree.set_entries([], keep_view=False)         # jiný projekt
    qapp.processEvents()
    tree.set_entries(entries())
    qapp.processEvents()
    assert tree.verticalScrollBar().value() == 0
    assert tree.currentItem() is None or current_path(tree) != "slozka19/soubor399.txt"


def test_user_scroll_cancels_pending_restore(tree, qapp):
    from PySide6.QtWidgets import QAbstractSlider
    tree.set_entries(entries())
    qapp.processEvents()
    scroll_to_end_and_select(tree, qapp, "slozka19/soubor399.txt")
    tree.set_entries(entries(100))                # neúplné – pozice se pamatuje
    qapp.processEvents()
    tree.verticalScrollBar().triggerAction(QAbstractSlider.SliderAction.SliderToMinimum)  # uživatel
    qapp.processEvents()
    tree.set_entries(entries())
    qapp.processEvents()
    assert tree.verticalScrollBar().value() == 0  # nevrací se tam, odkud uživatel odešel


def test_missing_top_item_scrolls_to_its_folder(tree, qapp):
    tree.set_entries(entries())
    qapp.processEvents()
    top = scroll_to_end_and_select(tree, qapp, "slozka19/soubor399.txt")
    folder = top.rpartition("/")[0] + "/"
    index = int(top[-7:-4])
    tree.set_entries(entries(skip={index}))       # horní soubor mezitím smazán
    qapp.processEvents()
    assert tree.verticalScrollBar().value() > 0   # zůstane dole, ne na začátku
    assert top_path(tree) == folder               # nahoře je jeho složka


def test_expansion_survives_empty_load(tree, qapp):
    from spm.gui.check_tree import PATH_ROLE, all_items
    tree.set_entries(entries())
    for item in all_items(tree):
        if item.data(0, PATH_ROLE) == "slozka03/":
            item.setExpanded(False)
    tree.set_entries([])
    qapp.processEvents()
    tree.set_entries(entries())
    expanded = {i.data(0, PATH_ROLE): i.isExpanded() for i in all_items(tree) if i.childCount()}
    assert expanded["slozka03/"] is False and expanded["slozka04/"] is True
    tree.set_entries([], keep_view=False)         # jiný obsah – výchozí rozbalení
    tree.set_entries(entries())
    assert all(i.isExpanded() for i in all_items(tree) if i.childCount())
