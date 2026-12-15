# Stoctave 0.13.0

Organize saved stations, look up streamed songs and convert local files.

- **Radio** — Choose **Open radio link** for a stream or playlist. Select **Find audio links on this page** to inspect a public webpage for explicit audio, Open Graph audio or playlist links. Script-only players may require a direct URL. Use **Station library → Edit station** to change the name, stream and backup URL or pin a favorite. Replacing a directory address detaches it from updates. Drag a saved row, press Alt+Up or Alt+Down, or use the station library menu. Moving across the favorite boundary changes the pin. Order is local to the profile.
- **Online lookup** — Open a song’s details to review MusicBrainz results. On remote tracks the selected fields appear separately below the original credits. Edit LRCLIB terms or try [optional search extensions](https://github.com/thgzzs/stoctave-player/blob/v0.13.0/docs/extensions.md). On Audius tracks, open the official track page to check whether the artist offers a download. Import a file you saved with **Import downloaded audio…**. The player does not save a playback stream.
- **Playback** — Hover or focus the seek bar to see the waveform. Finite streams build it as they play. Unheard positions remain blank. Live radio has no fixed timeline. Remote seeking allows approximate decoder positioning. Local files and CUE tracks retain accurate seeking. The spectrum settles and fades unless reduced motion is enabled.
- **Convert audio** — Select one or more complete local tracks and right-click **Tools → Convert audio**. Alternatively use **Add music → Tools** to pick files. Install a full FFmpeg executable on PATH separately. The Windows playback DLLs alone cannot encode files. Available encoders determine format choices. Pick a folder and preview the names. Library selections provide artist and album tokens. Direct file selection uses file stems and selection order. Conversion copies supported embedded tags, not library edits. Cover copying is limited to compatible embedded pictures in FLAC, ALAC, MP3 and AAC. Opus and Vorbis can also carry a JPEG or PNG front cover up to 8 MiB. WAV skips cover copying. After conversion, expand the report to see any differences in readable tags or embedded front covers. Fields that the tag reader cannot expose may be omitted. Use **Add music → Cancel library work** to stop a batch. Finished files remain, incomplete output is discarded and existing files are never replaced.

- **Interface** — Settings tabs and checkmarks follow the theme. A thin underline marks the clickable track title.
- **Search extensions** — Use **Add music → Tools → Manage extensions** to install metadata or lyrics search manifests. Review the destination and search terms before opening your browser.

## Installation

- **Windows x64** — From Stoctave 0.7.1 or later use **Settings → About**. For a fresh installation extract the ZIP or 7z and open `Stoctave/Stoctave.exe`. Older versions need the [manual upgrade](https://github.com/thgzzs/stoctave-player/blob/v0.13.0/docs/windows.md#upgrade-from-the-old-archive-layout).
- **Debian 13** — Run `sudo apt install ./stoctave_0.13.0_all.deb`. The wheel and source distribution require system GStreamer and PyGObject.
- Verify downloads against `SHA256SUMS`. Back up the library before upgrading. Existing catalog and profile paths are unchanged.
