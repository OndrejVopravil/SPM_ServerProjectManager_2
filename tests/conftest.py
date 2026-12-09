import sys

import pytest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def settle_panel(panel) -> None:
    """Počká, až panel stavu projektu dokončí všechna načítání stromu (i opakovaná – výběr
    projektu nebo akce mohou během načítání spustit další) a výsledky se zobrazí."""
    from PySide6.QtWidgets import QApplication
    for _ in range(50):
        if panel._thread is not None:
            panel._thread.wait()
        QApplication.processEvents()
        if (panel._thread is None or not panel._thread.isRunning()) and not panel._again:
            QApplication.processEvents()
            return


@pytest.fixture(autouse=True)
def _name_dialog_via_get_text(monkeypatch):
    """Zadání názvu s našeptáváním (gui.name_dialog.ask_text) jde v testech přes
    QInputDialog.getText – testy si ho nahrazují odpovědí. Samotné okno s našeptáváním
    testuje test_name_dialog.py (přes name_dialog.real_ask_text)."""
    from PySide6.QtWidgets import QInputDialog, QLineEdit

    from spm.gui import name_dialog
    if not hasattr(name_dialog, "real_ask_text"):
        name_dialog.real_ask_text = name_dialog.ask_text
    monkeypatch.setattr(name_dialog, "ask_text", lambda parent, title, label, text="", suggestions=(), *a, **k:
                        QInputDialog.getText(parent, title, label, QLineEdit.EchoMode.Normal, text))
    yield


@pytest.fixture(autouse=True)
def _isolated_app_dir(tmp_path, monkeypatch):
    """Žádný test nesmí zapsat skutečný settings.json (ani skripty) ve složce aplikace."""
    from spm import config
    monkeypatch.setattr(config, "APP_DIR", tmp_path / "app")
    yield


@pytest.fixture(autouse=True)
def _no_usage_network(monkeypatch):
    """Testy nikdy neposílají hlášení na skutečný server (spm.vopravil.cz)."""
    from spm import usage
    if not hasattr(usage, "real_ping"):
        usage.real_ping = usage.ping
    monkeypatch.setattr(usage, "ping", lambda *a, **k: None)
    yield
