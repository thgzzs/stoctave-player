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


def plan(tracks, folder, template, fmt):
    folder = Path(folder)
    if not folder.is_dir():
        raise ValueError("Choose an existing output folder.")
    result = []
    seen = set()
    for track in tracks:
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


def convert(binary, jobs, fmt, rate, quality, stopped, progress):
    """Publish only complete output files. Never replace a destination, even after preview."""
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
        except OSError as exc:
            errors.append(f"{src.name} — {exc.strerror or str(exc)}")
        except ValueError as exc:
            errors.append(f"{src.name} — {exc}")
        progress(i, len(jobs))
    return done, errors, stopped()


def show_converter(host, tracks):
    from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                                   QLineEdit, QMessageBox, QPlainTextEdit)
    from .ui import ChoiceBox, button, label
    from .connectivity import open_link
    from .lookup import fetch
    t = host.text
    # Ignore empty/relative PATH entries (a music folder is not a tool install).
    path = os.pathsep.join(d for d in os.get_exec_path() if Path(d).is_absolute())
    binary = shutil.which("ffmpeg", path=path) if path else None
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

    def refresh():
        try:
            jobs = plan(tracks, output.text(), template.text(), fmt.currentText()) if output.text() else []
            preview.setPlainText("\n".join(str(dest) for _, dest in jobs))
            submit.setEnabled(bool(jobs))
        except ValueError as exc:
            preview.setPlainText(str(exc))
            submit.setEnabled(False)

    def change():
        name = fmt.currentText()
        _, _, rates, covers = FORMATS[name]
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
        lines.append(t("Only compatible embedded tags transfer. Library edits and custom artwork stay local."))
        if not covers:
            lines.append(t("This output does not copy artwork."))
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
    dialog.deleteLater()
    if not accepted:
        return
    try:
        jobs = plan(tracks, output.text(), template.text(), fmt.currentText())
    except ValueError as exc:
        host.notify(str(exc))
        return
    args = binary, jobs, fmt.currentText(), sample.currentData(), quality.currentData()

    def finish(result):
        count, errors, canceled = result
        status = t("Canceled") if canceled else t("Converted")
        host.notify(f"{status} · {count}/{len(jobs)}")
        if errors:
            box = QMessageBox(host)
            box.setWindowTitle(t("Convert audio"))
            box.setText(t("Some files could not be converted."))
            box.setDetailedText("\n".join(errors))
            box.exec()

    host.run_library_job(lambda stop, progress: convert(*args, stop, progress), t("Converting audio…"), finish)
