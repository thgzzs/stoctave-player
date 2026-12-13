# Stoctave 0.10.0

Choose how your music server handles playback history and streaming quality. Sharing starts off. Local playback still works offline.

- **Listening history sync** is available in **Settings → Library** and **Discover → Music servers**. For each server, choose **Off**, **Send to server**, or **Send directly to ListenBrainz**. Now Playing notifications are optional and expire in memory. The dispatcher stops polling when the queue is idle.
- **Offline listens** keep their original account, route and timestamp. The player counts advancing playback and excludes pauses, buffering and seek jumps. Check your provider's history before retrying an unconfirmed delivery.
- **Streaming quality** defaults to Original. Select an optional MP3 cap per server. Playing shows what was requested and whether a bitrate was reported. The player rechecks seeking when a stream changes.
- **Flatpak** is a separate experimental build. Debian remains the supported Linux release package.

[Listening history and privacy](https://github.com/thgzzs/stoctave-player/blob/v0.10.0/docs/history-sync.md) · [Flatpak pilot](https://github.com/thgzzs/stoctave-player/blob/v0.10.0/docs/flatpak.md) · [Remaining checks](https://github.com/thgzzs/stoctave-player/issues/17)

## Installation

- **Windows x64** — From Stoctave 0.7.1 or later use **Settings → About**. For a fresh installation extract the ZIP or 7z and open `Stoctave/Stoctave.exe`. Older versions need the [manual upgrade](https://github.com/thgzzs/stoctave-player/blob/v0.10.0/docs/windows.md#upgrade-from-the-old-archive-layout).
- **Debian 13** — Run `sudo apt install ./stoctave_0.10.0_all.deb`. The wheel and source distribution require system GStreamer and PyGObject.
- Verify downloads against `SHA256SUMS`. Back up the library before upgrading. Existing catalog and profile paths are unchanged. The Windows upgrade check now covers a disposable Credential Manager entry on a hosted runner.
