"""Cmd+K command palette — quick actions without hunting menus."""

from PyQt6.QtCore import Qt, QStringListModel
from PyQt6.QtWidgets import (
    QDialog,
    QLabel,
    QLineEdit,
    QListView,
    QVBoxLayout,
)

from ui.styles import COLORS


class CommandPalette(QDialog):
    """Modal fuzzy-style command launcher."""

    def __init__(self, parent=None, actions=None):
        super().__init__(parent)
        self.setWindowTitle("Command Palette")
        self.setModal(True)
        self.setMinimumWidth(520)
        self._actions = actions or []
        self._chosen = None

        self.setStyleSheet(
            f"""
            QDialog {{ background: {COLORS['bg_primary']}; border: 1px solid {COLORS['border']}; border-radius: 10px; }}
            QLineEdit {{
                background: {COLORS['bg_input']}; color: {COLORS['text_primary']};
                border: 1px solid {COLORS['border']}; border-radius: 8px; padding: 10px 12px; font-size: 14px;
            }}
            QListView {{
                background: {COLORS['bg_card']}; color: {COLORS['text_primary']};
                border: none; outline: none; font-size: 13px;
            }}
            QListView::item {{ padding: 8px 12px; min-height: 28px; }}
            QListView::item:selected {{ background: rgba(102, 126, 234, 0.35); }}
            """
        )

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(10)

        hint = QLabel("Type to filter · Enter to run · Esc to close")
        hint.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 11px;")
        lay.addWidget(hint)

        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Search commands…")
        self.filter_edit.textChanged.connect(self._refilter)
        lay.addWidget(self.filter_edit)

        self.list_view = QListView()
        self._model = QStringListModel()
        self.list_view.setModel(self._model)
        self.list_view.doubleClicked.connect(self._accept_current)
        lay.addWidget(self.list_view, stretch=1)

        footer = QLabel("⌘K")
        footer.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 10px;")
        lay.addWidget(footer)

        self._refilter()
        self.filter_edit.setFocus()

    def set_actions(self, pairs):
        """pairs: list of (label: str, callback: callable)"""
        self._actions = pairs
        self._refilter()

    def _labels(self):
        return [p[0] for p in self._actions]

    def _refilter(self):
        q = self.filter_edit.text().strip().lower()
        labels = self._labels()
        if not q:
            self._model.setStringList(labels)
        else:
            self._model.setStringList([l for l in labels if q in l.lower()])
        if self._model.rowCount() > 0:
            self.list_view.setCurrentIndex(self._model.index(0, 0))

    def _accept_current(self):
        idx = self.list_view.currentIndex().row()
        if idx < 0:
            return
        label = self._model.data(self.list_view.currentIndex(), Qt.ItemDataRole.DisplayRole)
        for lbl, cb in self._actions:
            if lbl == label:
                self._chosen = cb
                self.accept()
                return

    def accept_current_if_any(self):
        self._accept_current()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Return and event.modifiers() == Qt.KeyboardModifier.NoModifier:
            self._accept_current()
            return
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            return
        super().keyPressEvent(event)

    def run_chosen(self):
        if callable(self._chosen):
            self._chosen()
