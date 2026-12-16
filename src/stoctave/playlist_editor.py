"""Playlist editing by occurrence ID. A history entry only retains selected rows."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence

from .ui import QueueList


class PlaylistEditor(QueueList):
    history_changed = Signal(bool, bool)

    def __init__(self, descriptions):
        super().__init__()
        self.setUniformItemSizes(True)
        self.descriptions = descriptions
        self.history = []
        self.position = 0
        self.limit = max(3, min(35, 100_000 // max(1, len(descriptions))))
        self.occurrences = list(descriptions)
        self.addItems(list(descriptions.values()))
        self.rows_dropped.connect(self.move_before)
        self.move_selected.connect(self.step)
        self.remove_selected.connect(self.remove)
        self.undo.connect(lambda: self.restore(-1))

    def drop_action(self, event):
        return Qt.DropAction.MoveAction if event.source() is self else Qt.DropAction.IgnoreAction

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Redo):
            self.restore(1)
        else:
            super().keyPressEvent(event)

    def order(self):
        return tuple(self.occurrences)

    def move_before(self, before):
        rows = self.selection_rows()
        start = before - sum(i < before for i in rows)
        self.record_edit(rows, list(range(start, start + len(rows))))

    def step(self, delta):
        rows = self.selection_rows()
        if rows and rows[0] + delta >= 0 and rows[-1] + delta < self.count():
            self.record_edit(rows, [i + delta for i in rows])

    def remove(self):
        self.record_edit(self.selection_rows(), [])

    def record_edit(self, rows, targets):
        if not rows or rows == targets:
            return
        ids = [self.occurrences[i] for i in rows]
        del self.history[self.position:]
        self.history.append((rows, targets, ids))
        if len(self.history) > self.limit:
            self.history.pop(0)
        self.position = len(self.history)
        self.apply_edit(rows, targets, ids)

    def restore(self, step):
        if 0 <= self.position + step <= len(self.history):
            rows, targets, ids = self.history[min(self.position, self.position + step)]
            self.position += step
            if step < 0:
                rows, targets = targets, rows
            self.apply_edit(rows, targets, ids)

    def apply_edit(self, rows, targets, ids):
        self.clearSelection()
        for i in reversed(rows):
            self.occurrences.pop(i)
            self.takeItem(i)
        for i, key in zip(targets, ids):
            self.occurrences.insert(i, key)
            self.insertItem(i, self.descriptions[key])
        if targets:
            self.setCurrentRow(targets[0])
            for i in targets:
                self.item(i).setSelected(True)
        self.history_changed.emit(self.position > 0, self.position < len(self.history))
