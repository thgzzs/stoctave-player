"""Release discovery and verified staging for the official portable Windows build."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import BadZipFile, ZipFile

from .identity import APP_AGENT, RELEASE_INDEX, REPOSITORY
from .online import LookupError

from . import connectivity


RELEASES = REPOSITORY + "/releases"
INDEX = RELEASE_INDEX
FORMER_RELEASES = "https://github.com/thgzzs/sonora/releases"
ARCHIVE_CAP = 256 * 1024 * 1024
EXTRACT_CAP = 768 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class Release:
    version: str
    notes: str
    asset: str = ""
    digest: str = ""
    preview: bool = False

    @property
    def url(self):
        if self.preview:
            return f"{REPOSITORY}/issues/17"
        return f"{RELEASES}/tag/v{self.version}"


def installed_version():
    try:
        return version("stoctave")
    except PackageNotFoundError:
        portable = Path(__file__).with_name("version.txt")
        if portable.is_file():
            return portable.read_text(encoding="ascii").strip()
        import tomllib
        source = Path(__file__).resolve().parents[2] / "pyproject.toml"
        if source.is_file():
            return tomllib.loads(source.read_text(encoding="utf-8"))["project"]["version"]
    return ""


def version_key(value):
    match = re.fullmatch(r"v?([0-9]{1,6})\.([0-9]{1,6})\.([0-9]{1,6})", value)
    return tuple(map(int, match.groups())) if match else ()


def github_url(url):
    parts = urlsplit(url)
    return (parts.scheme == "https" and parts.hostname in
            {"api.github.com", "github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}
            and parts.username is None and parts.port in (None, 443))


class ReleaseRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        connectivity.require_network()
        if not github_url(newurl):
            raise LookupError("GitHub redirected the update to an unexpected address.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(url, stopped, limit, *, output=None, open_url=None):
    if stopped.is_set():
        raise LookupError("Update canceled.")
    if not github_url(url):
        raise LookupError("The update address is invalid.")
    connectivity.require_network()
    request = Request(url, headers={"User-Agent": APP_AGENT,
                                    "Accept": "application/vnd.github+json" if url == INDEX else "*/*"})
    open_url = open_url or build_opener(ReleaseRedirect()).open
    amount = 0
    digest = hashlib.sha256()
    chunks = bytearray()
    try:
        connectivity.results["GitHub"] = "Check failed or interrupted"
        with open_url(request, timeout=10) as reply:
            while not stopped.is_set():
                block = reply.read(min(65536, limit + 1 - amount))
                if not block:
                    connectivity.results["GitHub"] = "Reached"
                    return digest.hexdigest() if output else bytes(chunks)
                amount += len(block)
                if amount > limit:
                    raise LookupError("The update download exceeds its size limit.")
                if output:
                    output.write(block)
                    digest.update(block)
                else:
                    chunks.extend(block)
    except OSError:
        raise LookupError("Could not download from the GitHub releases.") from None
    raise LookupError("Update canceled.")


def published_releases(stopped, open_url=None):
    try:
        data = json.loads(download(INDEX, stopped, 2 * 1024 * 1024, open_url=open_url))
    except (json.JSONDecodeError, UnicodeError):
        raise LookupError("GitHub returned an unreadable release list.") from None
    releases = []
    for row in data[:12] if isinstance(data, list) else []:
        if not isinstance(row, dict) or row.get("draft") or row.get("prerelease"):
            continue
        tag = row.get("tag_name", "")
        if not isinstance(tag, str) or not version_key(tag):
            continue
        version_text = tag.removeprefix("v")
        # Only the branded layout supports in-app installation from this version forward.
        names = (f"Stoctave-{version_text}-Windows-x64-portable.zip",
                 f"Stoctave-{version_text}-Windows-x64.zip", f"Sonora-{version_text}-Windows-x64.zip")
        if version_key(tag) >= (0, 7, 1):
            names = names[:1]
        allowed = {f"{base}/download/v{version_text}/{name}": name
                   for name in names for base in (RELEASES, FORMER_RELEASES)}
        asset_url = ""
        digest = ""
        for asset in row.get("assets", []) if isinstance(row.get("assets"), list) else ():
            if not isinstance(asset, dict):
                continue
            candidate, advertised = asset.get("browser_download_url"), asset.get("digest")
            if (isinstance(candidate, str) and candidate in allowed and asset.get("name") == allowed[candidate]
                    and isinstance(advertised, str) and re.fullmatch(r"sha256:[a-fA-F0-9]{64}", advertised)):
                asset_url = candidate
                digest = advertised.split(":", 1)[1].lower()
                if asset.get("name") == names[0]:
                    break
        notes = row.get("body") or ""
        releases.append(Release(version_text, notes[:25_000] if isinstance(notes, str) else "", asset_url if digest else "", digest))
    if not releases:
        raise LookupError("GitHub did not return any stable releases.")
    return sorted(releases, key=lambda release: version_key(release.version), reverse=True)


def portable_root():
    root = os.environ.get("STOCTAVE_PORTABLE_ROOT")
    pid = os.environ.get("STOCTAVE_LAUNCHER_PID", "")
    if sys.platform == "win32" and root and pid.isdecimal() and int(pid) > 0:
        directory = Path(root).resolve()
        if (directory / "Stoctave.exe").is_file() and (directory / "runtime/bin/pythonw.exe").is_file():
            return directory
    return None


def extract_update(archive_path, destination, stopped):
    with ZipFile(archive_path) as archive:
        entries = archive.infolist()
        if len(entries) > 30_000 or sum(entry.file_size for entry in entries) > EXTRACT_CAP:
            raise LookupError("The update archive exceeds its extraction limit.")
        seen = set()
        for entry in entries:
            if stopped.is_set():
                raise LookupError("Update canceled.")
            raw = entry.filename.replace("\\", "/").rstrip("/")
            parts = raw.split("/")
            if (not parts or parts[0] != "Stoctave" or
                    any(not part or part in (".", "..") or part.endswith((".", " "))
                        or re.search(r'[:<>|?*"\x00-\x1f]', part)
                        or re.fullmatch(r'(?i)(CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³])(?:\..*)?', part)
                        for part in parts) or stat.S_ISLNK(entry.external_attr >> 16)):
                raise LookupError("The update archive contains an unsafe file path.")
            key = raw.casefold()
            if key in seen:
                raise LookupError("The update archive contains a duplicate file path.")
            seen.add(key)
            target = destination.joinpath(*PurePosixPath(raw).parts)
            if entry.is_dir() or entry.filename.endswith("\\"):
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as source, target.open("xb") as output:
                    while data := source.read(131072):
                        if stopped.is_set():
                            raise LookupError("Update canceled.")
                        output.write(data)
    root = destination / "Stoctave"
    if not (root / "Stoctave.exe").is_file() or not (root / "runtime/bin/pythonw.exe").is_file():
        raise LookupError("The update archive is missing the launcher or runtime.")


def stage_update(release, root, stopped, open_url=None):
    if not release.asset or not re.fullmatch(r"[a-f0-9]{64}", release.digest):
        raise LookupError("This release has no verified portable update.")
    directory = Path(tempfile.mkdtemp(prefix=".stoctave-update-", dir=root.parent))
    ready = False
    try:
        archive = directory / "update.zip"
        with archive.open("wb") as output:
            digest = download(release.asset, stopped, ARCHIVE_CAP, output=output, open_url=open_url)
        if digest != release.digest:
            raise LookupError("The update failed its SHA-256 check. The installed copy was kept.")
        extract_update(archive, directory, stopped)
        archive.unlink()
        ready = True
        return directory
    except (BadZipFile, RuntimeError) as error:
        raise LookupError("The update package could not be read.") from error
    finally:
        if not ready:
            shutil.rmtree(directory, ignore_errors=True)


INSTALL_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$root = $env:STOCTAVE_UPDATE_ROOT
$stage = $env:STOCTAVE_UPDATE_STAGE
$data = $env:STOCTAVE_UPDATE_DATA
$log = Join-Path $data 'update-result.txt'
$source = Join-Path $stage 'Stoctave'
$backup = Join-Path $stage 'previous'
$files = @('Stoctave.exe', 'runtime')
$files += @(
    'README.txt', 'LICENSE', 'third-party-packages.txt', 'third-party-licenses' |
        Where-Object { Test-Path -LiteralPath (Join-Path $source $_) }
)
$replaced = @()
$moved = @()
try {
    $launcher = Get-Process -Id ([int]$env:STOCTAVE_LAUNCHER_PID) -ErrorAction SilentlyContinue
    if ($launcher -and !$launcher.WaitForExit(30000)) { throw 'The existing player process is still open.' }
    New-Item -ItemType Directory -Path $backup | Out-Null
    foreach ($name in $files) {
        $existing = Join-Path $root $name
        if (Test-Path -LiteralPath $existing) {
            Move-Item -LiteralPath $existing -Destination (Join-Path $backup $name)
            $moved += $name
        }
    }
    foreach ($name in $files) {
        Move-Item -LiteralPath (Join-Path $source $name) -Destination (Join-Path $root $name)
        $replaced += $name
    }
    'Stoctave update installed.' | Set-Content -LiteralPath $log -Encoding UTF8
} catch {
    $reason = $_.Exception.Message
    try {
        foreach ($name in $replaced) {
            Move-Item -LiteralPath (Join-Path $root $name) -Destination (Join-Path $source $name)
        }
        foreach ($name in $moved) {
            Move-Item -LiteralPath (Join-Path $backup $name) -Destination (Join-Path $root $name)
        }
        "Stoctave update failed. The previous version was kept. $reason" | Set-Content -LiteralPath $log -Encoding UTF8
    } catch {
        "Stoctave update could not restore its files. They are preserved in $stage. $reason" | Set-Content -LiteralPath $log -Encoding UTF8
        exit 1
    }
}
if (!$launcher -or $launcher.HasExited) {
    Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
    Start-Process -FilePath (Join-Path $root 'Stoctave.exe') -ArgumentList ('--data-dir "' + $data + '"')
}
"""


def install_on_exit(root, directory, data_directory):
    import base64

    root, data_directory = root.resolve(), data_directory.resolve()
    if any(data_directory.is_relative_to(root / name) for name in ("runtime", "third-party-licenses")):
        raise LookupError("Move your data directory outside the bundled application files before updating.")
    system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    powershell = system_root / "System32/WindowsPowerShell/v1.0/powershell.exe"
    environment = os.environ | {
        "STOCTAVE_UPDATE_ROOT": str(root), "STOCTAVE_UPDATE_STAGE": str(directory),
        "STOCTAVE_UPDATE_DATA": str(data_directory),
    }
    command = base64.b64encode(INSTALL_SCRIPT.encode("utf-16le")).decode("ascii")
    subprocess.Popen([str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
                     env=environment, creationflags=0x01000000 | subprocess.CREATE_NO_WINDOW, close_fds=True)


OFFLINE_NOTES = (
    Release("0.14.1", "Sort collections directly, adjust album and artist artwork in Appearance and find artist photos on Wikimedia Commons. Improved dialog contrast and streaming controls."),
    Release("0.14.0", "Customize Home, save collection views and explore local music offline. "
            "New detail controls, full-screen lyrics and compact navigation."),
    Release("0.13.1", "Smoother reordering for saved stations, the queue and playlists. "
            "Conversion previews now check files in the background."),
    Release("0.13.0", "Edit and reorder stations, look up streamed songs and watch waveforms fill during playback. "
            "Tools adds optional audio conversion and search extensions."),
    Release("0.12.1", "Windows radio now decodes ICY station metadata. Edit MusicBrainz searches, retry busy lookups "
            "and check Audius and Radio Browser from Library settings."),
    Release("0.12.0", "Library tabs stay in place. Drag and keyboard queue moves agree after shuffle. "
            "Try automatic headroom, review tag undo or keep three daily catalog and artwork backups."),
    Release("0.11.0", "Shuffle preserves duplicate occurrences and Play next. Offline mode pauses streams and sharing. "
            "Review pending listens, browse local recommendations and adjust lyric timing per track."),
    Release("0.10.0", "Optional server listening history and per-server streaming quality. Choose one destination "
                     "per server for this session. Unconfirmed listens wait for review."),
    Release("0.9.0", "The library, track details and Discover adapt to pane width and text size. "
                    "Focus mode fits the cover and credits to your window. Artist tiles use local album art."),
    Release("0.8.0", "Watched music folders use local change notifications with periodic checks for missed changes. "
                    "ListenBrainz holds unconfirmed submissions for review so you can check your history before retrying."),
    Release("0.7.1", "Refined Geist typography, an Artists grid, and responsive artist and album layouts. "
                    "The Windows launcher, desktop integration, and Linux packages use the Stoctave name."),
    Release("0.7.0", "Stoctave adds backup folder mapping, saved playlist undo and redo, portable playlists, "
                    "Navidrome playlist transfer, station lists, optional file identification and ListenBrainz."),
    Release("0.6.1", "Search online from the main search bar. Discover searches Audius and queues tracks "
                    "without starting playback. Radio plays directly and has a connection check. Album views, "
                    "Settings, and listening history have updated controls."),
    Release("0.6.0", "Explore brings Audius, radio, and Navidrome into the player. Lyrics wrap and fade "
                    "in both views. Both spectrum displays share a level scale. Radio stations can join "
                    "local tracks in playlists. The Windows portable player includes verified updates."),
    Release("0.5.0", "Redesigned transport, Focus mode, equalizer, and desktop settings. Added Windows media "
                    "controls and taskbar buttons, CUE and ReplayGain workflows, and Linux MPRIS."),
    Release("0.4.1", "Integrated Windows window controls and improved full-screen restoration."),
    Release("0.4.0", "Added the waveform timeline, persistent playback controls, and a refreshed visual identity."),
    Release("0.3.0", "Published the initial Windows and Debian desktop packages."),
)
