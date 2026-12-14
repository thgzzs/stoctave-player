"""Offline file-edit and loudness integration regressions."""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mutagen.flac import FLAC
from mutagen.oggvorbis import OggVorbis

from stoctave import playback
from stoctave.library import Catalog, scan
from stoctave.loudness import analyze
from stoctave.playback import Gst
from stoctave.tags import apply_tags, fingerprint, prepare_tags, validate_tags


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg generates the source recordings")
class AudioToolsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.first = self.root / "First.flac"
        self.second = self.root / "Second.flac"
        for db, path in ((0, self.first), (-6, self.second)):
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "sine=frequency=440:sample_rate=44100:duration=0.8", "-af", f"volume={db}dB",
                            "-metadata", "album=Test album", "-metadata", "comment=Unrelated metadata preserved",
                            "-c:a", "flac", str(path)], check=True)
            metadata = FLAC(path)
            metadata["comment"] = ["Unrelated metadata preserved"]
            metadata.save()

    def test_classical_tag_browser_is_paged_cancellable_and_local(self):
        from stoctave.matching import classical_page
        from stoctave.library import Catalog, scan
        from stoctave import playback

        for i, path in enumerate((self.first, self.second)):
            tags = FLAC(path)
            tags["composer"] = ["Fauré"]
            tags["work"] = ["Requiem"]
            tags["movement"] = [f"Part {i}"]
            tags.save()
        db = Catalog(self.root / "catalog")
        scan(db, [self.root], playback, lambda *_: None, lambda: False)
        first, cursor = classical_page(db, "FAURÉ requiem", 0, lambda: False, limit=1)
        second, _ = classical_page(db, "part", cursor, lambda: False)
        self.assertEqual(len(first), 1)
        self.assertEqual(len(second), 1)
        self.assertNotEqual(first[0][0], second[0][0])
        self.assertEqual(classical_page(db, "", 0, lambda: True), ([], None))

    def test_partial_batch_undo_rejects_files_changed_since_save(self):
        third = self.root / "third.flac"
        shutil.copyfile(self.first, third)
        edits, errors, _ = prepare_tags([self.first, self.second, third], validate_tags({"artist": "Saved"}),
                                        lambda: False, lambda *_: None)
        self.assertFalse(errors)
        reverse = []
        saved, errors, canceled = apply_tags(edits, lambda: len(reverse) == 2, lambda *_: None, undo=reverse)
        self.assertEqual((len(saved), errors, canceled), (2, [], True))
        changed = FLAC(self.second)
        changed["artist"] = ["Other editor"]
        changed.save()
        restored, errors, canceled = apply_tags(reverse, lambda: False, lambda *_: None)
        self.assertEqual((restored, len(errors), canceled), ([str(self.first)], 1, False))
        self.assertFalse(FLAC(self.first).get("artist"))
        self.assertEqual(FLAC(self.first)["comment"], ["Unrelated metadata preserved"])
        self.assertEqual(FLAC(self.second)["artist"], ["Other editor"])
        self.assertFalse(FLAC(third).get("artist"))

    def test_interrupted_batch_rechecks_each_file_without_altering_audio(self):
        third = self.root / "third.flac"
        shutil.copyfile(self.first, third)
        paths = [self.first, self.second, third]

        def pcm():
            return [subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path),
                    "-f", "s32le", "-"]) for path in paths]

        original = pcm()
        edits, errors, _ = prepare_tags(paths, validate_tags({"artist": "Saved"}), lambda: False, lambda *_: None)
        self.assertFalse(errors)
        attempted = []
        updated, errors, canceled = apply_tags(edits, lambda: len(attempted) == 1,
                                               lambda *_: None, attempted=attempted)
        self.assertEqual((updated, errors, canceled), ([str(self.first)], [], True))
        self.assertEqual(attempted, edits[:1])
        self.assertFalse(FLAC(third).get("artist"))
        changed = FLAC(self.second)
        changed["artist"] = ["Other edit"]
        changed.save()
        updated, errors, canceled = apply_tags(edits[1:], lambda: False, lambda *_: None)
        self.assertEqual(updated, [str(third)])
        self.assertEqual(len(errors), 1)
        self.assertIn(self.second.name, errors[0])
        self.assertFalse(canceled)
        self.assertEqual(FLAC(self.second)["artist"], ["Other edit"])
        self.assertFalse(list(self.root.glob(".stoctave-tags-*")))
        self.assertEqual(original, pcm())

    def test_tag_preview_atomic_write_and_late_conflict(self):
        selected = validate_tags({"artist": "One; Two", "date": "2026"})
        paths = [str(self.first), str(self.second)]
        edits, errors, canceled = prepare_tags(paths, selected, lambda: False, lambda *_: None)
        self.assertEqual((len(edits), errors, canceled), (2, [], False))
        self.assertEqual(edits[0].changes[0], ("artist", (), ("One", "Two")))
        self.assertNotIn("artist", FLAC(self.first))
        changed = FLAC(self.second)
        changed["artist"] = ["External change"]
        changed.save()
        with patch("stoctave.tags.fingerprint", side_effect=lambda path: (
                edits[1].fingerprint if path == edits[1].path else fingerprint(path))):
            updated, errors, canceled = apply_tags(edits, lambda: False, lambda *_: None)
        self.assertEqual(updated, [str(self.first)])
        self.assertFalse(canceled)
        self.assertIn("changed after the preview", errors[0])
        self.assertEqual(FLAC(self.first)["artist"], ["One", "Two"])
        self.assertEqual(FLAC(self.first)["comment"], ["Unrelated metadata preserved"])
        self.assertEqual(FLAC(self.second)["artist"], ["External change"])
        self.assertFalse(list(self.root.glob(".sonora-tags-*")))
        with self.assertRaises(ValueError):
            validate_tags({"tracknumber": "13/12"})

    def test_track_and_album_gain_use_measured_audio_and_cache(self):
        Gst.init(None)
        if not Gst.ElementFactory.find("rganalysis"):
            self.skipTest("ReplayGain plug-in unavailable")
        catalog = Catalog(self.root / "state")
        scan(catalog, [str(self.first), str(self.second)], playback, lambda *_: None, lambda: False)
        tracks = catalog.tracks()
        interrupted = []
        progress = lambda done, total: interrupted.append((done, total))
        self.assertEqual(analyze(catalog, tracks, False, lambda: bool(interrupted), progress), (1, 0, [], True))
        self.assertEqual(analyze(catalog, tracks, False, lambda: False, lambda *_: None), (1, 1, [], False))
        self.assertEqual(analyze(catalog, tracks, True, lambda: False, lambda *_: None), (2, 0, [], False))
        first, second = [catalog.replaygain(track.id) for track in tracks]
        self.assertAlmostEqual(second[0] - first[0], 6, delta=.3)
        self.assertAlmostEqual(second[1] / first[1], .5, delta=.02)
        self.assertEqual(first[2:], second[2:])
        self.assertAlmostEqual(first[3], first[1], delta=.001)
        reference = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(self.first), "-af",
                                    "pan=stereo|c0=c0|c1=c0,replaygain", "-f", "null", "-"],
                                   check=True, capture_output=True, text=True, encoding="utf-8", errors="replace").stderr
        self.assertAlmostEqual(first[0], float(re.search(r"track_gain\s*=\s*([+-][\d.]+)", reference)[1]), delta=.15)
        self.assertAlmostEqual(first[1], float(re.search(r"track_peak\s*=\s*([\d.]+)", reference)[1]), delta=.001)
        self.assertEqual(analyze(catalog, tracks, True, lambda: False, lambda *_: None), (0, 2, [], False))
        self.assertNotIn("replaygain_track_gain", FLAC(self.first))

    def test_interrupted_album_matches_uninterrupted_gain_peak_and_pcm(self):
        Gst.init(None)
        if not Gst.ElementFactory.find("rganalysis"):
            self.skipTest("ReplayGain plug-in unavailable")
        paths = [self.first, self.second]
        original = [path.read_bytes() for path in paths]
        measurements = []
        for name in ("reference", "resumed"):
            db = Catalog(self.root / name)
            scan(db, paths, playback, lambda *_: None, lambda: False)
            tracks = db.tracks()
            if name == "resumed":
                progress = []
                result = analyze(db, tracks, True, lambda: bool(progress),
                                 lambda done, total: progress.append((done, total)))
                self.assertEqual(progress, [(1, 2)])
                self.assertEqual(result, (0, 0, [], True))
                self.assertEqual([db.replaygain(t.id) for t in tracks], [None, None])
                db = Catalog(self.root / name)
            self.assertEqual(analyze(db, tracks, True, lambda: False, lambda *_: None), (2, 0, [], False))
            measurements.append([db.replaygain(t.id)[:4] for t in tracks])
        self.assertEqual(measurements[0], measurements[1])
        self.assertEqual([path.read_bytes() for path in paths], original)

    def test_vorbis_replaygain_preserves_audio_and_other_tags(self):
        target = self.root / "ReplayGain.ogg"
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(self.first), "-c:a", "libvorbis", str(target)], check=True)
        media = OggVorbis(target)
        media["comment"] = ["Keep this editorial note"]
        media.save()
        decode = ["ffmpeg", "-v", "error", "-i", str(target), "-f", "s16le", "-"]
        pcm = subprocess.check_output(decode)
        changes = {"replaygain_track_gain": ("-5.00 dB",), "replaygain_track_peak": ("0.6",)}
        edits, errors, canceled = prepare_tags([str(target)], changes, lambda: False, lambda *_: None)
        self.assertEqual((len(edits), errors, canceled), (1, [], False))
        self.assertNotIn("replaygain_track_gain", OggVorbis(target))
        self.assertEqual(apply_tags(edits, lambda: False, lambda *_: None), ([str(target)], [], False))
        self.assertEqual(OggVorbis(target)["replaygain_track_gain"], ["-5.00 dB"])
        self.assertEqual(OggVorbis(target)["comment"], ["Keep this editorial note"])
        self.assertEqual(subprocess.check_output(decode), pcm)

    def test_cue_replaygain_measures_only_each_segment(self):
        Gst.init(None)
        if not Gst.ElementFactory.find("rganalysis"):
            self.skipTest("ReplayGain plug-in unavailable")
        audio = self.root / "Sequence.flac"
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(self.first), "-i", str(self.second), "-filter_complex",
                        "[0:a][1:a]concat=n=2:v=0:a=1", str(audio)], check=True)
        cue = self.root / "Sequence.cue"
        sheet = ('TITLE "Analyzed segments"\nFILE "Sequence.flac" WAVE\nTRACK 01 AUDIO\nINDEX 01 00:00:00\n'
                 'TRACK 02 AUDIO\nINDEX 01 00:00:60\n')
        cue.write_text(sheet, encoding="utf-8")
        catalog = Catalog(self.root / "cue-catalog")
        self.assertEqual(scan(catalog, [str(cue)], playback, lambda *_: None, lambda: False)[2:], (0, []))
        ids = catalog.file_track_ids(str(cue))
        tracks = [catalog.track(key) for key in ids]
        self.assertEqual(analyze(catalog, tracks, True, lambda: False, lambda *_: None), (2, 0, [], False))
        first, second = [catalog.replaygain(key) for key in ids]
        self.assertAlmostEqual(second[0] - first[0], 6, delta=.3)
        self.assertAlmostEqual(second[1] / first[1], .5, delta=.02)
        self.assertEqual(first[2:], second[2:])
        self.assertEqual(analyze(catalog, tracks, True, lambda: False, lambda *_: None), (0, 2, [], False))
        cue.write_text(sheet.replace("00:00:60", "00:00:45"), encoding="utf-8")
        scan(catalog, [str(cue)], playback, lambda *_: None, lambda: False)
        self.assertEqual(catalog.file_track_ids(str(cue)), ids)
        self.assertEqual([catalog.replaygain(key) for key in ids], [None, None])
