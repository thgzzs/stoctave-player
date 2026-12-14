# Flatpak pilot

This is an experimental Linux build. It uses the KDE 6.11 runtime, the matching PySide base and the same Python player as the Debian package. The manifest pins Mutagen and PyGObject by SHA-256 and reuses runtime GStreamer. There is no bundled browser or separate playback engine.

Build from the repository root on a Linux host with Flatpak, flatpak-builder and a user Flathub remote.

```sh
flatpak-builder --user --install-deps-from=flathub --install --force-clean --repo=build/flatpak-repo \
  build/flatpak-app packaging/flatpak/io.github.thgzzs.Stoctave.yml
flatpak run io.github.thgzzs.Stoctave
flatpak run --user --unshare=network --env=QT_QPA_PLATFORM=offscreen --command=python3 \
  io.github.thgzzs.Stoctave - < packaging/flatpak/check.py
```

The sandbox has its own profile, read-only access to the standard Music directory, Wayland or X11, PulseAudio, optional network functions and the player's MPRIS name. For a one-off test with other files, use a read-only override such as `flatpak run --filesystem=/path/to/library:ro io.github.thgzzs.Stoctave`. The pilot does not grant general home or device access. File tag edits require a writable location. Keep production profiles separate.

The [first build](https://github.com/thgzzs/stoctave-player/actions/runs/49121350817) used Stoctave 0.9.0 on Ubuntu 24.04 CI. Its bundle was 57,056,944 bytes and the application tree was 293,018,513 bytes before the additional Qt binding cleanup. Neither number includes shared runtime installation costs. Three fresh processes with networking disabled reached their first offscreen frame in 838.7, 476.5 and 487.1 ms. Peak RSS through that frame was 122,408, 122,592 and 122,532 KiB. Timing starts inside Python before importing Qt and excludes launching the sandbox. Each run used a new library, imported a generated WAV and advanced playback with a clocked software sink.

The probe also found FLAC, Vorbis, Opus, WAV, HTTP, equalizer and libav AAC, APE and WMA elements. Factory discovery does not establish playback of each format. The [0.11.0 pilot](https://github.com/thgzzs/stoctave-player/actions/runs/49206587331) produced a 51,716,032-byte bundle and 246,615,292-byte application tree. Three new profiles reached first frame in 778.8, 469.9 and 459.1 ms. Peak RSS ranged from 123,348 to 123,672 KiB.

A fourth network-isolated run acquired the MPRIS session name, imported a read-only folder and advanced playback on WAV, FLAC, Vorbis, Opus, AAC in M4A and MP3. Missing credential storage returned no stored password. Physical output and switching, removable volumes, desktop keyring persistence and interactions with a real media controller remain open. [Pilot workflow](https://github.com/thgzzs/stoctave-player/blob/main/.github/workflows/flatpak.yml)

## Trimmed pilot in 0.10.0

The [second build](https://github.com/thgzzs/stoctave-player/actions/runs/49122547025) removes unused Qt bindings. The bundle fell to 51,700,864 bytes (9.4% smaller) and the app tree to 246,587,644 bytes (15.8% smaller). Three fresh offline processes reached the first frame in 929.1, 535.8 and 542.1 ms with peak RSS of 123,212, 123,604 and 123,240 KiB respectively. All three imported and played the WAV. These samples show a smaller download. Startup was slower in this run and peak memory stayed close. Separate hosted runners and warm caches limit timing comparisons.
