"""Verify explicit provider requests and direct Internet radio against local fixtures."""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from email.message import Message
from ssl import SSLContext, PROTOCOL_TLS_SERVER
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from unittest.mock import Mock, patch

from stoctave.library import Catalog
from stoctave.lyrics import read_lyrics_file
from stoctave.online import LookupError, OnlineClient
from stoctave.playback import AudioEngine, Gst, PlayQueue
from stoctave.radio import station_url, stream_candidates

RELEASE = "c93e17e6-8e4d-47c1-9b94-0eaaa87e4631"
RECORDING = "12169e15-ee17-4e29-98d9-099fd7a629e7"


class OnlineTests(unittest.TestCase):
    def test_recordings_are_ranked_and_cached_only_after_explicit_request(self):
        payload = {"recordings": [
            {"id": RECORDING, "title": "Track", "length": 180_000, "artist-credit": [{"name": "Artist"}],
             "releases": [{"id": RELEASE, "title": "Edition", "date": "2005-02-01"}]},
            {"title": "Track", "length": 230_000,
             "releases": [{"id": RELEASE, "title": "Compilation"}]},
        ]}
        opener = Mock(side_effect=lambda *_args, **_kwargs: io.BytesIO(json.dumps(payload).encode()))
        client = OnlineClient(opener)
        opener.assert_not_called()
        track = SimpleNamespace(title='Track "A"', artist="Artist", album="Edition", duration=181_000)
        choices = client.recordings(track, Event())
        self.assertEqual(choices[0][0], RELEASE)
        self.assertEqual(choices[0][2]["album"], "Edition")
        self.assertEqual(choices[0][2]["year"], "2005")
        self.assertEqual(choices[0][2]["recording_id"], RECORDING)
        sent = opener.call_args.args[0]
        self.assertIn("Edition", parse_qs(urlsplit(sent.full_url).query)["query"][0])
        self.assertIn("Stoctave/", sent.headers["User-agent"])
        self.assertEqual(client.recordings(track, Event()), choices)
        self.assertEqual(opener.call_count, 1)

    def test_musicbrainz_broadens_once_and_retry_clears_stale_results(self):
        track = SimpleNamespace(title="01 - Song (2024 Remaster)", artist="Artist", album="Album", duration=0)
        hit = json.dumps({"recordings": [{"title": "Song", "releases": [{"id": RELEASE, "title": "Album"}]}]}).encode()
        opener = Mock(side_effect=[io.BytesIO(b'{"recordings":[]}'), io.BytesIO(hit), io.BytesIO(hit)])
        client = OnlineClient(opener)
        stop = Mock(is_set=lambda: False, wait=lambda delay: False)
        miss = Mock()
        self.assertEqual(client.recordings(track, stop, confirmed_miss=miss)[0][0], RELEASE)
        miss.assert_not_called()
        self.assertEqual(parse_qs(urlsplit(opener.call_args.args[0].full_url).query)["query"],
                         ['recording:"Song" AND artist:"Artist"'])
        self.assertIsNone(client.cached(client.recording_url(track)))
        client.remember(client.recording_url(track), b'{"recordings":[]}')
        self.assertEqual(client.recordings(track, stop, cache=False)[0][0], RELEASE)
        self.assertIsNone(client.cached(client.recording_url(track)))
        self.assertIsNone(client.cached(client.recording_url(track, broad=True)))
        self.assertEqual(opener.call_count, 3)

    def test_musicbrainz_backoff_recovers_without_remembering_a_miss(self):
        track = SimpleNamespace(title="Song", artist="", album="", duration=0)
        reply = {"recordings": [{"title": "Song", "releases": [{"id": RELEASE}]}]}
        busy = [HTTPError("https://musicbrainz.org", 503, "Busy", Message(), io.BytesIO()) for _ in range(2)]
        client = OnlineClient(Mock(side_effect=[*busy, io.BytesIO(json.dumps(reply).encode())]))
        stop = Mock(is_set=lambda: False)
        stop.wait.return_value = False
        miss = Mock()
        with patch("stoctave.online.monotonic", return_value=100):
            self.assertEqual(client.recordings(track, stop, confirmed_miss=miss)[0][0], RELEASE)
        self.assertEqual([call.args[0] for call in stop.wait.call_args_list], [0, 2.5, 5])
        miss.assert_not_called()

    def test_musicbrainz_recording_link_uses_only_the_recording_endpoint(self):
        track = SimpleNamespace(title="", album="", duration=0)
        opener = Mock(return_value=io.BytesIO(json.dumps({"id": RECORDING, "releases": [{"id": RELEASE}]}).encode()))
        client = OnlineClient(opener)
        with self.assertRaises(LookupError):
            client.recording_releases("https://example.org/recording/" + RECORDING, track, Event())
        matches = client.recording_releases("https://musicbrainz.org/recording/" + RECORDING, track, Event())
        self.assertEqual(matches[0][0], RELEASE)
        opener.assert_called_once()
        self.assertEqual(urlsplit(opener.call_args.args[0].full_url).path, "/ws/2/recording/" + RECORDING)

    def test_audius_retries_range_rejection_and_validates_media(self):
        from stoctave.audius import Audius, media_url
        response = io.BytesIO()
        response.headers = Message()
        response.headers["Content-Type"] = "audio/mpeg"
        response.geturl = lambda: "https://media.example/track"
        opener = Mock(side_effect=[HTTPError("https://media.example", 416, "", Message(), io.BytesIO()), response])
        self.assertEqual(Audius.resolve("abc123", opener), "https://media.example/track")
        self.assertTrue(response.closed)
        self.assertEqual([call.args[0].get_header("Range") for call in opener.call_args_list], ["bytes=0-0", None])
        for url in ("http://example.org/x", "https://name@example.org/x", "https://example.org:bad/x"):
            with self.assertRaises(LookupError):
                media_url(url)
        for code in (403, 429):
            opener = Mock(side_effect=HTTPError("https://media.example", code, "", Message(), io.BytesIO()))
            with self.assertRaises(LookupError):
                Audius.resolve("abc123", opener)
            opener.assert_called_once()

    def test_audius_accepts_large_search_page_with_a_bound(self):
        from stoctave.audius import Audius
        payload = {"data": [{"title": "Track", "id": "abc123", "description": "x" * 1_048_576}]}
        opener = Mock(return_value=io.BytesIO(json.dumps(payload).encode()))
        self.assertEqual(Audius(OnlineClient(opener)).browse(Event(), "Search", query="Track")[0]["id"], "abc123")
        opener = Mock(return_value=io.BytesIO(b"x" * 4_194_305))
        with self.assertRaisesRegex(LookupError, "more data"):
            Audius(OnlineClient(opener)).browse(Event(), "Search", query="Track")

    def test_musicbrainz_caches_only_confirmed_no_matches_and_expires_them(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Catalog(directory)
            track = SimpleNamespace(title="Fixture", artist="Artist", album="", duration=1000)
            no_match = lambda: db.remember_musicbrainz_miss("fixture", 30)
            for reply in ({"error": "Temporary failure"}, {"recordings": []}):
                client = OnlineClient(Mock(return_value=io.BytesIO(json.dumps(reply).encode())))
                if "error" in reply:
                    with self.assertRaises(LookupError):
                        client.recordings(track, Event(), cache=False, confirmed_miss=no_match)
                    self.assertFalse(db.musicbrainz_miss("fixture"))
                else:
                    self.assertEqual(client.recordings(track, Event(), cache=False, confirmed_miss=no_match), [])
                    self.assertTrue(db.musicbrainz_miss("fixture"))
            db.write("UPDATE musicbrainz_misses SET expires=1 WHERE query='fixture'")
            self.assertFalse(db.musicbrainz_miss("fixture"))

    def test_provider_cancel_and_response_size(self):
        opener = Mock(side_effect=lambda *_args, **_kwargs: io.BytesIO(b"too-many"))
        client = OnlineClient(opener)
        stopped = Event()
        stopped.set()
        with self.assertRaises(LookupError):
            client.request("MusicBrainz", "https://musicbrainz.org/ws/2/recording", stopped)
        opener.assert_not_called()
        with self.assertRaisesRegex(LookupError, "more data"):
            client.request("MusicBrainz", "https://musicbrainz.org/ws/2/recording", Event(), limit=2)
        self.assertFalse(client.cache)

    def test_lyrics_search_returns_synchronized_candidate_with_duration(self):
        data = [{"trackName": "Track", "artistName": "Artist", "duration": 181,
                 "plainLyrics": "Line", "syncedLyrics": "[00:01.00] Line"}]
        opener = Mock(return_value=io.BytesIO(json.dumps(data).encode()))
        client = OnlineClient(opener)
        track = SimpleNamespace(title="Track", artist="Artist", album="", duration=181_000)
        [(caption, words)] = client.lyrics(track, Event())
        self.assertIn("3:01", caption)
        self.assertEqual(words, "[00:01.00] Line")
        self.assertFalse(client.cache)

    def test_library_preview_is_atomic_and_source_file_is_untouched(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Catalog(temp)
            paths = [Path(temp) / f"song-{number}.flac" for number in (1, 2)]
            rows = []
            for path in paths:
                path.write_bytes(b"original")
                rows.append(db.write("""INSERT INTO tracks
                    (path,mtime,size,title,artist,album,album_artist,genre,year,disc,number,duration,codec,rate,depth,channels,
                    bitrate,artwork,added) VALUES (?,1,8,'Before','Artist','Album','','','',1,1,10000,'FLAC',48000,16,2,0,'',1)""",
                    (str(path),)))
            first, second = (db.track(key) for key in rows)
            db.write("UPDATE tracks SET title='Newer edit' WHERE id=?", (second.id,))
            with self.assertRaises(ValueError):
                db.apply_online_details([first, second], fields={"title": "Preview"}, release=RELEASE)
            self.assertEqual(db.track(first.id).title, "Before")
            self.assertEqual(db.online_details(first.id), ("", ""))
            db.apply_online_details([first], fields={"title": "Accepted"}, release=RELEASE, recording=RECORDING,
                                    lyrics="[00:01] Line")
            self.assertEqual(db.track(first.id).title, "Accepted")
            self.assertEqual(db.online_details(first.id), (RELEASE, "[00:01] Line"))
            attached = Path(temp) / "attached.lrc"
            attached.write_bytes("[00:01] Local".encode("utf-16"))
            db.attach_lyrics(first.id, read_lyrics_file(attached))
            self.assertEqual(db.lyrics_for(first.id), ("[00:01] Local", "[00:01] Line"))
            self.assertEqual(db.recording_id(first.id), RECORDING)
            self.assertEqual(paths[0].read_bytes(), b"original")

    def test_saved_radio_is_a_stable_queue_reference(self):
        url = station_url("https://radio.example/stream#fragment")
        self.assertEqual(url, "https://radio.example/stream")
        for invalid in ("file:///music.wav", "https://user:secret@radio.example/live",
                        "https://[broken", "https://radio.example:0/live"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                station_url(invalid)
        with tempfile.TemporaryDirectory() as temp:
            db = Catalog(temp)
            key = db.station(url, "My station", saved=True)
            self.assertLess(key, 0)
            self.assertEqual(db.station(url, "Temporary name"), key)
            queue = PlayQueue()
            queue.start([key, key])
            db.configure("session", queue.dump())
            reopened = Catalog(temp)
            self.assertEqual(reopened.stations()[0].title, "My station")
            self.assertTrue(reopened.track_map([key])[key].live)
            self.assertEqual(PlayQueue(reopened.setting("session")).peek(), key)
            self.assertEqual(reopened.tracks(count=True), 0)

    def test_radio_directory_passes_filters_and_resolves_on_selection(self):
        station = {"name": "Example Station", "stationuuid": RELEASE, "country": "Brazil", "codec": "AAC"}
        opener = Mock(side_effect=(io.BytesIO(json.dumps([station]).encode()),
                                   io.BytesIO(b'{"ok": true, "url": "https://station.example/live"}')))
        client = OnlineClient(opener)
        [(key, name, caption, direct)] = client.stations({"country": "Brazil", "tag": "Jazz"}, Event())
        self.assertEqual((key, name), (RELEASE, "Example Station"))
        self.assertIn("Brazil", caption)
        self.assertEqual(direct, ())
        filters = parse_qs(urlsplit(opener.call_args.args[0].full_url).query)
        self.assertEqual(filters["country"], ["Brazil"])
        self.assertEqual(filters["tag"], ["Jazz"])
        self.assertEqual(filters["limit"], ["25"])
        self.assertEqual(opener.call_count, 1)
        client.not_before.clear()  # Keep this fixture independent of wall-clock throttling.
        self.assertEqual(client.station_stream(key, Event()), "https://station.example/live")


    def test_station_playlists_resolve_relative_streams_and_preserve_hls(self):
        def resolve(url, payload, content="audio/x-scpls", *, inspect=False):
            response = unittest.mock.MagicMock()
            response.__enter__.return_value = response
            response.read.return_value = payload
            response.geturl.return_value = url
            response.headers = Message()
            response.headers["Content-Type"] = content
            return stream_candidates(url, Mock(return_value=response), inspect=inspect)

        self.assertEqual(resolve("https://radio.example/live/relay.pls",
                                 b"[playlist]\nFile1=../first.aac\nFile2=https://other.example/live\n"),
                         ["https://radio.example/first.aac", "https://other.example/live"])
        hls = "https://radio.example/live/index.m3u8"
        self.assertEqual(resolve(hls, b"#EXTM3U\n#EXT-X-TARGETDURATION:6\nchunk.ts"), [hls])
        self.assertEqual(resolve("https://radio.example/entry", b"#EXTM3U\n/live\n", "audio/x-mpegurl", inspect=True),
                         ["https://radio.example/live"])
        with self.assertRaisesRegex(ValueError, "web page"):
            resolve("https://radio.example/entry", b"<p>Player</p>", "text/html", inspect=True)
        with self.assertRaisesRegex(ValueError, "no playable"):
            resolve("https://radio.example/list.m3u", b"#EXTM3U\nfile:///private.wav")

    def test_radio_connection_check_distinguishes_dns_and_timeout(self):
        from socket import gaierror
        from urllib.error import URLError

        for reason, message in ((gaierror(), "hostname"), (TimeoutError(), "respond in time"),
                                (ConnectionRefusedError(), "refused the connection")):
            with self.subTest(reason=type(reason).__name__):
                with self.assertRaisesRegex(ValueError, message):
                    stream_candidates("https://radio.example/stream", Mock(side_effect=URLError(reason)), inspect=True)

    def test_radio_connection_check_does_not_read_the_live_stream(self):
        response = unittest.mock.MagicMock()
        response.__enter__.return_value = response
        response.geturl.return_value = "https://radio.example/stream"
        response.headers = Message()
        response.headers["Content-Type"] = "audio/mpeg"
        opener = Mock(return_value=response)
        self.assertEqual(stream_candidates(response.geturl.return_value, opener, probe_only=True),
                         [response.geturl.return_value])
        self.assertEqual(opener.call_args.args[0].get_method(), "HEAD")
        response.read.assert_not_called()

    def test_directory_address_change_preserves_station_and_bookmarks(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Catalog(directory)
            key = db.station("https://radio.example/original", "Saved", saved=True, directory_id=RELEASE)
            db.write("UPDATE radio_stations SET favorite=1 WHERE id=?", (-key,))
            db.write("INSERT INTO radio_bookmarks(station,title,artist,heard_at) VALUES(?,?,?,?)",
                     (-key, "Title", "Artist", 12))
            reopened = Catalog(directory)
            new_key = reopened.station("https://radio.example/current", "Different", directory_id=RELEASE,
                                       alternate="https://relay.example/current")
            self.assertEqual(new_key, key)
            self.assertEqual(reopened.station_links(key), (RELEASE, "https://relay.example/current"))
            self.assertEqual((reopened.track(key).favorite, reopened.track(key).title), (1, "Saved"))
            self.assertEqual(reopened.track(key).path, "https://radio.example/current")
            self.assertEqual(reopened.query("SELECT station,title FROM radio_bookmarks"), [(-key, "Title")])



@unittest.skipUnless(os.environ.get("STOCTAVE_TEST_HTTP") == "1", "requires a runner with localhost sockets")
class RadioTransportTests(unittest.TestCase):
    def test_loopback_mp3_and_aac_decode_and_can_stop(self):
        ffmpeg = os.environ.get("STOCTAVE_TEST_FFMPEG") or shutil.which("ffmpeg")
        self.assertTrue(ffmpeg, "FFmpeg generates local stream fixtures")
        Gst.init(None)
        self.assertTrue(AudioEngine.supports("souphttpsrc"))
        fixtures = {}
        with tempfile.TemporaryDirectory() as temp:
            for extension, codec, container, content in (("mp3", "libmp3lame", "mp3", "audio/mpeg"),
                                                          ("aac", "aac", "adts", "audio/aac")):
                path = Path(temp) / ("test." + extension)
                subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "sine=440:duration=1.2",
                                "-c:a", codec, "-f", container, str(path)], check=True)
                fixtures["/" + extension] = content, path.read_bytes()

        fixtures["/icy"] = fixtures["/plain"] = fixtures["/mp3"]
        requested = {}

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path not in fixtures:
                    self.send_error(404)
                    return
                media, data = fixtures[self.path]
                self.send_response(200)
                self.send_header("Content-Type", media)
                requested[self.path] = self.headers.get("Icy-MetaData")
                if self.path in ("/icy", "/plain") and requested[self.path] == "1":
                    self.send_header("icy-metaint", "1024")
                    tag = bytes([2]) + b"StreamTitle='Test radio';".ljust(32, b"\0")
                    data = b"".join(data[i:i+1024] + (tag if i+1024 <= len(data) else b"")
                                    for i in range(0, len(data), 1024))
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(thread.join, 3)
            try:
                for path in fixtures:
                    with self.subTest(path=path):
                        sink = Gst.ElementFactory.make("fakesink")
                        sink.set_property("signal-handoffs", True)
                        frames = []
                        sink.connect("handoff", lambda _, data, _pad: frames.append(data.get_size()))
                        engine = AudioEngine(sink)
                        try:
                            if path == "/icy":
                                self.assertTrue(engine.supports("icydemux"))
                            supports = engine.supports
                            with patch.object(engine, "supports", side_effect=lambda name:
                                              False if name == "icydemux" and path == "/plain" else supports(name)):
                                self.assertTrue(engine.load_stream(f"http://127.0.0.1:{server.server_port}{path}"))
                            end = time.monotonic() + 8
                            events = []
                            def tagged():
                                return any(kind == "radio-tags" and tags[0] == "Test radio" for kind, tags in events)

                            while time.monotonic() < end and (not frames or path == "/icy" and not tagged()):
                                events.extend(engine.poll())
                                time.sleep(.025)
                            self.assertTrue(frames, events)
                            if path == "/icy":
                                self.assertEqual(requested[path], "1")
                                self.assertTrue(tagged(), events)
                            if path == "/plain":
                                self.assertNotEqual(requested[path], "1")
                            self.assertFalse([event for event in events if event[0] in ("error", "radio-error")])
                            self.assertTrue(engine.live)
                        finally:
                            engine.close()
                        self.assertFalse(engine.live)
            finally:
                server.shutdown()


    def test_player_falls_back_after_station_returns_404(self):
        from PySide6.QtWidgets import QApplication
        from stoctave.app import Window

        app = QApplication.instance() or QApplication([])
        Gst.init(None)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "relay.mp3"
            ffmpeg = os.environ.get("STOCTAVE_TEST_FFMPEG") or shutil.which("ffmpeg")
            subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "sine=duration=4",
                            "-c:a", "libmp3lame", str(path)], check=True)
            payload = path.read_bytes()
            requests = []

            class Handler(BaseHTTPRequestHandler):
                def log_message(self, *_):
                    pass

                def do_GET(self):
                    requests.append(self.path)
                    if self.path != "/fallback":
                        self.send_error(404)
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/mpeg")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)

            with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
                proto = "http"
                if cert := os.environ.get("STOCTAVE_TEST_TLS_CERT"):
                    context = SSLContext(PROTOCOL_TLS_SERVER)
                    context.load_cert_chain(cert, os.environ["STOCTAVE_TEST_TLS_KEY"])
                    server.socket = context.wrap_socket(server.socket, server_side=True)
                    proto = "https"
                base = f"{proto}://127.0.0.1:{server.server_port}"
                db = Catalog(directory)
                station = db.station(base + "/old", "Test radio", saved=True, directory_id=RELEASE,
                                     alternate=base + "/fallback")
                Thread(target=server.serve_forever, daemon=True).start()
                sink = Gst.ElementFactory.make("fakesink")
                sink.set_property("sync", True)
                window = Window(db, AudioEngine(sink))
                try:
                    window.play_track(station)
                    deadline = time.monotonic() + 9
                    while time.monotonic() < deadline:
                        app.processEvents()
                        if window.engine.position() > 250:
                            break
                        time.sleep(.02)
                    else:
                        self.fail(f"Fallback produced no playback. Notices: {window.notice}. Requests: {requests}")
                    self.assertEqual(requests.count("/old"), 1)
                    self.assertIn("/fallback", requests)
                    self.assertTrue(window.current.live)
                    self.assertFalse(window.seekbar.isEnabled())
                finally:
                    window.quit_player()
                    app.processEvents()
                    server.shutdown()


class ProviderCooldownTests(unittest.TestCase):
    def test_musicbrainz_retries_a_short_retry_after_once(self):
        headers = Message()
        headers["Retry-After"] = "1"
        problem = HTTPError("https://musicbrainz.org/ws/2/recording", 503, "Busy", headers, io.BytesIO())
        opener = Mock(side_effect=(problem, io.BytesIO(b'{"recordings":[]}')))
        client = OnlineClient(opener)
        started = time.monotonic()
        self.assertEqual(client.data("MusicBrainz", problem.url, Event()), {"recordings": []})
        self.assertEqual(opener.call_count, 2)
        self.assertGreaterEqual(time.monotonic() - started, 1)

    def test_musicbrainz_reuses_the_server_cooldown_and_does_not_retry_early(self):
        headers = Message()
        headers["Retry-After"] = "120"
        url = "https://musicbrainz.org/ws/2/recording"
        opener = Mock(side_effect=HTTPError(url, 429, "Busy", headers, io.BytesIO()))
        client = OnlineClient(opener)
        with self.assertRaisesRegex(LookupError, "busy"):
            client.data("MusicBrainz", url, Event())
        with self.assertRaisesRegex(LookupError, "asked the player to wait"):
            client.data("MusicBrainz", url, Event())
        opener.assert_called_once()


class ProviderCompatibilityTests(unittest.TestCase):
    def test_station_page_sources_are_explicit_bounded_and_relative(self):
        from stoctave.radio import AudioLinks
        for base in ("https://radio.example/player/", "https://independent.example/player/"):
            page = AudioLinks(base)
            page.feed("""<audio><source src="stream"><source src="https://cdn.example/audio"></audio>
                <video><source src="movie"></video><a href="listen.pls">Listen</a>
                <audio src="stream"></audio><audio src="file:///private"></audio>
                <meta property="og:audio" content="https://user:pass@private.example/">
                <script>window.src='https://unexpected.example/'</script>""")
            self.assertEqual(page.links, [base + "stream", "https://cdn.example/audio", base + "listen.pls"])
            page.feed("".join(f'<audio src="{n}"></audio>' for n in range(30)))
            self.assertEqual(len(page.links), 10)

    def test_lyrics_fallback_and_cancellation(self):
        track = SimpleNamespace(title="01 Song (2024 Remaster)", artist="Artist · Guest", duration=90000, album="")
        rows = [{"trackName": "Song", "duration": 140, "plainLyrics": "Wrong version"},
                {"trackName": "Song", "duration": 90, "plainLyrics": "Best version"}]
        fake = Mock(side_effect=[[], rows])
        client = OnlineClient()
        client.data = fake
        self.assertEqual(client.lyrics(track, Event())[0][1], "Best version")
        self.assertEqual(parse_qs(urlsplit(fake.call_args.args[1]).query)["q"], ["Artist Song"])
        client.data = Mock(return_value=[{"instrumental": True}])
        self.assertIn("Instrumental", client.lyrics(track, Event())[0][0])
        client.data = Mock(return_value=[])
        self.assertEqual(client.lyrics(track, Event()), [])
        self.assertEqual(client.data.call_count, 3)
        stop = Event()
        stop.set()
        with self.assertRaisesRegex(LookupError, "canceled"):
            client.lyrics(track, stop)
        self.assertEqual(client.data.call_count, 3)

    def test_lyrics_service_busy_does_not_trigger_fuzzy_search(self):
        headers = Message()
        headers["Retry-After"] = "60"
        opener = Mock(side_effect=HTTPError("https://lrclib.net/api/search", 429, "", headers, io.BytesIO()))
        track = SimpleNamespace(title="Song", artist="Artist")
        with self.assertRaisesRegex(LookupError, "429"):
            OnlineClient(opener).lyrics(track, Event())
        opener.assert_called_once()

    def test_audius_download_action_only_opens_official_track_page(self):
        from stoctave.audius import Audius
        client = Mock()
        service = Audius(client)
        client.data.return_value = {"data": {"permalink": "/artist/example-track"}}
        self.assertEqual(service.track_page("abc", Event()), "https://audius.co/artist/example-track")
        for path in ("//example.com/file", "https://other.example/artist/track", None):
            client.data.return_value = {"data": {"permalink": path}}
            with self.assertRaises(LookupError):
                service.track_page("abc", Event())
