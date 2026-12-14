# Stoctave for Windows x64

Extract the portable ZIP or the smaller 7z archive and open `Stoctave/Stoctave.exe`. Windows 11 24H2 supports extracting 7z in File Explorer. On Windows 10, use the ZIP or extract the 7z with an archive tool such as 7-Zip. Leave the `runtime` directory beside the executable. Use **Add music** to index your files or folders. Stoctave uses the default Windows audio device initially. The output menu exposes devices reported by GStreamer.

The Windows package is unsigned. It bundles the runtime and loads it from the directory containing Stoctave.exe, so no separate setup for Python, Qt, or GStreamer is needed. The application is portable. By default your catalog and preferences are stored under the current user’s application data directory. Use `--data-dir` to choose another storage location.

<a id="upgrade-from-061"></a>

## Upgrade from the old archive layout

For the first release containing `Stoctave.exe`, choose the new portable ZIP or 7z from the Releases page. Quit the old player, including any copy in the tray, extract the new archive to its own folder, and open `Stoctave/Stoctave.exe`. If you use `--data-dir`, pass the same path on first launch. The default profile, catalog identifiers and system credential entries stay in place. Refresh pinned shortcuts that point to the previous executable.

The [published upgrade check](https://github.com/thgzzs/stoctave-player/actions/workflows/published-upgrade.yml) downloads both official ZIPs on a fresh hosted Windows runner, checks their digests and uses their own runtimes. The 0.7.0 runtime creates a disposable profile, playlist with a repeated local recording and a remote entry, rating, queue, settings, history, pending listen and a randomly named Windows Credential Manager entry. The current runtime reopens that profile and verifies the fixture credential. Both updaters receive the published GitHub metadata. A checksum-pinned copy of Navidrome 0.65.0 runs on the runner's loopback interface with external services and insights disabled. A disposable account is created while the old player is installed. The published Stoctave runtime uses the restored password to sign in and read the account's playlists. The runner reruns queue, disconnected-server, history and playlist tests against the public ZIP. No personal server is contacted. The test server is never packaged with the player.

The display name is Stoctave. The current Windows launcher is `Stoctave.exe`. The Python package, desktop entry and Linux executable use `stoctave`. Linux media sessions register `org.mpris.MediaPlayer2.stoctave.instance<PID>`. The Qt profile ID remains `Sonora` and credential keys retain the `Sonora/MusicServer/` namespace to preserve existing profiles.

The 0.7.0 updater only understands the old archive layout. The renamed ZIP ends in `-Windows-x64-portable.zip` so the old updater can show the release page without trying to install it. New builds use that ZIP for SHA-256-verified in-app updates. The 0.6.1 updater also requires the original repository URL, so download the archive directly if you are on that release.

## Desktop integration

Minimize, maximize or restore, and close are in the upper-right corner of the window. Drag the open area beside them to move the window, double-click it to maximize or restore, or drag an outside edge to resize. The full-screen button stays at the right end of the playback controls.

Hover over Stoctave's taskbar entry to access previous, play/pause and next in its thumbnail. A window hidden via **Keep playing when the window is closed** uses the notification-area menu until restored.

When Stoctave exits, its launcher closes the per-launch Windows job that contains the bundled interpreter and its helper processes. **Quit** in the notification-area menu exits a player configured to close to the tray.

The Windows archive includes Python, the Qt modules Stoctave uses, GStreamer and the libraries needed by their plug-ins. The native workflow rebuilds shared FFmpeg DLLs from a pinned release, with audio decoding, local file demuxing and the library interfaces required by the GStreamer plug-in. The full MSYS2 FFmpeg stays on the build host to generate fixtures and establish the reference decoder registry. The staged portable runtime keeps only DLLs reached from its imports and verifies that no full FFmpeg DLL is substituted. The licensed source reference and build options ship in `third-party-licenses/stoctave-ffmpeg`.

The Debian package declares runtime components as system dependencies. The Windows package omits Qt test bindings, the offscreen test plug-in, Python development modules, and encoder- or test-only plug-ins. The solid 7z and ZIP contain the same runtime. The Windows workflow publishes an unpacked size, archive sizes, SHA-256 hashes, runtime-group totals and the largest files alongside its test artifacts. Shared DLLs are counted once.

## Build and verification

The [Windows workflow](https://github.com/thgzzs/stoctave-player/actions/workflows/windows.yml) uses a Windows x64 runner and MSYS2 UCRT64 dependencies. It builds the Windows media-session bridge with the Windows SDK and runs the executable from the actual extracted ZIP. Each of 14 fixtures must produce decoded audio buffers and advance through playback. The WAV and FLAC checks also require a waveform. The WAV check applies a light palette during playback, minimizes the window, and exercises native pause, seek and play messages. CI also checks decoded PCM, looks for processes remaining after normal exit, and verifies interpreter shutdown after terminating its launcher. Windows shell routing and sound through a physical device require the checks below.

The release workflow generates the 7z from the tested ZIP and extracts both archives to compare their contents byte for byte before publishing.

See [the Stoctave repository](https://github.com/thgzzs/stoctave-player) for source code and build scripts. The portable bundle includes the MSYS2 package manifest and accompanying dependency notices.

## Physical verification matrix

Use the portable CI build on a physical Windows 10 or 11 PC in an interactive desktop session. Use a separate test profile (`Stoctave.exe --data-dir C:\Temp\stoctave-hardware`) and a few known local fixtures with visible album art. Record the Stoctave commit, Windows build, GStreamer version, drivers, endpoints and actual result for each row. The hosted runner can exercise native APIs, but has no interactive physical endpoints for these checks.

| Pending check | Equipment and test | Expected result |
| --- | --- | --- |
| Windows shell and physical transport | A multimedia keyboard and a headset with transport buttons. Play an album with art; check the Windows media flyout while minimized and in the tray. Use play, pause, next, previous, and supported seek/stop with a second media app open. Close the player. | Correct title, artwork and playback state. Each action occurs once on the selected session. The session disappears when Stoctave exits. |
| Windows taskbar thumbnail | An interactive Explorer desktop. Hover over the taskbar entry, click previous, play/pause, and next while minimized, and verify the icon and disabled states when the queue reaches its end. Restart Explorer and restore Stoctave from the tray. | The thumbnail controls appear for the taskbar window and rebuild when Explorer recreates the entry. Play/pause updates its icon. The hosted workflow exercises the native message path. |
| Endpoint selection and USB DAC | A USB DAC with a known format range or display and a second playback endpoint. Switch while playing 44.1 kHz and 96 kHz material, unplug the chosen endpoint, reconnect it, and restart the player. | Playback recovers at the same track and approximate position on the default endpoint. The chosen device stays saved. The displayed sink format agrees with the negotiated sink input. Record the hardware rate separately. |
| Bluetooth and power | An A2DP headset and, if available, a Bluetooth speaker. Disconnect and reconnect, exercise the headset controls, change profile, and sleep/wake the PC during playback. Change the OS default while Stoctave uses the system-default setting. | Audio returns or presents a clear recoverable error. The track and queue remain intact. The output menu and transport reflect the active endpoint or state. |
| Removable library | A removable NTFS/exFAT drive with a watched music folder and saved playlists and history. Unplug it, rescan, reconnect it and repeat with a changed drive letter. | Unavailable files keep their IDs and user data. Rescan restores the original location and folder relinking handles a new letter after review. The software test covers an unavailable folder and its return. |
| WASAPI Exclusive | A USB DAC and known-supported sample formats. Probe the packaged sink with the endpoint idle and occupied, then try an unsupported format. Test returning to shared output after a failure. | Exclusive opens only when explicitly requested and reflects the actual negotiated state. Unsupported or busy endpoints produce a clear error and allow shared-mode recovery. Stoctave keeps shared output as the default and currently leaves exclusive mode disabled. |
| Bit-perfect output | A DAC or interface with a verified digital capture path. Use known PCM, disable DSP, ReplayGain and resampling, and set software volume to unity. Capture output and align the PCM samples with the source before comparing. | The captured samples match the reference exactly for each claimed format and endpoint configuration. Software sink equality alone covers decoding and routing within Stoctave. |

The format shown in Stoctave is the negotiated input to a GStreamer sink. The Windows mixer, driver, endpoint or DSP can change the downstream signal.
