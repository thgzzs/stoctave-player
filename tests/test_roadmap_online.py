"""Issue #11 tests for optional enrichment, history and format interchange."""
import io
import json
import tempfile
import unittest
from http.client import RemoteDisconnected
from pathlib import Path
from socket import gaierror
from threading import Event
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from unittest.mock import Mock, patch

from stoctave import discovery_extras, fingerprint, server_playlists, station_list
from stoctave.library import Catalog, MusicServer
from stoctave.listenbrainz import ElapsedListen, ListenBrainz, Rejected, deliver, queue_listen
from stoctave.navidrome import Subsonic
from stoctave.online import LookupError, OnlineClient

RECORDING = "12169e15-ee17-4e29-98d9-099fd7a629e7"
RELEASE = "c93e17e6-8e4d-47c1-9b94-0eaaa87e4631"
STATION = "9f6a442e-6372-49b0-9d45-892c57fa0602"
PROFILE = MusicServer("source", "Home server", "https://music.example", "listener")


class RoadmapOnlineTests(unittest.TestCase):
    def test_acoustid_post_omits_path_and_reuses_musicbrainz_release_preview(self):
        answers = [
            {"status": "ok", "results": [{"score": .98, "recordings": [{"id": RECORDING, "title": "Song"}]}]},
            {"id": RECORDING, "title": "Song", "length": 72000,
             "releases": [{"id": RELEASE, "title": "Album"}]},
        ]
        opener = Mock(side_effect=[io.BytesIO(json.dumps(reply).encode()) for reply in answers])
        client = OnlineClient(opener)
        progress = Event()
        with patch.object(fingerprint, "calculate", return_value=(72, "AQADtFKe4L38LHY76OX")):
            self.assertEqual(fingerprint.matches(client, "fpcalc", "/music/private.wav", "private-key", progress)[0][0],
                             RECORDING)
        request = opener.call_args.args[0]
        self.assertNotIn("private-key", request.full_url)
        self.assertNotIn(b"private.wav", request.data)
        self.assertEqual(parse_qs(request.data.decode())["duration"], ["72"])
        self.assertFalse(client.cache)
        track = Mock(album="Album", duration=72000)
        [(release, _, fields)] = client.recording_releases(RECORDING, track, progress)
        self.assertEqual((release, fields["recording_id"]), (RELEASE, RECORDING))
        self.assertEqual(urlsplit(opener.call_args.args[0].full_url).path, "/ws/2/recording/" + RECORDING)

    def test_acoustid_personal_key_is_single_use_and_body_only(self):
        opener = Mock(return_value=io.BytesIO(b'{"status":"error","error":{"code":21}}'))
        client = OnlineClient(opener)
        with patch.object(fingerprint, "calculate", return_value=(72, "AQADtFKe4L38LHY76OX")):
            with self.assertRaisesRegex(ValueError, "requires a user key"):
                fingerprint.matches(client, "fpcalc", "file.wav", "app-secret", Event(), user_key="personal-secret")
        request = opener.call_args.args[0]
        self.assertEqual(parse_qs(request.data.decode())["user"], ["personal-secret"])
        self.assertNotIn("secret", request.full_url)
        self.assertFalse(client.cache)

    def test_station_list_round_trip_retains_existing_identity_and_omits_private_urls(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            first, second = Catalog(path / "first"), Catalog(path / "second")
            export = path / "stations.json"
            first.station("https://radio.example/changed?token=private", "Directory", saved=True, directory_id=STATION)
            first.station("https://radio.example/manual", "Direct", saved=True)
            first.station("https://radio.example/private?key=secret", "Private", saved=True)
            existing = second.station("https://radio.example/old", "My name", directory_id=STATION)
            self.assertEqual(station_list.export_stations(first, export, lambda: False), (2, 1))
            self.assertNotIn("secret", export.read_text())
            self.assertNotIn("token=private", export.read_text())
            found = station_list.read_stations(export)
            self.assertEqual(station_list.import_stations(second, found, lambda: False), 2)
            self.assertIn(existing, [track.id for track in second.stations()])
            self.assertEqual(second.track(existing).title, "My name")
            self.assertIsNone(station_list.import_stations(second, found, lambda: True))
            self.assertEqual(len(second.stations()), 2)

    def test_listen_boundary_skips_jumps_and_preserves_original_start(self):
        listen = ElapsedListen()
        for idx, position in enumerate((0, 250, 500, 30_000, 30_250, 30_500)):
            self.assertEqual(listen.advance(position, (idx + 1) / 4, 100_000 + idx * 250, 2000), idx == 5)
        self.assertEqual((listen.started_at_ms, listen.heard), (100_000, 1000))

    def test_pending_listens_survive_offline_and_never_cross_accounts(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Catalog(directory)
            db.save_music_server(PROFILE)
            track, = db.server_tracks(PROFILE, [{"id": "external-id", "title": "Song", "artist": "Artist", "duration": 80}])
            db.apply_online_details([track], recording=RECORDING)
            event = db.mark_played(track.id)
            queue_listen(db, "primary", event, track, 1_000_543)
            queue_listen(db, "primary", event, track, 1_000_543)
            db = Catalog(directory)
            client = Mock()
            stop = Event()
            clock = Mock(return_value=1500)
            self.assertEqual(deliver(db, "different", "mock-token", client, stop, clock=clock), "")
            client.submit.assert_not_called()
            client.submit.side_effect = Rejected("rate limit", status=429, delay=90)
            self.assertEqual(deliver(db, "primary", "mock-token", client, stop, clock=clock), "retry")
            payload = client.submit.call_args.args[1]
            self.assertEqual(payload["listened_at"], 1000)
            self.assertEqual(payload["track_metadata"]["additional_info"]["recording_mbid"], RECORDING)
            self.assertNotIn("external-id", json.dumps(payload))
            self.assertNotIn("music.example", json.dumps(payload))
            client.submit.reset_mock(side_effect=True)
            clock.return_value = 1589
            self.assertEqual(deliver(db, "primary", "mock-token", client, stop, clock=clock), "")
            clock.return_value = 1590
            self.assertEqual(deliver(db, "primary", "mock-token", client, stop, clock=clock), "sent")
            self.assertEqual(client.submit.call_args.args[1], payload)
            self.assertFalse(db.query("SELECT event FROM listenbrainz_pending"))
            queue_listen(db, "primary", event, track, 1_000_543)
            db.remove_history_events([event])
            self.assertFalse(db.query("SELECT event FROM listenbrainz_pending"))
            self.assertFalse(db.history_events())

    def test_saved_listen_is_filtered_again_before_delivery(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Catalog(directory)
            db.save_music_server(PROFILE)
            track, = db.server_tracks(PROFILE, [{"id": "test", "title": "Song", "artist": "Artist", "duration": 60}])
            event = db.mark_played(track.id)
            queue_listen(db, "listener", event, track, 100_987)
            payload = {"path": "/private/audio", "track_metadata": {
                "track_name": "Song", "artist_name": "Artist", "release_name": "file:///private",
                "additional_info": {"recording_mbid": RECORDING, "url": "https://private/?token=secret"}}}
            db.write("UPDATE listenbrainz_pending SET payload=?", (json.dumps(payload),))
            client = Mock()
            self.assertEqual(deliver(db, "listener", "token", client, Event()), "sent")
            sent = client.submit.call_args.args[1]
            self.assertEqual(sent["listened_at"], 100)
            self.assertIn(RECORDING, json.dumps(sent))
            self.assertNotIn("private", json.dumps(sent))

    def test_listenbrainz_uses_authorization_header_and_validates_account(self):
        opener = Mock(return_value=io.BytesIO(b'{"valid":true,"user_name":"account"}'))
        self.assertEqual(ListenBrainz(opener).validate("a-private-token", Event()), "account")
        sent = opener.call_args.args[0]
        self.assertEqual(sent.headers["Authorization"], "Token a-private-token")
        self.assertNotIn("a-private-token", sent.full_url)

    def test_listenbrainz_holds_lost_replies_across_restart_and_continues_other_listens(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Catalog(directory)
            db.save_music_server(PROFILE)
            track, = db.server_tracks(PROFILE, [{"id": "track", "title": "Song", "artist": "Artist", "duration": 80}])
            first, second = (db.mark_played(track.id) for _ in range(2))
            queue_listen(db, "listener", first, track, 1_000_543)
            queue_listen(db, "listener", second, track, 1_120_764)
            stop, token = Event(), "a-private-token"
            now = lambda: 2000

            def lose_reply(request, **_):
                self.assertEqual(db.query("SELECT delivery_unconfirmed FROM listenbrainz_pending WHERE event=?",
                                          (first,)), [(1,)])
                self.assertEqual(json.loads(request.data)["payload"][0]["listened_at"], 1000)
                raise RemoteDisconnected("Reply lost after possible acceptance")

            self.assertEqual(deliver(db, "listener", token, ListenBrainz(lose_reply), stop, clock=now), "unconfirmed")
            reopened = Catalog(directory)
            opener = Mock(return_value=io.BytesIO(b'{"status":"ok"}'))
            client = ListenBrainz(opener)
            self.assertEqual(deliver(reopened, "listener", token, client, stop, clock=now), "sent")
            self.assertEqual(json.loads(opener.call_args.args[0].data)["payload"][0]["listened_at"], 1120)
            self.assertEqual(deliver(reopened, "listener", token, client, stop, clock=now), "")
            opener.assert_called_once()
            self.assertEqual(reopened.query("SELECT event,started_at_ms,delivery_unconfirmed FROM listenbrainz_pending"),
                             [(first, 1_000_543, 1)])

    def test_listenbrainz_distinguishes_unsent_requests_from_lost_acknowledgments(self):
        for response, expected in ((URLError(gaierror("No address")), False),
                                   (URLError(ConnectionRefusedError()), False),
                                   (TimeoutError(), True), (RemoteDisconnected(), True),
                                   (io.BytesIO(b'{"other":"missing status"}'), True)):
            with self.subTest(response=response):
                opener = Mock(side_effect=[response])
                with self.assertRaises(Rejected) as result:
                    ListenBrainz(opener).submit("a-private-token", {"listened_at": 1000}, Event())
                self.assertEqual(result.exception.unconfirmed, expected)

    def test_legacy_listen_timestamp_migrates_once_after_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Catalog(directory)
            db.save_music_server(PROFILE)
            track, = db.server_tracks(PROFILE, [{"id": "track", "title": "Song", "artist": "Artist", "duration": 30}])
            legacy, newer = (db.mark_played(track.id) for _ in range(2))
            db.write("PRAGMA user_version=0")
            db.write("ALTER TABLE listenbrainz_pending DROP COLUMN delivery_unconfirmed")
            entry = {"track_metadata": {"track_name": "Song", "artist_name": "Artist"}, "listened_at": 1234}
            db.write("INSERT INTO listenbrainz_pending(event,account,payload) VALUES(?,?,?)",
                     (legacy, "listener", json.dumps(entry)))
            db.write("INSERT INTO listenbrainz_pending(event,account,payload,started_at_ms) VALUES(?,?,?,?)",
                     (newer, "listener", json.dumps(entry), 1_234_567))
            for _ in range(2):
                db = Catalog(directory)
                self.assertEqual(db.query("PRAGMA user_version"), [(1,)])
                self.assertEqual(db.query("SELECT started_at_ms FROM listenbrainz_pending ORDER BY event"),
                                 [(1_234_000,), (1_234_567,)])
                self.assertEqual(db.query("SELECT delivery_unconfirmed FROM listenbrainz_pending"), [(0,), (0,)])
            client, stop = Mock(), Event()
            client.submit.side_effect = Rejected("Reply lost")
            self.assertEqual(deliver(db, "listener", "a-private-token", client, stop, clock=lambda: 2000), "retry")
            client.submit.side_effect = None
            self.assertEqual(deliver(Catalog(directory), "listener", "a-private-token", client, stop,
                                     clock=lambda: 2500), "sent")
            self.assertEqual([call.args[1]["listened_at"] for call in client.submit.call_args_list], [1234, 1234])

    def test_listenbrainz_ignores_unknown_duration_and_counts_half_of_thirty_seconds(self):
        listen = ElapsedListen()
        for tick in range(16):
            self.assertFalse(listen.advance(tick * 1000, tick, 200_000 + tick * 1000, 0))
        self.assertEqual(listen.heard, 0)
        listen = ElapsedListen()
        for tick in range(16):
            self.assertEqual(listen.advance(tick * 1000, tick, 200_000 + tick * 1000, 30_000), tick == 15)

    def test_recommendations_match_confirmed_recording_without_sending_library_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Catalog(directory)
            db.save_music_server(PROFILE)
            track, = db.server_tracks(PROFILE, [{"id": "song", "title": "Different tag", "artist": "Artist"}])
            db.apply_online_details([track], recording=RECORDING)
            service = Mock()
            service.request.side_effect = [
                {"playlists": [{"playlist": {"identifier": f"https://listenbrainz.org/playlist/{RELEASE}", "title": "Jams"}}]},
                {"playlist": {"track": [
                    {"title": "Song", "creator": "Artist", "identifier": [f"https://musicbrainz.org/recording/{RECORDING}"]},
                    {"title": "Other", "creator": "Nobody", "identifier": ["https://example.invalid/recording/test"]},
                ]}},
            ]
            stop = Event()
            self.assertEqual(discovery_extras.created_for("name", stop, service), [(RELEASE, "Jams")])
            self.assertEqual(discovery_extras.recommendations(RELEASE, db, stop, service), [
                ("Song", "Artist", RECORDING, track.id), ("Other", "Nobody", "", None)])
            for call in service.request.call_args_list:
                self.assertIsNone(call.args[1])
                self.assertNotIn("Different tag", call.args[0])

    def test_external_bookmarks_accept_only_designated_https_links(self):
        self.assertEqual(discovery_extras.bookmark("https://artist.bandcamp.com/album/name?private-key=1"),
                         ("Bandcamp", "https://artist.bandcamp.com/album/name/"))
        self.assertEqual(discovery_extras.bookmark("https://www.mixcloud.com/artist/mix/"),
                         ("Mixcloud", "https://www.mixcloud.com/artist/mix/"))
        for url in ("file:///test", "https://mixcloud.com.example/dj/show", "https://secret@mixcloud.com/dj/show"):
            with self.assertRaises(LookupError):
                discovery_extras.bookmark(url)

    def test_playlist_creation_uses_form_post_and_preserves_duplicate_ids(self):
        def respond(request, **_):
            endpoint = urlsplit(request.full_url).path.split("/")[-1]
            if endpoint == "ping.view":
                result = {"type": "navidrome"}
            elif endpoint == "getOpenSubsonicExtensions.view":
                result = {"openSubsonicExtensions": [{"name": "formPost", "versions": [1]}]}
            elif endpoint == "createPlaylist.view":
                self.assertEqual(request.get_method(), "POST")
                self.assertFalse(urlsplit(request.full_url).query)
                self.assertEqual(parse_qs(request.data.decode())["songId"], ["one", "two", "one"])
                result = {"playlist": {"id": "new"}}
            elif endpoint == "getPlaylist.view":
                result = {"playlist": {"id": "new", "entry": [{"id": key} for key in ("one", "two", "one")]}}
            return io.BytesIO(json.dumps({"subsonic-response": {"status": "ok", **result}}).encode())

        client = Subsonic(PROFILE, "secret", respond)
        self.assertEqual(server_playlists.create_snapshot(client, "Snapshot", ["one", "two", "one"], Event()), "new")
        client.server_type = "other"
        with self.assertRaisesRegex(LookupError, "verified for Navidrome"):
            server_playlists.listing(client, Event())

    def test_legacy_empty_artist_search_falls_back_to_the_grouped_artist_index(self):
        calls = []

        def respond(request, **_):
            endpoint = urlsplit(request.full_url).path.rsplit("/", 1)[-1]
            calls.append(endpoint)
            if endpoint == "search3.view":
                result = {"searchResult3": {}}
            else:
                result = {"artists": {"index": [{"artist": [{"id": "one"}]}, {"artist": [{"id": "two"}]}]}}
            return io.BytesIO(json.dumps({"subsonic-response": {"status": "ok", **result}}).encode())

        client = Subsonic(PROFILE, "fixture", respond)
        self.assertEqual(client.browse(Event(), "Artists"), [{"id": "one"}, {"id": "two"}])
        self.assertEqual(client.browse(Event(), "Artists", 1), [{"id": "two"}])
        self.assertEqual(calls, ["search3.view", "getArtists.view", "getArtists.view"])
