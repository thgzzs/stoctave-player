"""Explicit local Chromaprint analysis and optional AcoustID resolution."""
from __future__ import annotations

import json
import re
import subprocess
from contextlib import suppress
from pathlib import Path
from time import monotonic
from urllib.parse import urlencode
from uuid import UUID

from .online import LookupError, text_field


def calculate(helper, filename, canceled):
    if canceled.is_set():
        raise LookupError("Identification canceled.")
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if hasattr(subprocess, "CREATE_NO_WINDOW") else {}
    try:
        process = subprocess.Popen([helper, "-length", "120", "-json", str(Path(filename).absolute())],
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **options)
    except OSError:
        raise LookupError("Could not start the installed Chromaprint helper.") from None
    deadline = monotonic() + 20
    with process:
        try:
            while not canceled.is_set() and monotonic() < deadline:
                try:
                    output, _ = process.communicate(timeout=.10)
                    break
                except subprocess.TimeoutExpired:
                    continue
            else:
                raise LookupError("Fingerprint analysis canceled or timed out.")
        finally:
            if process.poll() is None:
                with suppress(ProcessLookupError):
                    process.kill()
                process.communicate()
    try:
        if process.returncode or len(output) > 96_000:
            raise ValueError
        parsed = json.loads(output)
        seconds = parsed["duration"]
        fingerprint = parsed["fingerprint"]
        if (type(seconds) not in (int, float) or not 0 < seconds <= 86_400
                or not isinstance(fingerprint, str) or not re.fullmatch(r"[A-Za-z0-9_-]{10,90000}", fingerprint)):
            raise ValueError
        return round(seconds), fingerprint
    except (KeyError, TypeError, ValueError):
        raise LookupError("Chromaprint could not fingerprint this audio file.") from None


def matches(client, helper, filename, key, canceled, *, user_key=""):
    from .connectivity import require_network
    require_network()
    seconds, fingerprint = calculate(helper, filename, canceled)
    fields = {"client": key, "duration": seconds, "fingerprint": fingerprint,
              "meta": "recordings", "format": "json"}
    if user_key:
        fields["user"] = user_key
    payload = urlencode(fields).encode("ascii")
    data = client.data("AcoustID", "https://api.acoustid.org/v2/lookup", canceled, cache=False, body=payload)
    if not isinstance(data, dict) or data.get("status") != "ok" or not isinstance(data.get("results"), list):
        error = data.get("error") if isinstance(data, dict) else None
        if isinstance(error, dict) and error.get("code") == 21:
            raise LookupError("AcoustID requires a user key. Retry with both keys or search by tags.")
        raise LookupError("AcoustID could not complete the lookup. Check your keys or search by tags.")
    found = {}
    for result in data["results"][:15]:
        if not isinstance(result, dict) or type(score := result.get("score")) not in (int, float) or not 0 < score <= 1:
            continue
        recordings = result.get("recordings")
        for row in recordings[:12] if isinstance(recordings, list) else []:
            try:
                identity = str(UUID(row["id"]))
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
            artists = row.get("artists")
            credit = " · ".join(text_field(x.get("name"), 80) for x in artists[:4] if isinstance(x, dict)) if isinstance(artists, list) else ""
            title = text_field(row.get("title")) or identity
            caption = " · ".join(filter(None, (title, credit, f"{score:.0%}", identity[:8])))
            if identity not in found or score > found[identity][0]:
                found[identity] = score, caption
    return [(identity, caption) for identity, (_, caption) in sorted(found.items(), key=lambda item: -item[1][0])[:12]]
