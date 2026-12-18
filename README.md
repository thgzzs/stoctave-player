# Stoctave

Stoctave is a desktop music player for Linux and Windows x64. It offers **local-first, lossless playback with explicit output reporting**. Play your files offline without an account, or mix them with radio and music server tracks. The player shows the source format and the audio negotiated at the GStreamer sink. Physical output depends on your system and device.

[Download](https://github.com/thgzzs/stoctave-player/releases/latest) · [0.14.1 release notes](docs/release-0.14.1.md) · [Screenshots](#screenshots) · [Benchmarks](docs/benchmarks.md) · [Roadmap](https://github.com/thgzzs/stoctave-player/issues/17)

![Stoctave library with the playback inspector](docs/stoctave-library.webp)

## Run on Windows x64

Download the Windows x64 ZIP or the smaller 7z archive from the [latest release](https://github.com/thgzzs/stoctave-player/releases/latest). Extract the archive and open the bundled executable with its `runtime` folder alongside it. The renamed Windows build opens from `Stoctave/Stoctave.exe`. See [Windows packaging](docs/windows.md) for the one-time upgrade from older archive layouts.

## Install on Debian 13

Download the Debian package from the [latest release](https://github.com/thgzzs/stoctave-player/releases/latest) and run `sudo apt install ./stoctave_0.14.1_all.deb` in your download folder. To build it from a checkout, run the following commands.

```sh
output=$(mktemp -d)
./packaging/build-deb.sh "$output"
sudo apt install "$output"/*_all.deb
stoctave
```

The renamed Debian package is `stoctave`. Installing it replaces the older Debian package and keeps your profile. If you installed the older Python distribution into the same virtual environment, remove it before installing the new wheel.

The package declares desktop and GStreamer dependencies. Install the appropriate GStreamer output plug-in for your system. The optional `gstreamer1.0-libav` package enables additional decoders, such as the FFmpeg APE and WMA decoders. Decoder availability depends on your distribution.

An [experimental Flatpak build](docs/flatpak.md) is available for isolated Linux testing.

### Run from source

On Debian 13 or Ubuntu 24.04:

```sh
sudo apt install python3-venv python3-gi gir1.2-gstreamer-1.0 gir1.2-gst-plugins-base-1.0 \
  gstreamer1.0-plugins-base gstreamer1.0-plugins-good gstreamer1.0-plugins-bad \
  gstreamer1.0-libav gstreamer1.0-pulseaudio ffmpeg
/usr/bin/python3 -m venv --system-site-packages .venv
.venv/bin/pip install -e .
.venv/bin/stoctave
```

Use the system Python when creating the environment so it can see the distribution’s PyGObject bindings. Use `--data-dir /path/to/data` to run with an isolated library. Audio files and music folders passed on the command line are indexed locally. Files passed directly also start playback.

## Use Stoctave

### Home and Library

- Use the button beside **Home** to change the order or visibility of listening shelves. Select **Reset** to restore the default order. Pause playback to bring back the resume card.
- Sort each collection directly below its title. Switch Albums and Artists between artwork and list views, or Songs and Favorites between table and list. Use the main search field to filter your library.
- **Settings → Appearance** controls artwork size (Large by default) and artist banners. **Settings → Library → Library health** checks the catalog.
- On an artist page, choose **More actions → Search Wikimedia Commons…** to review the search term, choose a file and preview the photo and license before applying it. **Photo source and license** opens the original file page.
- **Discover → Search** starts with local picks. A provider receives a query only when you submit it. Select a recent search to refill the field. Clear the query to return to local suggestions.
- Use the heart on an artist, album or playlist to add the whole collection to Favorites. Use **More actions** for artist photos, album lookup or playlist editing. The pin adds a Home shortcut.
- Open a song to expand **Credits** and **File details**. Use **Immersive lyrics** for full-screen reading and Esc to return.

### Library and playlists

- Switch between Overview, Albums, Songs and Favorites from one fixed header. Confirmed editions stay separate across album views and recommendations. **From your library** also lists unfinished albums.
- Open **Add music** for library health, classical tags or a preview of the last tag batch you can undo. **Music locations and backup** can rotate three daily catalog and artwork snapshots. [Back up audio separately](docs/privacy.md#keep-backups-private).

- Choose **Add music** to import files, watch a folder, or import an M3U, M3U8, or PLS playlist. Stoctave watches for directory changes, checks all folders at startup and every 30 minutes, and retries disconnected roots or failed watches every three minutes. For a missed edit or a network share, choose **Rescan music folders**. The **Music locations and backup** dialog manages folders, missing files, and database and artwork backups.
- From a track’s context menu, play it, queue it, favorite it, add it to a playlist, or explicitly edit its file tags. Double-click a track or press Enter to play it. Ctrl+F opens local search. Use `path:"Live Demos"` to match a filename or folder, or enable **Include similar matches** to look for a near match when the exact search is empty.
- Use the plus button beside **Playlists** to create a manual or rules-based collection. **Manage playlist** lets you rename, duplicate, export, or reorder a manual playlist. **Export portable playlist** preserves mixed sources and duplicate entries in a `.stoctave.json` file. Import it from **Add music** and use the preview to map folders or link servers. **Undo last saved playlist edit** restores the previous order and removed occurrences until you save another edit or add tracks.

### Playback and appearance

- Drag a queue entry or move it with the keyboard. The queue menu can undo the latest move or removal. Shuffle remembers occurrences across restarts.
- In **Settings → Audio**, choose automatic headroom, soft limiting or DSP bypass. Recall tuning manually for a selected output. **Appearance** offers spectrum, VU and oscilloscope views. **Desktop** can keep only the mini player on top.

- Drag a panel divider to give the library or queue more room. Track titles stay visible as the album and artist columns fold away. On small windows, the navigation and inspector buttons open a single panel at a time.
- Use **Settings → Appearance** for 85–155% text size independently of the desktop's display scale. In Focus mode, resize the window to move the credits [below the artwork](docs/stoctave-focus-portrait.webp) or [beside it](docs/stoctave-focus-wide.webp).
- The right pane switches between **Playing**, **Queue**, and **Lyrics**. Stoctave reads matching local `.lrc` and `.txt` files or supported embedded lyrics. Use **Attach lyrics file** on Song or Lyrics to select a different local file. **Find lyrics** checks a track’s server before LRCLIB.
- **Settings** manages themes, density, accent, keyboard shortcuts, devices, ReplayGain, EQ, spectrum, balance, and preamp. The displayed source properties describe the indexed file. When available, sink caps describe what GStreamer negotiated at its sink input. They do not establish what the audio server or hardware delivers.
- The floating transport has an output menu and a full-screen view. Click its track title to open the full song page, including local lyrics and file details. The compact transport groups additional controls in the overflow menu. Settings also opens a mini player. Playback session, position, queue, and the volume are restored on restart. Playback waits for the listener to press Play.
- Drag the seek line to preview a time and release to seek. Hover or tab to the line to reveal its waveform. The **Equalizer** button to the left of **Audio output** opens ten vertical bands and presets. Volume and mute control Stoctave's playback independently of the equalizer. The default volume shortcuts are Ctrl+Up and Ctrl+Down. The waveform can be disabled in Settings.
- Press **Ctrl+Shift+F** for Focus mode with blurred album art behind the player, or press **F11** for full screen. The spectrum and waveform controls are in **Settings → Appearance**.
- Double-click a track or use its **Play** action to play it while preserving the upcoming queue. Use **Play all** to start a folder, album, or playlist in order.
- Shuffle keeps repeated tracks and **Play next** in order when you turn it off. Repeat-all reshuffles each pass. **Previous** remembers 256 positions. Listening history stays separate.
- Choose a lyrics source and adjust its timing per track. Positive offsets delay the lines. Use **From your library** for forgotten favorites, unplayed albums and recent additions.

### Online sources and history

- In **Settings → Library**, apply **Offline mode** to stop streams and pause requests and uploads. **Connection checks** tests one destination at a time. Set an optional radio timer to advance to the queue. [Privacy, backups and provider controls](docs/privacy.md)

- The Song and Album pages offer **Online lookup** for details, artwork, and lyrics. Use **Discover → Radio** to find a station or enter a direct stream or playlist URL. Select a station and choose **Check connection** to test its address. Stations play live, while the upcoming queue holds tracks. Online requests start from an explicit action.
- Open **Settings → About** for release notes and update checks. On Windows, the portable updater verifies the published ZIP and installs after Stoctave closes. Automatic checking is opt-in.
- Type a query in the main search bar and select **Search online**, or open **Discover → Search**. The source selector defaults to Audius and also lists connected music servers. Queuing keeps a track reference. Stoctave resolves its audio when you play it.
- **Listening history** supports removing selected plays or clearing all history and play counts. **Settings → Library** links to history, watched folders, and backup controls.
- Use **Discover → Music servers** to browse a Navidrome collection by album, artist, recently added, most played, favorite albums, or genre where supported. Queue its tracks beside local files, or save both in the same Stoctave playlist. Stoctave starts offline and keeps saved track references when the server is unavailable. **Play local copy** can recover from a failed stream when the library has a matching file.
- **Import server playlist** and **Copy to music server** transfer one-way Navidrome snapshots. **Radio → Station library** imports, edits and exports saved stations. **Discover → Links** keeps album and show links and can open public ListenBrainz recommendations.
- **Identify this file** can use an installed Chromaprint helper and an AcoustID application key plus a user key when required. Both are entered for one lookup.
- In **Settings → Library → Listening history sync**, connect to ListenBrainz or choose one destination per music server for this session. Sharing and Now Playing both start off. [Eligibility, privacy and retry guidance](docs/history-sync.md)
- In **Discover → Music servers**, choose Original or an optional MP3 bitrate cap for the selected server. Playing shows the requested and reported rates separately.

## Performance

The [0.12.0 comparison](docs/verification-0.12.0.md) covers 100,000 synthetic rows, clocked playback, queue changes, rescan cost and 17 display configurations. The combined candidate measured 310 ms median first paint, 1.11 ms median search p95 and 45.82 ms median scroll and redraw p95. [Earlier measurements and protocols](docs/benchmarks.md) include limitations and workloads.

### Folder monitoring measurements

On a Debian 13 development host (AMD EPYC 9V74, virtual ext4, warm cache), a 15-track fixture library triggered three scans in ten minutes with polling and zero with the 0.8.0 event prototype, both idle and during repeat playback. With Qt offscreen, two seven-trial runs detected a copied three-track album in a median of 398 and 399 ms (382–443 ms overall). [Workload, build details and limits](docs/benchmarks.md#folder-monitoring-in-the-080-development-build)

## Test and build

```sh
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests -v
.venv/bin/pip install build
.venv/bin/python -m build
./packaging/build-deb.sh
```

FFmpeg generates the integration test music and is optional at runtime. See [contributing](CONTRIBUTING.md), [architecture](docs/architecture.md), [development notes](docs/unreleased.md), and [remaining checks](docs/limitations.md).

## Screenshots

[Desktop, compact and portrait before and after](docs/verification-0.14.0.md) · [Compact artist navigation](docs/stoctave-rail.webp)

| Portrait Focus | Wide Focus |
| --- | --- |
| <img src="docs/stoctave-focus-portrait.webp" alt="Cover above the track credits" width="160"> | <img src="docs/stoctave-focus-wide.webp" alt="Cover beside the track credits" width="640"> |

| Library | Player | Online and settings |
| --- | --- | --- |
| [First launch](docs/stoctave-first-launch.webp) | [Song](docs/stoctave-track.webp) | [Discover](docs/stoctave-explore.webp) |
| [Artists](docs/stoctave-artists.webp) | [Lyrics](docs/stoctave-lyrics.webp) | [Radio](docs/stoctave-radio.webp) |
| [Album and queue](docs/stoctave-album-queue.webp) | [Focus](docs/stoctave-focus.webp) | [Light theme](docs/stoctave-light.webp) |
| [Playlist](docs/stoctave-playlist.webp) | [Equalizer](docs/stoctave-equalizer.webp) | [About](docs/stoctave-about.webp) |
| [Music servers](docs/stoctave-servers.webp) | [History sync](docs/stoctave-sync.webp) | [Flatpak pilot](docs/flatpak.md) |
| [Network settings](docs/stoctave-privacy.webp) | [Connection checks](docs/stoctave-connections.webp) | [Privacy guide](docs/privacy.md) |
| [Compact](docs/stoctave-compact.webp) | [Portrait](docs/stoctave-portrait.webp) | [Brand assets](docs/brand/README.md) |

Capture these views from Qt with disposable recordings and artwork. The fixtures stay outside the shipping packages.

```sh
.venv/bin/pip install '.[screenshots]'
fixtures=$(mktemp -d)
.venv/bin/python tools/fixtures.py "$fixtures"
QT_QPA_PLATFORM=offscreen .venv/bin/python tools/capture.py "$fixtures" docs
```

Stoctave uses Qt 6, SQLite, and GStreamer. Geist and Geist Mono ship with the app. Stoctave is licensed under [GPL-3.0-or-later](LICENSE).
