"""Compare queue operations against a checkout selected through PYTHONPATH."""
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from stoctave.library import Catalog
from stoctave.playback import PlayQueue


def bench(count, db):
    queue = PlayQueue()
    queue.start(range(1, count + 2))
    samples = {name: [] for name in ("next", "back", "play next", "save")}
    for iteration in range(201):
        started = perf_counter_ns()
        queue.advance()
        advanced = perf_counter_ns()
        queue.back()
        returned = perf_counter_ns()
        if hasattr(queue, "insert"):
            queue.insert(0, [iteration + 1])
        else:
            queue.upcoming.insert(0, iteration + 1)
        inserted = perf_counter_ns()
        queue.advance()
        if iteration:
            for name, elapsed in zip(samples, (advanced-started, returned-advanced, inserted-returned)):
                samples[name].append(elapsed / 1000)
        if iteration % 10 == 0:
            started = perf_counter_ns()
            db.configure("session", dict(queue.dump(), offset=iteration))
            samples["save"].append((perf_counter_ns()-started) / 1000)
    print(count, {n: (round(median(v), 2), round(sorted(v)[int(.95*len(v))], 2)) for n, v in samples.items()})


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        db = Catalog(temp)
        for count in (1000, 10000, 100000):
            bench(count, db)
