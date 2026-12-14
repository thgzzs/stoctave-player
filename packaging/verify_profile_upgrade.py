"""Open a profile from the published Windows runtime in the renamed package."""
import argparse
import hashlib
from http.client import HTTPConnection
import io
import json
import os
import secrets
import sys
import tomllib
from time import monotonic, sleep
from importlib import import_module
from pathlib import Path
from threading import Event
from unittest.mock import patch


def credential_identity(credentials, profile):
    with (patch.object(credentials.sys, "platform", "win32"),
          patch.object(credentials, "windows_password", side_effect=lambda key, *_: key)):
        return credentials.password_for(profile)


def seed_local_server(port, username, password):
    """Create the disposable account only on the runner's loopback interface."""
    deadline = monotonic() + 30
    while True:
        connection = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.connect()
            break
        except ConnectionRefusedError:
            connection.close()
            if monotonic() >= deadline:
                raise
            sleep(.25)
    try:
        data = json.dumps(dict(username=username, password=password, name="Upgrade fixture")).encode()
        connection.request("POST", "/auth/createAdmin", data, {"Content-Type": "application/json"})
        response = connection.getresponse()
        assert response.status in (200, 201), response.status
        response.read()
    finally:
        connection.close()


def verify_sign_in(server, value):
    from urllib.request import ProxyHandler, build_opener
    from stoctave.navidrome import NoRedirect, Subsonic

    client = Subsonic(server, value, build_opener(ProxyHandler({}), NoRedirect()).open)
    client.probe(Event())
    assert client.ready and client.server_type == "navidrome"
    # Exercise an authenticated library operation in addition to ping.
    assert client.request("getPlaylists", Event()).get("status") == "ok"
    print("Authenticated to the isolated Navidrome server using the restored Windows credential.")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("seed", "verify"))
    cli.add_argument("profile", type=Path)
    cli.add_argument("fixture", type=Path)
    cli.add_argument("--published", type=Path, help="Release metadata for the disposable Windows runner")
    cli.add_argument("--fixture-port", type=int)
    args = cli.parse_args()
    if args.fixture_port is not None and (not args.published or not 1024 <= args.fixture_port <= 65535):
        cli.error("Use a disposable hosted runner with a local fixture port.")
    endpoint = f"http://127.0.0.1:{args.fixture_port}" if args.fixture_port else "https://example.invalid"
    if args.published and (sys.platform != "win32" or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"):
        cli.error("Published credential checks require a disposable hosted Windows runner.")
    with (Path(__file__).resolve().parents[1] / "pyproject.toml").open("rb") as project:
        version = tomllib.load(project)["project"]["version"]
    module = "sonora" if args.action == "seed" else "stoctave"
    playback = import_module(f"{module}.playback")
    library = import_module(f"{module}.library")
    identity = import_module(f"{module}.identity")
    listenbrainz = import_module(f"{module}.listenbrainz")
    credentials = import_module(f"{module}.server_credentials")
    updates = import_module(f"{module}.updates")
    from PySide6.QtCore import QCoreApplication, QStandardPaths

    app = QCoreApplication([])
    app.setApplicationName(identity.PROFILE_ID)
    app.setOrganizationName(identity.PROFILE_ID)
    default_path = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
    location = args.profile / "profile-location.txt"
    if args.published:
        # Use the same public release response for both installed updaters.
        # Exercise discovery before opening a catalog or restoring a session.
        index = args.published.read_bytes()
        candidate, = updates.published_releases(Event(), lambda *_a, **_kw: io.BytesIO(index))
        assert candidate.version == version and candidate.url.endswith(f"/tag/v{version}")
        if args.action == "seed":
            assert not candidate.asset
        else:
            assert candidate.asset.endswith(f"/Stoctave-{version}-Windows-x64-portable.zip")
            assert candidate.digest == args.published.with_suffix(".sha256").read_text().strip()
        print("Published update recognized by", updates.installed_version())
    db = library.Catalog(args.profile)
    expected = args.profile / "credential-id.txt"
    if args.action == "seed":
        assert updates.installed_version() == "0.7.0"
        location.write_text(default_path, encoding="utf-8")
        # The shipped updater must offer the release page instead of attempting the new ZIP format.
        asset = f"Stoctave-{version}-Windows-x64-portable.zip"
        release = {"tag_name": f"v{version}", "assets": [{"name": asset, "digest": "sha256:" + "a" * 64,
                   "browser_download_url": f"{updates.RELEASES}/download/v{version}/{asset}"}]}
        candidate, = updates.published_releases(Event(), lambda *_a, **_kw: io.BytesIO(json.dumps([release]).encode()))
        assert candidate.version == version and not candidate.asset and candidate.url.endswith(f"/tag/v{version}")
        fixture = args.fixture.resolve(strict=True)
        result = library.scan(db, [fixture], playback, lambda *_: None, lambda: False)
        assert result[:3] == (1, 0, 0), result
        local, = db.file_track_ids(str(fixture))
        db.rate(local, 5)
        db.mark_played(local)
        key = "upgrade-fixture-" + secrets.token_hex(16)
        server = db.save_music_server(library.MusicServer(key, "Music server", endpoint, "fixture"))
        if args.published:
            value = secrets.token_urlsafe(32)
            if args.fixture_port:
                seed_local_server(args.fixture_port, server.username, value)
            assert credentials.password_for(server, value) is True
            (args.profile / "fixture.sha256").write_text(hashlib.sha256(value.encode()).hexdigest())
        remote, = db.server_tracks(server, [{"id": "fixture", "title": "Remote fixture", "artist": "Fixture Artist", "duration": 45}])
        playlist = db.write("INSERT INTO playlists(name) VALUES ('Upgrade fixture')")
        db.playlist_add(playlist, [local, remote.id, local])
        event = db.mark_played(remote.id)
        listenbrainz.queue_listen(db, "fixture-account", event, remote, 1_700_000_001)
        db.configure("preferences", {"volume": 33, "theme": "Light"})
        db.configure("session", {"current": local, "upcoming": [remote.id, local]})
        expected.write_text(credential_identity(credentials, server), encoding="utf-8")
        return
    assert updates.installed_version() == version
    assert default_path == location.read_text(encoding="utf-8")
    playlist, = db.query("SELECT id FROM playlists WHERE name='Upgrade fixture'")[0]
    first, remote, last = db.tracks(playlist=playlist, limit=-1)
    assert first.id == last.id and first.rating == 5 and remote.remote_id == "fixture"
    assert {track.id for _, track, *_ in db.history_events()} == {first.id, remote.id}
    for _ in range(2):
        db = library.Catalog(args.profile)
        assert db.query("SELECT started_at_ms FROM listenbrainz_pending") == [(1_700_000_001_000,)]
    assert db.setting("session")["upcoming"] == [remote.id, first.id]
    assert db.setting("preferences")["volume"] == 33
    server, = db.music_servers()
    assert credential_identity(credentials, server) == expected.read_text(encoding="utf-8")
    if args.published:
        assert server.id.startswith("upgrade-fixture-") and server.url == endpoint
        value = credentials.password_for(server)
        assert value and hashlib.sha256(value.encode()).hexdigest() == (args.profile / "fixture.sha256").read_text()
        print("Reopened the disposable 0.7.0 credential in Windows Credential Manager.")
        if args.fixture_port:
            verify_sign_in(server, value)
    print("Preserved the legacy library, queue, playlist order, settings, history, pending listen timestamp, and credential lookup identity.")


if __name__ == "__main__":
    main()
