# Stoctave 0.12.1

This hotfix addresses radio playback on Windows, MusicBrainz searches and Audius streams.

- **Radio** now includes the Windows decoder that separates ICY station metadata from audio. Stoctave can request audio alone if the decoder is missing or a connection fails. Playlist resolution no longer consumes the stream startup timer. For Zeno, use **Open stream URL** with the station’s direct stream.zeno.fm address.
- **MusicBrainz** retries short service interruptions and shows how long to wait after a longer refusal. A busy response never counts as a missing song. If a search finds no usable release, the player can try simpler terms. Choose **Online lookup → Edit MusicBrainz search…** to adjust the title, artist and album or paste a MusicBrainz recording link. Review the result before applying any changes. Search uses text or a recording ID and does not upload audio.
- **Audius** accepts larger search pages and retries without a byte range when a public media host rejects the initial probe. Private and restricted tracks remain unavailable.

Use **Settings → Library → Connection checks** to test MusicBrainz, Radio Browser or Audius separately. Each check uses a fixed query. A directory can respond even when a specific station or track is offline. Provider tests use controlled responses and local streams. Live service availability varies.

## Installation

- **Windows x64** — From Stoctave 0.7.1 or later use **Settings → About**. For a fresh installation extract the ZIP or 7z and open `Stoctave/Stoctave.exe`. Older versions need the [manual upgrade](https://github.com/thgzzs/stoctave-player/blob/v0.12.1/docs/windows.md#upgrade-from-the-old-archive-layout).
- **Debian 13** — Run `sudo apt install ./stoctave_0.12.1_all.deb`. The wheel and source distribution require system GStreamer and PyGObject.
- Verify downloads against `SHA256SUMS`. Back up the library before upgrading. Existing catalog and profile paths are unchanged.

The [published Windows upgrade check](https://github.com/thgzzs/stoctave-player/actions/workflows/published-upgrade.yml) uses a disposable Sonora 0.7.0 profile and a local Navidrome server to test saved sign-in. Live ListenBrainz and AcoustID verification, native large-library benchmarks and physical-device tests remain open.
