# Network and privacy controls

For local playback only, open **Settings → Library**, select **Offline mode** and choose **Apply changes**. The choice survives restart. A disconnected network and a deliberately disabled connection have different effects. For example, with networking allowed you can still play music from a reachable home server during an internet outage.

![Network and privacy settings](stoctave-privacy.webp)

## What offline mode does

The player stops the current internet or server stream, drops pending resolutions and blocks new service requests, external web links, update downloads and listening uploads. A request already sent cannot be recalled. Leave the setting off if you want to use a server on your LAN. This switch controls the player's online features. Operating system services such as mounted network folders are separate.

Local files, CUE ranges, cached details, local recommendations, lyrics and queue edits work offline. A failed entry stays available for retry. Choose Next to skip it or **Play local copy** to review available files yourself. Re-enable networking, apply changes and resume the stream when ready.

Open **Connection checks** to check MusicBrainz, Audius or Radio Browser with a fixed public query or ping one configured server. A successful public check confirms a reply from that directory. An individual stream can still be offline. A server can be reachable yet reject your sign-in. Check its address and availability on a connection failure, sign in again for authentication errors and choose another operation if the server lacks a feature. Unknown means the operation has no result yet. The text area uses numbered servers and fixed status messages. Copy that text for support. The selector above it can show a private profile name, so avoid sharing your entire screen.

![Connection report with an untested server](stoctave-connections.webp)

## Which requests leave the device

All contacted services can see your network address. Use HTTPS where possible. An HTTP radio station or server can expose requests and their content on the network.

| Action | Destination and data | How to stop or clear it |
| --- | --- | --- |
| Search online or play a catalog track | Audius receives search terms, page offsets or a track ID. Streaming contacts the returned media host. Opening a track page requests its public link and launches the official site in your browser. | Use library search. Remove saved entries from playlists and the queue. |
| Find, check or play radio | Radio Browser receives filters or a station UUID for directory actions. A connection check, playlist expansion or playback contacts station hosts. Optional page inspection requests the submitted page and follows redirects, reads up to 256 KiB of HTML and runs no page scripts. | Remove saved stations. Leave the timer at **Until skipped** for continuous playback. Timed radio counts active playback and advances to the queue or stops. |
| Sign in, browse, transfer a playlist, fetch lyrics or play server music | Your selected server receives the username, authentication proof, requested IDs, search or browsing parameters and any requested stream rate. A playlist copy sends the name and selected song IDs. A server can log plays independently of scrobbling. | Disconnect or remove the profile and clear remembered credentials in the system credential store if used. An uploaded playlist must be removed on the server. |
| Search Wikimedia Commons | Commons receives the confirmed search terms. Wikimedia receives a thumbnail request after you choose a result. | Offline mode blocks requests. Only Apply saves the photo, file reference, author and license in the profile. Cancel to keep the existing photo. |
| Look up details or artwork | MusicBrainz receives title, artist and album terms or a recording ID. Cover Art Archive and its image hosts receive release or image references. | Skip online lookup. A canceled preview leaves the catalog unchanged. Set the unmatched-search retention period to Off to stop remembering new misses. |
| Identify a file | An installed fpcalc analyzes the file locally. AcoustID receives a fingerprint, duration and the keys you enter in a single uncached POST body. File paths and audio stay local. | Cancel or leave both keys blank for a MusicBrainz tag search. Keys are never saved to the catalog. |
| Find lyrics | A linked server is tried first. If there is no usable answer, LRCLIB can receive the title and artist, simplified search terms and the title alone. Edit LRCLIB search sends the edited terms directly. | Choose an attached file, embedded or sidecar lyrics, or previously saved lyrics. Timing offsets stay local. |
| [Search extensions](extensions.md) | The external browser receives an HTTPS search URL with artist and title after confirmation. The site can use browser cookies. | Cancel the prompt, disable the extension or switch on offline mode. |
| Convert audio | An optional local FFmpeg process reads the selected file and writes to the chosen folder. Opening the download page contacts ffmpeg.org through your browser. | Cancel library work to stop the current batch. |
| Request recommendations | ListenBrainz receives a public username and the selected playlist ID. Saved recording IDs are compared locally. | Use **From your library**. Neither local picks nor public recommendation lookup requires listening-history sharing. |
| Share history or Now Playing | [One destination per route](history-sync.md) receives the allowed song data. Now Playing is separately optional. | Choose Off, disconnect, or restart. Remove a pending entry or clear uploads in **Listening history sync**. Clearing local history removes related pending entries. Remote history is managed at the provider. |
| Check for releases or install an update | GitHub receives requests for public release information and selected downloads. | Disable automatic checking in **Settings → About**. Manual checking is independent. |
| Open a link | The system browser handles the selected address, including Bandcamp, Mixcloud and recommendation links. | Remove bookmarks in **Discover → Links**. Browser history and cookies are managed by the browser. |

## Keep backups private

**Library and backup** exports a snapshot of the SQLite catalog and stored artwork. It can contain filesystem locations, station URLs, profile names and addresses, playlists, ratings, settings, queue positions, saved metadata, lyrics, local history and pending submissions. Keep the archive private. A restore can return earlier pending listens. Review them before reconnecting an account.

With **Keep three daily library backups** enabled, Stoctave checks once an hour while running and saves at most one automatic snapshot per 24 hours. It rotates three files in the backups folder shown in Music locations and backup. A new archive replaces the oldest only after a complete write. Disabling rotation keeps existing snapshots. These local archives share the disk with the catalog. Copy backups elsewhere for protection against disk failure.

**Add music → Review undo of last tag batch** previews a reversal of successfully written fields during this session. It rechecks file identity, size, timestamps and affected values before replacing each file. It skips stale files. A canceled undo keeps the unattempted portion available for review.

Restoring the snapshot replaces the catalog and its artwork. Audio files, earlier file tags, sidecars, external accounts and system credential stores are outside this archive. Keep a separate backup of originals before writing tags. Each tag update replaces one file at a time. After interruption, review completed, failed and untouched items. Reopen a fresh preview for changed files and retry only the outstanding edits.

## Provider acceptance

Before enabling a source, record its benefit and permitted operations, desktop distribution and playback terms, artist credit and artwork rules, credential owner, quota and retry behavior, durable identifiers, request bounds and cancellation, offline behavior and tests on Linux and Windows. Hold back any action whose permissions or runtime requirements are unclear.

| Source | Decision and scope | Limits and verification |
| --- | --- | --- |
| Audius and Radio Browser | Keep the existing defaults. Show source and artist or station credit. Use playable public results and directory references. No rights to redistribute audio or illustrations are assumed. | No embedded key. Pages of 40 Audius tracks or up to 25 stations. Keep track IDs or station UUIDs. Skip restricted catalog results. Stop stale requests and resolve again on play. |
| Personal servers | Users supply their own endpoint and sign-in. Only the server can authorize playback and transfers. Keep server favorites independent. | Profile plus item ID, 40-item browsing pages and up to 1,000 entries per supported playlist snapshot. Unknown operations stay independent. Reconnect to the original profile. |
| ListenBrainz | Public discovery is separate from authenticated history. Show artist and track, review edition conflicts and link missing items externally. | Up to 12 playlists and 40 recommendations. The outbox keeps 500 events with account-bound retry and rate-limit handling. Live account acceptance is outstanding. |
| MusicBrainz, Cover Art Archive, LRCLIB and AcoustID | Source-labelled previews for personal catalog use. Require explicit application. Keep original audio separate. [AcoustID key requirements](https://acoustid.org/webservice) distinguish application and user keys. | Space public queries by at least one second per provider. Honor retry delays, cap responses and allow cancellation. Keep recording and release IDs separate. Live fingerprint acceptance still requires user-controlled credentials. |
| Jamendo | [Terms, clauses 2 and 3](https://devportal.jamendo.com/api_terms_of_use) link registration to an application, protect personal credentials and require compliance with each work's license. Permission for independent users to register the same distributed client remains unclear. | Keep imported IDs dormant. No bundled credential, proxy or native playback. Obtain clarification, quota details and per-track permission and attribution rules before paging, cancellation and cross-platform trials. |
| Mainstream services and Last.fm | [Spotify's streaming policy](https://developer.spotify.com/policy) requires Premium for full music streaming and imposes credit and display rules. Keep external links. [Last.fm desktop authorization](https://www.last.fm/pt/api/desktopauth) requires browser approval, signed requests and a session credential. | Defer direct scrobbling until live ListenBrainz acceptance and a credential design are verified. No proprietary SDK or embedded browser. |
| Wikimedia Commons | Artist photos only, selected manually. Check the subject and license on the original file page before reuse. | Up to ten image results per search. Requests are spaced at least one second apart. Results without creator or attribution and license information are skipped. No match leaves the existing picture unchanged. |
| Discogs | No documented need for additional edition matches yet. | Revisit with a concrete mismatch. |

These limits describe client behavior. Providers can impose lower quotas. Linux tests use local HTTP fixtures and simulated failures. Windows portable tests exercise saved references, offline controls, matching and recovery. Neither set of tests grants distribution permission or verifies a live account. New sources need both platform checks before enabling playback.
