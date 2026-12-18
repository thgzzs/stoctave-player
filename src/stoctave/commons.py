"""User-initiated Commons photo search. Only a confirmed thumbnail enters the profile."""
from html import unescape
import re
from urllib.parse import urlencode

from . import connectivity
from .online import LookupError, online_client

PROVIDER = "Wikimedia Commons"
THUMBNAILS = ("https://upload.wikimedia.org/wikipedia/commons/",
              "https://thumb.wikimedia.org/wikipedia/commons/")


def search(client, artist, stop):
    params = dict(action="query", format="json", formatversion=2, generator="search",
                  gsrsearch=artist + " filetype:bitmap", gsrnamespace=6, gsrlimit=10,
                  prop="imageinfo", iiprop="url|mime|extmetadata", iiurlwidth=500,
                  iiextmetadatafilter="Artist|Attribution|Credit|LicenseShortName|LicenseUrl")
    data = client.data(PROVIDER, "https://commons.wikimedia.org/w/api.php?" + urlencode(params), stop, cache=False)
    if not isinstance(data, dict) or "error" in data:
        raise LookupError("Wikimedia Commons could not complete the search.")
    results = []
    query = data.get("query")
    pages = query.get("pages", []) if isinstance(query, dict) else []
    for page in pages if isinstance(pages, list) else ():
        if not isinstance(page, dict) or not isinstance(page.get("pageid"), int) or not page.get("title"):
            continue
        images = page.get("imageinfo")
        if not isinstance(images, list) or not images or not isinstance(images[0], dict):
            continue
        info = images[0]
        url = info.get("thumburl")
        if not isinstance(url, str) or not url.startswith(THUMBNAILS):
            continue
        if info.get("mime") not in ("image/jpeg", "image/png", "image/webp"):
            continue

        def field(key):
            fields = info.get("extmetadata")
            entry = fields.get(key) if isinstance(fields, dict) else None
            value = entry.get("value", "") if isinstance(entry, dict) else ""
            return " ".join(unescape(re.sub(r"<[^>]*>", " ", str(value))).split())

        author = field("Artist") or field("Attribution")
        license_name = field("LicenseShortName")
        if not author or not license_name:
            continue
        source = f"https://commons.wikimedia.org/?curid={page['pageid']}"
        credit = dict.fromkeys(filter(None, (author, field("Attribution"), field("Credit"),
                                             license_name, field("LicenseUrl"))))
        results.append((page["title"], url, source, " · ".join(credit)))
    return results


def find_photo(host, artist):
    from PySide6.QtWidgets import QInputDialog
    from .lookup import choose, fetch, preview_cover

    if connectivity.offline.is_set():
        host.notify(connectivity.OFFLINE)
        return
    term, ok = QInputDialog.getText(host, PROVIDER, host.text("Search Wikimedia Commons for"), text=artist)
    if not ok or not term.strip():
        return
    client = online_client(host)
    results = fetch(host, PROVIDER, lambda stop: search(client, term.strip(), stop))
    if results == []:
        host.notify("No photos with author and license information found.")
    if not results:
        return
    index = choose(host, PROVIDER, [title for title, *_ in results])
    if index is None:
        return
    title, url, source, credit = results[index]
    data = fetch(host, PROVIDER, lambda stop: client.request(PROVIDER, url, stop, limit=4_194_304))
    if data and preview_cover(host, data, 1, photo=(artist, title, credit, source)):
        try:
            host.apply_cover("artist", artist, host.db.store_artwork(data),
                             attribution=dict(title=title, credit=credit, source=source))
        except (OSError, ValueError) as error:
            host.notify(str(error))
