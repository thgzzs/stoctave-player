# Stoctave 0.12.0

Overview, Albums, Songs and Favorites now share one header. Switch tabs or change the Albums view without moving your pointer. The tabs wrap together on narrow panes.

- **Queue** uses the same order for dragging and keyboard moves, including duplicate tracks and shuffled sessions. Undo the last move or removal from the queue menu.
- **From your library** separates confirmed editions and finds unfinished albums. **Add music** includes a library health report and an on-demand browser for embedded classical tags.
- **Settings → Audio** adds optional automatic headroom, a soft limiter, effects bypass and manual recall of saved tuning for a named output. Bypass can change loudness. The EQ popup warns about possible clipping.
- **Settings → Appearance** offers VU meters and an oscilloscope alongside the spectrum. Scope availability depends on the output exposing its latest PCM buffer. The mini player can remember its width and stay on top independently.
- **Music locations and backup** can keep three daily catalog and artwork snapshots. Audio files need their own backup. **Add music** can preview undo for the last file-tag batch during this session. Changed files are skipped.

The player still uses shared system output by default. [Test results and limits](https://github.com/thgzzs/stoctave-player/blob/v0.12.0/docs/verification-0.12.0.md) · [Privacy and recovery](https://github.com/thgzzs/stoctave-player/blob/v0.12.0/docs/privacy.md)

## Installation

- **Windows x64** — From Stoctave 0.7.1 or later use **Settings → About**. For a fresh installation extract the ZIP or 7z and open `Stoctave/Stoctave.exe`. Older versions need the [manual upgrade](https://github.com/thgzzs/stoctave-player/blob/v0.12.0/docs/windows.md#upgrade-from-the-old-archive-layout).
- **Debian 13** — Run `sudo apt install ./stoctave_0.12.0_all.deb`. The wheel and source distribution require system GStreamer and PyGObject.
- Verify downloads against `SHA256SUMS`. Back up the library before upgrading. Existing catalog and profile paths are unchanged.

The [published Windows upgrade check](https://github.com/thgzzs/stoctave-player/actions/workflows/published-upgrade.yml) uses a disposable Sonora 0.7.0 profile and a local Navidrome server to test saved sign-in. Live ListenBrainz and AcoustID verification, native large-library benchmarks and physical-device tests remain open.
