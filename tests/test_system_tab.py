"""Tvrdá systémová záložka „Tento počítač“ – prochází libovolné úložiště (i nově připojené USB),
bez nastavování; jde vždy jen jedna, nejde přejmenovat ani odebrat."""
import json
import os

import pytest

from spm import config
from spm.config import AppSettings, Settings, settings_path
from test_drag_drop import write  # noqa: F401 – fixture pomocné funkce


@pytest.fixture(autouse=True)
def app_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "APP_DIR", tmp_path / "app")
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))


def make_app(tmp_path) -> AppSettings:
    (tmp_path / "O").mkdir()
    app = AppSettings.from_settings(Settings(server_root=str(tmp_path / "O"), local_root=str(tmp_path / "lO")),
                                    name="Nástrojárna")
    return app


# --- config: ensure_system_tab, is_folder, odebrání / přejmenování ------------------------

def test_ensure_system_tab_adds_exactly_once(tmp_path):
    app = make_app(tmp_path)
    assert not any(w.get("system") for w in app.workspaces)
    assert app.ensure_system_tab() is True
    (system,) = [w for w in app.workspaces if w.get("system")]
    assert system["name"] == "Tento počítač" and system["folder_root"] == ""
    assert app.view(system["id"]).is_folder is True               # chová se jako záložka Složka
    assert app.ensure_system_tab() is False                       # podruhé už nic nepřidá
    assert sum(1 for w in app.workspaces if w.get("system")) == 1


def test_system_tab_cannot_be_removed_or_renamed(tmp_path):
    app = make_app(tmp_path)
    app.ensure_system_tab()
    (system,) = [w for w in app.workspaces if w.get("system")]
    with pytest.raises(ValueError, match="nelze odebrat"):
        app.remove_workspace(system["id"])
    with pytest.raises(ValueError, match="nelze přejmenovat"):
        app.rename_workspace(system["id"], "Jiný název")
    assert system["name"] == "Tento počítač"
    assert any(w["id"] == system["id"] for w in app.workspaces)    # pořád tam je


def test_load_adds_system_tab_to_legacy_settings(tmp_path):
    settings_path().parent.mkdir(parents=True)
    settings_path().write_text(json.dumps({"server_root": str(tmp_path / "PROJEKTY"), "local_root": "C:\\L"}),
                               encoding="utf-8")
    app = AppSettings.load()
    system = [w for w in app.workspaces if w.get("system")]
    assert len(system) == 1
    data = json.loads(settings_path().read_text(encoding="utf-8"))  # uloženo rovnou
    assert any(w.get("system") for w in data["workspaces"])


def test_load_adds_system_tab_to_modern_settings_without_one(tmp_path):
    settings_path().parent.mkdir(parents=True)
    settings_path().write_text(json.dumps({"workspaces": [
        {"id": "w1", "name": "O", "server_root": str(tmp_path / "O")}]}), encoding="utf-8")
    app = AppSettings.load()
    assert [w["id"] for w in app.workspaces if not w.get("system")] == ["w1"]  # pořadí zachováno
    assert sum(1 for w in app.workspaces if w.get("system")) == 1
    reloaded = AppSettings.load()                                   # podruhé se nic nepřidává
    assert sum(1 for w in reloaded.workspaces if w.get("system")) == 1


def test_protected_zones_ignore_system_tab():
    from spm.folder_zones import ProtectedZones
    workspaces = [{"id": "s", "name": "Tento počítač", "system": True,
                  "server_root": "P:\\by-omylem", "local_root": ""}]
    zones = ProtectedZones.from_workspaces(workspaces)
    assert zones.zone_of(__import__("pathlib").Path("P:\\by-omylem\\x.txt")) is None


# --- GUI: záložka v liště, menu, přepnutí ------------------------------------------------

@pytest.fixture
def window(tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from spm.gui.main_window import MainWindow
    qapp = QApplication.instance() or QApplication([])
    app = make_app(tmp_path)
    app.ensure_system_tab()
    w = MainWindow(app)
    w.refresh(check_names=False)
    yield w
    if w._name_check:
        w._name_check.wait()
    w.close()
    qapp.processEvents()


def _system_tab_index(w) -> int:
    return next(i for i in range(w.tabs.count())
               if w.app_settings.workspace(w.tabs.tabData(i)).get("system"))


def test_system_tab_shown_last_with_computer_icon(window):
    w = window
    assert w.tabs.count() == 2
    i = _system_tab_index(w)
    assert w.tabs.tabText(i) == "Tento počítač"
    assert "libovolné úložiště" in w.tabs.tabToolTip(i)
    assert not w.tabs.tabIcon(i).isNull()


def test_tab_menu_hides_rename_and_remove_for_system_tab(window, monkeypatch):
    """_tab_menu_items rozhoduje, které položky menu se postaví (menu samo přes QMenu.exec()
    volat nejde otestovat bez skutečného popup okna – PySide6 toto volání nejde monkeypatchnout)."""
    from PySide6.QtWidgets import QInputDialog

    w = window
    i = _system_tab_index(w)
    ws_id = w.tabs.tabData(i)
    other_id = next(ws["id"] for ws in w.app_settings.workspaces if ws["id"] != ws_id)

    assert w._tab_menu_items(ws_id) == {"rename": False, "settings": False,
                                        "storage_archive": False, "remove": False}
    assert w._tab_menu_items(other_id) == {"rename": True, "settings": True,
                                           "storage_archive": True, "remove": True}

    # přímé volání (bez menu) je také neúčinné – nespadne, jen nic neudělá
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("Nový název", True))
    w.rename_workspace(ws_id)
    assert w.app_settings.workspace(ws_id)["name"] == "Tento počítač"
    w.remove_workspace(ws_id)
    assert any(ws["id"] == ws_id for ws in w.app_settings.workspaces)


def test_switch_to_system_tab_shows_computer_view(window):
    w = window
    i = _system_tab_index(w)
    w.tabs.setCurrentIndex(i)
    assert w.settings.is_folder is True
    assert w.pages.currentWidget() is w.folder_panel
    assert w.folder_panel.root is None
    assert "Tento počítač" in w.folder_panel.title.text()
