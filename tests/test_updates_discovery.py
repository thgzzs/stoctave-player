"""Check verified update staging and local persistence of public catalog references."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

from stoctave.audius import Audius, PROFILE
from stoctave.library import Catalog
from stoctave.online import LookupError, OnlineClient
from stoctave.updates import INSTALL_SCRIPT, Release, published_releases, stage_update, version_key


ASSET = "https://github.com/thgzzs/stoctave-player/releases/download/v0.7.1/Stoctave-0.7.1-Windows-x64-portable.zip"


def response(data):
    return Mock(side_effect=lambda *_a, **_kw: io.BytesIO(data))


class UpdatesDiscoveryTests(unittest.TestCase):
    def test_github_release_check_ignores_prereleases_and_validates_asset(self):
        listing = [
            {"tag_name": "v10.0.0", "prerelease": True},
            {"tag_name": "v0.11.0", "draft": True},
            {"tag_name": "v0.7.1", "body": "Details", "assets": [
                {"name": "Stoctave-0.7.1-Windows-x64-portable.zip", "browser_download_url": ASSET, "digest": "sha256:" + "a" * 64},
            ]},
            {"tag_name": "v0.5.0", "body": "Initial release"},
        ]
        latest, older = published_releases(Event(), response(json.dumps(listing).encode()))
        self.assertEqual((latest.version, latest.asset, latest.digest), ("0.7.1", ASSET, "a" * 64))
        self.assertEqual(older.asset, "")
        self.assertGreater(version_key("0.11.0"), version_key("0.7.1"))

    def test_update_verifies_digest_and_rejects_archive_traversal(self):
        def archive(extra=None):
            data = io.BytesIO()
            with ZipFile(data, "w") as bundle:
                bundle.writestr("Stoctave/Stoctave.exe", b"fixture executable")
                bundle.writestr("Stoctave/runtime/bin/pythonw.exe", b"fixture runtime")
                if extra:
                    bundle.writestr(extra, "invalid file")
            return data.getvalue()

        with tempfile.TemporaryDirectory() as temp:
            parent = Path(temp)
            root = parent / "Stoctave"
            root.mkdir()
            existing = root / "Stoctave.exe"
            existing.write_bytes(b"installed")
            valid = archive()
            invalid = archive("Stoctave/../outside.txt")
            for payload, expected_error, digest in (
                    (invalid, "unsafe file path", hashlib.sha256(invalid).hexdigest()),
                    (valid, "SHA-256", "a" * 64)):
                with self.assertRaisesRegex(LookupError, expected_error):
                    stage_update(Release("0.7.1", "", ASSET, digest), root, Event(), response(payload))
                self.assertEqual([path.name for path in parent.iterdir()], [root.name])
            staged = stage_update(Release("0.7.1", "", ASSET, hashlib.sha256(valid).hexdigest()),
                                  root, Event(), response(valid))
            self.assertEqual(existing.read_bytes(), b"installed")
            self.assertTrue((staged / "Stoctave/runtime/bin/pythonw.exe").exists())

    def test_rebrand_updater_can_find_the_original_release_under_the_new_repository(self):
        older = "https://github.com/thgzzs/stoctave-player/releases/download/v0.6.1/Sonora-0.6.1-Windows-x64.zip"
        listing = [{"tag_name": "v0.6.1", "assets": [
            {"name": "Sonora-0.6.1-Windows-x64.zip", "browser_download_url": older, "digest": "sha256:" + "b" * 64}]}]
        release, = published_releases(Event(), response(json.dumps(listing).encode()))
        self.assertEqual(release.asset, older)

    @unittest.skipUnless(sys.platform == "win32", "requires Windows PowerShell")
    def test_windows_installer_replaces_managed_files_and_keeps_user_files(self):
        system = Path(os.environ["SystemRoot"]) / "System32"
        shell = system / "WindowsPowerShell/v1.0/powershell.exe"
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root, stage, data = (parent / "current", parent / "staging", parent / "profile")
            (root / "runtime").mkdir(parents=True)
            (stage / "Stoctave" / "runtime").mkdir(parents=True)
            data.mkdir()
            (root / "Stoctave.exe").write_bytes(b"old launcher")
            (root / "runtime" / "old.txt").touch()
            (root / "custom.txt").write_bytes(b"user file")
            (root / "third-party-packages.txt").write_bytes(b"old notices")
            (stage / "Stoctave" / "runtime" / "new.txt").touch()
            (stage / "Stoctave" / "third-party-packages.txt").write_bytes(b"new notices")
            (stage / "Stoctave" / "LICENSE").write_bytes(b"new license")
            shutil.copyfile(system / "where.exe", stage / "Stoctave" / "Stoctave.exe")
            # Wait for the relaunched fixture before the Windows temporary directory is removed.
            script = INSTALL_SCRIPT.replace("Start-Process -FilePath", "Start-Process -Wait -FilePath")
            command = base64.b64encode(script.encode("utf-16le")).decode("ascii")
            environment = os.environ | {
                "STOCTAVE_UPDATE_ROOT": str(root), "STOCTAVE_UPDATE_STAGE": str(stage),
                "STOCTAVE_UPDATE_DATA": str(data), "STOCTAVE_LAUNCHER_PID": "2147483647",
            }
            subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
                           check=True, capture_output=True, env=environment, timeout=20)
            self.assertTrue((root / "runtime" / "new.txt").exists())
            self.assertFalse((root / "runtime" / "old.txt").exists())
            self.assertEqual((root / "custom.txt").read_bytes(), b"user file")
            self.assertEqual((root / "third-party-packages.txt").read_bytes(), b"new notices")
            self.assertEqual((root / "LICENSE").read_bytes(), b"new license")
            self.assertIn("update installed", (data / "update-result.txt").read_text(encoding="utf-8-sig"))

    def test_audius_pagination_skips_gated_tracks_and_keeps_local_references(self):
        song = {"id": "abcd1", "title": "Far Shore", "duration": 130, "is_streamable": True,
                "user": {"name": "Abvale"}}
        opener = response(json.dumps({"data": [song, song | {"is_stream_gated": True}]}).encode())
        audius = Audius(OnlineClient(opener))
        eligible, gated = audius.browse(Event(), "Search", 40, query="Far shore")
        self.assertIsNone(gated)
        query = parse_qs(urlsplit(opener.call_args.args[0].full_url).query)
        self.assertEqual((query["query"], query["offset"]), (["Far shore"], ["40"]))
        with tempfile.TemporaryDirectory() as temp:
            db = Catalog(temp)
            db.save_music_server(PROFILE)
            first = db.server_tracks(PROFILE, [eligible])[0]
            playlist = db.write("INSERT INTO playlists(name) VALUES ('Discovery')")
            db.playlist_add(playlist, [first.id, first.id])
            reopened = Catalog(temp)
            self.assertEqual(reopened.music_servers(), [])
            tracks = reopened.tracks(playlist=playlist)
            self.assertEqual([track.remote_id for track in tracks], ["abcd1", "abcd1"])
            self.assertEqual(tracks[0].server_name, "Audius")
            self.assertEqual((tracks[0].title, tracks[0].artist), ("Far Shore", "Abvale"))


    def test_search_button_and_return_submit_audius_queries(self):
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtWidgets import QApplication
        from stoctave.app import Window
        from stoctave.playback import AudioEngine, Gst
        from stoctave.server_browser import ServerBrowser

        app = QApplication.instance() or QApplication([])
        opener = response(json.dumps({"data": [
            {"id": "test123", "title": "Chill skies", "user": {"name": "Test Artist"}},
        ]}).encode())
        Gst.init(None)
        with tempfile.TemporaryDirectory() as directory:
            window = Window(Catalog(directory), AudioEngine(Gst.ElementFactory.make("fakesink")))
            window.db.save_music_server(PROFILE)
            client = Audius(OnlineClient(opener))
            browser = ServerBrowser(window, client, "", discovery=True)
            try:
                browser.show()
                app.processEvents()
                opener.assert_not_called()
                with patch.object(client, "browse", side_effect=LookupError("The music server did not respond in time.")):
                    browser.query.setText("chill")
                    browser.search_button.click()
                self.assertTrue(browser.retry.isVisible())
                browser.query.setText("edited")
                browser.retry.click()
                self.assertFalse(browser.retry.isVisible())
                self.assertEqual(browser.query.text(), "chill")
                self.assertIn("query=chill", opener.call_args.args[0].full_url)
                self.assertTrue(browser.isVisible())
                browser.query.setFocus()
                browser.query.setText("test artist")
                client.client.not_before.clear()
                app.sendEvent(browser.query, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return,
                                                      Qt.KeyboardModifier.NoModifier))
                self.assertIn("query=test+artist", opener.call_args.args[0].full_url)
                self.assertTrue(browser.isVisible())
                found = window.db.query("SELECT title FROM tracks WHERE server_id=?", (PROFILE.id,))
                self.assertEqual(found, [("Chill skies",)])
            finally:
                browser.close()
                window.quit_player()
                app.processEvents()

    def test_explore_keeps_radio_and_audius_in_the_main_window(self):
        from time import monotonic, sleep
        from PySide6.QtWidgets import QApplication, QPushButton
        from stoctave.app import Window
        from stoctave.playback import AudioEngine, Gst

        app = QApplication.instance() or QApplication([])
        Gst.init(None)
        with tempfile.TemporaryDirectory() as directory:
            db = Catalog(directory)
            db.configure("preferences", {"scale": 155, "reduce_motion": True})
            station = db.station("https://radio.example/live", "My station", saved=True)
            window = Window(db, AudioEngine(Gst.ElementFactory.make("fakesink")))
            try:
                window.resize(490, 650)
                window.show()
                window.navigate("Explore")
                explore = window.explore_page
                self.assertTrue(explore.isVisible())
                audio = explore.pages["Discover"]
                audio.client.client.open_url = response(json.dumps({"data": [
                    {"id": "example", "title": "First result", "user": {"name": "Artist"}}
                ]}).encode())
                window.search.setText("first")
                self.assertTrue(window.online_search.isVisible())
                window.online_search.click()
                deadline = monotonic() + 3
                while audio.loading and monotonic() < deadline:
                    app.processEvents()
                    sleep(.015)
                self.assertFalse(audio.loading)
                self.assertEqual(audio.tracks[0].title, "First result")
                self.assertIs(audio.window(), window)
                self.assertFalse(window.online_search.isVisible())
                song = audio.tracks[0].id
                window.show_inspector("Queue")
                with patch.object(window, "start_server_track") as start:
                    for name in ("Add to queue", "Play next"):
                        next(control for control in audio.findChildren(QPushButton) if control.text() == name).click()
                    self.assertEqual(window.queue.upcoming, [song, song])
                    self.assertEqual(db.setting("session")["upcoming"], [song, song])
                    self.assertIsNone(window.current)
                    start.assert_not_called()
                    window.toggle_play()
                    start.assert_called_once()
                    self.assertEqual(window.current.id, song)
                explore.tabs["Radio"].click()
                radio = explore.pages["Radio"]
                self.assertEqual([track.id for track in radio.tracks], [station])
                self.assertNotIn("Add to queue", [control.text() for control in radio.findChildren(QPushButton)])
                window.enqueue([station])
                window.insert_in_queue([station], 0)
                self.assertEqual(window.queue.upcoming, [song])
                db.rate(station, 4)
                playlist = db.write("INSERT INTO playlists(name) VALUES ('Mixed')")
                db.playlist_add(playlist, [audio.tracks[0].id, station, station])
                self.assertEqual(db.tracks(playlist=playlist, search="rating:4", ids=True), [station, station])
                window.navigate("Playlist", playlist)
                self.assertEqual(window.active_table.model().rowCount(), 3)
                window.navigate("Explore")
                self.assertIs(window.explore_page, explore)
                self.assertEqual(explore.deck.currentWidget(), radio)
                self.assertEqual(radio.tracks[0].rating, 4)
                window.resize(455, 380)
                app.processEvents()
                self.assertGreater(explore.verticalScrollBar().maximum(), 0)
                self.assertGreater(radio.listing.height(), radio.listing.horizontalHeader().height())
            finally:
                window.quit_player()
                app.processEvents()
