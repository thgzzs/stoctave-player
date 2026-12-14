# Listening history and streaming quality

Open **Settings → Library → Listening history sync** or **Discover → Music servers → Listening history sync**. The controls apply to this session. The app starts with sharing off. No new daemon, account or background connection is required for local playback.

![Listening history controls](stoctave-sync.webp)

## Choose a destination

- **ListenBrainz** — Connect with a user token to share eligible local and Audius listens. The token stays in memory. The payload contains the artist and track title, album if present, the playback start time and a confirmed MusicBrainz recording ID when available.
- **Off** — Each personal music server starts here, including when ListenBrainz is connected. Local favorites and play history still work.
- **Send to server** — The player signs in to the selected profile and sends its song ID and start time using Subsonic. Your server may forward plays to services you configured there. Review its settings first.
- **Send directly to ListenBrainz** — Connect to ListenBrainz first. The player uses the same metadata allowlist as for local tracks. It sends no scrobble to the music server.

Choose a route before playing a track. Changing the destination does not move existing listens. Choose **Also share Now Playing** separately for temporary notifications. They expire after eight seconds if unsent and never enter the saved queue. Switching tracks or pausing drops a waiting notification. A request already received by a provider cannot be withdrawn.

## When a play qualifies

The player samples advancing media time against a monotonic clock. It skips pauses, buffering, seek jumps, stalled positions and long gaps between samples. It excludes radio and unknown durations. For supported tracks of at least one second, ListenBrainz uses half the duration or four minutes, whichever comes first. A 30-second recording can qualify after 15 seconds. Stoctave uses a conservative rule for server forwarding, requiring a duration strictly over 30 seconds before applying the same listening threshold. Forwarding services may have additional rules.

## Offline and retry behavior

The SQLite queue retains up to 500 events across all accounts. At capacity an ordinary pending event from the same account and route is removed first, then the oldest ordinary event elsewhere. In-flight and uncertain events are protected. If all 500 are protected the new listen is discarded. The dialog shows totals for pending, failed and unconfirmed events and counts discards without listing song metadata for them. Clearing uploads resets this counter. [Offline mode](privacy.md) suspends delivery. Deleting local history deletes its pending listens. A queued play keeps its playback identity, metadata, original destination, account and millisecond timestamp. For server tracks the destination key includes the profile ID, endpoint and username. Reconnect to that same destination and account after restarting. The player does not send old events to a replacement profile. Older ListenBrainz entries retain their original account and timestamp.

One dispatcher claims one event before a request. It holds no database write lock while sending. ListenBrainz receives whole Unix seconds and Subsonic receives milliseconds. Rate limits delay new and pending work for that service and account. Confirmed temporary failures back off for up to eight attempts. A sign-in or permission failure pauses the affected destination. Idle sessions stop polling when there is no work.

If a connection fails after submission, **Delivery unconfirmed** means a provider may already have accepted the listen. Check the provider's history before choosing **Retry selected listen**. Remote providers can still create duplicates. Clearing pending uploads affects all accounts on this device and leaves local play history intact.

## Per-server streaming

In **Discover → Music servers**, select a profile and choose **Original** or a requested MP3 rate. Original requests raw audio. Other choices request a maximum of 96, 128, 192, 256 or 320 kbps on the next stream. The server can ignore the request. The Playing panel shows the requested setting and the stream bitrate reported by GStreamer, or marks it unverified. That value can vary and is independent of output device format. Remote files do not enter the local waveform scanner.

## Verification

An isolated Navidrome 0.65.0 instance on loopback indexed a generated 34-second FLAC. All external integrations were disabled. Stoctave read the recent, frequent, starred, genre and genre-album views. Now Playing returned the test title without changing the count. A completed submission incremented it once, retained the supplied millisecond timestamp and made the song's album appear in Most Played. A second dispatcher pass found no duplicate. FFprobe identified the original as FLAC and a requested 128 kbps response as MP3 at 128,000 bits/s. During a separate timed player run with a clocked software sink and a pause, the queue accepted the listen after 17 seconds of advancing audio.

The [dispatcher tests](../tests/test_listen_sync.py) use isolated catalogs and controlled responses. The [server tests](../tests/test_navidrome.py) exercise HTTP range playback, transcoding fixtures, reconnect, offline playlists and a delayed failure after switching back to a local track. Live third-party forwarding, a consenting ListenBrainz account and physical output still require separate checks.

[ListenBrainz JSON](https://listenbrainz.readthedocs.io/en/latest/users/json.html) · [OpenSubsonic scrobble](https://opensubsonic.github.io/docs/endpoints/scrobble/) · [Stream parameters](https://opensubsonic.github.io/docs/endpoints/stream/)

## Server checks for 0.10.0

On an isolated Navidrome 0.65.0 server, a Now Playing notification left the play count unchanged. A completed submission advanced it once and preserved the original millisecond timestamp. A separate timed player run with a pause confirmed automatic submission during playback. A raw FLAC and a 128 kbps MP3 request produced distinct streams. No external forwarding or personal listening account was used.

On a disposable Koel 10.0.0 instance with 15 generated tracks, sign-in with the generated Subsonic key negotiated 1.16.1. Recently Added returned five albums. Most Played and Favorites went from empty to one album each after seeding the fixture. Genres returned four entries and one genre opened two albums. Offset pagination, artwork, an HTTP 206 range response, and reconnection after stopping and restarting the server passed. The app still treats server browsing as read-only. Ratings and favorites remain local.
