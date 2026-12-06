# Mac library launcher

Keep `Download-Library.command`, `run_library.py`, `.venv`, and `source` in one project folder. The installed folder is `/Volumes/MattData/Matt Documents/tiddl`.
Double-click this file in Finder. Terminal starts the library download and waits for Return when the run ends.

The launcher resolves its own folder, changes into it, and calls `./.venv/bin/python ./run_library.py`. The runner resolves its source and logs relative to its own file. Move the whole project folder together; copying only the launcher is not sufficient. It sets PATH for FFmpeg, uses the existing `/Users/matthewstanbro/.tiddl` login and configuration, and writes all new logs to the project `logs` folder. Login links appear only when login is required. Login device codes are excluded from the run log. It does not open a browser.

StudioDrive must be a mounted volume. The runner tests writes in the destination, tracks and M3U folders before it sends a TIDAL request. A kernel file lock prevents two new launchers from running together. The old launcher's lock is also honored and released on normal exit or interruption. An old lock left by a killed process must be checked before removal.

The default run downloads favorite tracks newest-first, saved albums, and both saved and owned playlists. At most three library resources are active at once. Album and playlist pages finish before the next page is fetched. Three audio downloads can run at once. Completion order can differ from queue order. The configured filename is `tracks/{item.artist} - {item.title} - {item.id}`. Common templates and a lookup by TIDAL track ID reuse one existing audio path across all library sources. Lookup accepts the old ID-first names and the new ID-last names. Changing the template does not rename existing audio or change existing cue paths. Existing audio is skipped, with no metadata rewrite or modification-time update.

The source starts from `test/pr427-primary-artist` at `d72a3d5cee692a4b4eb8c8775f152a2bf64fbab3`. This includes PR #427's Hi-Res/stereo playback profile change (`a7739f736b9b46f06e33e7b8a4eb350ec840050a`), which is absent from the released 3.4.4 code. The Mac additions:

- Put the singular `track.artist` first, then the supplied `track.artists`, with exact-name duplicate removal in first-occurrence order. Preserve all characters and spacing in tags. Set ALBUMARTIST to the track's primary artist. FLAC ARTIST remains a list of separate values.
- Sanitize only slash, NUL and Finder's reserved colon in APFS path segments. Reuse existing paths by track ID before writing a new file.
- Read favorite track creation dates with pagination and sort newest-first. Read the paginated combined saved/owned playlist endpoint. The latter endpoint is also used in [python-tidal](https://github.com/EbbLabs/python-tidal/blob/main/tidalapi/user.py).
- Stop on an HTTP 429 from the API, login, cover, or audio server. Save a cooldown that follows Retry-After (seconds or HTTP date), or 15 minutes when no valid interval is given. Later runs send no requests during that cooldown. A 404 is reported once for that request and ordinary queue work can continue.
- Remove partial temporary audio files after failed requests. Do not print server response bodies or authorization headers. Suppress upstream debug logs during the run.

Local checks, with no TIDAL requests:

```sh
cd "/Volumes/MattData/Matt Documents/tiddl"
./Download-Library.command --check
```

A limited one-track download:

```sh
./Download-Library.command --track TRACK_ID
```

Control-C is reported as an incomplete run. Final totals distinguish downloaded audio, unavailable requests and other failures. Missing lyrics are optional and do not make an audio download fail.

The project test suite includes an actual generated FLAC, exact artist-order and Unicode checks, existing-file reuse and M3U checks, pagination, missing-drive protection, run locking, log redaction, and 404/429 handling. Tests do not replace the Finder GUI check. LaunchServices association can be checked without opening a window. Actual Finder/Terminal acceptance still requires the isolated automation desktop or a check by Matthew.

To rebuild the environment, use Python 3.13, install `macos/requirements.lock.txt` with uv, and install this source with `uv pip install --no-deps -e .`. Copy the two files in `macos` to the install folder and set mode 700 on the `.command` file. Do not copy logs, caches or login files into the repository.
