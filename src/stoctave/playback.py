"""GStreamer playback adapter and the application's ordered play queue."""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstAudio", "1.0")
gi.require_version("GstPbutils", "1.0")
from gi.repository import Gio, GLib, Gst, GstAudio, GstPbutils


from .queue_model import PlayQueue


AUDIO_QUEUE_MS = 30
FLAT_EQ = (0,) * 10


def headroom_db(preamp, bands):
    """Conservative reserve for overlapping positive filters, with 1 dB margin."""
    boost = max(0, preamp) + sum(max(0, band) for band in bands)
    return boost + 1 if boost else 0


class AudioEngine:
    """GStreamer owns decoding, clocking, DSP and the audio sink."""

    def __init__(self, sink=None):
        Gst.init(None)
        self.pipeline = Gst.ElementFactory.make("playbin3")
        if self.pipeline is None:
            raise RuntimeError("GStreamer playbin3 is unavailable. Install gst-plugins-base.")
        self.bus = self.pipeline.get_bus()
        self.end_handler = None
        self.meter = None
        self.scope_sink = None
        self.lock = threading.RLock()
        self.following = None
        self.following_gain = 0.0
        self.handoff_gain = None
        self.filter_started = False
        self.handoff = None
        self.started = False
        self.wanted = Gst.State.NULL
        self.pending_seek = None
        self.segment_start = self.segment_end = 0
        self.default_sink = sink
        self.sink = sink
        self.device = ""
        self.monitor = None
        # Use the output stream's volume when available, with playbin's downstream fallback.
        self.pipeline.set_property("flags", 2 | 16 | 2048)
        if sink:
            self.pipeline.set_property("audio-sink", sink)
        self.filters = {}
        self.dsp_profile = None
        self.master_volume = (1.0, False)
        self.pipeline.connect("about-to-finish", self._about_to_finish)
        self.pipeline.connect("element-setup", self.setup_output)
        self.pipeline.connect("source-setup", self.setup_stream_source)
        self.live = False
        self.icy_metadata = False
        self.radio_ready = False
        self.radio_http = 0
        self.remote = False
        self.remote_bitrate = 0
        self.buffering = False
        self.remote_ready = False
        self.remote_seekable = False
        self.trust_bundle = None
        self.tls_database = None
        self.tls_path = None
        self.configure_dsp()

    def setup_stream_source(self, pipeline, source):
        if self.live or self.remote:
            settings = [("timeout", 8), ("retries", 0), ("user-agent", "Stoctave music player")]
            settings.append(("iradio-mode", self.live and self.icy_metadata))
            if self.remote:
                settings.append(("automatic-redirect", False))
            for name, value in settings:
                if source.find_property(name) is not None:
                    source.set_property(name, value)
            if source.find_property("tls-database") is not None:
                self.apply_stream_trust(source)

    def apply_stream_trust(self, source):
        configured = os.environ.get("SSL_CERT_FILE", "")
        if self.tls_path != configured:
            self.tls_database = None
            self.tls_path = configured
            if self.trust_bundle:
                self.trust_bundle.cleanup()
                self.trust_bundle = None
            anchors = configured if configured and Path(configured).is_file() else None
            if sys.platform == "win32":
                from .stream_trust import windows_bundle

                try:
                    anchors, self.trust_bundle = windows_bundle(anchors)
                except (AttributeError, OSError):
                    pass
            if anchors:
                try:
                    self.tls_database = Gio.TlsFileDatabase.new(str(anchors))
                except GLib.Error:
                    pass
        if self.tls_database is not None:
            source.set_property("tls-database", self.tls_database)

    def setup_output(self, _pipeline, element):
        parent = element.get_parent()
        if parent is None:
            return
        audio_chain = parent.get_name() == "abin"
        if audio_chain and element.get_name() == "aqueue":
            # This queue holds PCM that has already gone through EQ.
            factory = element.get_factory()
            if factory and factory.get_name() == "queue":
                element.set_property("max-size-time", AUDIO_QUEUE_MS * Gst.MSECOND)
        if not element.flags & Gst.ElementFlags.SINK:
            return
        if element.find_property("last-sample") and (audio_chain or isinstance(element, GstAudio.StreamVolume)):
            self.scope_sink = element
        if isinstance(element, GstAudio.StreamVolume):
            output = element
        elif audio_chain and isinstance(element, Gst.Bin):
            output = element.get_by_interface(GstAudio.StreamVolume)
        else:
            return
        if output is not None:
            # A newly selected sink can lose playbin's pending volume on a chain rebuild.
            # Seed it before the first buffer, including when autoaudiosink changes child.
            level, muted = self.master_volume
            if muted:
                output.set_property("mute", True)
            output.set_property("volume", level)
            if not muted:
                output.set_property("mute", False)

    def configure_buffer(self, milliseconds):
        duration = int(milliseconds) * Gst.MSECOND if milliseconds else -1
        self.pipeline.set_property("buffer-duration", duration)
        flags = int(self.pipeline.get_property("flags"))
        self.pipeline.set_property("flags", flags | 256 if milliseconds else flags & ~256)

    def wake_on_end(self, wake):
        """Notify the event loop only. The consumer still owns the bus and queue."""
        if self.end_handler is not None:
            self.bus.disconnect(self.end_handler)
            self.bus.disable_sync_message_emission()
            self.end_handler = None
        if wake is not None:
            self.bus.enable_sync_message_emission()
            self.end_handler = self.bus.connect("sync-message::eos", lambda *_: wake())

    def close(self):
        self.wake_on_end(None)
        self.stop()
        self.tls_database = None
        if self.trust_bundle:
            self.trust_bundle.cleanup()
            self.trust_bundle = None
        self.tls_path = None
        if self.monitor:
            self.monitor.stop()

    def stop(self):
        with self.lock:
            self.started = False
            self.following = None
            self.handoff = None
            self.handoff_gain = None
            self.filter_started = False
        self.pending_seek = None
        self.segment_start = self.segment_end = 0
        self.wanted = Gst.State.NULL
        self.pipeline.set_state(Gst.State.NULL)
        self.scope_sink = None
        self.remote_bitrate = 0
        self.buffering = False
        self.live = self.remote = self.remote_ready = self.remote_seekable = False
        self.radio_ready = False
        self.radio_http = 0
        while self.bus.pop():
            pass

    def load_stream(self, uri, *, metadata=True):
        # ICY inserts metadata into the audio byte stream. Explicitly disable
        # souphttpsrc's default request when the demuxer cannot be loaded.
        self.icy_metadata = metadata and self.supports("icydemux")
        return self.load_network(uri, live=True)

    def load_network(self, uri, *, live=False, offset=0):
        from .connectivity import offline
        if offline.is_set():
            return False
        self.stop()
        self.live = live
        self.remote = not live
        self.pipeline.set_property("uri", uri)
        if "rgvolume" in self.filters:
            self.filters["rgvolume"].set_property("fallback-gain", 0.0)
        self.pending_seek = offset if offset and self.remote else None
        self.wanted = Gst.State.PLAYING
        requested = Gst.State.PAUSED if self.pending_seek is not None else self.wanted
        return self.pipeline.set_state(requested) != Gst.StateChangeReturn.FAILURE

    def query_remote_seek(self):
        query = Gst.Query.new_seeking(Gst.Format.TIME)
        return self.pipeline.query(query) and query.parse_seeking()[1]

    def load(self, path, *, playing=True, offset=0, following=None, gain=0.0, following_gain=0.0,
             segment=(0, 0)):
        self.stop()
        self.segment_start, self.segment_end = segment
        self.pipeline.set_property("uri", Path(path).absolute().as_uri())
        if "rgvolume" in self.filters:
            self.filters["rgvolume"].set_property("fallback-gain", gain)
        self.set_following(following, gain=following_gain)
        self.pending_seek = offset if offset or any(segment) else None
        self.wanted = Gst.State.PLAYING if playing else Gst.State.PAUSED
        # Seek after preroll, before releasing the pipeline to start playback.
        requested = Gst.State.PAUSED if self.pending_seek is not None else self.wanted
        return self.pipeline.set_state(requested) != Gst.StateChangeReturn.FAILURE

    def set_playing(self, playing):
        self.wanted = Gst.State.PLAYING if playing else Gst.State.PAUSED
        if self.pending_seek is None:
            self.pipeline.set_state(self.wanted)

    def continue_segment(self, start, end):
        """After EOS, reuse the decoder for the next adjacent segment of this stream."""
        if self.wanted != Gst.State.PLAYING or not self.segment_end or self.segment_end != start:
            return False
        previous = self.segment_start, self.segment_end
        self.segment_start, self.segment_end = start, end
        if self.seek(0):
            return True
        self.segment_start, self.segment_end = previous
        return False

    def seek(self, milliseconds):
        if self.pending_seek is not None:
            self.pending_seek = max(0, int(milliseconds))
            return True
        when = self.segment_start + max(0, int(milliseconds)) * Gst.MSECOND
        # Avoid decoding from an earlier position to get sample accuracy over HTTP.
        flags = Gst.SeekFlags.FLUSH if self.remote else Gst.SeekFlags.FLUSH | Gst.SeekFlags.ACCURATE
        if self.segment_end:
            when = min(when, self.segment_end - 1)
            return self.pipeline.seek(1.0, Gst.Format.TIME, flags, Gst.SeekType.SET, when,
                                      Gst.SeekType.SET, self.segment_end)
        return self.pipeline.seek_simple(Gst.Format.TIME, flags, when)

    def position(self):
        if self.pending_seek is not None:
            return self.pending_seek
        ok, value = self.pipeline.query_position(Gst.Format.TIME)
        return max(0, value - self.segment_start) // Gst.MSECOND if ok else 0

    def volume(self, volume, muted=False):
        volume = min(1.0, max(0.0, volume))
        muted = bool(muted)
        previous_level, previous_mute = self.master_volume
        self.master_volume = (volume, muted)
        if muted and not previous_mute:
            self.pipeline.set_property("mute", True)
        if volume != previous_level:
            self.pipeline.set_property("volume", volume)
        if not muted and previous_mute:
            self.pipeline.set_property("mute", False)

    def set_following(self, path=None, *, gain=0.0):
        with self.lock:
            if self.handoff is None:
                self.following = Path(path).absolute().as_uri() if path else None
                self.following_gain = gain
                return True
        return False

    def _about_to_finish(self, playbin):
        with self.lock:
            if self.following is not None and self.handoff is None:
                self.handoff = self.following
                self.handoff_gain = self.following_gain
                self.following = None
                playbin.set_property("uri", self.handoff)

    def poll(self):
        events = []
        if self.monitor is not None:
            bus = self.monitor.get_bus()
            while (notice := bus.pop()) is not None:
                if notice.type == Gst.MessageType.DEVICE_REMOVED:
                    if device := notice.parse_device_removed():
                        events.append(("device-removed", self.device_key(device)))
                elif notice.type == Gst.MessageType.DEVICE_ADDED:
                    if device := notice.parse_device_added():
                        events.append(("device-added", self.device_key(device)))
        while (message := self.bus.pop()) is not None:
            kind = message.type
            if kind == Gst.MessageType.ERROR:
                error, _debug = message.parse_error()
                selected_output_failed = (self.device and self.sink and message.src
                                          and (message.src == self.sink or message.src.has_as_ancestor(self.sink))
                                          and GLib.quark_from_string(error.domain) == Gst.ResourceError.quark())
                if self.live and not selected_output_failed:
                    events.append(("radio-error", self.radio_error(error)))
                else:
                    reason = ("The music server track could not play. Retry it or choose Next."
                              if self.remote else error.message)
                    events.append(("output-error" if selected_output_failed else "error", reason))
            elif kind == Gst.MessageType.BUFFERING:
                self.buffering = message.parse_buffering() < 100
            elif kind == Gst.MessageType.STREAM_START:
                with self.lock:
                    if self.started and self.handoff:
                        events.append(("advance", self.handoff))
                        self.handoff = None
                    self.started = True
            elif kind == Gst.MessageType.ASYNC_DONE and self.remote and not self.remote_ready:
                self.remote_ready = True
                self.remote_seekable = bool(self.query_remote_seek())
                offset = self.pending_seek
                self.pending_seek = None
                if offset and self.remote_seekable:
                    self.seek(offset)
                if offset is not None:
                    self.pipeline.set_state(self.wanted)
                events.append(("server-ready", None))
            elif kind == Gst.MessageType.ASYNC_DONE and self.pending_seek is not None:
                offset = self.pending_seek
                self.pending_seek = None
                if not self.seek(offset) and (self.segment_start or self.segment_end):
                    events.append(("error", "The decoder could not seek to the CUE track boundary."))
                    break
                self.pipeline.set_state(self.wanted)
            elif self.live and not self.radio_ready and (
                    kind == Gst.MessageType.ASYNC_DONE or
                    (kind == Gst.MessageType.STATE_CHANGED and message.src == self.pipeline
                     and message.parse_state_changed()[1] == Gst.State.PLAYING)):
                # A live pipeline can start without an asynchronous preroll.
                self.radio_ready = True
                events.append(("radio-ready", None))
            elif self.remote and kind in (Gst.MessageType.DURATION_CHANGED, Gst.MessageType.ASYNC_DONE):
                if self.remote_ready:
                    seekable = bool(self.query_remote_seek())
                    if seekable != self.remote_seekable:
                        self.remote_seekable = seekable
                        events.append(("server-seekable", seekable))
            elif kind == Gst.MessageType.TAG and self.remote:
                found, rate = message.parse_tag().get_uint(Gst.TAG_BITRATE)
                if found and rate and rate != self.remote_bitrate:
                    self.remote_bitrate = rate
                    events.append(("server-bitrate", rate))
            elif kind == Gst.MessageType.TAG and self.live:
                tags = message.parse_tag()
                found_title, title = tags.get_string("title")
                found_artist, artist = tags.get_string("artist")
                if found_title or found_artist:
                    events.append(("radio-tags", (title if found_title else "", artist if found_artist else "")))
            elif kind == Gst.MessageType.ELEMENT:
                structure = message.get_structure()
                if self.live and structure and structure.get_name() == "http-headers":
                    code = structure.get_value("http-status-code")
                    if type(code) is int:
                        self.radio_http = code
                if structure and structure.get_name() == "level" and message.src == self.meter:
                    peaks = tuple(structure.get_value("peak"))
                    events.append(("peak", peaks))
                    if self.remote:
                        valid, stamp = structure.get_uint64("stream-time")
                        if valid and stamp != Gst.CLOCK_TIME_NONE:
                            events.append(("stream-peak", (stamp // Gst.MSECOND, max(peaks, default=-100))))
                    events.append(("rms", tuple(structure.get_value("rms"))))
                if structure and structure.get_name() == "spectrum":
                    # get_value cannot marshal GstValueList without the optional gst-python overrides.
                    ok, values = structure.get_list("magnitude")
                    if ok:
                        events.append(("spectrum", tuple(values.get_nth(i) for i in range(values.n_values))))
            elif kind == Gst.MessageType.EOS:
                events.append(("ended", None))
        return events

    def radio_error(self, error):
        status = self.radio_http
        if status == 407:
            return "The network proxy requires sign-in for this station.", True, False
        if status in (401, 403):
            return f"The station or network refused access (HTTP {status}).", True, False
        if status >= 400:
            return f"The station returned HTTP {status}.", status < 500 and status not in (408, 429), False
        domain = GLib.quark_from_string(error.domain)
        if domain == Gst.ResourceError.quark() and error.code == Gst.ResourceError.NOT_FOUND:
            return "The station address is unavailable.", True, False
        if domain == Gst.StreamError.quark():
            if error.code in (Gst.StreamError.TYPE_NOT_FOUND, Gst.StreamError.WRONG_TYPE):
                return "The station address did not return a supported audio stream.", True, True
            if error.code == Gst.StreamError.CODEC_NOT_FOUND:
                return "The station uses an audio codec that is unavailable.", True, False
        reason = error.message.casefold()
        if "certificate" in reason:
            return "The station’s HTTPS certificate could not be verified.", True, False
        if "tls handshake" in reason:
            return "The secure connection to the station failed.", True, False
        if "resolve" in reason or "name or service not known" in reason:
            return "The station’s hostname could not be resolved.", True, False
        if "refused" in reason:
            return "The station server refused the connection.", True, False
        if "timed out" in reason or "timeout" in reason:
            return "The station did not respond in time.", False, False
        return "Could not connect to the station. Check the address and connection.", False, False

    def devices(self):
        if self.monitor is None:
            self.monitor = Gst.DeviceMonitor.new()
            self.monitor.add_filter("Audio/Sink", Gst.Caps.from_string("audio/x-raw"))
            self.monitor.start()
        devices = {}
        for device in self.monitor.get_devices():
            devices[self.device_key(device)] = (device.get_display_name(), device)
        return devices

    @staticmethod
    def device_key(device):
        props = device.get_properties()
        fields = ("device.id", "object.path", "device.path", "node.name", "device.name")
        return next((str(props.get_value(field)) for field in fields if props and props.has_field(field)),
                    device.get_display_name())

    def choose_device(self, key):
        if key == "":
            self.stop()
            self.sink = self.default_sink
        else:
            entry = self.devices().get(key)
            sink = entry[1].create_element(None) if entry else None
            if sink is None:
                return False
            self.stop()
            self.sink = sink
        self.pipeline.set_property("audio-sink", self.sink)
        self.device = key
        return True

    @staticmethod
    def supports(name):
        return bool(Gst.ElementFactory.find(name))

    def spectrum_messages(self, enabled):
        spectrum = self.filters.get("spectrum")
        if spectrum is not None and spectrum.get_property("post-messages") != enabled:
            spectrum.set_property("post-messages", enabled)

    def scope_samples(self):
        """Read one bounded snapshot on the UI thread, without a streaming callback."""
        import struct

        sink = self.scope_sink or self.sink
        if not sink or not sink.find_property("last-sample"):
            return ()
        sample = sink.get_property("last-sample")
        if not sample or not sample.get_caps() or not sample.get_buffer():
            return ()
        caps = sample.get_caps().get_structure(0)
        if caps.get_string("layout") != "interleaved":
            return ()
        fmt = caps.get_string("format") or ""
        kind = {"S16": "h", "S32": "i", "F32": "f", "F64": "d"}.get(fmt[:-2])
        channels = caps.get_value("channels")
        if not kind or not 1 <= channels <= 32:
            return ()
        width = struct.calcsize(kind)
        frame = width * channels
        buf = sample.get_buffer()
        count = min(256, buf.get_size() // frame)
        data = buf.extract_dup(0, count * frame)
        divisor = (1 << (8*width - 1)) if fmt.startswith("S") else 1
        pattern = ("<" if fmt.endswith("LE") else ">") + kind + "x" * (frame - width)
        return tuple(max(-1., min(1., value/divisor)) for value, in struct.iter_unpack(pattern, data))

    def meter_messages(self, enabled):
        if self.meter is not None and self.meter.get_property("post-messages") != enabled:
            self.meter.set_property("post-messages", enabled)

    def configure_dsp(self, *, replaygain=False, album_gain=False, bands=(), preamp=0, balance=0,
                      spectrum=False, spectrum_bands=32, auto_headroom=False, meter=False, limiter=False):
        profile = (replaygain, album_gain, preamp, balance, spectrum, spectrum_bands, auto_headroom, meter, limiter)
        if profile == self.dsp_profile and (self.update_equalizer(bands) or not any(bands)):
            return
        filters = {}
        for kind, enabled in [
            ("rgvolume", replaygain), ("reserve", auto_headroom),
            ("equalizer-10bands", any(bands) or self.supports("equalizer-10bands")),
            ("volume", preamp != 0), ("audiopanorama", balance != 0),
            ("rglimiter", limiter), ("spectrum", spectrum),
        ]:
            if enabled:
                element = Gst.ElementFactory.make("volume" if kind == "reserve" else kind)
                if element is None:
                    raise RuntimeError(f"GStreamer plug-in {kind} is unavailable.")
                filters[kind] = element
        if "equalizer-10bands" in filters:
            for i, gain in enumerate(bands or FLAT_EQ):
                filters["equalizer-10bands"].set_property(f"band{i}", gain)
        if "reserve" in filters:
            filters["reserve"].set_property("volume", 10 ** (-headroom_db(preamp, bands) / 20))
        if "volume" in filters:
            filters["volume"].set_property("volume", 10 ** (preamp / 20))
        if "audiopanorama" in filters:
            filters["audiopanorama"].set_property("panorama", balance)
        if "rgvolume" in filters:
            gain = filters["rgvolume"]
            gain.set_property("album-mode", album_gain)
            gain.get_static_pad("sink").add_probe(Gst.PadProbeType.EVENT_DOWNSTREAM, self._audio_stream_start)
        if "spectrum" in filters:
            filters["spectrum"].set_property("bands", spectrum_bands if spectrum_bands in (16, 32, 64) else 32)
            filters["spectrum"].set_property("interval", 100_000_000)
            filters["spectrum"].set_property("threshold", -80)
        splitter = Gst.ElementFactory.make("audiobuffersplit")
        if splitter:
            Gst.util_set_object_arg(splitter, "output-buffer-duration", "1/100")
        chain = None
        level = Gst.ElementFactory.make("level") if meter else None
        if filters or splitter or level:
            chain = Gst.Bin.new("stoctave-dsp")
            items = [Gst.ElementFactory.make("audioconvert")]
            if splitter:
                items.append(splitter)
            # Attenuate before EQ. Lowering an already clipped integer
            # sample after the equalizer cannot restore its waveform.
            for kind, element in filters.items():
                if kind == "volume" and preamp < 0 and "equalizer-10bands" in filters:
                    continue
                if kind == "equalizer-10bands" and preamp < 0:
                    items.append(filters["volume"])
                if kind == "equalizer-10bands" and not limiter:
                    # Flat EQ passes audio through. Double precision avoids truncating
                    # high-resolution PCM while negotiating the equalizer's input format.
                    endian = "LE" if sys.byteorder == "little" else "BE"
                    precision = Gst.ElementFactory.make("capsfilter")
                    precision.set_property("caps", Gst.Caps.from_string(
                        f"audio/x-raw,format={{S16{endian},F64{endian}}}"))
                    items.append(precision)
                elif kind == "audiopanorama" and "equalizer-10bands" in filters and not limiter:
                    items.append(Gst.ElementFactory.make("audioconvert"))
                items.append(element)
            if level:
                level.set_property("interval", 100 * Gst.MSECOND)
                level.set_property("post-messages", False)
                items.append(level)
            if filters:
                items.append(Gst.ElementFactory.make("audioconvert"))
            for current in items:
                chain.add(current)
            for source, target in zip(items, items[1:]):
                if not source.link(target):
                    raise RuntimeError("Unable to link the audio filter chain.")
            chain.add_pad(Gst.GhostPad.new("sink", items[0].get_static_pad("sink")))
            chain.add_pad(Gst.GhostPad.new("src", items[-1].get_static_pad("src")))
        self.stop()
        self.filters = filters
        self.meter = level
        self.preamp = preamp
        self.pipeline.set_property("audio-filter", chain)
        self.dsp_profile = profile

    def update_equalizer(self, bands):
        equalizer = self.filters.get("equalizer-10bands")
        if not equalizer:
            return False
        reserve = self.filters.get("reserve")
        if reserve:
            target = 10 ** (-headroom_db(self.preamp, bands) / 20)
            previous = reserve.get_property("volume")
            if target < previous:
                reserve.set_property("volume", target)
        # Remove boosts before applying new ones, including live preset changes.
        changes = []
        for index, gain in enumerate(bands or FLAT_EQ):
            band = f"band{index}"
            old = equalizer.get_property(band)
            if old != gain:
                changes.append((gain - old, band, gain))
        for _, band, gain in sorted(changes):
            equalizer.set_property(band, gain)
        if reserve and target > previous:
            reserve.set_property("volume", target)
        return True

    def _audio_stream_start(self, pad, info):
        if info.get_event().type == Gst.EventType.STREAM_START:
            with self.lock:
                if self.filter_started and self.handoff_gain is not None:
                    self.filters["rgvolume"].set_property("fallback-gain", self.handoff_gain)
                    self.handoff_gain = None
                self.filter_started = True
        return Gst.PadProbeReturn.OK

    def signal_format(self):
        configured = self.pipeline.get_property("audio-sink")
        if configured:
            caps = self.sink_audio_caps(configured)
            if caps:
                return self.describe_audio(caps)
        sinks = self.pipeline.iterate_recurse()
        for _ in range(64):
            result, sink = sinks.next()
            if result == Gst.IteratorResult.RESYNC:
                sinks.resync()
                continue
            if result != Gst.IteratorResult.OK:
                break
            factory = sink.get_factory()
            if factory and "Sink" in (factory.get_metadata("klass") or "").split("/"):
                caps = self.sink_audio_caps(sink)
                if caps:
                    return self.describe_audio(caps)
        return ""

    @staticmethod
    def sink_audio_caps(sink):
        pad = sink.get_static_pad("sink")
        caps = pad.get_current_caps() if pad else None
        if caps and caps.get_size() and caps.get_structure(0).get_name() == "audio/x-raw":
            return caps
        return None

    @staticmethod
    def describe_audio(caps):
        fields = caps.get_structure(0)
        return " · ".join(str(fields.get_value(key)) + suffix for key, suffix in (
            ("format", ""), ("rate", " Hz"), ("channels", " ch"),
        ) if fields.has_field(key))
