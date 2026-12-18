"""Full-window settings using the same palette and controls as the player."""
from __future__ import annotations

import json
import re
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QKeySequence
from PySide6.QtWidgets import (
    QColorDialog, QFileDialog, QFormLayout, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPlainTextEdit, QScrollArea, QSlider, QSystemTrayIcon, QTabWidget, QWidget,
)

from .i18n import LANGUAGES
from .identity import APP_NAME
from .connectivity import open_link
from .ui import (CheckBox, CheckItemDelegate, SettingsTabs, RADIUS_XL, RADIUS_TRANSPORT, ActionGrid, ChoiceBox, GlassPanel, NumberField, THEMES, WheelScroll, button, label, stack,
                 stylesheet, theme_palette, widget_palette)

SWATCHES = {"Lavender": "#c1adff", "Sea glass": "#54cbb1", "Sky": "#68a9ed", "Amber": "#e5a448", "Rose": "#da7793", "Mint": "#81c67b"}


class SettingCheck(CheckBox):
    def __init__(self, caption):
        super().__init__()
        self.setAccessibleName(caption)
        row = stack(self, horizontal=True, margins=(23, 2, 0, 2))
        text = label(caption)
        text.setWordWrap(True)
        text.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row.addWidget(text, 1)
        policy = self.sizePolicy()
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def hitButton(self, position):
        return self.rect().contains(position)

    def sizeHint(self):
        return self.layout().sizeHint()

    def minimumSizeHint(self):
        return self.layout().minimumSize()

    def heightForWidth(self, width):
        return self.layout().heightForWidth(width)


class SettingsPage(QWidget):
    def __init__(self, window, navigation):
        super().__init__(window)
        self.host = window
        self.t = window.text
        self.original = window.settings
        self.dsp = window.dsp
        self.accent = self.original.get("accent", "")
        self.outputs_loaded = False
        self.surfaces = []
        self.setObjectName("settingsPage")
        root = stack(self, margins=(2, 0, 2, 2), spacing=0)
        panel = self.surface(window.colors(), RADIUS_TRANSPORT, floating=True)
        root.addWidget(panel)
        self.panel_layout = stack(panel, margins=(23, 17, 23, 17), spacing=14)

        head = QWidget()
        row = stack(head, horizontal=True, spacing=12)
        row.addWidget(label(self.t("Settings"), "heading"), 1)
        row.addWidget(window.control("Back to player", "close", window.leave_preferences))
        self.panel_layout.addWidget(head)
        self.tabs = QTabWidget()
        self.tabs.setTabBar(SettingsTabs())
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().setUsesScrollButtons(True)
        self.tabs.tabBar().setExpanding(False)
        self.tabs.tabBar().setDrawBase(False)
        self.tabs.setAccessibleName(self.t("Settings"))
        self.panel_layout.addWidget(self.tabs, 1)

        self.build_appearance(navigation)
        self.build_audio()
        self.build_library()
        self.build_desktop()
        self.build_shortcuts()
        self.build_about()
        self.section_picker = ChoiceBox()
        self.section_picker.setAccessibleName(self.t("Settings section"))
        for index in range(self.tabs.count()):
            self.section_picker.addItem(self.tabs.tabText(index))
        self.section_picker.hide()
        self.section_picker.currentIndexChanged.connect(self.tabs.setCurrentIndex)
        self.panel_layout.insertWidget(1, self.section_picker)
        self.tabs.currentChanged.connect(self.tab_changed)

        self.error = label("", "muted")
        self.error.setWordWrap(True)
        self.error.hide()
        self.panel_layout.addWidget(self.error)
        footer = QWidget()
        row = stack(footer, horizontal=True, spacing=9)
        row.addStretch()
        row.addWidget(button(self.t("Cancel"), window.leave_preferences, style="flat"))
        row.addWidget(button(self.t("Apply changes"), self.apply, style="primary"))
        self.panel_layout.addWidget(footer)
        self.preview()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        short = event.size().height() < 450
        self.panel_layout.setContentsMargins(*(14, 7, 14, 7) if short else (23, 17, 23, 17))
        self.panel_layout.setSpacing(5 if short else 14)
        self.fit_sections()

    def fit_sections(self):
        margins = self.panel_layout.contentsMargins()
        available = self.width() - margins.left() - margins.right()
        narrow = available < self.tabs.tabBar().sizeHint().width() + 8
        self.tabs.tabBar().setVisible(not narrow)
        self.section_picker.setVisible(narrow)

    def surface(self, colors, radius, **options):
        panel = GlassPanel(colors, radius=radius, vertical=True, **options)
        self.surfaces.append(panel)
        return panel

    def tab(self, name):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        WheelScroll(scroll, self.host.motion_enabled)
        page = QWidget()
        page.setObjectName("settingsPage")
        layout = stack(page, margins=(1, 12, 1, 4))
        card = self.surface(self.host.colors(), RADIUS_XL)
        card.setMaximumWidth(840)
        centered = QWidget()
        row = stack(centered, horizontal=True)
        row.addStretch(1)
        row.addWidget(card, 14)
        row.addStretch(1)
        layout.addWidget(centered)
        layout.addStretch()
        content = stack(card, margins=(16, 14, 16, 15), spacing=12)
        scroll.setWidget(page)
        self.tabs.addTab(scroll, self.t(name))
        return content

    def form(self, layout):
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(11)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(form)
        return form

    def row(self, form, caption, field):
        if caption:
            title = label(self.t(caption), "strong")
            title.setWordWrap(True)
            title.setBuddy(field)
            if not field.accessibleName():
                field.setAccessibleName(self.t(caption))
            form.addRow(title, field)
        else:
            form.addRow(field)

    def combo(self, choices, selected):
        result = ChoiceBox()
        for caption, value in choices:
            result.addItem(self.t(caption), value)
        result.setCurrentIndex(max(0, result.findData(selected)))
        return result

    def spin(self, low, high, value, suffix="", step=1):
        result = NumberField()
        result.setRange(low, high)
        result.setSingleStep(step)
        result.setSuffix(suffix)
        result.setValue(value)
        return result

    def check(self, caption, selected):
        result = SettingCheck(self.t(caption))
        result.setChecked(selected)
        return result

    def section(self, layout, title):
        header = label(self.t(title), "section")
        header.setWordWrap(True)
        layout.addWidget(header)

    def build_appearance(self, navigation):
        content = self.tab("Appearance")
        self.section(content, "Theme and text")
        form = self.form(content)
        self.theme = self.combo(((name, name) for name in THEMES), self.original.get("theme", "Dark"))
        self.density = self.combo(((name, name) for name in ("Cozy", "Compact")), self.original.get("density", "Cozy"))
        self.scale = self.spin(85, 155, self.original.get("scale", 100), "%", 5)
        self.language = self.combo(((title, key) for key, title in LANGUAGES.items()), self.original.get("language", "en"))
        for caption, field in (("Theme", self.theme), ("Density", self.density), ("Interface text size", self.scale), ("Language", self.language)):
            self.row(form, caption, field)

        self.artwork_size = self.combo((("Small", 104), ("Medium", 132), ("Large", 180)),
                                       self.original.get("artwork_size", 180))
        self.row(form, "Artwork size", self.artwork_size)
        self.artist_banners = self.check("Show artist banners", self.original.get("artist_banners", True))
        content.addWidget(self.artist_banners)

        picker = QWidget()
        colors = stack(picker, spacing=7)
        samples = stack(horizontal=True, spacing=5)
        for title, shade in SWATCHES.items():
            swatch = button("", lambda checked=False, value=shade: self.choose_accent(value))
            swatch.setAccessibleName(self.t(title))
            swatch.setToolTip(self.t(title))
            swatch.setFixedSize(26, 26)
            swatch.setStyleSheet(f"QPushButton {{background:{shade}; border-radius:13px; padding:0;}}")
            samples.addWidget(swatch)
        samples.addStretch()
        colors.addLayout(samples)
        self.accent_button = button("", self.pick_accent)
        self.accent_button.setObjectName("accentSample")
        self.accent_button.setAccessibleName(self.t("Custom color…"))
        colors.addWidget(ActionGrid([self.accent_button, button(self.t("Theme default"),
                                                               lambda: self.choose_accent(""), style="flat")]))
        self.row(form, "Accent", picker)
        for signal in (self.theme.currentIndexChanged, self.density.currentIndexChanged, self.scale.valueChanged):
            signal.connect(self.preview)

        self.section(content, "Navigation and presets")
        navigation_form = self.form(content)
        self.navigation = QListWidget()
        self.navigation.setObjectName("navigationChoices")
        self.navigation.setItemDelegate(CheckItemDelegate(self.navigation))
        self.navigation.setMaximumHeight(126)
        for page, _ in navigation[1:]:
            entry = QListWidgetItem(self.t("Discover" if page == "Explore" else page))
            entry.setData(Qt.ItemDataRole.UserRole, page)
            entry.setFlags(entry.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            entry.setCheckState(Qt.CheckState.Unchecked if page in self.original.get("hidden_nav", []) else Qt.CheckState.Checked)
            self.navigation.addItem(entry)
        self.row(navigation_form, "Visible pages", self.navigation)
        self.row(navigation_form, "Appearance preset", ActionGrid([
            button(self.t("Import preset"), self.load_preset, style="flat"),
            button(self.t("Export preset"), self.save_preset, style="flat"),
        ]))

        self.section(content, "Playback visuals")
        self.reduce_motion = self.check("Reduce motion", self.original.get("reduce_motion", False))
        self.queue_covers = self.check("Show album covers in the queue", self.original.get("queue_covers", True))
        self.waveform = self.check("Show waveform in the playback timeline", self.original.get("waveform", True))
        for field in (self.reduce_motion, self.queue_covers, self.waveform):
            content.addWidget(field)
        self.build_spectrum(content)

    def choose_accent(self, accent):
        self.accent = accent
        self.preview()

    def pick_accent(self):
        color = QColorDialog.getColor(QColor(self.accent or self.host.colors()["accent"]), self,
                                      self.t("Accent color"), QColorDialog.ColorDialogOption.DontUseNativeDialog)
        if color.isValid():
            self.choose_accent(color.name())

    def preview(self):
        colors = theme_palette(self.theme.currentData(), self.accent)
        self.control_colors = widget_palette(colors)
        self.setPalette(self.control_colors)
        self.setStyleSheet(stylesheet(colors, self.density.currentData(), self.scale.value()))
        self.accent_button.setText(colors["accent"].upper())
        self.accent_button.setStyleSheet(
            f"QPushButton#accentSample {{background:{colors['accent']}; color:{colors['on_accent']};}}")
        self.accent_button.setToolTip(self.t("Custom color…"))
        for panel in self.surfaces:
            panel.colors = colors
            panel.set_tint(colors["tint"])
            panel.update()
        self.fit_sections()

    def load_preset(self):
        path, _ = QFileDialog.getOpenFileName(self, self.t("Import appearance preset"), "", "Stoctave (*.json)")
        if not path:
            return
        try:
            with Path(path).open("rb") as source:
                raw = source.read(8193)
            if len(raw) > 8192:
                raise ValueError("Appearance presets are limited to 8 KiB.")
            preset = json.loads(raw)
            if not isinstance(preset, dict) or preset.get("version") != 1:
                raise ValueError("Choose a version 1 Stoctave appearance preset.")
            name, shade, scale = (preset.get(key) for key in ("theme", "accent", "scale"))
            if name not in THEMES or not isinstance(shade, str) or (shade and not re.fullmatch(r"#[0-9a-fA-F]{6}", shade)):
                raise ValueError("The preset theme or accent is invalid.")
            if type(scale) is not int or not 85 <= scale <= 155:
                raise ValueError("The preset text size must be between 85 and 155.")
            self.theme.setCurrentIndex(self.theme.findData(name))
            self.scale.setValue(scale)
            self.choose_accent(shade)
            self.show_error("")
        except (OSError, ValueError, TypeError) as error:
            self.show_error(str(error))

    def save_preset(self):
        path, _ = QFileDialog.getSaveFileName(self, self.t("Export appearance preset"), "stoctave-appearance.json", "JSON (*.json)")
        if path:
            try:
                data = dict(version=1, theme=self.theme.currentData(), accent=self.accent, scale=self.scale.value())
                Path(path).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
                self.show_error("")
            except OSError as error:
                self.show_error(str(error))

    def build_audio(self):
        content = self.tab("Audio")
        self.audio_tab = self.tabs.widget(self.tabs.count() - 1)
        self.section(content, "Audio output")
        form = self.form(content)
        self.device = self.combo((("System default", ""),), "")
        selected = self.original.get("device", self.host.engine.device) or ""
        if selected:
            self.device.addItem(selected, selected)
            self.device.setCurrentIndex(1)
        self.row(form, "Device", self.device)
        self.buffer = self.spin(0, 15000, self.original.get("buffer_ms", 0), " ms", 250)
        self.buffer.setSpecialValueText(self.t("Automatic"))
        self.buffer.setToolTip(self.t("Source buffering. Audio-device latency is independent."))
        self.row(form, "Source buffering", self.buffer)
        self.section(content, "Levels and balance")
        form = self.form(content)
        self.gain = self.check("Normalize playback volume", self.dsp["replaygain"])
        self.gain.setEnabled(self.host.engine.supports("rgvolume"))
        self.album_gain = self.check("Prefer album gain", self.dsp["album_gain"])
        self.album_gain.setEnabled(self.gain.isChecked() and self.gain.isEnabled())
        self.gain.toggled.connect(self.album_gain.setEnabled)
        self.row(form, "ReplayGain", self.gain)
        self.row(form, "", self.album_gain)
        self.preamp = self.spin(-20, 12, self.dsp["preamp"], " dB")
        self.row(form, "Preamp", self.preamp)
        self.reserve = self.check("Automatic headroom", self.dsp.get("auto_headroom", False))
        self.reserve.setToolTip(self.t("Reduce gain before EQ by the sum of positive boosts plus 1 dB."))
        self.row(form, "", self.reserve)
        self.limiter = self.check("Soft limiter", self.dsp.get("limiter", False))
        self.limiter.setEnabled(self.host.engine.supports("rglimiter"))
        self.limiter.setToolTip(self.t("Uses floating-point processing and softens loud peaks."))
        self.row(form, "", self.limiter)
        self.bypass = self.check("Bypass audio effects", self.dsp.get("bypass", False))
        self.bypass.setToolTip(self.t("Skip ReplayGain, EQ, preamp, balance and protection. Volume may change."))
        self.row(form, "", self.bypass)
        self.balance = QSlider(Qt.Orientation.Horizontal)
        self.balance.setRange(-100, 100)
        self.balance.setValue(round(100 * self.dsp["balance"]))
        self.balance.setEnabled(self.host.engine.supports("audiopanorama"))
        self.row(form, "Stereo balance", self.balance)
        self.tunings = dict(self.original.get("output_tunings", {}))
        self.tuning_bands = list(self.dsp["bands"])
        self.remember_tuning = self.check("Save tuning for this output on Apply", False)
        content.addWidget(self.remember_tuning)
        self.load_tuning = button(self.t("Recall saved tuning"), self.recall_tuning, style="flat")
        content.addWidget(self.load_tuning)
        self.device.currentIndexChanged.connect(self.select_tuning)
        self.select_tuning()

    def select_tuning(self, *_):
        self.remember_tuning.setChecked(False)
        key = self.device.currentData()
        self.remember_tuning.setEnabled(bool(key))
        self.load_tuning.setEnabled(bool(key and key in self.tunings))

    def recall_tuning(self):
        # Never apply headphone compensation just because the default device changed.
        if profile := self.tunings.get(self.device.currentData()):
            self.tuning_bands = list(profile["bands"])
            self.preamp.setValue(profile["preamp"])
            self.balance.setValue(profile["balance"])
            self.reserve.setChecked(profile["auto_headroom"])
            self.limiter.setChecked(profile["limiter"] and self.limiter.isEnabled())
            self.bypass.setChecked(False)


    def build_spectrum(self, content):
        self.analyzer = self.check("Show visualization in Now Playing", self.dsp["spectrum"])
        self.dock_analyzer = self.check("Show spectrum behind the track title", self.original.get("transport_spectrum", True))
        self.dock_analyzer.setEnabled(self.host.engine.supports("spectrum"))
        modes = [("Spectrum", "spectrum"), ("VU meters", "vu"), ("Oscilloscope", "scope")]
        self.visual = self.combo(modes, self.original.get("visual", "spectrum"))
        self.visual.setEnabled(self.analyzer.isChecked())
        self.analyzer.toggled.connect(self.visual.setEnabled)
        self.visual.setToolTip(self.t("Oscilloscope uses the latest PCM buffer if the output exposes it."))
        content.addWidget(self.dock_analyzer)
        content.addWidget(self.analyzer)
        self.row(self.form(content), "Visualization", self.visual)
        bands = (("Minimal · 16 bands", 16), ("Classic · 32 bands", 32), ("Detailed · 64 bands", 64))
        self.spectrum_size = self.combo(bands, self.dsp["spectrum_bands"])
        def update_spectrum_size():
            self.spectrum_size.setEnabled(self.analyzer.isEnabled()
                                           and (self.analyzer.isChecked() or self.dock_analyzer.isChecked()))

        update_spectrum_size()
        self.analyzer.toggled.connect(update_spectrum_size)
        self.dock_analyzer.toggled.connect(update_spectrum_size)
        self.row(self.form(content), "Spectrum preset", self.spectrum_size)

    def build_library(self):
        content = self.tab("Library")
        self.section(content, "Music locations and backup")
        content.addWidget(button(self.t("Library and backup"), self.host.library_settings, style="flat"))
        content.addWidget(button(self.t("Library health…"), lambda: self.host.run_maintenance("health"), style="flat"))
        from .connectivity import diagnostics
        self.section(content, "Network and privacy")
        self.offline = self.check("Offline mode", self.original.get("offline", False))
        content.addWidget(self.offline)
        hint = label(self.t("Pause streams, lookups, updates and uploads. Your library and pending listens stay on this device."), "muted")
        hint.setWordWrap(True)
        content.addWidget(hint)
        content.addWidget(button(self.t("Connection checks"), lambda: diagnostics(self.host, self), style="flat"))
        self.radio_minutes = self.spin(0, 720, self.original.get("radio_minutes", 0), self.t(" min"))
        self.radio_minutes.setSpecialValueText(self.t("Until skipped"))
        self.row(self.form(content), "Radio timer for new stations", self.radio_minutes)
        self.section(content, "Online metadata")
        self.metadata_miss_days = self.spin(0, 90, self.original.get("metadata_miss_days", 30), self.t(" days"))
        self.metadata_miss_days.setSpecialValueText(self.t("Off"))
        self.row(self.form(content), "Remember unmatched MusicBrainz searches", self.metadata_miss_days)
        self.section(content, "Listening history")
        content.addWidget(button(self.t("Open listening history"), self.open_history, style="flat"))
        content.addWidget(button(self.t("Listening history sync…"), lambda: self.host.configure_listenbrainz(self), style="flat"))

    def open_history(self):
        self.host.leave_preferences()
        self.host.navigate("Listening history")

    def build_desktop(self):
        content = self.tab("Desktop")
        self.section(content, "Window and notification area")
        tray_available = QSystemTrayIcon.isSystemTrayAvailable()
        self.always_on_top = self.check("Always on top", self.original.get("always_on_top", False))
        self.tray = self.check("Show notification-area controls", self.original.get("tray", False))
        self.notifications = self.check("Show notifications", self.original.get("notifications", True))
        self.close_to_tray = self.check("Keep playing when the window is closed", self.original.get("close_to_tray", False))
        self.mini_top = self.check("Keep mini player on top", self.original.get("mini_top", False))
        for field in (self.always_on_top, self.mini_top, self.notifications, self.tray, self.close_to_tray):
            content.addWidget(field)
        self.tray.setEnabled(tray_available)
        self.close_to_tray.setEnabled(tray_available)
        self.section(content, "Player layouts")
        content.addWidget(ActionGrid([button(self.t(name), lambda _checked=False, mode=name: self.open_mode(mode),
                                             style="flat") for name in ("Mini player", "Focus")]))

    def open_mode(self, mode):
        self.host.leave_preferences()
        self.host.set_mode(mode)

    def build_shortcuts(self):
        content = self.tab("Shortcuts")
        self.section(content, "Keyboard shortcuts")
        form = self.form(content)
        self.keys = {}
        for command, (_, default) in self.host.shortcut_map().items():
            self.keys[command] = QLineEdit(self.original.get("shortcuts", {}).get(command, default))
            self.row(form, command, self.keys[command])

    def build_about(self):
        from . import updates

        self.updates = updates
        content = self.tab("About")
        self.about_tab = self.tabs.count() - 1
        current = updates.installed_version()
        heading = label(f"{APP_NAME} {current}", "heading")
        heading.setWordWrap(True)
        content.addWidget(heading)
        description = label(self.t("An offline-first desktop music player for local files, radio, and music servers."), "muted")
        description.setWordWrap(True)
        content.addWidget(description)
        credits = label(self.t("Stoctave by thgzzs and contributors. GPL-3.0-or-later. Built with Qt, GStreamer, "
                               "Mutagen, and SQLite. Geist and Geist Mono by Vercel."), "muted")
        credits.setWordWrap(True)
        content.addWidget(credits)
        self.auto_update = self.check("Automatically check for updates", self.original.get("auto_update", False))
        content.addWidget(self.auto_update)
        self.update_status = label("", "muted")
        self.update_status.setWordWrap(True)
        content.addWidget(self.update_status)
        self.install = button(self.t("Download and install"), self.install_release)
        self.install.hide()
        content.addWidget(ActionGrid([button(self.t("Check for updates"), self.check_releases, style="primary"),
                                      self.install]))
        content.addWidget(label(self.t("Version history"), "section"))
        self.release_choice = ChoiceBox()
        self.release_choice.setAccessibleName(self.t("Version history"))
        self.release_choice.currentIndexChanged.connect(self.show_release)
        content.addWidget(self.release_choice)
        self.release_notes = QPlainTextEdit()
        self.release_notes.setReadOnly(True)
        self.release_notes.setMinimumHeight(125)
        self.release_notes.setAccessibleName(self.t("Release notes"))
        content.addWidget(self.release_notes)
        self.release_link = button(self.t("View release on GitHub"), self.open_release, style="flat")
        content.addWidget(self.release_link)
        content.addWidget(button(self.t("Source and credits"), lambda: open_link(self.host, updates.REPOSITORY),
                                 style="flat"))
        self.show_releases(self.host.release_history or updates.OFFLINE_NOTES, checked=bool(self.host.release_history))

    def show_release(self, _index):
        release = self.release_choice.currentData()
        if release:
            self.release_notes.setPlainText(release.notes)
            self.release_link.setText(self.t("View roadmap on GitHub" if release.preview else "View release on GitHub"))

    def open_release(self):
        if release := self.release_choice.currentData():
            open_link(self.host, release.url)

    def show_releases(self, releases, *, checked=True):
        self.release_choice.clear()
        for release in releases:
            self.release_choice.addItem(f"{APP_NAME} {release.version}", release)
        self.show_release(self.release_choice.currentIndex())
        self.next_release = releases[0]
        available = self.updates.version_key(self.next_release.version) > self.updates.version_key(self.updates.installed_version())
        self.install.setVisible(bool(checked and available and self.next_release.asset and self.updates.portable_root()))
        if checked and available:
            self.update_status.setText(self.t("Stoctave {version} is available.").format(version=self.next_release.version))
        elif checked:
            self.update_status.setText(self.t("You’re on the latest stable version."))
        else:
            self.update_status.setText("")

    def text(self, message):
        return self.t(message)

    def notify(self, message):
        self.update_status.setText(self.t(message))

    def check_releases(self):
        from .lookup import fetch

        if releases := fetch(self, "GitHub", self.updates.published_releases, message="Checking for Stoctave updates…"):
            self.host.release_history = releases
            self.show_releases(releases)

    def install_release(self):
        from shutil import rmtree

        from .lookup import fetch

        root = self.updates.portable_root()
        if root is None:
            return
        if self.host.db.directory.resolve().is_relative_to(root / "runtime"):
            self.notify("Move your data directory outside the bundled runtime before updating.")
            return
        question = self.t("Close Stoctave and install version {version}? Stoctave will reopen after the update.").format(
            version=self.next_release.version)
        if QMessageBox.question(self, APP_NAME, question) != QMessageBox.StandardButton.Yes:
            return
        stage = fetch(self, "GitHub", lambda stop: self.updates.stage_update(self.next_release, root, stop),
                      timeout=360, message="Downloading and verifying the Stoctave update…")
        if stage:
            try:
                self.updates.install_on_exit(root, stage, self.host.db.directory)
            except (OSError, ValueError) as error:
                rmtree(stage, ignore_errors=True)
                self.notify(self.t("The Windows updater could not start.") + " " + str(error))
                return
            self.host.quit_player()

    def tab_changed(self, index):
        if index < 0:
            return
        self.host.settings_tab = index
        self.section_picker.setCurrentIndex(index)
        if self.tabs.widget(index) is not self.audio_tab or self.outputs_loaded:
            return
        self.outputs_loaded = True
        selected = self.device.currentData()
        known = self.host.engine.devices()
        self.device.clear()
        self.device.addItem(self.t("System default"), "")
        for key, (name, _) in known.items():
            self.device.addItem(name, key)
        if selected and selected not in known:
            self.device.addItem(selected, selected)
        self.device.setCurrentIndex(max(0, self.device.findData(selected)))

    def show_error(self, message):
        self.error.setText(self.t(message))
        self.error.setVisible(bool(message))

    def apply(self):
        overrides = {key: field.text().strip() for key, field in self.keys.items()}
        sequences = [QKeySequence.fromString(value, QKeySequence.SequenceFormat.PortableText).toString()
                     for value in overrides.values() if value]
        if any(not value or "Unknown" in value for value in sequences) or len(sequences) != len(set(sequences)):
            self.show_error("Settings were unchanged because a keyboard shortcut is invalid or duplicated.")
            return
        dsp = dict(replaygain=self.gain.isChecked(), album_gain=self.album_gain.isChecked(),
                   bands=self.tuning_bands, preamp=self.preamp.value(), auto_headroom=self.reserve.isChecked(),
                   limiter=self.limiter.isChecked(), bypass=self.bypass.isChecked(),
                   balance=self.balance.value() / 100, spectrum=self.analyzer.isChecked(),
                   spectrum_bands=self.spectrum_size.currentData())
        if self.device.currentData() and self.remember_tuning.isChecked():
            self.tunings[self.device.currentData()] = dict(bands=self.tuning_bands, preamp=self.preamp.value(),
                                                          balance=self.balance.value(), auto_headroom=self.reserve.isChecked(),
                                                          limiter=self.limiter.isChecked())
        hidden = [item.data(Qt.ItemDataRole.UserRole) for i in range(self.navigation.count())
                  if (item := self.navigation.item(i)).checkState() == Qt.CheckState.Unchecked]
        updates = dict(artwork_size=self.artwork_size.currentData(), artist_banners=self.artist_banners.isChecked(),
                       output_tunings=self.tunings, theme=self.theme.currentData(), density=self.density.currentData(), accent=self.accent,
                       scale=self.scale.value(), language=self.language.currentData(), hidden_nav=hidden,
                       always_on_top=self.always_on_top.isChecked(), mini_top=self.mini_top.isChecked(), tray=self.tray.isChecked(),
                       notifications=self.notifications.isChecked(),
                       close_to_tray=self.close_to_tray.isChecked(), reduce_motion=self.reduce_motion.isChecked(),
                       waveform=self.waveform.isChecked(), visual=self.visual.currentData(), transport_spectrum=self.dock_analyzer.isChecked(),
                       buffer_ms=self.buffer.value(), shortcuts=overrides, queue_covers=self.queue_covers.isChecked(),
                       radio_minutes=self.radio_minutes.value(), offline=self.offline.isChecked(),
                       auto_update=self.auto_update.isChecked(), metadata_miss_days=self.metadata_miss_days.value())
        if error := self.host.apply_preferences(updates, dsp, self.device.currentData()):
            self.show_error(error)
