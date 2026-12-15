# Architecture and research

## Interfaces

| Component | Responsibility |
| --- | --- |
| `app.py` | Qt window, routing, interactions, presentation of playback state and background scan coordination |
| `ui.py` | Theme tokens, artwork cache, icons, keyboard-operable widgets and paginated table model |
| `responsive.py` | Viewport spacing, two-group layouts, active Discover page sizing and Focus mode geometry |
| `settings.py`, `i18n.py` | Integrated settings tabs, palette preview and offline interface translations |
| `folders.py`, `scan_trace.py` | Qt directory events, retry timers and opt-in scan markers |
| `library.py` | SQLite schema, search, incremental indexing, metadata reads, playlists, and backups |
| `listenbrainz.py`, `listenbrainz_ui.py`, `navidrome.py` | [Opt-in history](history-sync.md), session routes, one dispatcher, rate limits, provider requests and streaming quality |
| `playback.py` | GStreamer adapter, device monitoring, DSP, bounded track playback and audio handoff |
| `queue_model.py` | Per-occurrence ranks in shuffled sessions, Play next priority, repeat refills and the 256-entry Previous limit |
| `conversion.py`, `extensions.py` | On-demand local encoder jobs and [declarative searches](extensions.md) |
| `sources.py`, `connectivity.py` | Source selection, lazy stream resolution, radio timer, network policy and redacted connection reports |
| `matching.py` | Recording and release evidence, confirmed local and server candidates and local discovery queries |
| `cue.py`, `loudness.py`, `tags.py` | Local CUE parsing, cached ReplayGain measurements and transactional file-tag updates |
| `windows_media.py`, `packaging/windows-media.cpp` | Optional Windows SDK media session. A background worker publishes state and native messages return commands to Qt. |

GStreamer keeps decoding, audio timing and buffer delivery in its own streaming threads. Qt polls bus events on the GUI thread. A guarded handoff supplies the next URI to `playbin3` before the current track finishes. CUE playback uses the original file with a decoder-enforced start and stop time. Rescans, relinks, tag writes and loudness analysis share a single background library worker slot. SQLite uses WAL and imports are committed in small batches. The table model requests 200 rows at a time and keeps six pages. The in-memory artwork cache is bounded by both image count and bytes.

## Layout and scaling

Qt lays out widgets in logical pixels. Text scale changes font metrics and the target sizes of controls. Device pixel ratio determines the backing resolution of artwork. Avoid applying both to the same layout dimension.

The main window decides when to show a single pane. Within it, each page uses its own width. The toolbar responds to splitter changes, action groups measure their translated children, and the track view reserves the duration and number columns before allocating optional metadata. Reflow keeps the live table, selection, playback queue and pending Discover requests in place.

To check a fractional scale on Linux, run `QT_QPA_PLATFORM=offscreen QT_SCALE_FACTOR=1.5 python -m unittest discover -s tests -p test_responsive.py`. The test uses enlarged Portuguese text, long titles and an isolated catalog. Check mixed-DPI monitor transitions separately on the desktop.

## Music folder changes

Qt registers directory watches before the background worker enumerates their contents. The worker submits batches of up to 128 names to the Qt thread. The watcher waits for 350 ms of quiet, with a 1.5 second deadline for a continuous burst. An event pass skips already watched child trees in both the walk and indexed catalog ranges. New trees are traversed recursively. A separate event for an existing child still runs. An active worker retains pending paths until it finishes. Unwatching a root drops its pending events and registrations unless another root covers them.

Directory notifications can miss in-place edits and remote changes. Full reconciliation runs at startup, on request and every 30 minutes. Missing watches and rejected registrations trigger a three-minute retry for the affected roots. The catalog directory itself stays out of Qt watches to avoid a feedback loop from SQLite journal activity.

## Playback foundation

| Candidate | Strengths | Integration decision |
| --- | --- | --- |
| Audacious | Mature gapless, ReplayGain, EQ, plug-in architecture and native frontends. Linux package launches headless and recognizes the reference FLAC. | A Stoctave frontend could be an Audacious interface plug-in. Its overlapping playlist, metadata, configuration, and UI lifecycle would also become integration concerns. Revisit if native output or platform priorities change. |
| DeaDBeeF | Modular player with broad format and DSP support and an existing API for plug-ins. | An upstream fork or GUI plug-in is viable. This would couple Stoctave to a second application lifecycle and its component licenses. |
| Strawberry | Qt frontend and GStreamer, mature collection features, strong local-library precedent. | Independent Stoctave UI and catalog retain the useful GStreamer substrate without adopting an additional complete player. |
| Qmmp | Lightweight Qt player with distinct decoder, output, and effects plug-ins. | Useful alternative for a native plug-in architecture. The GStreamer device monitor and application-level pipeline provided a simpler integration here. |
| GStreamer | Embeddable, independent clock and pipeline, dynamic decoders and outputs, controllable DSP and gapless handoff. | Selected. Tests exercised indexed metadata, 96 kHz playback, exact decoded samples, seeking, transitions, and DSP through this API. |
| FFmpeg | Broad decoding, robust probes and media conversion, LGPL/GPL according to configuration. | Used for test fixtures and optional local conversion with a separately installed executable. GStreamer can use platform-packaged gst-libav decoders while retaining device and DSP integration. |

Sources: [Audacious project and feature list](https://github.com/audacious-media-player/audacious), [DeaDBeeF project](https://deadbeef.sourceforge.io/about.html), [Strawberry project](https://github.com/strawberrymusicplayer/strawberry), [Qmmp project](https://qmmp.ylsoftware.com/), [GStreamer playbin3](https://gstreamer.freedesktop.org/documentation/playback/playbin3.html), [GStreamer gapless playback design](https://gstreamer.freedesktop.org/documentation/additional/design/playbin.html), [FFmpeg licensing](https://ffmpeg.org/legal.html).

A C++ Qt 6 frontend could reduce interpreter and binding overhead. Qt Quick would be appropriate for heavier transitions and animation, at the cost of another scene graph and application layer. The first implementation uses native Qt Widgets via PySide6 to validate the complete request path and keep keyboard and windowing behavior in Qt. Rust would still need the same native toolkit and audio stack. The current implementation has no web runtime.

## Reference study and design decisions

| Reference | Observations and implications |
| --- | --- |
| Juxtopposed Spotify Redesign | Reviewed the published Figma cover and frames across the 19:27 supplied video. The tour emphasizes navigation ownership, album and artist hierarchy, compact table rows, artwork-led history, an optional right panel, consistent icons, and progress and playback feedback. The public cover and walkthrough informed the original build. The desktop refinement also uses the uploaded Library, Playlist, Song, album grid, Now Playing, and standalone transport PNG exports. |
| Spotify desktop | The supplied video includes the actual Spotify desktop UI alongside the proposed redesign. Spotify’s published desktop update documents library navigation, Now Playing, and keeping a larger browsing area available. Interaction with an installed Spotify client was unavailable. |
| Winamp | Reviewed all 19 supplied image references, including library taxonomy, artwork and creator pages, compact transport, dense list views, blue structural surfaces and the visual distinction between navigation and content. Stoctave adapts those strengths to a local collection. |
| Audacious and DeaDBeeF | Their documentation favors quick local access, persistent playback controls and straightforward output/effects selection. Audacious 4.4.2 also ran headless with the FLAC fixture. |
| foobar2000 and AIMP | Their public documentation makes ReplayGain, output settings and codec support explicit. Stoctave reports source metadata and negotiated sink input separately. |
| Strawberry, Qmmp and MusicBee | Project documentation emphasizes library organization, metadata and compact browsing, informing the Songs, Albums, Artists, Genres and Folders views and track context menu. |

Sources: [Figma community reference](https://www.figma.com/community/file/1376999463181735262/spotify-redesign), [design walkthrough](https://www.youtube.com/watch?v=suhEIUapSJQ), [Spotify desktop update](https://newsroom.spotify.com/2023-06-20/spotify-desktop-experience-redesign-your-library-now-playing-views-customize/), [foobar2000](https://www.foobar2000.org/), [AIMP](https://www.aimp.ru/), [MusicBee](https://www.getmusicbee.com/).

Stoctave uses dark violet-gray surfaces, a lavender accent, a compact sidebar, and gradient glass surfaces tinted by local artwork. The library grid adapts to available width. Playlists with room for two columns show a generated artwork collage and artist links beside the track list. The Song page gives local lyrics, track artwork, and file details a dedicated view. The floating transport puts controls and progress on the left, track details in the center, and audio controls on the right. Navigation crossfades and artwork-tint transitions can be disabled with Reduce motion. The sidebar and exported wordmark pair the same Geist typography with the S-shaped ribbon inside an octagonal frame.

## Licensing and attribution

Stoctave uses the system GLib, GStreamer, GStreamer plug-ins, and PyGObject. Qt and the PySide6 bindings are installed separately under their upstream terms. Python, SQLite, and Mutagen retain their respective upstream licensing. Stoctave uses Geist and Geist Mono for interface text and time readouts. The wheel, Debian package, and Windows bundle include both variable fonts and their SIL Open Font License 1.1 notice. [Geist project](https://github.com/vercel/geist-font) · [Bundled font license](../src/stoctave/fonts/OFL.txt).

The Debian package and wheel contain Stoctave source and the Stoctave icon. They refer to external dependencies and do not ship binaries or source from the alternate players evaluated above. GStreamer plug-ins can have different licenses, and distribution builders should check those shipped in their environment.
