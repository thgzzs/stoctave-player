# Stoctave extension API 1

The first implementation supports browser searches for metadata and lyrics. Each extension is a small JSON document. The host owns the menu, user prompts and browser launch. Stoctave never imports an extension as code.

## Try a search

1. Save [the sample manifest](../examples/metadata-search.json).
2. Open **Add music → Tools → Manage extensions**. Choose **Install or update…** and review the identifier, revision and destination. Installation leaves the extension disabled.
3. Select the entry, choose **Enable / disable** and review the disclosure. Open **Track details → Online lookup** for a song and choose the new search.
4. Check the exact destination and search terms. Accept to open your browser, or cancel to keep the terms local. If a MusicBrainz search finishes with no releases, the enabled metadata searches are also available there.

A browser search can use existing browser cookies and the site may redirect you. The player does not import search results or sign in for you. Offline mode prevents launches. Disable or remove an entry in the same manager. The catalog stores the manifest and activation flag, so library backups can also contain them.

## Compatibility

Use UTF-8 JSON, up to 4 KiB. All seven fields are required. Unknown fields and unsupported API versions fail validation. A profile accepts 32 manifests. Updates must use the same ID and a larger integer revision. Every update requires reactivation, including changes to the destination. Invalid entries are skipped on lookup. The player reads no extension files at startup.

| Field | Rule |
| --- | --- |
| api | Integer 1 |
| id | 2–64 lowercase ASCII letters, digits, periods or hyphens, starting with a letter |
| revision | Integer from 1 to 999999 |
| name | 1–48 letters, digits, spaces, underscores, periods or hyphens |
| kind | metadata or lyrics |
| endpoint | HTTPS domain and path, including the initial slash. No query, fragment, credentials, IP literal or port |
| parameter | Query key starting with an ASCII letter, followed by up to 31 letters, digits, underscores or hyphens |

The host joins the artist and title with one space, truncating each to 150 characters, then URL-encodes them as one parameter. The manifest cannot specify a shell command, local path, request body, credentials or headers. The user chooses the manifest file. Its contents are copied into the profile. Changing the original file has no effect.

## Capability boundaries

All capabilities share the manifest version check. The following table distinguishes shipped handlers from reserved designs. The loader rejects every reserved kind. Implementing any of them requires an API revision and separate tests.

| Capability | Input and result | Access boundary |
| --- | --- | --- |
| Metadata and lyrics | Selected song → reviewed browser search | Explicit confirmation per search |
| Streaming | Public track ID → temporary candidate URL | Reserved. Host validates redirects and keeps credentials outside manifests |
| Radio link resolution | Submitted address → bounded station candidates | Reserved. Validate links before playback and prohibit scripts |
| Effects | Audio parameters → approved DSP configuration | Reserved. Restrict to bounded host effects |
| Visualizers | Downsampled levels → display settings | Reserved. Cap update rate and stop when hidden |
| Themes | Named palette and contrast constraints → preview | Reserved. Existing appearance presets remain separate |
| Audio formats | MIME types → installed decoder capability | Reserved. No native library loading from a manifest |

There is no public registry or publisher verification in this version. Review each destination yourself. Executable extensions require a separate isolation design.
