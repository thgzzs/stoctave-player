"""No external accounts or services. Exercise the actual adapters and session dispatcher."""
from dataclasses import replace
from io import BytesIO
import json
import os
from ssl import SSLCertVerificationError
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication

from stoctave.library import Catalog, MusicServer
from stoctave.listenbrainz import (ElapsedListen, ListenBrainz, MAX_FAILURES, Rejected, deliver,
                                   profile_route, queue_listen)
from stoctave.listenbrainz_ui import ListenSync
from stoctave.navidrome import Subsonic

PROFILE = MusicServer("server-1", "Living room", "https://music.example", "listener")
ROUTE = profile_route(PROFILE)
START = 1_800_000_012_345


def response(code=None, version="1.16.1"):
    body = {"status": "ok", "version": version}
    if code is not None:
        body.update(status="failed", error={"code": code, "message": "sensitive user metadata"})
    return BytesIO(json.dumps({"subsonic-response": body}).encode())


class SyncTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = temp.name
        self.db = Catalog(self.path)
        self.db.save_music_server(PROFILE)
        self.track, = self.db.server_tracks(PROFILE, [
            {"id": "recording/1", "artist": "Band", "title": "Song", "duration": 80}])
        self.opener = Mock()
        self.server = Subsonic(PROFILE, "secret", self.opener)
        self.stop = Event()
        self.now = 1000

    def enqueue(self):
        event = self.db.mark_played(self.track.id)
        self.assertTrue(queue_listen(self.db, PROFILE.username, event, self.track, START, route=ROUTE))
        return event

    def flush(self):
        return deliver(self.db, PROFILE.username, "", self.server, self.stop, route=ROUTE, clock=lambda: self.now)

    def test_server_retry_reopen_protocol_fallback_and_frozen_timestamp(self):
        event = self.enqueue()
        self.opener.side_effect = [URLError(ConnectionRefusedError()), response(30, "1.13.0"), response()]
        self.assertEqual(self.flush(), "retry")
        self.db = Catalog(self.path)
        self.db.write("UPDATE tracks SET remote_id='replacement',title='new' WHERE id=?", (self.track.id,))
        self.now += 31
        for other in (replace(PROFILE, url="https://other.example"), replace(PROFILE, username="other"),
                      replace(PROFILE, id="replacement")):
            self.assertEqual(deliver(self.db, PROFILE.username, "", Subsonic(other, "other", self.opener),
                                     self.stop, route=ROUTE), "")
        self.assertEqual(deliver(self.db, PROFILE.username, "token", Mock(), self.stop), "")
        self.assertEqual(self.flush(), "sent")
        self.assertEqual(self.server.version, "1.13.0")
        self.assertEqual(self.opener.call_count, 3)
        for call in self.opener.call_args_list:
            req = call.args[0]
            self.assertEqual(req.full_url, PROFILE.url + "/rest/scrobble.view")
            args = parse_qs(req.data.decode())
            self.assertEqual((args["id"], args["time"], args["submission"]),
                             (["recording/1"], [str(START)], ["true"]))
            self.assertNotIn(b"secret", req.data)
        self.assertFalse(queue_listen(self.db, "another", event, self.track, START))
        self.assertEqual(self.flush(), "")

    def test_http_200_subsonic_errors_and_uncertain_delivery(self):
        self.enqueue()
        self.opener.side_effect = [response(40), response(50), response(20), response(0), TimeoutError()]
        for expected in ("credentials", "permission", "unsupported", "retry", "unconfirmed"):
            self.assertEqual(self.flush(), expected)
            self.now += 500
        self.db = Catalog(self.path)
        self.assertEqual(self.flush(), "")
        self.assertEqual(self.db.query("SELECT delivery_unconfirmed,attempts FROM listenbrainz_pending"), [(1, 1)])
        self.assertNotIn("sensitive", str(self.db.query("SELECT * FROM listenbrainz_pending")))

    def test_rate_limit_survives_new_events_and_does_not_block_other_destinations(self):
        self.enqueue()
        self.opener.side_effect = [HTTPError("redacted", 429, "", {"Retry-After": "120"}, None), response()]
        self.assertEqual(self.flush(), "retry")
        self.enqueue()
        self.now += 119
        self.assertEqual(self.flush(), "")
        event = self.db.mark_played(self.track.id)
        route = profile_route(PROFILE, direct=True)
        queue_listen(self.db, "artist", event, self.track, START, route=route)
        client = Mock()
        self.assertEqual(deliver(self.db, "artist", "token", client, self.stop, route=route), "sent")
        entry = client.submit.call_args.args[1]
        self.assertEqual(entry["listened_at"], START // 1000)
        self.assertNotIn(self.track.remote_id, str(entry))
        self.now += 1
        self.assertEqual(self.flush(), "sent")

    def test_tls_failure_is_bounded_and_redacted(self):
        self.enqueue()
        self.opener.side_effect = URLError(SSLCertVerificationError("private diagnostic"))
        for _ in range(MAX_FAILURES):
            self.assertEqual(self.flush(), "retry")
            self.now += 4000
        self.assertEqual(self.flush(), "")
        self.assertEqual(self.opener.call_count, MAX_FAILURES)
        self.assertNotIn("private", str(self.db.query("SELECT * FROM listenbrainz_pending")))

    def test_claim_token_isolates_stale_completion(self):
        self.enqueue()
        started, finish = Event(), Event()

        def wait(*args, **kwargs):
            started.set()
            finish.wait(3)
            return response()

        self.opener.side_effect = wait
        worker = Thread(target=self.flush)
        worker.start()
        try:
            self.assertTrue(started.wait(2))
            self.assertEqual(self.flush(), "")
            self.db.write("UPDATE listenbrainz_pending SET claim='replacement'")
        finally:
            finish.set()
            worker.join(3)
        self.assertEqual(self.db.query("SELECT claim FROM listenbrainz_pending"), [("replacement",)])

    def test_duration_boundary_and_jumps(self):
        for duration in (0, -1, None, 30_000, 30_001):
            for server in (True, False):
                listen = ElapsedListen()
                for tick in range(17):
                    eligible = listen.advance(tick * 1000, tick, START + tick * 1000, duration, server=server)
                self.assertEqual(eligible, duration == 30_001 or duration == 30_000 and not server)
        live = replace(self.track, id=-1)
        self.assertFalse(queue_listen(self.db, "listener", self.enqueue(), live, START))
        listen = ElapsedListen()
        for position, second in [(0, 0), (1000, 1), (1000, 2), (91000, 3), (1000, 4), (1200, 10)]:
            listen.advance(position, second, START + second * 1000, 120000)
        self.assertEqual((listen.heard, listen.started_at_ms), (1000, START))

    def sync(self):
        host = QObject()
        host.db, host.notify = self.db, Mock()
        sync = ListenSync(host)
        # Canceling a lookup drops its callback immediately. A worker that
        # already opened SQLite must also release the file before Windows
        # can delete the temporary profile. Cleanups run in reverse order.
        self.addCleanup(self.wait, lambda: not sync.dispatch_lock.locked())
        self.addCleanup(sync.stop)
        return sync

    def wait(self, test):
        end = monotonic() + 3
        while not test() and monotonic() < end:
            self.app.processEvents()
            sleep(.01)
        self.assertTrue(test())

    def test_dispatcher_counts_only_playback_and_freezes_route(self):
        sync = self.sync()
        self.opener.side_effect = URLError(ConnectionRefusedError())
        sync.set_server(PROFILE, "server", self.server)
        self.wait(lambda: not sync.upload.pending)
        self.assertFalse(sync.timer.isActive())
        sync.history_event = self.db.mark_played(self.track.id, sync.listen.playback_id)
        for position, second, playing in [(0, 0, True), (1000, 1, True), (1500, 2, False),
                                           (6000, 9, True), (7000, 10, True)]:
            sync.observe(self.track, position, second, playing)
        self.assertEqual(sync.listen.heard, 2000)
        for tick in range(1, 39):
            sync.observe(replace(self.track, remote_id="edited"), 7000 + tick * 1000, 10 + tick, True)
        self.wait(lambda: self.db.query("SELECT 1 FROM listenbrainz_pending"))
        self.wait(lambda: self.opener.call_count == 1 and not sync.upload.pending)
        sync.set_server(PROFILE, "off")
        sync.client = Mock()
        sync.start("listener", "token")
        self.wait(lambda: not sync.upload.pending)
        sync.set_server(PROFILE, "direct")
        self.wait(lambda: not sync.upload.pending)
        self.assertFalse(sync.timer.isActive())
        sync.client.submit.assert_not_called()
        route, payload = self.db.query("SELECT route,payload FROM listenbrainz_pending")[0]
        self.assertEqual((route, json.loads(payload)["id"]), (ROUTE, self.track.remote_id))

    def test_now_playing_is_ephemeral_discards_stale_and_omits_timestamp(self):
        sync = self.sync()
        sync.set_server(PROFILE, "server", self.server)
        self.wait(lambda: not sync.upload.pending)
        sync.now_playing = True
        sync.notice = (monotonic()-1, ROUTE, self.track)
        sync.flush()
        self.wait(lambda: not sync.upload.pending)
        self.opener.assert_not_called()
        sync.notice = (monotonic()+3, ROUTE, self.track)
        sync.reset_track()
        self.assertIsNone(sync.notice)
        self.opener.return_value = response()
        now = monotonic()
        sync.observe(self.track, 0, now, True)
        sync.observe(self.track, 500, now + .5, True)
        self.wait(lambda: not sync.upload.pending)
        fields = parse_qs(self.opener.call_args.args[0].data.decode())
        self.assertNotIn("time", fields)
        self.assertEqual(fields["submission"], ["false"])
        self.assertFalse(self.db.query("SELECT * FROM listenbrainz_pending"))
        opener = Mock(return_value=BytesIO(b'{"status":"ok"}'))
        ListenBrainz(opener).playing_now("test-token", {"track_metadata": {}}, self.stop)
        body = json.loads(opener.call_args.args[0].data)
        self.assertEqual(body["listen_type"], "playing_now")
        self.assertNotIn("listened_at", body["payload"][0])

    def test_reconnect_never_replays_an_old_notification_or_changes_account(self):
        sync = self.sync()
        sync.client = Mock()
        sync.start("first", "test-token")
        self.wait(lambda: not sync.upload.pending)
        track = replace(self.track, server_id="")
        sync.now_playing = True
        now = monotonic()
        sync.observe(track, 0, now, True)
        sync.observe(track, 250, now + .25, True)
        self.wait(lambda: not sync.upload.pending)
        sync.client.playing_now.assert_called_once()
        sync.start("other", "different-token")
        sync.observe(track, 500, now + .5, True)
        self.wait(lambda: not sync.upload.pending)
        sync.client.playing_now.assert_called_once()
        sync.start("first", "refreshed-token")
        sync.observe(track, 750, now + .75, True)
        self.wait(lambda: not sync.upload.pending)
        self.assertEqual(sync.client.playing_now.call_count, 2)
        self.assertEqual(sync.client.playing_now.call_args.args[0], "refreshed-token")
        sync.reset_track()
        sync.start("first", "refreshed-token")
        self.wait(lambda: not sync.upload.pending)
        self.assertEqual(sync.client.playing_now.call_count, 2)

    def test_server_permission_pauses_only_that_route(self):
        sync = self.sync()
        sync.start("user", "test-token")
        self.wait(lambda: not sync.upload.pending)
        self.enqueue()
        self.opener.return_value = response(50)
        sync.set_server(PROFILE, "server", self.server)
        self.wait(lambda: not sync.upload.pending)
        self.assertEqual(list(sync.routes), [""])
        sync.host.notify.assert_called_once()
