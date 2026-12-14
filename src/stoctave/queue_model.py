"""Queue positions identify occurrences, even when catalog IDs repeat."""
from collections import defaultdict, deque
import random

BACK_LIMIT = 256


def legacy_order(keys, cycle):
    """Best effort for old shuffled sessions, which stored no permutation."""
    slots = defaultdict(deque)
    for index, key in enumerate(cycle):
        slots[key].append(index)
    return [slots[key].popleft() if slots[key] else len(cycle) + i for i, key in enumerate(keys)]


class PlayQueue:
    def __init__(self, state=None):
        state = state or {}
        self.current = state.get("current")
        self.upcoming = list(state.get("upcoming", []))
        self.previous = list(state.get("previous", [])[-BACK_LIMIT:])
        self.cycle = list(state.get("cycle", []))
        self.shuffled = bool(state.get("shuffle"))
        self.repeat = state.get("repeat", 0)
        self.pinned = min(len(self.upcoming), max(0, state.get("pinned", 0)))
        self.order = None
        if self.shuffled:
            saved = state.get("order")
            if (isinstance(saved, list) and len(saved) == len(self.upcoming)
                    and all(type(i) is int for i in saved) and len(set(saved)) == len(saved)):
                self.order = saved.copy()
            else:
                self.order = legacy_order(self.upcoming, self.cycle)
        self._refill = None

    def dump(self):
        state = dict(current=self.current, upcoming=self.upcoming, previous=self.previous,
                     cycle=self.cycle, shuffle=self.shuffled, repeat=self.repeat, pinned=self.pinned)
        if self.shuffled:
            state["order"] = self.order
        return state

    def _permutation(self, keys, pinned=0):
        indexes = list(range(pinned, len(keys)))
        random.shuffle(indexes)
        indexes[:0] = range(pinned)
        return [keys[i] for i in indexes], indexes

    def start(self, collection, index=0):
        self.cycle = list(collection)
        self.current = self.cycle[index]
        self.previous = self.cycle[max(0, index-BACK_LIMIT):index]
        self.upcoming = self.cycle[index + 1:]
        self.pinned = 0
        self._refill = self.order = None
        if self.shuffled:
            self.upcoming, self.order = self._permutation(self.cycle[:index] + self.upcoming)
            self.previous = []

    def _remember(self):
        if self.current is not None:
            self.previous.append(self.current)
            if len(self.previous) > BACK_LIMIT:
                del self.previous[0]

    def start_track(self, key):
        if self.current != key:
            self._remember()
        self.current = key
        self._refill = None
        if key > 0:
            keys = self.upcoming if self.order is None else [k for _, k in sorted(zip(self.order, self.upcoming))]
            self.cycle = [key, *(queued for queued in keys if queued > 0)]

    def candidates(self):
        # Preloading, missing-file checks and advancing must see the same draw.
        if self.upcoming or self.repeat != 1 or not self.cycle:
            return self.upcoming
        if not self.shuffled:
            return self.cycle
        if self._refill is None:
            self._refill = self._permutation(self.cycle)
        return self._refill[0]

    def peek(self, *, automatic=True):
        if self.repeat == 2 and automatic:
            return self.current
        keys = self.candidates()
        return keys[0] if keys else None

    def advance(self, *, automatic=True):
        if self.repeat == 2 and automatic:
            return self.current
        if not self.candidates():
            return None
        return self.take(0)

    def take(self, index):
        if not self.upcoming:
            if self.shuffled:
                self.candidates()
                self.upcoming, self.order = self._refill
            else:
                self.upcoming = self.cycle.copy()
            self._refill = None
        self._remember()
        self.current = self.upcoming.pop(index)
        if self.order is not None:
            self.order.pop(index)
        self.pinned -= int(index < self.pinned)
        return self.current

    def back(self):
        if self.previous:
            if self.current is not None and self.current > 0:
                self.insert(0, [self.current], priority=True)
            self.current = self.previous.pop()
        return self.current

    def shuffle(self, enabled):
        if enabled == self.shuffled:
            return
        self._refill = None
        self.shuffled = enabled
        if enabled:
            self.upcoming, self.order = self._permutation(self.upcoming, self.pinned)
        else:
            self.upcoming = [key for _, key in sorted(zip(self.order, self.upcoming))]
            self.order = None

    def insert(self, before, keys, *, priority=False):
        before = min(len(self.upcoming), max(0, before))
        self._refill = None
        if self.order is not None:
            if before == 0:
                rank = min(self.order, default=0) - len(keys)
            elif before == len(self.order):
                rank = max(self.order, default=-1) + 1
            else:
                rank = self.order[before]
                self.order = [i + len(keys) if i >= rank else i for i in self.order]
            self.order[before:before] = range(rank, rank + len(keys))
        self.upcoming[before:before] = keys
        if priority or before < self.pinned:
            self.pinned += len(keys)
        if self.current is None:
            self.cycle = self.upcoming.copy()

    def snapshot(self):
        return self.upcoming.copy(), self.order.copy() if self.shuffled else None, self.pinned

    def restore(self, snapshot):
        self.upcoming, self.order, self.pinned = snapshot
        if self.current is None:
            self.cycle = self.upcoming.copy()
        self._refill = None

    def remove(self, rows):
        self.pinned -= sum(i < self.pinned for i in rows)
        self.upcoming = [key for i, key in enumerate(self.upcoming) if i not in rows]
        if self.order is not None:
            self.order = [rank for i, rank in enumerate(self.order) if i not in rows]

    def _place(self, positions, moved):
        """Anchor moved runs before their next visible neighbor, also after unshuffle."""
        self._refill = None
        self.upcoming = [self.upcoming[i] for i in positions]
        if self.order is not None:
            # Occurrences, not track IDs. Keep unrelated entries in original order.
            anchors = {}
            run = []
            for index in positions:
                if index in moved:
                    run.append(index)
                elif run:
                    anchors[index] = run
                    run = []
            restored = []
            if positions[0] in moved and anchors:
                restored.extend(anchors.pop(next(iter(anchors))))
            for index in sorted((i for i in positions if i not in moved), key=self.order.__getitem__):
                restored.extend(anchors.get(index, ()))
                restored.append(index)
            restored.extend(run)
            if self.pinned:
                # Play Next reserves the leading slots, even across a boundary edit.
                priority = positions[:self.pinned]
                pinned = set(priority)
                restored = priority + [i for i in restored if i not in pinned]
            ranks = [0] * len(positions)
            for rank, index in enumerate(restored):
                ranks[index] = rank
            self.order = [ranks[i] for i in positions]
        if self.current is None:
            self.cycle = self.upcoming.copy()

    def reorder(self, rows, before):
        count = len(self.upcoming)
        moved = {i for i in rows if 0 <= i < count}
        if not moved:
            return []
        before = min(count, max(0, before)) - sum(i < before for i in moved)
        selected = list(range(before, before + len(moved)))
        if moved != set(selected):
            positions = [i for i in range(count) if i not in moved]
            positions[before:before] = sorted(moved)
            self._place(positions, moved)
        return selected

    def move(self, rows, delta):
        count = len(self.upcoming)
        selected = {i for i in rows if 0 <= i < count}
        positions = list(range(count))
        moved = set()
        for i in sorted(selected, reverse=delta > 0):
            target = i + delta
            if 0 <= target < count and target not in selected:
                positions[i], positions[target] = positions[target], positions[i]
                moved.add(i)
                selected.remove(i)
                selected.add(target)
        if not moved:
            return []
        self._place(positions, moved)
        return sorted(selected)


class QueueEdit:
    """One undo step bound to the exact occurrences and playback state."""
    def __init__(self, queue, rows):
        self.before = queue.snapshot()
        self.selection = sorted(set(rows))
        self.current = queue.current
        self.after = None

    def finish(self, queue):
        self.after = queue.snapshot()
        return self if self.before != self.after else None

    def applies(self, queue):
        return self.current == queue.current and self.after == (queue.upcoming, queue.order, queue.pinned)
