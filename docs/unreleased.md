# Development notes

See [issue #17](https://github.com/thgzzs/stoctave-player/issues/17) for open work and acceptance checks.

## Stoctave 0.14.1

[Library controls and artist photo hotfix](release-0.14.1.md)

## Stoctave 0.14.0

[Release notes and installation](release-0.14.0.md) · [Desktop comparison and large collection measurements](verification-0.14.0.md)

## Stoctave 0.13.1

[Release notes and installation](release-0.13.1.md) · [Reordering measurements](verification-0.13.1.md)

## Stoctave 0.13.0

[Release notes and installation](release-0.13.0.md)

- **Radio** — Choose **Open radio link** for a stream or playlist. Select **Find audio links on this page** to inspect a public webpage for explicit audio, Open Graph audio or playlist links. Script-only players may require a direct URL. Use **Station library → Edit station** to change the name, stream and backup URL or pin a favorite. Replacing a directory address detaches it from updates. Drag a saved row, press Alt+Up or Alt+Down, or use the station library menu. Moving across the favorite boundary changes the pin. Order is local to the profile.
- **Online lookup** — Open a song’s details to review MusicBrainz results. On remote tracks the selected fields appear separately below the original credits. Edit LRCLIB terms or try [optional search extensions](extensions.md). On Audius tracks, open the official track page to check whether the artist offers a download. Import a file you saved with **Import downloaded audio…**. The player does not save a playback stream.
- **Playback** — Hover or focus the seek bar to see the waveform. Finite streams build it as they play. Unheard positions remain blank. Live radio has no fixed timeline. Remote seeking allows approximate decoder positioning. Local files and CUE tracks retain accurate seeking. The spectrum settles and fades unless reduced motion is enabled.
- **Convert audio** — Select one or more complete local tracks and right-click **Tools → Convert audio**. Alternatively use **Add music → Tools** to pick files. Install a full FFmpeg executable on PATH separately. The Windows playback DLLs alone cannot encode files. Available encoders determine format choices. Pick a folder and preview the names. Library selections provide artist and album tokens. Direct file selection uses file stems and selection order. Conversion copies supported embedded tags, not library edits. Cover copying is limited to compatible embedded pictures in FLAC, ALAC, MP3 and AAC. Opus and Vorbis can also carry a JPEG or PNG front cover up to 8 MiB. WAV skips cover copying. After conversion, expand the report to see any differences in readable tags or embedded front covers. Fields that the tag reader cannot expose may be omitted. Use **Add music → Cancel library work** to stop a batch. Finished files remain, incomplete output is discarded and existing files are never replaced.

## Stoctave 0.12.1

[Hotfix notes](release-0.12.1.md) cover Windows radio playback, MusicBrainz search and Audius stream compatibility.

## Stoctave 0.12.0

[Release notes](release-0.12.0.md) · [Layout, audio, package and performance checks](verification-0.12.0.md)

- The fixed library header keeps the same tab targets across four views.
- Queue moves share one shuffle rule. Catalog browsing and recommendations distinguish confirmed editions.
- Automatic headroom, soft limiting, output tuning, visualizations and rotating backups are optional.

## Stoctave 0.11.0

[Release notes](release-0.11.0.md) · [Network controls](privacy.md) · [Queue and audio measurements](benchmarks.md)

- Shuffle and repeat preserve queue occurrences across session saves. Previous history is bounded.
- Offline mode, delivery review, server diagnostics, local recommendations, lyric timing and timed radio share the existing catalog and playback engine.
- Gain staging, conflict confirmation and interrupted tag recovery have dedicated regression checks.

## Stoctave 0.10.0

[Release notes](release-0.10.0.md)

- [Session-only sharing controls](history-sync.md) route eligible server plays to Subsonic or directly to ListenBrainz. One bounded queue keeps original timestamps and holds ambiguous submissions for review.
- Server quality preferences apply to the next stream. [Flatpak](flatpak.md) runs in separate CI with offline startup and playback measurements.

## Stoctave 0.9.0

[Release notes](release-0.9.0.md)

- Library and Discover pages adapt to the width of the active pane. Focus mode rearranges art and credits to fit the space above the transport. Settings measures translated tab labels before switching to the section picker.
- Browsing skips redundant artwork work, sidebar reconstruction and empty album filters. Artist artwork comes from the local catalog in the same query as the track counts.
- The [screenshot gallery](../README.md#screenshots) includes compact, portrait, wide, light and dark layouts.

## Stoctave 0.8.0

[Release notes](release-0.8.0.md)

- Watched folders use debounced Qt directory notifications and periodic reconciliation. [Measure a scan](benchmarks.md#folder-scan-protocol)

- ListenBrainz holds a pending listen for review if the service might have received it without acknowledging it. Confirmed connection failures and rate limits retain their bounded retries. The listening-history dialog can resend an individual unconfirmed listen after you check your account history.

## Stoctave 0.7.1

[Release notes](release-0.7.1.md)

- Shared Geist roles cover page headings, navigation, controls, and track metadata. Geist Mono covers timings and audio readouts. Artists gains independent grid and list views, and album artwork moves between a side column and a compact header as space changes.
- Windows uses the `Stoctave` archive folder, `Stoctave.exe`, and a renamed bundled runtime module. Linux uses the `stoctave` command, Debian package, Python distribution, desktop entry, and icon. Existing profile locations, track keys and credential-store identifiers remain compatible.
- The first renamed Windows ZIP requires a manual installation from 0.7.0. In-app checks from 0.7.0 can open the release page. The renamed build uses its new archive format for subsequent updates.
- Discover replaces the Explore label. Song rows highlight across the table, and their number becomes Play or Pause while you hover. The sidebar wordmark fits the available width. Appearance shows accent swatches in a row and the active color behind its hex value. Desktop settings can mute app notices and the tray reminder.
- In Discover, compatible music servers can show recently added albums, most played albums, favorite albums, and albums by genre. Basic browsing remains available when an optional view is unsupported.
- **Find lyrics** checks the music server first when a server track has no local lyrics, with LRCLIB as a fallback. **Play local copy** can recover from a failed stream for the current queue occurrence using a confirmed recording ID or exact tags and close duration. It keeps the server reference saved.
- The ListenBrainz queue stores playback start times in Unix milliseconds and converts to seconds when submitting. Existing queued timestamps migrate once. Requests still go only to the opt-in account.

## Stoctave 0.7.0

- The **Stoctave** wordmark pairs the original S ribbon with a new octagonal frame. Existing profile paths, operating-system application IDs, package names, and credential keys remain compatible. [Windows upgrade instructions](windows.md#upgrade-from-061)
- **Explore → Discover** lets you search Audius or a saved music server. **Search online** in the main search bar follows that selection. Changing sources cancels the previous search. **Explore → Radio** continues to use Radio Browser.
- **Export portable playlist** writes a versioned `.stoctave.json` collection with local and CUE tracks, music server tracks, Audius, and radio. Import previews unresolved entries and offers folder mapping and server linking. The format preserves order and duplicates and excludes server credentials and temporary stream URLs. Standard exports report omitted entries.
- Music servers negotiate down from OpenSubsonic 1.16.1 to supported Subsonic versions through 1.13.0. Authenticated requests use fresh token salts. Unsupported extension discovery falls back to the base API. Koel and Ampache credential hints are in the connection dialog.
- MusicBrainz keeps confirmed no-matches on disk for 30 days by default and offers a manual retry. A confirmed song match stores its recording and release IDs separately. **Attach lyrics file** accepts UTF-8 or UTF-16 text and LRC, including its timing offset. Attached lyrics take precedence over the source file and LRCLIB.

- **Identify this file** uses an installed `fpcalc` helper and an AcoustID application key entered for that lookup. It sends the fingerprint and duration and lets you choose a recording and edition before previewing changed fields. Searches fall back to MusicBrainz tags when the helper is absent, the track is a CUE segment, or the key is left blank. The helper is separate from Stoctave packages.
- **Explore → Music servers** imports a Navidrome playlist as a new local copy. **Manage playlist → Copy to music server** previews matching server entries and the count omitted, then creates a new list. Both directions preserve duplicate occurrences and order. A different server or an older Navidrome version may lack the verified playlist endpoints or form POST.
- **Explore → Radio → Station library** can rename and unsave stations or import and export versioned station lists. The export uses Radio Browser IDs or credential-free direct addresses. **Explore → Links** opens saved Bandcamp album and Mixcloud show links in the browser. Public ListenBrainz recommendation playlists use confirmed MusicBrainz IDs or exact title and artist matches from the catalog.
- **Settings → Library → ListenBrainz** lets you opt into sharing listens from newly started tracks. A listen qualifies after half its duration or four minutes of observed playback, whichever comes first. Artist, title, album, original start time, and any confirmed recording ID go to the service. Your token stays in memory. Pending submissions survive a restart and resume for the same account when you reconnect. The queue is capped at 500 entries. Removing local plays also removes their pending submissions. Already-submitted or in-flight listens can be managed on ListenBrainz.

The [issue #11 checklist](https://github.com/thgzzs/stoctave-player/issues/11) records earlier coverage. Jamendo needs confirmation that the desktop credential flow is permitted for a distributed app, plus a registered test credential to validate attribution, quotas, and streaming. Live AcoustID matching needs a user key. Live ListenBrainz submission needs a consenting test account. The published 0.7.0 Windows runtime was previously verified against a profile from 0.6.1. Last.fm follows live ListenBrainz account verification. Wikimedia Commons requires per-image author, source, license and attribution, so existing cover sources stay in place. Discogs remains conditional on a demonstrated edition-matching gap. [Jamendo API terms](https://devportal.jamendo.com/api_terms_of_use) · [Commons license metadata](https://attribution.wikimedia.org/attribution-signals/license.html) · [ListenBrainz submission rules](https://listenbrainz.readthedocs.io/en/latest/users/api/core.html#post--1-submit-listens)

Navidrome 0.64.2 was exercised on Linux with a temporary loopback server and generated music. The connector accepted valid token authentication, rejected a wrong password, discovered extensions, paged albums, searched tracks, and fetched artwork. GStreamer opened and sought in the original stream and played a local FLAC after the server was stopped.

Navidrome 0.64.2 also passed private playlist creation and a fresh-profile round trip with three entries, including a duplicate. Airsonic-Advanced 10.6.0 negotiated Subsonic 1.15.0. On a local fixture library it passed album pagination, artist browsing via the legacy index, song search, cover art, audio playback, and recovery to local playback. Its tested stream was non-seekable. Real `fpcalc` 1.6.2 fingerprinted a generated FLAC. AcoustID response and ListenBrainz submission tests use fixtures because they require provider keys or an opt-in account. Public ListenBrainz playlists were checked against the live endpoint.

Koel and Ampache passed generated or documented demo sign-in, album pagination, artist browsing, song search, artwork, streaming and switching back to a local file on Linux. Koel sought to five seconds. Ampache's tested stream reported no seek support. Disconnect recovery was reproduced on the local Navidrome and Airsonic-Advanced fixtures. The tested versions and accounts do not establish support for every server configuration. [Koel Subsonic setup](https://docs.koel.dev/usage/subsonic) · [Ampache demo service](https://ampache.org/docs/clients/demo-server/)

### Development-host benchmark

The same Linux host ran seven offscreen Qt launches for each revision, an indexed search workload against 100,000 synthetic tracks, and one 26-second FLAC through a synchronized software sink.

| Measurement | 0.6.1 baseline | 0.7.0 preview |
| --- | ---: | ---: |
| First paint median | 271.5 ms | 248.9 ms |
| First paint memory median | 88.5 MiB | 88.6 MiB |
| Indexed search p95 | 0.80 ms | 0.75 ms |
| FLAC steady memory | 34.4 MiB | 34.4 MiB |
| FLAC process CPU | 245.5 ms | 259.7 ms |

These are development-host observations. The single playback sample does not establish a CPU trend. Native packaged startup, scrolling, local and remote time to first audio, and the first Windows upgrade remain release checks.

## Desktop revision in 0.6.1

- The main search bar offers **Search online** after you enter a query. **Explore → Discover** searches Audius. Queue edits keep online track references and wait for playback before opening a stream.
- Albums use a shared heading and view toggle for artwork and album lists. Artwork tiles fill with a blurred copy of their cover. Favorites show a filled heart, while buttons reserve the focus outline for keyboard navigation.
- Radio plays the selected station directly and offers **Check connection** for DNS, proxy, timeout, HTTP, and certificate errors. The app ships with no default station. Saved stations and mixed playlists stay available.
- Settings group playback visuals under Appearance and add a Library tab for music locations, backups, and listening history. History supports deleting individual plays or clearing the complete log and play counts.

## Explore and playback

- **Explore** appears after Folders in the navigation. Audius, Radio, and Music servers use the centre pane. Favorite, rating, queue, and playlist actions use Stoctave’s local catalog across sources.
- Timed lyrics wrap and scroll on both the Song page and the sidebar. Active lines crossfade and following respects Reduce motion and manual scrolling. Both spectrum views interpolate on the same normalized scale.
- Windows streams use the configured CA bundle and the Windows trusted server root store. MusicBrainz respects a provider cooldown and retries a short interruption once.

## Consolidation

- **Explore → Radio** searches station names, countries, languages and genres. Try `SomaFM` or `Groove Salad`. **Open stream URL** accepts the broadcaster’s direct audio or station playlist link, such as `https://ice2.somafm.com/groovesalad-128-mp3`. Stoctave keeps alternate directory URLs, refreshes an obsolete directory address, and reports HTTP errors, web pages and certificate failures separately. A station plays live until you stop it or choose Next.
- Enter a track title or artist in **Explore → Discover** and select **Search Audius** or press Enter. Use `chill` as a quick catalog check. An empty search, results with playback restrictions, and provider connection errors have separate messages. Audius searches its own public catalog. Local search stays offline under the main search bar.
- Opening a profile uses one indexed read for startup settings, and the update timer runs only when automatic update checks are enabled.

## Optional online sources

- **Online lookup** on Song and Album requests edition matches from MusicBrainz and previews each changed library field. Album lookup applies common release fields to the selected album. **Find cover** previews Cover Art Archive artwork before replacing the displayed cover. You can still restore the embedded artwork from the track menu. **Write library details to file** uses the separate tag review and save flow.
- **Find lyrics** on Song previews a LRCLIB candidate with its track, artist, album, and duration. Local lyrics take precedence. Accepted lyrics stay in the library and can sync in the Playing inspector.
- **Explore → Radio → Open stream URL** plays direct HTTP or HTTPS radio. **Saved stations** reopens favorites. Radio Browser search accepts station name, country, language, or genre. The Playing inspector distinguishes the station from its reported song, offers a retry, and can save the reported title and artist as a bookmark.
- Radio Browser search uses the directory’s resolved stream when available. Stoctave resolves PLS and M3U station playlists and tries their alternate links on reconnect. Windows also packages the GStreamer HLS demuxer and MPEG transport stream parser.
- The seek bar is disabled for radio. Stoctave tries at most two reconnects per manual play and keeps the queue intact after a failure. A restored station remains stopped until you choose Play.
- Stoctave contacts providers only from an online action. Metadata candidate and cover response caches are bounded in memory. Manual playlists can contain local tracks, server tracks and live stations.

### Music servers and mixed playlists

- **Explore → Music servers → Connect music server** connects a Navidrome server through OpenSubsonic. Enter its final HTTPS address, including any configured reverse-proxy path. HTTP is accepted for a trusted local server. The browser pages through Albums, Artists and song search. Open an album to see its tracks and load its cover on demand.
- Play server tracks through Stoctave’s audio engine or add them to the same queue and manual playlists as local tracks. Ratings, favorites and playlist edits are saved in Stoctave. A saved server track retains its title, artist and server label when disconnected. Stoctave keeps the queue intact after a failed stream. **Retry server track** and **Sign in** are available from Now Playing and Track details.
- Starting Stoctave with a restored server track leaves it stopped. On Play, Stoctave authorizes a fresh request for the original audio. The seek control becomes available when GStreamer reports seek support. The output inspector shows negotiated audio. Server transitions restart decoding and have no gapless guarantee.
- Passwords stay in memory for the session, with optional Windows Credential Manager or Linux Secret Service storage through `secret-tool`. Backups retain server profiles and playlist references. On a new computer, sign in again. M3U, M3U8 and PLS export includes local files and displays the number of omitted server entries.
- **Explore → Discover** searches public Audius tracks by name without asking the listener for an account. Choose tracks to play, queue, favorite or add to a Stoctave playlist. Each saved item keeps its title, artist and Audius ID. Playback resolves the stream on demand. Gated, unlisted and unavailable search results stay out of the playable list.
- Server-side favorites and playlist synchronization remain future work.

## Changes after 0.5.0

- Album cards, Now Playing and Focus fade the artwork’s edge colors to transparency within each cover’s padding. **Settings → Appearance → Show album covers in the queue** also controls the artwork beside current and upcoming entries. Current and upcoming queue tracks show covers, titles, and artists. Mouse-wheel scrolling eases between positions and follows the reduced-motion setting. Trackpad scrolling keeps the platform’s own gestures.
- Undo the last committed reorder or removal of a manual playlist from **Manage playlist**. Undo persists between launches and preserves track order and duplicate occurrences. Adding tracks clears the saved undo for that playlist.
- The Search page has an optional **Include similar matches** toggle. Stoctave tries the normal indexed query first and searches a bounded set of candidates for common accent differences and typos when it finds no exact track matches. Use `path:"Live Demos"` to match a filename or directory.
- An unavailable queue selection or track detail shows the affected directory and offers retry or relinking actions. Backup restore previews the track and playlist counts and lists watched folders before replacement.
- Resume a canceled ReplayGain batch from **Add music**. Track scans reuse completed results during the current session. A resumed album scan runs the album pass again so its gain is measured across the full album. Saving tags still requires explicit confirmation.
- The analyzer pauses spectrum messages when Stoctave is hidden or minimized. Waveforms reuse up to 512 saved peak envelopes across sessions. The waveform worker keys them by file revision and CUE range.

## Desktop interface

- **Settings → About** includes credits, release notes, version history and **Check for updates**. Optional automatic checks run at most once a day and can be enabled in About. The Windows portable ZIP updater checks the published archive digest, stages a replacement, closes Stoctave, then replaces its launcher and runtime and reopens the app. Linux packages can be updated through their usual installation method.
- An explicit Windows quit closes the launcher’s process group. The launcher allows up to 12 seconds for workers and playback to shut down, then ends the group if it is still running. If **Keep playing when the window is closed** is enabled, choose **Quit Stoctave** from the tray icon or the player menu before replacing the files.
- The playback timeline uses a thinner line and keeps the existing hover waveform and pointer target.


- The transport is translucent. Repeat has distinct off, queue, and one-track states, with an accented outline for both active states. Play and pause use a lit gradient. A live, muted spectrum sits behind the track title and can be turned off in Audio settings.
- Focus and full-screen views fill the background with a cached, blurred album cover. **Ctrl+Shift+F** opens or exits Focus. The equalizer has shaded slider handles with a visible zero line. Menus and library tables have rounded, theme-aware edges and more labels are available in Brazilian Portuguese.

- Settings fill the player window with Appearance, Audio, Desktop and Shortcuts tabs. Appearance previews theme, accent and scale before applying. English and Brazilian Portuguese can be selected without restarting. The sidebar wordmark uses the same bundled Geist Semibold as the exported Stoctave lockup.
- Dark, light and OLED restore the original lavender defaults. Custom accents still tint neutral surfaces across the waveform, navigation, settings, fallback artwork and running app icon. The window has rounded corners in restored frameless mode. Library and Settings animations fade current content and respect reduced-motion settings.
- The desktop transport shows previous, play/pause, next, shuffle and repeat, followed by the timeline, track information and volume/output controls. Narrow windows wrap those groups into two rows. Settings forms wrap and the equalizer reflows at larger text sizes. Play and pause update transport state without rebuilding track or inspector widgets.
- The seek timeline reveals a taller waveform above and below the line on hover, keyboard focus, or while seeking. Reduced-motion mode shows and hides it immediately. The **Equalizer** button immediately to the left of **Audio output** opens a floating ten-band equalizer with vertical sliders and presets. Both buttons remain visible in compact layouts. Band changes apply while listening and are stored with the profile.
- In **Settings → Desktop**, enable **Keep playing when the window is closed** to send Stoctave to the notification area. The tray menu restores the player, controls playback or quits. This setting is available when the desktop provides a system tray.
- The Windows taskbar thumbnail offers previous track, play/pause and next track. The buttons follow playback and queue state. The notification area retains its separate controls when the player is hidden there.
- The Song page keeps artwork and file details in the main pane when showing the current track. The Playing inspector keeps the output, processing and queue information visible. Album pages use a compact cover and show tagged disc and track numbers without repeating the album title in every row.
- Linux exposes player state, metadata and media controls through the local MPRIS session bus when one is available.

## Playback

- Master volume and mute control the audio output independently of DSP. Shared-mode Windows playback uses the native WASAPI stream control. Other outputs can use their native volume interface or fall back to software gain after the PCM queue. Volume and mute persist across songs and output changes. Equalizer sliders apply while dragging, and switching from Flat to a preset keeps the current stream open.
- Playing an individual track preserves the upcoming queue. **Play all** starts a folder, album, or playlist in order. **Play next** and **Add to queue** edit the queue explicitly.
- Waveform analysis uses its own audio-only decode pipeline with a bounded fallback if the first decoder produces no envelope. The Windows preview tests repeated Matroska waveform generation while playing the same file through a software sink, separately from the extracted player's codec checks.
- On Windows, the portable build registers an operating-system media session. Now Playing shows the title, artist, album and available artwork. The session accepts play, pause, next, previous, stop and seek commands. The app retains its in-window media-key shortcuts when the bridge is unavailable.
- The engine stages the next file before playback begins. Software tests cover exact PCM across a FLAC-to-WAV transition, decoder output across additional formats, recovery after malformed audio, and gain changes at the next stream boundary.
- Stoctave indexes single-file and multi-file CUE sheets as logical tracks. Each logical track has its own playlist, history and rating identity. Playback and seeking honor INDEX 01 boundaries. Adjacent tracks in the same file can reuse the decoder on automatic advance. Standard playlist export references the original audio files for CUE entries.
- The track menu can measure ReplayGain for selected files, CUE segments or an entire available album. Analysis uses GStreamer’s ReplayGain algorithm at an 89 dB reference and caches a gain and analyzed sample peak separately from file tags. The explicit preview-and-save action supports FLAC and Ogg Vorbis. Album mode uses a common album gain when available, followed by track gain or unity if no gain is available. The cached fallback gain is constrained using the analyzed peak and positive preamp.
- When the monitor reports that a selected audio device was removed, or its sink reports a resource error, playback reopens at the current position on the system default. The preferred device stays saved. Stoctave reports its return and lets you choose when to switch back.

## Library

- Album and folder pages and smart playlists can be pinned to Home. **Edit pins** reorders or removes pins. Smart playlist pins open the saved filter, so they continue to reflect the current library.
- **Play file…** in Add music indexes and plays the selected file without adding a watched folder. **Add audio files…** continues to index files for later. Manual playlists show unavailable occurrences in their saved order. **Play all** skips an unavailable opening track and leaves it in the queue.
- Drag tracks from a library or playlist table into the open **Queue**. Select several queued tracks to drag them together, press Alt+Up or Alt+Down to move them, or press Delete to remove them. The queue menu can undo a removal or clear, and save the current track and the remaining order as a playlist with duplicate occurrences. Tracks marked unavailable stay in the queue and are skipped when advancing to an available track.
- Rescans distinguish missing files from unavailable locations. In **Music locations and backup**, **Relink folder…** previews the two paths and counts matched, missing, and conflicting tracks. Confirmed matches commit together and keep their track IDs and history. An unavailable track's menu offers a retry and, for watched sources, a route to locate the folder. **Review replacement…** compares a single audio file candidate. Two already-indexed entries keep their own IDs.
- Tag editing shows before-and-after values for each file. Artist and genre fields accept semicolon-separated values. Saving stages a sibling copy and replaces the source after checking it again for changes. Files with hard links, read-only files, and files locked against replacement can be skipped with a per-file error. Successful changes are reindexed. CUE titles and performers are edited in the CUE sheet.
- **Cancel library work** is available in the Add music menu while a scan or maintenance job is active. Completed batches are kept. Tag analysis, file copy and tag saves run off the UI and audio threads.

## Verification limits

The Windows verification matrix covers the remaining device and output checks. ReplayGain analysis currently covers mono and stereo source files. A canceled album scan can be restarted as a full album measurement, and completed track scans are reused. CUE continuation still uses a boundary seek, and sample-exact tests measure decoded PCM rather than wall-clock audio continuity. A different source or gain can require a decoder restart. External playlist segment interchange remains open.
