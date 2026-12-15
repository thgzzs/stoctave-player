"""Verify music-server references, offline restore and authenticated seekable playback."""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import tempfile
import time
import unittest
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from urllib.parse import parse_qs, urlsplit
from unittest.mock import Mock, patch

from stoctave import playback
from stoctave.library import Catalog, MusicServer, scan
from stoctave.lyrics import parse_lyrics
from stoctave.navidrome import bitrate_for, SERVER_PAGE, Subsonic, UnsupportedBrowse, server_url
from stoctave.online import LookupError
from stoctave.playback import AudioEngine, Gst, PlayQueue


SONG = {"id": "song/123", "title": "Night Drive", "artist": "Serein", "albumId": "a1",
        "coverArt": "al-a1", "album": "Dusk", "suffix": "wav", "duration": 6}
PROFILE = MusicServer("test-music", "Home server", "https://example.invalid/music", "listener")
PASSWORD = "fixture-password"


def wav_file(path):
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        audio.writeframes((b"\x01\x00\xff\xff" * 4000) * 6)


class NavidromeTests(unittest.TestCase):
    def test_lyrics_lookup_prefers_attached_and_server_lyrics_before_lrclib(self):
        from stoctave.lookup import lookup_lyrics

        host, server, online = Mock(), Mock(), Mock()
        host.server_profile.return_value = PROFILE
        track = Mock(id=5, streamed=True)
        online.lyrics.return_value = [("External", "External lyrics")]
        server.lyrics.return_value = [("Home server", "Server lyrics")]
        with patch("stoctave.server_browser.server_session", return_value=server) as connect, \
             patch("stoctave.lookup.fetch", side_effect=lambda _host, _provider, action: action(Event())), \
             patch("stoctave.lookup.choose", return_value=None) as picker:
            host.db.lyrics_for.return_value = ("Attached words", "")
            lookup_lyrics(host, online, track)
            connect.assert_not_called()
            host.db.lyrics_for.return_value = ("", "")
            lookup_lyrics(host, online, track)
            online.lyrics.assert_not_called()
            self.assertEqual(picker.call_args.args[1:], ("Choose server lyrics", ["Home server"]))
            server.lyrics.return_value = []
            lookup_lyrics(host, online, track)
            online.lyrics.assert_called_once()
            self.assertEqual(picker.call_args.args[1:], ("Choose lyrics from LRCLIB", ["External"]))

    def test_server_lyrics_preserve_millisecond_offsets_and_legacy_identity(self):
        client = Subsonic(PROFILE, PASSWORD)
        client.extensions = {"songLyrics": (1,)}
        track = Mock(remote_id="abc", artist="Artist", title="Song")
        structured = {"lyricsList": {"structuredLyrics": [{
            "displayTitle": "Song", "lang": "eng", "offset": 120, "synced": True,
            "line": [{"start": 20, "value": "First"}, {"start": 2345, "value": "Second"},
                     {"start": -1, "value": "Invalid"}],
        }]}}
        with patch.object(client, "request", return_value=structured) as request:
            [(caption, words)] = client.lyrics(track, Event())
            self.assertIn("eng", caption)
            self.assertEqual(parse_lyrics(words), [(0, "First"), (2225, "Second")])
            self.assertEqual(request.call_args.kwargs, {"id": "abc"})
        client.extensions = {"other": (1,)}
        with patch.object(client, "request", return_value={"lyrics": {
                "artist": "artist", "title": "Song", "value": "Plain lyric"}}) as request:
            [(_, words)] = client.lyrics(track, Event())
            self.assertEqual(parse_lyrics(words), [(None, "Plain lyric")])
            self.assertEqual(request.call_args.args[0], "getLyrics")
        with patch.object(client, "request", return_value={"lyrics": {
                "artist": "Another artist", "title": "Song", "value": "Conflicting match"}}):
            self.assertEqual(client.lyrics(track, Event()), [])

    def test_album_views_page_server_results_and_pass_genre_names(self):
        genres = [{"value": f"Genre {index:02d}"} for index in range(SERVER_PAGE + 2)]
        genres.insert(2, {"value": ""})
        answers = iter([{"albumList2": {"album": [{"id": "a1"}]}}] * 3 +
                       [{"genres": {"genre": genres}}, {"albumList2": {"album": [{"id": "a2"}]}}])
        addresses = []

        def open_url(request, **_options):
            addresses.append(urlsplit(request.full_url))
            return io.BytesIO(json.dumps({"subsonic-response": {"status": "ok", **next(answers)}}).encode())

        stop, client = Event(), Subsonic(PROFILE, PASSWORD, open_url)
        for view in ("Recently added", "Most played", "Favorite albums"):
            self.assertEqual(client.browse(stop, view, SERVER_PAGE), [{"id": "a1"}])
        self.assertEqual(client.browse(stop, "Genres", SERVER_PAGE),
                         [{"id": name, "name": name} for name in ("Genre 40", "Genre 41")])
        self.assertEqual(client.browse(stop, "Genre", key="Rock & Roll"), [{"id": "a2"}])
        queries = [parse_qs(address.query) for address in addresses]
        self.assertEqual([query["type"][0] for query in queries[:3]], ["newest", "frequent", "starred"])
        self.assertTrue(all(query["size"] == [str(SERVER_PAGE + 1)] and query["offset"] == [str(SERVER_PAGE)]
                            for query in queries[:3]))
        self.assertTrue(addresses[3].path.endswith("/getGenres.view"))
        self.assertEqual(queries[4]["genre"], ["Rock & Roll"])

    def test_unsupported_browse_view_is_disabled_per_profile(self):
        opener = Mock(side_effect=lambda *_a, **_kw: io.BytesIO(b'{"subsonic-response": '
                      b'{"status": "failed", "error": {"code": 0, "message": "not implemented"}}}'))
        client = Subsonic(PROFILE, PASSWORD, opener)
        for _ in range(2):
            with self.assertRaisesRegex(UnsupportedBrowse, "unavailable"):
                client.browse(Event(), "Genres")
        opener.assert_called_once()
        self.assertEqual(client.unavailable_views, {"Genres"})
        self.assertFalse(Subsonic(PROFILE, PASSWORD).unavailable_views)

    def test_negotiates_declared_version_and_probes_extensions_without_credentials(self):
        calls = []

        def respond(request, **_):
            url = urlsplit(request.full_url)
            fields = parse_qs(url.query)
            calls.append((url.path, fields))
            if fields["v"] == ["1.16.1"]:
                payload = {"status": "failed", "version": "1.13.0", "error": {"code": 30}}
            elif url.path.endswith("getOpenSubsonicExtensions.view"):
                self.assertFalse({"u", "t", "s"} & fields.keys())
                payload = {"status": "ok", "openSubsonicExtensions": [{"name": "transcodeOffset", "versions": [1]}]}
            else:
                payload = {"status": "ok"}
            return io.BytesIO(json.dumps({"subsonic-response": payload}).encode())

        client = Subsonic(PROFILE, PASSWORD, respond)
        self.assertEqual(client.probe(Event(), extensions=True), {"transcodeOffset": (1,)})
        self.assertEqual([fields["v"][0] for _, fields in calls], ["1.16.1", "1.13.0", "1.13.0"])
        self.assertEqual(parse_qs(urlsplit(client.stream("track")).query)["v"], ["1.13.0"])
        client.probe(Event())
        self.assertEqual(len(calls), 3)

    def test_legacy_extension_probe_and_too_old_client_errors(self):
        def reply(code=None):
            return io.BytesIO(json.dumps({"subsonic-response": {"status": "failed" if code else "ok",
                                                                  "error": {"code": code}}}).encode())

        legacy = Subsonic(PROFILE, PASSWORD, Mock(side_effect=(reply(), reply(70))))
        self.assertEqual(legacy.probe(Event(), extensions=True), {})
        self.assertTrue(legacy.ready)
        strict = Subsonic(PROFILE, PASSWORD, Mock(return_value=reply(20)))
        with self.assertRaisesRegex(LookupError, "requires a newer Subsonic API"):
            strict.probe(Event())
        self.assertEqual(strict.opener.call_count, 1)

    def test_stream_uses_fresh_tokens_and_stable_id(self):
        client = Subsonic(PROFILE, PASSWORD)
        first, second = map(urlsplit, (client.stream(SONG["id"]), client.stream(SONG["id"])))
        self.assertEqual(first.path, "/music/rest/stream.view")
        one, two = [parse_qs(url.query) for url in (first, second)]
        self.assertNotEqual(one["s"], two["s"])
        self.assertNotEqual(one["t"], two["t"])
        self.assertEqual(one["id"], [SONG["id"]])
        self.assertEqual(one["format"], ["raw"])
        self.assertNotIn("maxBitRate", one)
        capped = parse_qs(urlsplit(client.stream(SONG["id"], 128)).query)
        self.assertEqual((capped["format"], capped["maxBitRate"]), (["mp3"], ["128"]))
        with tempfile.TemporaryDirectory() as root:
            db = Catalog(root)
            db.configure("stream_kbps:" + PROFILE.id, 128)
            self.assertEqual(bitrate_for(Catalog(root), PROFILE.id), 128)
            self.assertEqual(bitrate_for(db, "other"), 0)
            db.configure("stream_kbps:" + PROFILE.id, "invalid")
            self.assertEqual(bitrate_for(db, PROFILE.id), 0)
        self.assertEqual(one["t"], [hashlib.md5((PASSWORD + one["s"][0]).encode()).hexdigest()])
        self.assertNotIn(PASSWORD, first.geturl())
        for invalid in ("file:///tmp/server", "https://u:p@example.invalid", "https://example.invalid/?token=s"):
            with self.assertRaises(LookupError):
                server_url(invalid)
        self.assertEqual(server_url(" https://music.example.org/navidrome/ "), "https://music.example.org/navidrome")

    def test_browse_paginates_and_errors_never_include_authentication(self):
        payload = {"subsonic-response": {"status": "ok", "searchResult3": {"song": [SONG]}}}
        opener = Mock(side_effect=lambda *_args, **_kw: io.BytesIO(json.dumps(payload).encode()))
        client = Subsonic(PROFILE, PASSWORD, opener)
        self.assertEqual(client.browse(Event(), "Search", SERVER_PAGE, query="Drive & dusk"), [SONG])
        sent = urlsplit(opener.call_args.args[0].full_url)
        query = parse_qs(sent.query)
        self.assertEqual(sent.path, "/music/rest/search3.view")
        self.assertEqual(query["query"], ["Drive & dusk"])
        self.assertEqual(query["songOffset"], [str(SERVER_PAGE)])
        self.assertEqual(query["songCount"], [str(SERVER_PAGE + 1)])
        canceled = Event()
        canceled.set()
        with self.assertRaisesRegex(LookupError, "canceled"):
            client.browse(canceled, "Albums")
        self.assertEqual(opener.call_count, 1)
        payload["subsonic-response"] = {"status": "failed", "error": {"code": 40, "message": sent.query}}
        with self.assertRaisesRegex(LookupError, "^The music server rejected"):
            client.request("ping", Event())

    def test_saved_mixed_playlist_survives_restore_and_duplicate_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = Catalog(root / "catalog")
            track = db.save_music_server(PROFILE)
            local = root / "local.wav"
            wav_file(local)
            scan(db, [local], playback, lambda *_: None, lambda: False)
            local_id = db.tracks()[0].id
            remote = db.server_tracks(track, [SONG])[0]
            other = db.save_music_server(MusicServer("another", "Other server", PROFILE.url, "other"))
            other_remote = db.server_tracks(other, [SONG])[0]
            self.assertNotEqual(other_remote.id, remote.id)
            db.write("UPDATE tracks SET favorite=1 WHERE id=?", (remote.id,))
            updated = db.server_tracks(track, [SONG | {"title": "Night Drive (2026)"}])[0]
            self.assertEqual((updated.id, updated.favorite), (remote.id, 1))
            self.assertEqual(updated.server_name, PROFILE.name)
            self.assertNotIn(PROFILE.url, updated.path)
            playlist = db.write("INSERT INTO playlists(name) VALUES(?)", ("Mixed",))
            sequence = [local_id, remote.id, local_id, remote.id]
            db.playlist_add(playlist, sequence)
            queue = PlayQueue()
            queue.start(sequence, 1)
            db.configure("session", queue.dump())
            db.verify_files(lambda: False)
            reopened = Catalog(root / "catalog")
            self.assertEqual(reopened.music_servers(), [PROFILE, other])
            self.assertEqual(reopened.tracks(playlist=playlist, ids=True), sequence)
            self.assertEqual(PlayQueue(reopened.setting("session")).upcoming, sequence[2:])
            self.assertEqual(reopened.tracks(view="Favorites", ids=True), [remote.id])
            self.assertEqual(reopened.tracks(search="Night Drive", ids=True), [])
            self.assertEqual(reopened.tracks(view="Missing", ids=True), [])
            self.assertEqual(reopened.track(remote.id).missing, 0)
            restored = root / "restored"
            restored.mkdir()
            snapshot = restored / "library.sqlite3"
            db.export(snapshot)
            self.assertNotIn(PASSWORD.encode(), snapshot.read_bytes())
            self.assertEqual(Catalog(restored).tracks(playlist=playlist, ids=True), sequence)

    def test_status_preserves_next_local_track_when_password_unavailable(self):
        from PySide6.QtWidgets import QApplication
        from stoctave.app import Window

        application = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = Catalog(root)
            wav_file(local := root / "local.wav")
            scan(db, [local], playback, lambda *_: None, lambda: False)
            local_id = db.tracks()[0].id
            db.save_music_server(PROFILE)
            remote = db.server_tracks(PROFILE, [SONG])[0]
            queue = PlayQueue()
            queue.start([remote.id, local_id])
            db.configure("session", queue.dump())
            db.configure("play_offset", 1800)
            db.configure("preferences", {"waveform": False})
            Gst.init(None)
            window = Window(db, AudioEngine(Gst.ElementFactory.make("fakesink")))
            try:
                self.assertEqual(window.current.id, remote.id)
                self.assertEqual(window.position, 1800)
                self.assertFalse(window.is_playing)
                self.assertFalse(window.engine.remote)
                self.assertFalse(window.seekbar.isEnabled())
                with patch.object(window.engine, "supports", return_value=True), patch(
                        "stoctave.server_credentials.password_for", return_value=None) as credential:
                    window.toggle_play()
                    deadline = time.monotonic() + 3
                    while window.is_playing and time.monotonic() < deadline:
                        application.processEvents()
                        time.sleep(.01)
                    credential.assert_called_once_with(PROFILE)
                self.assertFalse(window.is_playing)
                self.assertIn("Sign in", window.notice)
                self.assertEqual(window.queue.upcoming, [local_id])
                window.next()
                self.assertEqual(window.current.id, local_id)
                self.assertTrue(window.is_playing)
            finally:
                window.quit_player()
                application.processEvents()

    def test_offline_launch_slow_server_and_late_failure_preserve_local_playback(self):
        from PySide6.QtWidgets import QApplication
        from stoctave.app import Window

        app = QApplication.instance() or QApplication([])
        Gst.init(None)
        with tempfile.TemporaryDirectory() as directory:
            db = Catalog(directory)
            wav_file(sample := Path(directory) / "local.wav")
            scan(db, [sample], playback, lambda *_: None, lambda: False)
            local = db.tracks()[0]
            db.save_music_server(PROFILE)
            remote, = db.server_tracks(PROFILE, [SONG])
            order = [remote.id, local.id, remote.id]
            playlist = db.write("INSERT INTO playlists(name) VALUES('Mixed')")
            db.playlist_add(playlist, order)
            queue = PlayQueue()
            queue.start(order)
            db.configure("session", queue.dump())
            db.configure("preferences", {"reduce_motion": True, "waveform": False})
            started, release, finished = Event(), Event(), Event()

            def slow(*args, **kwargs):
                started.set()
                release.wait(4)
                finished.set()
                raise TimeoutError("private network detail")

            sink = Gst.ElementFactory.make("fakesink")
            sink.set_property("sync", True)
            with patch("socket.create_connection", side_effect=AssertionError("offline")) as network:
                window = Window(db, AudioEngine(sink))
                try:
                    window.show()
                    window.navigate("Playlist", playlist)
                    window.enqueue([remote.id])
                    app.processEvents()
                    network.assert_not_called()
                    self.assertFalse(window.is_playing)
                    window.server_passwords[PROFILE] = PASSWORD
                    window.server_clients[PROFILE] = Subsonic(PROFILE, PASSWORD, slow)
                    window.toggle_play()
                    self.assertTrue(started.wait(2))
                    window.next()
                    self.assertEqual(window.current.id, local.id)
                    release.set()
                    self.assertTrue(finished.wait(2))
                    deadline = time.monotonic() + 4
                    while window.position < 250 and time.monotonic() < deadline:
                        app.processEvents()
                        time.sleep(.02)
                    self.assertGreaterEqual(window.position, 250)
                    self.assertTrue(window.is_playing)
                    self.assertNotIn("private", window.notice)
                    self.assertEqual(db.tracks(playlist=playlist, ids=True), order)
                finally:
                    release.set()
                    window.quit_player()
                    app.processEvents()

    def test_browser_can_browse_and_queue_a_server_track(self):
        from PySide6.QtWidgets import QApplication, QListWidget, QPushButton
        from stoctave.app import Window
        from stoctave.server_browser import ServerBrowser

        application = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = Catalog(root)
            wav_file(local := root / "local.wav")
            scan(db, [local], playback, lambda *_: None, lambda: False)
            db.configure("session", {"current": db.tracks()[0].id})
            db.configure("preferences", {"waveform": False})
            db.save_music_server(PROFILE)
            responses = {
                "/music/rest/getAlbumList2.view": {"albumList2": {"album": [{"id": "a1", "name": "Dusk"}]}},
                "/music/rest/getAlbum.view": {"album": {"id": "a1", "song": [SONG]}},
            }

            def open_response(request, **_options):
                payload = responses[urlsplit(request.full_url).path]
                return io.BytesIO(json.dumps({"subsonic-response": {"status": "ok", **payload}}).encode())

            Gst.init(None)
            window = Window(db, AudioEngine(Gst.ElementFactory.make("fakesink")))
            browser = ServerBrowser(window, Subsonic(PROFILE, PASSWORD, open_response), "")
            try:
                browser.show()
                application.processEvents()
                listing = browser.findChild(QListWidget)
                self.assertEqual(listing.currentItem().text(), "Dusk")
                listing.itemActivated.emit(listing.currentItem())
                add = next(button for button in browser.findChildren(QPushButton) if button.text() == "Add to queue")
                add.click()
                [key] = window.queue.upcoming
                self.assertEqual(db.track(key).remote_id, SONG["id"])
            finally:
                browser.close()
                window.quit_player()
                application.processEvents()

    @unittest.skipUnless(os.environ.get("STOCTAVE_TEST_HTTP"), "set STOCTAVE_TEST_HTTP on a native runner")
    def test_authenticated_http_wav_seek_and_failure(self):
        Gst.init(None)
        self.assertTrue(AudioEngine.supports("souphttpsrc"))
        with tempfile.TemporaryDirectory() as directory:
            wav_file(sample := Path(directory) / "sample.wav")
            original = sample.read_bytes()
            mp3 = sample.with_suffix(".mp3")
            subprocess.run([os.environ.get("STOCTAVE_TEST_FFMPEG", "ffmpeg"), "-v", "error", "-i", str(sample),
                            "-ar", "44100", "-c:a", "libmp3lame", "-b:a", "128k", str(mp3)], check=True)
            transcoded = mp3.read_bytes()
            requests = []

            class Fixture(BaseHTTPRequestHandler):
                def log_message(self, *_args):
                    pass

                def do_GET(self):
                    args = parse_qs(urlsplit(self.path).query)
                    expected = hashlib.md5((PASSWORD + args.get("s", [""])[0]).encode()).hexdigest()
                    if args.get("id") != [SONG["id"]] or args.get("t") != [expected]:
                        self.send_error(403)
                        return
                    capped = args.get("maxBitRate") == ["128"] and args.get("format") == ["mp3"]
                    pcm = transcoded if capped else original
                    match = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
                    start, end = (int(match[1]), int(match[2] or len(pcm) - 1)) if match else (0, len(pcm) - 1)
                    requests.append((start, args["s"][0]))
                    self.send_response(206 if match else 200)
                    self.send_header("Content-Type", "audio/mpeg" if capped else "audio/wav")
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(end - start + 1))
                    if match:
                        self.send_header("Content-Range", f"bytes {start}-{end}/{len(pcm)}")
                    self.end_headers()
                    try:
                        self.wfile.write(pcm[start:end + 1])
                    except (ConnectionError, OSError):
                        pass

            with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                profile = MusicServer("loopback", "Loopback", f"http://127.0.0.1:{server.server_port}", "listener")
                client = Subsonic(profile, PASSWORD)
                sink = Gst.ElementFactory.make("fakesink")
                sink.set_property("sync", True)
                engine = AudioEngine(sink)
                try:
                    engine.configure_dsp(meter=True)
                    engine.meter_messages(True)
                    self.assertTrue(engine.load_network(client.stream(SONG["id"]), offset=2000))
                    self.wait_audio(engine, lambda: engine.remote_ready and engine.position() >= 2000)
                    self.assertTrue(engine.remote_seekable)
                    self.assertTrue(engine.seek(4400))
                    waveform = []
                    self.wait_audio(engine, lambda: engine.position() >= 4400 and any(
                        stamp >= 4400 for stamp, level in waveform), waveform=waveform)
                    self.assertTrue(any(start > 0 for start, _salt in requests), requests)
                    self.assertTrue(engine.load_network(client.stream(SONG["id"], 128)))
                    self.assertFalse(engine.remote_seekable)
                    self.wait_audio(engine, lambda: engine.remote_ready and engine.position() > 150)
                    self.assertTrue(engine.remote_seekable)
                    self.assertTrue(engine.seek(2000))
                    self.wait_audio(engine, lambda: engine.position() >= 2000)
                    self.assertTrue(engine.load_network(client.stream("unavailable")))
                    error = self.wait_audio(engine, lambda: False, expect_error=True)
                    self.assertIn("Retry", error)
                    self.assertNotIn(profile.url, error)
                    self.assertNotIn(PASSWORD, error)
                    salt = requests[0][1]
                    self.assertTrue(engine.load_network(client.stream(SONG["id"])))
                    self.wait_audio(engine, lambda: engine.remote_ready)
                    self.assertNotEqual(requests[-1][1], salt)
                    self.assertTrue(engine.load(sample))
                    self.assertFalse(engine.remote or engine.remote_seekable or engine.remote_bitrate)
                    self.wait_audio(engine, lambda: engine.position() > 200)
                finally:
                    engine.close()
                    server.shutdown()
                    thread.join(timeout=3)

    def wait_audio(self, engine, ready, *, expect_error=False, waveform=None):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            for event, message in engine.poll():
                if waveform is not None and event == "stream-peak":
                    waveform.append(message)
                if event == "error":
                    if expect_error:
                        return message
                    self.fail(message)
            if ready():
                return None
            time.sleep(.02)
        self.fail("The network playback operation timed out.")
