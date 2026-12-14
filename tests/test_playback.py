from __future__ import annotations

import math
import os
import shutil
import struct
import subprocess
import tempfile
import time
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from stoctave import playback, waveform
from stoctave.library import MISSING, OFFLINE, Catalog, scan, track_values
from stoctave.playback import AudioEngine, Gst
from stoctave.waveform import PEAKS, decode_peaks


FFMPEG = os.environ.get("STOCTAVE_TEST_FFMPEG") or shutil.which("ffmpeg")


@unittest.skipUnless(FFMPEG, "ffmpeg is used only to generate test files")
class PlaybackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.root = Path(cls.tmp.name)
        cls.rate = 96000
        cls.samples = 24000
        cls.pcm = b"".join(struct.pack("<hh", (i % 997) - 400, 400 - (i % 997)) for i in range(cls.samples))
        source = cls.root / "source.wav"
        with wave.open(str(source), "wb") as audio:
            audio.setparams((2, 2, cls.rate, 0, "NONE", "not compressed"))
            audio.writeframes(cls.pcm)
        cls.file = cls.root / "reference.flac"
        subprocess.run([FFMPEG, "-v", "error", "-i", str(source), "-c:a", "flac",
                        "-metadata", "title=Reference", "-metadata", "artist=Sonora Test",
                        str(cls.file)], check=True)

    def make_engine(self, kind="fakesink", sync=True):
        Gst.init(None)
        sink = Gst.ElementFactory.make(kind)
        sink.set_property("sync", sync)
        engine = AudioEngine(sink)
        self.addCleanup(engine.close)
        return engine, sink

    def until(self, engine, predicate, limit=4):
        events = []
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            events.extend(engine.poll())
            self.assertFalse([value for event, value in events if event == "error"])
            if predicate(events):
                return events
            time.sleep(.008)
        self.fail(f"Timed out awaiting playback condition, saw {events!r}")

    def test_lossless_pcm_reaches_gstreamer_sink(self):
        engine, sink = self.make_engine("appsink", sync=False)
        sink.set_property("caps", Gst.Caps.from_string("audio/x-raw,format=S16LE,rate=96000,channels=2,layout=interleaved"))
        sink.set_property("emit-signals", True)
        chunks = []

        def capture(appsink):
            sample = appsink.emit("pull-sample")
            data = sample.get_buffer()
            chunks.append(data.extract_dup(0, data.get_size()))
            return Gst.FlowReturn.OK

        sink.connect("new-sample", capture)
        self.assertTrue(engine.load(self.file))
        self.until(engine, lambda events: ("ended", None) in events)
        self.assertEqual(b"".join(chunks), self.pcm)

    def test_flat_equalizer_preserves_high_resolution_pcm(self):
        engine, sink = self.make_engine("appsink", sync=False)
        sink.set_property("caps", Gst.Caps.from_string("audio/x-raw,format=S32LE,rate=48000,channels=1"))
        sink.set_property("emit-signals", True)
        source = self.root / "high-resolution.wav"
        samples = b"".join(struct.pack("<i", (index * 721_379) % 2**31 - 2**30) for index in range(5013))
        with wave.open(str(source), "wb") as file:
            file.setparams((1, 4, 48000, 0, "NONE", ""))
            file.writeframes(samples)
        chunks = []

        def capture(appsink):
            buffer = appsink.emit("pull-sample").get_buffer()
            chunks.append(buffer.extract_dup(0, buffer.get_size()))
            return Gst.FlowReturn.OK

        sink.connect("new-sample", capture)
        self.assertTrue(engine.load(source))
        self.until(engine, lambda events: ("ended", None) in events)
        self.assertEqual(b"".join(chunks), samples)

    def test_live_controls_update_clocked_pcm_without_restarting(self):
        engine, sink = self.make_engine("appsink")
        sink.set_property("caps", Gst.Caps.from_string("audio/x-raw,format=S16LE,rate=48000,channels=1"))
        sink.set_property("emit-signals", True)
        source = self.root / "live-controls.wav"
        rate = 48_000
        with wave.open(str(source), "wb") as file:
            file.setparams((1, 2, rate, 0, "NONE", ""))
            cycle = struct.pack("<48000h", *(round(3_000 * math.sin(2 * math.pi * 947 * frame / rate))
                                            for frame in range(rate)))
            file.writeframes(cycle * 6)
        peaks = []

        def capture(appsink):
            buffer = appsink.emit("pull-sample").get_buffer()
            data = buffer.extract_dup(0, buffer.get_size())
            peaks.append((buffer.pts, max(abs(value) for value, in struct.iter_unpack("<h", data))))
            return Gst.FlowReturn.OK

        def change(action, expected, limit=300):
            before = len(peaks)
            pts = peaks[-1][0]
            action()
            self.until(engine, lambda _events: any(expected(peak) for _, peak in peaks[before:]))
            first = next(time for time, peak in peaks[before:] if expected(peak))
            self.assertLessEqual(first - pts, limit * Gst.MSECOND)
            self.assertGreater(first, pts)
            self.assertEqual(engine.wanted, Gst.State.PLAYING)

        sink.connect("new-sample", capture)
        self.assertTrue(engine.load(source))
        self.until(engine, lambda _events: peaks and peaks[-1][0] >= 300 * Gst.MSECOND)
        limit = 40 if engine.supports("audiobuffersplit") else 300
        change(lambda: engine.volume(.25), lambda peak: 749 <= peak <= 751, limit)
        change(lambda: engine.volume(.25, True), lambda peak: peak == 0, limit)
        change(lambda: engine.volume(.25, False), lambda peak: 749 <= peak <= 751, limit)
        if eq := engine.filters.get("equalizer-10bands"):
            bands = [0] * 10
            bands[5] = 12
            change(lambda: self.assertTrue(engine.update_equalizer(bands)), lambda peak: peak > 1_500)
            change(lambda: self.assertTrue(engine.update_equalizer([0] * 10)), lambda peak: 749 <= peak <= 751)
            self.assertIs(engine.filters["equalizer-10bands"], eq)

    def test_output_volume_targets_stream_and_survives_device_switch(self):
        Gst.init(None)
        # Model a sink that provides GstStreamVolume without needing an audio device.
        def output():
            return Gst.parse_bin_from_description(
                "volume name=stream-volume ! fakesink name=renderer sync=true", True)

        default, replacement = output(), output()
        engine = AudioEngine(default)
        self.addCleanup(engine.close)
        engine.volume(.35)
        self.assertTrue(engine.load(self.file))
        self.until(engine, lambda _events: engine.started)
        initial = default.get_by_name("stream-volume")
        self.assertAlmostEqual(initial.get_property("volume"), .35)
        if engine.supports("equalizer-10bands"):
            self.assertTrue(engine.update_equalizer([2] * 10))
        engine.volume(.2, True)
        self.assertAlmostEqual(initial.get_property("volume"), .2)
        self.assertTrue(initial.get_property("mute"))

        device = SimpleNamespace(create_element=lambda _name: replacement)
        with patch.object(engine, "devices", return_value={"other": ("Other output", device)}):
            self.assertTrue(engine.choose_device("other"))
        switched = replacement.get_by_name("stream-volume")
        preroll = []

        def first_buffer(_pad, _info):
            preroll.append((switched.get_property("volume"), switched.get_property("mute")))
            return Gst.PadProbeReturn.REMOVE

        sink = replacement.get_by_name("renderer")
        sink.get_static_pad("sink").add_probe(Gst.PadProbeType.BUFFER, first_buffer)
        self.assertTrue(engine.load(self.file))
        self.until(engine, lambda _events: preroll)
        level, muted = preroll[0]
        self.assertAlmostEqual(level, .2)
        self.assertTrue(muted)
        engine.volume(.2, False)
        self.assertFalse(switched.get_property("mute"))

    def test_waveform_disk_cache_respects_revision_and_cue_range(self):
        store = self.root / "waveform-test.sqlite"
        original = ("track.flac", 4000, 100, 200, 0, 400)
        with patch.object(waveform, "DISK_ENTRIES", 2):
            self.assertEqual(waveform.read_or_decode(store, original, lambda: (.25, 1), lambda: False), (.25, 1))
            self.assertEqual(waveform.read_or_decode(store, original, lambda: self.fail("Decoded a cached waveform"),
                                                     lambda: False), (.25, 1))
            for new in (("track.flac", 4000, 100, 200, 0, 405), ("track.flac", 4000, 101, 200, 0, 400)):
                self.assertEqual(waveform.read_or_decode(store, new, lambda: (.5,), lambda: False), (.5,))
            self.assertEqual(waveform.read_or_decode(store, original, lambda: (.75,), lambda: False), (.75,))
            self.assertEqual(waveform.read_or_decode(store, original, lambda: (), lambda: True), ())

    def test_waveform_retains_silence_and_a_right_only_signal(self):
        Gst.init(None)
        source = self.root / "silence then stereo.wav"
        with wave.open(str(source), "wb") as audio:
            audio.setparams((2, 2, 16000, 0, "NONE", "not compressed"))
            audio.writeframes(bytes(16000 * 4) + struct.pack("<hhhh", 0, 12000, 0, -12000) * 8000)
        peaks = decode_peaks(source, 2000, lambda: False)
        self.assertTrue(peaks)
        self.assertLessEqual(len(peaks), PEAKS)
        self.assertLess(max(peaks[:len(peaks) // 3]), .02)
        self.assertGreater(min(peaks[len(peaks) * 2 // 3: -2]), .7)
        self.assertEqual(decode_peaks(source, 2000, lambda: True), ())

    def test_matroska_waveform_while_the_same_file_is_playing(self):
        filename = os.environ.get("STOCTAVE_TEST_MATROSKA")
        path = Path(filename) if filename else self.root / "waveform.mka"
        if not filename:
            subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                            "sine=frequency=440:sample_rate=48000:duration=2", "-c:a", "flac", str(path)], check=True)
        engine, _ = self.make_engine()
        for attempt in range(4):
            with self.subTest(attempt=attempt):
                self.assertTrue(engine.load(path))
                peaks = decode_peaks(path, 2000, lambda: False)
                self.assertEqual(len(peaks), 250)
                self.assertGreater(min(peaks[10:-10]), .9)
                self.until(engine, lambda _events: engine.position() > 100)
                engine.stop()

    def test_waveform_uses_alternate_decoder_when_primary_has_no_envelope(self):
        calls = []
        analyze = waveform.analyze_envelope

        def simulate(path, duration, canceled, start, end, deadline, direct):
            calls.append(direct)
            return () if direct else analyze(path, duration, canceled, start, end, deadline, direct)

        Gst.init(None)
        with patch.object(waveform, "analyze_envelope", side_effect=simulate):
            self.assertTrue(any(decode_peaks(self.root / "source.wav", 250, lambda: False)))
        self.assertEqual(calls, [True, False])

    def test_gapless_handoff_at_sink(self):
        engine, sink = self.make_engine("appsink", sync=True)
        sink.set_property("caps", Gst.Caps.from_string("audio/x-raw,format=S16LE,rate=96000,channels=2,layout=interleaved"))
        sink.set_property("emit-signals", True)
        chunks = []

        def capture(appsink):
            sample = appsink.emit("pull-sample")
            data = sample.get_buffer()
            chunks.append((data.pts, data.duration, data.extract_dup(0, data.get_size())))
            return Gst.FlowReturn.OK

        sink.connect("new-sample", capture)
        shortened = self.root / "unaligned.flac"
        frames = self.samples - 137
        subprocess.run([FFMPEG, "-v", "error", "-i", str(self.file), "-af", f"atrim=end_sample={frames}",
                        "-c:a", "flac", str(shortened)], check=True)
        engine.load(shortened, following=self.root / "source.wav")
        events = self.until(engine, lambda events: ("ended", None) in events)
        self.assertEqual(events.count(("advance", (self.root / "source.wav").as_uri())), 1)
        self.assertEqual(b"".join(chunk[2] for chunk in chunks), self.pcm[:frames * 4] + self.pcm)

    def test_master_volume_retains_gain_and_mute_across_streams(self):
        engine, sink = self.make_engine("appsink")
        sink.set_property("caps", Gst.Caps.from_string("audio/x-raw,format=S16LE,rate=96000,channels=2,layout=interleaved"))
        sink.set_property("emit-signals", True)
        chunks = []

        def capture(appsink):
            buffer = appsink.emit("pull-sample").get_buffer()
            chunks.append(buffer.extract_dup(0, buffer.get_size()))
            return Gst.FlowReturn.OK

        sink.connect("new-sample", capture)
        reference = [sample for sample, in struct.iter_unpack("<h", self.pcm)]
        engine.volume(.25)
        for filename, following, muted in (
            (self.file, self.root / "source.wav", False),
            (self.root / "source.wav", None, False),
            (self.file, self.root / "source.wav", True),
        ):
            with self.subTest(filename=filename.name, following=bool(following), muted=muted):
                if muted:
                    engine.volume(.25, True)
                    if engine.supports("spectrum"):
                        engine.configure_dsp(spectrum=True)
                chunks.clear()
                self.assertTrue(engine.load(filename, following=following))
                events = self.until(engine, lambda events: ("ended", None) in events)
                if following:
                    self.assertIn(("advance", following.as_uri()), events)
                result = [sample for sample, in struct.iter_unpack("<h", b"".join(chunks))]
                expected = reference * (2 if following else 1)
                self.assertEqual(len(result), len(expected))
                if muted:
                    self.assertFalse(any(result))
                else:
                    self.assertLessEqual(max(abs(value - source * .25) for value, source in zip(result, expected)), 1)

    def test_decoder_format_matrix(self):
        cases = (("mp3", "libmp3lame"), ("m4a", "aac"), ("ogg", "libvorbis"),
                 ("opus", "libopus"), ("aiff", "pcm_s16be"))
        for extension, encoder in cases:
            with self.subTest(extension=extension):
                source = self.root / f"codec.{extension}"
                subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                                "sine=frequency=499:sample_rate=48000:duration=0.4",
                                "-c:a", encoder, str(source)], check=True)
                engine, sink = self.make_engine("appsink", sync=False)
                chunks = []
                sink.set_property("caps", Gst.Caps.from_string("audio/x-raw,format=S16LE"))
                sink.set_property("emit-signals", True)

                def capture(appsink):
                    sample = appsink.emit("pull-sample").get_buffer()
                    chunks.append(sample.extract_dup(0, sample.get_size()))
                    return Gst.FlowReturn.OK

                sink.connect("new-sample", capture)
                self.assertTrue(engine.load(source))
                self.until(engine, lambda events: ("ended", None) in events)
                decoded = b"".join(chunks)
                self.assertGreater(len(decoded), 30_000)
                self.assertGreater(max(decoded), 0)
                engine.close()

    def test_duration_falls_back_to_the_audio_header(self):
        Gst.init(None)
        source = self.root / "source.wav"
        discovered = playback.GstPbutils.Discoverer.new(Gst.SECOND).discover_uri(source.as_uri())
        unknown_duration = SimpleNamespace(get_audio_streams=discovered.get_audio_streams, get_duration=lambda: Gst.CLOCK_TIME_NONE)
        discoverer = SimpleNamespace(discover_uri=lambda uri: unknown_duration)
        values = track_values(source, discoverer, self.root)
        self.assertEqual(values["duration"], round(self.samples * 1000 / self.rate))

    def test_lossy_priming_and_padding(self):
        """Measure actual decoded frames and markers near both ends of an odd-length source."""
        frames = 23_457
        original = self.root / "markers.wav"
        reference = b"".join(struct.pack("<h", round(18000 * math.sin(i * .071)))
                             if 40 < i < 450 or frames - 480 < i < frames - 40 else b"\0\0"
                             for i in range(frames))
        with wave.open(str(original), "wb") as audio:
            audio.setparams((1, 2, 48_000, 0, "NONE", ""))
            audio.writeframes(reference)
        cases = (("mp3-ffmpeg", "mp3", "libmp3lame", ("-q:a", "2")),
                 ("mp3-lame", "mp3", "libmp3lame", ("-q:a", "2")),
                 ("m4a", "m4a", "aac", ("-b:a", "192k")), ("opus", "opus", "libopus", ("-b:a", "128k")))
        for name, extension, encoder, options in cases:
            with self.subTest(name=name):
                target = self.root / f"{name}.{extension}"
                subprocess.run([FFMPEG, "-v", "error", "-i", str(original), "-c:a", encoder,
                                *options, str(target)], check=True)
                if name == "mp3-lame":
                    # The FFmpeg muxer writes the LAME-compatible fields with its own ID.
                    # Exercise the parser's LAME-ID path with the same delay/padding and PCM.
                    data = bytearray(target.read_bytes())
                    xing = data.index(b"Xing", 0, 1024)
                    match = next((offset for marker in (b"Lavc", b"Lavf", b"LAME")
                                  if (offset := data.find(marker, xing, xing + 256)) >= 0), None)
                    self.assertIsNotNone(match, "Encoder did not write a recognized Xing extension")
                    encoder_id = match
                    data[encoder_id:encoder_id + 9] = b"LAME3.100"
                    target.write_bytes(data)
                engine, sink = self.make_engine("appsink", sync=False)
                sink.set_property("caps", Gst.Caps.from_string("audio/x-raw,format=S16LE,rate=48000,channels=1"))
                sink.set_property("emit-signals", True)
                chunks = []

                def capture(appsink):
                    buffer = appsink.emit("pull-sample").get_buffer()
                    chunks.append(buffer.extract_dup(0, buffer.get_size()))
                    return Gst.FlowReturn.OK

                sink.connect("new-sample", capture)
                following = original if extension == "opus" else None
                self.assertTrue(engine.load(target, following=following))
                events = self.until(engine, lambda events: ("ended", None) in events)
                pcm = b"".join(chunks)
                if following:
                    self.assertEqual(events.count(("advance", following.as_uri())), 1)
                    self.assertEqual(pcm[len(reference):], reference)
                    pcm = pcm[:len(reference)]
                audible = [i for i, (value,) in enumerate(struct.iter_unpack("<h", pcm)) if abs(value) > 3000]
                self.assertTrue(audible)
                actual = len(pcm) // 2
                first, last = audible[0], audible[-1]
                print(f"\nPCM trim {name} ({Gst.version_string()}): {actual}/{frames} frames, "
                      f"audible markers {first}–{last}", flush=True)
                # Decoder variants may leave FFmpeg-tagged MP3 padding or lose the AAC
                # opening marker. Track that behavior explicitly without masking larger losses.
                self.assertLessEqual(abs(actual - frames), 2 * 1152)
                self.assertLess(abs(last - (frames - 41)), 1152)
                if (name in ("mp3-lame", "opus") or (extension == "m4a" and Gst.version()[:3] >= (1, 28, 9))
                        or os.environ.get("STOCTAVE_REQUIRE_PCM_TRIM") == "1"):
                    self.assertLessEqual(abs(actual - frames), int(extension == "m4a"))
                    self.assertLess(abs(first - 41), 20)
                    self.assertLess(abs(last - (frames - 41)), 20)
                elif extension == "mp3":
                    self.assertLessEqual(first, 1200)

    def test_malformed_file_reports_error_and_engine_can_reload(self):
        corrupted = self.root / "broken.flac"
        corrupted.write_bytes(b"fLaC" + bytes(80))
        engine, _ = self.make_engine()
        engine.load(corrupted)
        error = None
        deadline = time.monotonic() + 4
        while not error and time.monotonic() < deadline:
            error = next((message for kind, message in engine.poll() if kind == "error"), None)
            time.sleep(.008)
        self.assertTrue(error)
        self.assertTrue(engine.load(self.file))
        self.until(engine, lambda events: ("ended", None) in events)

    def test_device_bus_ignores_other_extended_message_types(self):
        engine, sink = self.make_engine()
        bus = Gst.Bus.new()
        engine.monitor = SimpleNamespace(get_bus=lambda: bus, stop=lambda: None)
        bus.post(Gst.Message.new_custom(Gst.MessageType.DEVICE_CHANGED, sink,
                                        Gst.Structure.new_empty("device-changed")))
        self.assertEqual(engine.poll(), [])

    def test_cached_replaygain_changes_at_stream_boundary(self):
        engine, sink = self.make_engine("appsink", sync=True)
        if not Gst.ElementFactory.find("rgvolume"):
            self.skipTest("ReplayGain plug-in unavailable")
        sink.set_property("caps", Gst.Caps.from_string("audio/x-raw,format=F32LE,channels=2,rate=96000"))
        sink.set_property("emit-signals", True)
        data = bytearray()

        def capture(appsink):
            buffer = appsink.emit("pull-sample").get_buffer()
            data.extend(buffer.extract_dup(0, buffer.get_size()))
            return Gst.FlowReturn.OK

        sink.connect("new-sample", capture)
        engine.configure_dsp(replaygain=True)
        engine.load(self.file, following=self.root / "source.wav", following_gain=-6.020599913)
        self.until(engine, lambda events: ("ended", None) in events)
        samples = struct.unpack(f"<{len(data) // 4}f", data)
        midpoint = self.samples * 2
        self.assertEqual(len(samples), midpoint * 2)
        first_peak, second_peak = max(map(abs, samples[:midpoint])), max(map(abs, samples[midpoint:]))
        self.assertAlmostEqual(second_peak / first_peak, .5, delta=.02)

    def test_seek_pause_resume_and_dsp(self):
        engine, _ = self.make_engine()
        self.assertTrue(engine.load(self.file, playing=False, offset=110))
        self.until(engine, lambda _events: 95 <= engine.position() < 170 and engine.pending_seek is None)
        self.until(engine, lambda _events: "96000 Hz" in engine.signal_format())
        self.assertTrue(engine.seek(50))
        self.until(engine, lambda _events: 45 <= engine.position() < 80)
        engine.set_playing(True)
        self.until(engine, lambda events: ("ended", None) in events)
        if engine.supports("equalizer-10bands") and engine.supports("audiopanorama"):
            engine.configure_dsp(bands=[1] * 10, preamp=-4, balance=.2)
            self.assertEqual(set(engine.filters), {"equalizer-10bands", "volume", "audiopanorama"})
            engine.load(self.file)
            self.until(engine, lambda events: ("ended", None) in events)

    def test_bounded_scope_and_meter_with_live_protection(self):
        from threading import Event
        engine, sink = self.make_engine()
        if not all(engine.supports(name) for name in ("level", "equalizer-10bands")):
            self.skipTest("Level and EQ are required")
        ready = Event()
        engine.wake_on_end(ready.set)
        engine.configure_dsp(auto_headroom=True, meter=True)
        engine.meter_messages(True)
        self.assertEqual(engine.filters["reserve"].get_property("volume"), 1)
        self.assertTrue(engine.load(self.file))
        frames = self.until(engine, lambda events: any(kind == "rms" for kind, _ in events))
        self.assertTrue(any(kind == "peak" and len(value) == 2 for kind, value in frames))
        values = engine.scope_samples()
        self.assertTrue(0 < len(values) <= 256)
        self.assertTrue(0 < max(values) <= 1)
        engine.update_equalizer([6, 3] + [0] * 8)
        self.assertAlmostEqual(engine.filters["reserve"].get_property("volume"), 10 ** (-10/20), places=5)
        engine.update_equalizer([0] * 10)
        self.assertEqual(engine.filters["reserve"].get_property("volume"), 1)
        engine.meter_messages(False)
        self.assertFalse(engine.meter.get_property("post-messages"))
        self.assertTrue(ready.wait(3))
        self.until(engine, lambda events: ("ended", None) in events)

    def test_spectrum_uses_decoded_audio(self):
        engine, _ = self.make_engine()
        if not engine.supports("spectrum"):
            self.skipTest("GStreamer spectrum plug-in is unavailable")
        recording = self.root / "spectrum.wav"
        rate = 48_000
        with wave.open(str(recording), "wb") as output:
            output.setparams((1, 2, rate, 0, "NONE", ""))
            pcm = (round(15_000 * math.sin(2 * math.pi * 3_100 * frame / rate)) for frame in range(rate // 3))
            output.writeframes(struct.pack("<16000h", *pcm))
        engine.configure_dsp(spectrum=True)
        self.assertTrue(engine.load(recording))
        events = self.until(engine, lambda events: ("ended", None) in events)
        magnitudes = [message for event, message in events if event == "spectrum"]
        self.assertTrue(magnitudes)
        self.assertTrue(all(len(bands) == 32 for bands in magnitudes))
        self.assertTrue(any(max(bands) > -35 and min(bands) == -80 for bands in magnitudes))

    def test_index_incremental_missing_file_and_recovery(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "music"
            root.mkdir()
            file = root / self.file.name
            shutil.copy(self.file, file)
            db = Catalog(Path(temp) / "data")

            def run():
                return scan(db, [str(root)], playback, lambda *_: None, lambda: False)

            self.assertEqual(run()[:3], (1, 0, 0))
            track = db.tracks()[0]
            self.assertEqual((track.title, track.artist, track.codec, track.rate, track.depth),
                             ("Reference", "Sonora Test", "FLAC", 96000, 16))
            self.assertEqual(run()[:3], (0, 1, 0))
            file.rename(root / "held")
            run()
            self.assertEqual(db.track(track.id).missing, MISSING)
            (root / "held").rename(file)
            run()
            self.assertFalse(db.track(track.id).missing)

    def test_moved_track_keeps_playlist_rating_and_history(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            music = root / "music"
            album = music / "Album"
            album.mkdir(parents=True)
            shutil.copy2(self.file, album / "Title.flac")
            db = Catalog(root / "data")
            run = lambda: scan(db, [str(music)], playback, lambda *_: None, lambda: False)
            run()
            track = db.tracks()[0]
            playlist = db.write("INSERT INTO playlists(name) VALUES ('Favorites')")
            db.playlist_add(playlist, [track.id])
            db.rate(track.id, 5)
            db.mark_played(track.id)
            (album / "Title.flac").rename(album / "Renamed.flac")
            album.rename(music / "Moved")
            run()
            restored = db.track(track.id)
            self.assertEqual(Path(restored.path), music / "Moved" / "Renamed.flac")
            self.assertEqual((restored.rating, restored.plays), (5, 1))
            self.assertEqual([t.id for t in db.tracks(playlist=playlist)], [track.id])
            self.assertEqual(db.tracks(search="renamed")[0].id, track.id)

    def test_ambiguous_move_requires_review_and_keeps_both_track_ids(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            original = [root / name for name in ("First.flac", "Second.flac")]
            for name in original:
                shutil.copy2(self.file, name)
            db = Catalog(root / "data")
            run = lambda paths: scan(db, list(map(str, paths)), playback, lambda *_: None, lambda: False)
            run(original)
            first, second = sorted(db.tracks(), key=lambda track: track.path)
            self.assertEqual(db.find_duplicates(lambda: False), 2)
            folder = db.write("INSERT INTO playlists(name) VALUES ('Saved')")
            db.playlist_add(folder, [second.id, first.id, second.id])
            db.mark_played(second.id)
            db.rate(second.id, 5)
            session = {"current": second.id, "offset": 100, "queue": [first.id]}
            db.configure("session", session)
            replacement = root / "Recovered.flac"
            shutil.copy2(self.file, replacement)
            for name in original:
                name.unlink()
            db.verify_files(lambda: False)
            self.assertIn("Multiple unavailable tracks", run([replacement])[3][0])
            self.assertFalse(db.file_track_ids(str(replacement)))
            preview = db.prepare_relink(second.id, replacement, playback, lambda: False)
            self.assertTrue(preview.matched_hash)
            self.assertEqual(db.track(second.id).missing, MISSING)
            # A successful review cannot be reused if the candidate changes on disk.
            saved = replacement.stat().st_mtime_ns
            os.utime(replacement, ns=(saved, saved + 1_000_000_000))
            with self.assertRaisesRegex(ValueError, "during review"):
                db.apply_relink(preview)
            db.apply_relink(db.prepare_relink(second.id, replacement, playback, lambda: False))
            self.assertEqual((db.track(first.id).path, db.track(first.id).missing), (first.path, MISSING))
            current = db.track(second.id)
            self.assertEqual((Path(current.path), current.rating, current.plays), (replacement, 5, 1))
            self.assertEqual(db.setting("session"), session)
            self.assertEqual([track.id for track, _ in db.listening_history()], [second.id])
            self.assertEqual([row[1] for row in db.playlist_items(folder)], [second.id, first.id, second.id])

    def test_folder_relink_reports_unmatched_entries_and_rolls_back_conflicts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            original, target = root / "Old", root / "Replacement"
            original.mkdir()
            for index in range(4):
                shutil.copy2(self.file, original / f"{index}.flac")
            shutil.copytree(original, target)
            db = Catalog(root / "data")
            index = lambda paths: scan(db, paths, playback, lambda *_: None, lambda: False)
            index([str(original), str(target / "0.flac")])
            db.write("INSERT INTO roots VALUES (?)", (str(original),))
            (target / "3.flac").unlink()
            shutil.rmtree(original)
            ids = [track.id for track in db.tracks() if Path(track.path).parent == original]
            preview = db.prepare_root_relink(original, target, lambda: False)
            self.assertEqual((len(preview.matches), preview.missing, preview.review), (2, 1, 1))
            stale = preview.matches[-1]
            db.write("UPDATE tracks SET mtime=mtime+1 WHERE id=?", (stale.key,))
            with self.assertRaisesRegex(ValueError, "library changed after preview"):
                db.apply_root_relink(preview, lambda: False)
            self.assertTrue(all(Path(db.track(key).path).parent == original for key in ids))
            self.assertEqual(db.query("SELECT path FROM roots"), [(str(original),)])

    def test_offline_watch_folder_and_manual_remap(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            original = root / "Old"
            original.mkdir()
            source = Path(shutil.copy2(self.file, original))
            db = Catalog(root / "data")
            db.write("INSERT INTO roots VALUES (?)", (str(original),))
            run = lambda: scan(db, [str(original)], playback, lambda *_: None, lambda: False)
            run()
            track = db.tracks()[0]
            db.rate(track.id, 4)
            db.mark_played(track.id)
            db.write("UPDATE tracks SET custom_artwork='stored-cover' WHERE id=?", (track.id,))
            playlist = db.write("INSERT INTO playlists(name) VALUES ('Removable collection')")
            db.playlist_add(playlist, [track.id])
            session = {"current": track.id, "offset": 500, "upcoming": [track.id]}
            db.configure("session", session)
            target = root / "Replacement"
            # A byte-for-byte copy can have another filesystem identity.
            shutil.copytree(original, target)
            source.unlink()
            original.rmdir()
            run()
            self.assertEqual(db.track(track.id).missing, OFFLINE)
            self.assertEqual(db.tracks(view="Missing")[0].id, track.id)
            shutil.copytree(target, original)
            run()
            self.assertEqual(db.track(track.id).missing, 0)
            shutil.rmtree(original)
            run()
            self.assertEqual(db.remap_root(original, target, lambda: True), (0, 0, True))
            preview = db.prepare_root_relink(original, target, lambda: False)
            self.assertEqual((len(preview.matches), preview.missing, preview.review), (1, 0, 0))
            self.assertEqual(db.track(track.id).path, str(source))
            self.assertEqual(db.apply_root_relink(preview, lambda: True), (0, 0, True))
            candidate = target / source.name
            stamp = candidate.stat().st_mtime_ns
            os.utime(candidate, ns=(stamp, stamp + 1_000_000_000))
            with self.assertRaisesRegex(ValueError, "changed after preview"):
                db.apply_root_relink(preview, lambda: False)
            self.assertEqual(db.track(track.id).path, str(source))
            os.utime(candidate, ns=(stamp, stamp))
            preview = db.prepare_root_relink(original, target, lambda: False)
            self.assertEqual(db.apply_root_relink(preview, lambda: False), (1, 0, False))
            self.assertEqual(db.remap_root(original, target, lambda: False), (0, 0, False))
            restored = db.track(track.id)
            self.assertEqual(Path(restored.path), target / source.name)
            self.assertEqual((restored.rating, restored.plays, restored.artwork), (4, 1, "stored-cover"))
            self.assertEqual(db.tracks(playlist=playlist, ids=True), [track.id])
            self.assertEqual(db.setting("session"), session)
            self.assertEqual(db.query("SELECT path FROM roots"), [(str(target),)])
