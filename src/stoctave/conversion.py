"""Optional, single-worker conversion for complete local audio files."""
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory

# extension, encoder, accepted bitrates (kb/s), attached picture support
FORMATS = {
    "FLAC": ("flac", "flac", (), True),
    "ALAC": ("m4a", "alac", (), True),
    "WAV": ("wav", "pcm_s16le", (), False),
    "MP3": ("mp3", "libmp3lame", (128, 192, 256, 320), True),
    "AAC": ("m4a", "aac", (128, 192, 256, 320), True),
    "Opus": ("opus", "libopus", (64, 96, 128, 192, 256), False),
    "Vorbis": ("ogg", "libvorbis", (96, 128, 160, 192), False),
}
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def available(binary):
    try:
        output = subprocess.run([binary, "-hide_banner", "-encoders"], capture_output=True,
                                timeout=5, creationflags=FLAGS, check=True).stdout.decode(errors="replace")
    except (OSError, subprocess.SubprocessError):
        return []
    encoders = set(re.findall(r"^\s*A\S{5}\s+(\S+)", output, re.M))
    return [name for name, (_, codec, _, _) in FORMATS.items() if codec in encoders]


def plan(tracks, folder, template, fmt, *, stopped=None):
    folder = Path(folder)
    if not folder.is_dir():
        raise ValueError("Choose an existing output folder.")
    result = []
    seen = set()
    for track in tracks:
        if stopped and stopped():
            return []
        if track.streamed or track.cue_path or not Path(track.path).is_file():
            raise ValueError("Select complete local audio files.")
        values = {"title": track.title, "artist": track.artist, "album": track.album,
                  "number": f"{track.number:02}", "file": Path(track.path).stem}
        stem = re.sub(r"\{(title|artist|album|number|file)\}", lambda m: values[m[1]], template)
        stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", stem).strip(" .")
        if not stem or re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM\d|LPT\d)(\..*)?", stem):
            raise ValueError("Choose a valid file name.")
        dest = folder / (stem + "." + FORMATS[fmt][0])
        if os.path.lexists(dest) or dest.name.casefold() in seen:
            raise ValueError("Output already exists or repeats in this batch — " + dest.name)
        seen.add(dest.name.casefold())
        result.append((Path(track.path), dest))
    return result


def check_metadata(src, out, fmt):
    """Compare readable tag values and the front cover before publishing."""
    import base64
    import mutagen
    from mutagen.flac import Picture
    from .library import ART_LIMIT, embedded_art
    from .tags import TAG_ERRORS

    def tags(path):
        media = mutagen.File(path, easy=True)
        if media is None:
            raise ValueError("Unknown tags")
        ignored = {"encoder", "encodedby", "encoding", "metadata_block_picture", "coverart", "coverartmime"}
        return {k.casefold(): tuple(map(str, v)) for k, v in (media.tags or {}).items()
                if k.casefold() not in ignored and not k.startswith("APIC") and isinstance(v, (list, tuple))}

    try:
        before = tags(src)
        after = tags(out)
        missing = sorted(k for k, values in before.items() if after.get(k) != values)
        art = embedded_art(src)
    except TAG_ERRORS:
        return ["metadata"]
    if art:
        # Ogg containers store the cover in a Vorbis comment instead of a video stream.
        if fmt in ("Opus", "Vorbis") and len(art) <= ART_LIMIT and art.startswith((b"\xff\xd8", b"\x89PNG")):
            picture = Picture()
            picture.type = 3
            picture.mime = "image/png" if art.startswith(b"\x89PNG") else "image/jpeg"
            picture.data = art
            media = mutagen.File(out)
            media["metadata_block_picture"] = [base64.b64encode(picture.write()).decode("ascii")]
            media.save()
        try:
            if embedded_art(out) != art:
                missing.append("artwork")
        except TAG_ERRORS:
            missing.append("artwork")
    return missing


def convert(binary, jobs, fmt, rate, quality, stopped, progress, report=None):
    """Publish only complete output files. Never replace a destination, even after preview."""
    from .tags import TAG_ERRORS
    _, codec, bitrates, covers = FORMATS[fmt]
    options = ["-ar", str(rate)] if rate else []
    if bitrates:
        options += ["-b:a", f"{quality}k"]
    elif fmt == "WAV":
        codec = f"pcm_s{quality}le"
    else:
        options += ["-sample_fmt", "s16" if quality == 16 else "s32", "-bits_per_raw_sample", str(quality)]
    if covers:
        options += ["-map", "0:v?", "-map", "-0:V?", "-c:v", "copy", "-disposition:v", "attached_pic"]
    errors = []
    done = 0
    for i, (src, dest) in enumerate(jobs, 1):
        if stopped():
            break
        try:
            with TemporaryDirectory(prefix=".stoctave-", dir=dest.parent) as temp:
                out = Path(temp) / ("audio" + dest.suffix)
                command = [binary, "-nostdin", "-v", "error", "-xerror", "-n", "-protocol_whitelist", "file",
                           "-threads", "1", "-i", str(src.absolute()), "-map", "0:a:0", "-map_metadata", "0",
                           "-threads", "1", "-c:a", codec, *options, str(out)]
                with subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                      creationflags=FLAGS) as process:
                    while process.poll() is None:
                        if stopped():
                            process.kill()
                            process.wait()
                            return done, errors, True
                        try:
                            process.wait(timeout=.1)
                        except subprocess.TimeoutExpired:
                            pass
                if stopped():
                    break
                if process.returncode or not out.is_file() or not out.stat().st_size:
                    raise ValueError("Encoder rejected this input or output setting.")
                missing = check_metadata(src, out, fmt)
                if stopped():
                    break
                # Prefer atomic publication. FAT volumes may not support hard links.
                try:
                    os.link(out, dest)
                except FileExistsError:
                    raise
                except OSError:
                    with out.open("rb") as source, dest.open("xb") as target:
                        try:
                            while block := source.read(1024 * 1024):
                                if stopped():
                                    raise InterruptedError("Canceled")
                                target.write(block)
                            target.flush()
                        except OSError:
                            target.close()
                            dest.unlink(missing_ok=True)
                            raise
                done += 1
                if missing and report is not None:
                    report.append(f"{dest.name} — {', '.join(missing)}")
        except OSError as exc:
            errors.append(f"{src.name} — {exc.strerror or str(exc)}")
        except TAG_ERRORS as exc:
            errors.append(f"{src.name} — {exc}")
        progress(i, len(jobs))
    return done, errors, stopped()


class ConversionPreview:
    """Debounce changes and run at most one filesystem check per dialog."""
    def __init__(self, parent, tracks, render):
        from PySide6.QtCore import QTimer
        self.tracks = tracks
        self.render = render
        self.timer = QTimer(parent)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.poll)
        self.pending = self.worker = self.cancel = None
        self.result = None

    def stop(self):
        self.timer.stop()
        self.pending = None
        if self.cancel:
            self.cancel.set()

    def request(self, folder, template, fmt):
        self.stop()
        if folder:
            self.pending = folder, template, fmt
            self.timer.start(160)

    def poll(self):
        from threading import Event, Thread
        if self.worker and self.worker.is_alive():
            self.timer.start(40)
            return
        if self.pending:
            args, self.pending = self.pending, None
            self.cancel = Event()
            self.worker = Thread(target=self.check, args=(args, self.cancel), daemon=True,
                                 name="Stoctave conversion preview")
            self.worker.start()
            self.timer.start(40)
        elif self.cancel and not self.cancel.is_set():
            self.render(*self.result)

    def check(self, args, cancel):
        try:
            jobs = plan(self.tracks, *args, stopped=cancel.is_set)
            self.result = ([str(dest) for _, dest in jobs[:50]], len(jobs))
        except (ValueError, OSError) as exc:
            self.result = ([str(exc)], 0)


def show_converter(host, tracks):
    from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                                   QLineEdit, QMessageBox, QPlainTextEdit)
    from .ui import ChoiceBox, button, label
    from .connectivity import open_link
    from .lookup import fetch
    t = host.text
    # Ignore empty/relative PATH entries (a music folder is not a tool install).
    exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    binary = next((tool for d in os.get_exec_path() if Path(d).is_absolute()
                   and (tool := shutil.which(os.path.join(d, exe)))), None)
    formats = fetch(host, "FFmpeg", lambda stop: available(binary), message="Checking encoders…") if binary else []
    if formats is None:
        return
    if not formats:
        if QMessageBox.question(host, t("Convert audio"), t("FFmpeg is required. Open its download page?"),
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            open_link(host, "https://ffmpeg.org/download.html")
        return
    if not tracks:
        from types import SimpleNamespace
        from .library import AUDIO
        extensions = " ".join("*" + ext for ext in sorted(AUDIO))
        paths, _ = QFileDialog.getOpenFileNames(host, t("Convert audio"), "", f"Audio ({extensions})")
        if not paths:
            return
        tracks = [SimpleNamespace(path=path, streamed=False, cue_path="", title=Path(path).stem,
                                  number=index, artist="", album="") for index, path in enumerate(paths, 1)]
    dialog = QDialog(host)
    dialog.setWindowTitle(t("Convert audio"))
    form = QFormLayout(dialog)
    form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
    output = QLineEdit()
    output.setReadOnly(True)

    def browse():
        folder = QFileDialog.getExistingDirectory(dialog, t("Output folder"), output.text())
        if folder:
            output.setText(folder)

    form.addRow(button(t("Output folder"), browse, style="flat"), output)
    template = QLineEdit("{file}")
    template.setMaxLength(160)
    template.setAccessibleName(t("Name template"))
    form.addRow(t("Name template"), template)
    form.addRow(label("{file}   {number}   {artist}   {album}   {title}", "muted"))
    fmt, sample, quality = ChoiceBox(), ChoiceBox(), ChoiceBox()
    fmt.addItems(formats)
    form.addRow(t("Format"), fmt)
    form.addRow(t("Sample rate"), sample)
    quality_label = label("")
    form.addRow(quality_label, quality)
    note = label("", "muted")
    note.setWordWrap(True)
    form.addRow(note)
    preview = QPlainTextEdit()
    preview.setReadOnly(True)
    form.addRow(preview)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    submit = buttons.button(QDialogButtonBox.StandardButton.Ok)
    submit.setText(t("Convert audio"))
    form.addRow(buttons)

    def render(paths, count):
        if count > len(paths):
            paths.append(t("Showing the first 50 files.") + f" (50/{count})")
        preview.setPlainText("\n".join(paths))
        submit.setEnabled(bool(count))

    checker = ConversionPreview(dialog, tracks, render)

    def refresh():
        submit.setEnabled(False)
        preview.setPlainText(t("Checking files…") if output.text() else "")
        checker.request(output.text(), template.text(), fmt.currentText())

    def change():
        name = fmt.currentText()
        _, _, rates, _ = FORMATS[name]
        sample.clear()
        if name != "Opus":
            sample.addItem(t("Original"), 0)
        hz = (48000,) if name == "Opus" else (44100, 48000) if rates else (44100, 48000, 96000, 192000)
        for value in hz:
            sample.addItem(f"{value} Hz", value)
        quality.clear()
        quality_label.setText(t("Bitrate" if rates else "Bit depth"))
        for value in rates or (16, 24):
            quality.addItem(f"{value} kb/s" if rates else f"{value} bit", value)
        quality.setCurrentIndex(1)
        lines = [t("Lossy encoding reduces quality.")] if rates else []
        if name == "WAV":
            lines.append(t("WAV may omit album artist, custom fields and track totals."))
            lines.append(t("This output does not copy artwork."))
        lines.append(t("Only compatible embedded tags transfer. Library edits and custom artwork stay local."))
        note.setText(" ".join(lines))
        refresh()

    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    fmt.currentIndexChanged.connect(change)
    output.textChanged.connect(refresh)
    template.textChanged.connect(refresh)
    change()
    dialog.resize(min(host.screen().availableGeometry().width()-32, 540), dialog.sizeHint().height())
    accepted = dialog.exec()
    checker.stop()
    paths = output.text(), template.text(), fmt.currentText()
    rate, depth = sample.currentData(), quality.currentData()
    dialog.deleteLater()
    if not accepted or not submit.isEnabled():
        return
    report = []

    def run(stop, progress):
        jobs = plan(tracks, *paths, stopped=stop)
        return convert(binary, jobs, paths[2], rate, depth, stop, progress, report)

    def finish(result):
        count, errors, canceled = result
        status = t("Canceled") if canceled else t("Converted")
        host.notify(f"{status} · {count}/{len(tracks)}")
        if errors or report:
            box = QMessageBox(host)
            box.setWindowTitle(t("Convert audio"))
            failed = t("Some files could not be converted.")
            warning = t("Some tags or covers changed or could not be verified.")
            box.setText(" ".join(text for text, items in ((failed, errors), (warning, report)) if items))
            sections = []
            if errors:
                sections.append("\n".join([failed, *errors]))
            if report:
                sections.append("\n".join([warning, *report]))
            box.setDetailedText("\n\n".join(sections))
            box.exec()

    host.run_library_job(run, t("Converting audio…"), finish)
