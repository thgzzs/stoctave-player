"""Regression cases from issue 17, section 12."""
from itertools import permutations
import json
import unittest

from stoctave.queue_model import PlayQueue, QueueEdit


class QueueMoves(unittest.TestCase):
    def test_all_adjacent_moves_match_drag(self):
        for order in permutations(range(4)):
            for row in range(3):
                state = dict(current=9, shuffle=True, upcoming=[i+1 for i in order], order=list(order))
                a, b = PlayQueue(state), PlayQueue(state)
                a.move([row], 1)
                b.reorder([row], row+2)
                self.assertEqual(a.upcoming, b.upcoming)
                a = PlayQueue(json.loads(json.dumps(a.dump())))
                a.shuffle(False)
                b.shuffle(False)
                self.assertEqual(a.upcoming, b.upcoming, (order, row))

    def test_pins_duplicates_multiple_and_restore(self):
        for rows, delta, target in (([2, 3], 1, 5), ([1, 2], -1, 0), ([0], 1, 2)):
            state = dict(current=9, shuffle=True, upcoming=[4, 3, 1, 2, 3], order=[-1, 2, 0, 1, 3], pinned=1)
            a, b = PlayQueue(state), PlayQueue(state)
            edit = QueueEdit(a, rows)
            a.move(rows, delta)
            b.reorder(rows, target)
            self.assertEqual(a.dump(), b.dump())
            self.assertTrue(edit.finish(a).applies(a))
            first = b.upcoming[0]
            b.shuffle(False)
            self.assertEqual(b.upcoming[0], first)
            self.assertFalse(edit.applies(b))
            a.restore(edit.before)
            self.assertEqual(a.dump(), PlayQueue(state).dump())


class Editions(unittest.TestCase):
    def test_unplayed_edition_includes_both_discs(self):
        from tempfile import TemporaryDirectory
        from stoctave.library import Catalog
        from stoctave.matching import local_picks
        with TemporaryDirectory() as directory:
            db = Catalog(directory)
            for i, release in enumerate(("studio", "live", "live", "", "")):
                db.write("""INSERT INTO tracks(path,title,artist,album,album_artist,genre,year,disc,number,mtime,
                    size,codec,duration,rate,depth,channels,bitrate,artwork,added)
                    VALUES (?,?,'Artist','Record','','','',?,1,0,0,'FLAC',6000,48000,16,1,0,'',0)""",
                    (f"fixture-{i}.flac", f"Cut {i}", 1+i%2))
                if release:
                    db.apply_online_details([db.track(i+1)], release=release)
            db.mark_played(1)
            rows = local_picks(db)[1][1]
            self.assertEqual([r[0] for r in rows], [2, 4])
            for key, expected in ((2, [2, 3]), (4, [4, 5])):
                group = db.edition_key(key)
                self.assertCountEqual(db.tracks(group=("album", group), ids=True), expected)
            db.mark_played(3)
            self.assertEqual([r[0] for r in local_picks(db)[1][1]], [4])
            self.assertEqual([r[0] for r in local_picks(db, 1)[3][1]], [2])
            self.assertEqual(len(db.albums(editions=True)), 3)
            self.assertEqual(db.local_counts(), (5, 3))
            self.assertEqual(len(db.tracks(group=("album", ("Record", "Artist")), ids=True)), 5)
            self.assertEqual(db.library_health(lambda: False), (5, 0, 5, 0, 0))


class Recovery(unittest.TestCase):
    def test_rotation_has_three_slots_and_cancel_keeps_previous_archive(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from stoctave.backup import rotate_archive, stage_archive
        from stoctave.library import Catalog

        with TemporaryDirectory() as directory:
            catalog = Catalog(directory)
            cover = catalog.store_artwork(b"test artwork")
            original = Path(directory) / "private.flac"
            original.write_bytes(b"audio")
            for n in range(4):
                catalog.configure("revision", n)
                archive = rotate_archive(catalog, lambda: False)
            snapshots = {path: path.read_bytes() for path in archive.parent.glob("*.zip")}
            self.assertEqual(len(snapshots), 3)
            calls = iter([False, False, True])
            with self.assertRaisesRegex(ValueError, "canceled"):
                rotate_archive(catalog, lambda: next(calls, True))
            self.assertEqual({path: path.read_bytes() for path in archive.parent.glob("*.zip")}, snapshots)
            staged = stage_archive(archive, directory, lambda: False)
            try:
                self.assertEqual(staged.catalog.setting("revision"), 3)
                self.assertEqual((staged.catalog.artwork / cover).read_bytes(), b"test artwork")
                self.assertFalse((staged.catalog.directory / original.name).exists())
            finally:
                staged.directory.cleanup()
