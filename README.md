# x-bookmark-export

Standalone Python CLI for exporting X bookmarks from a browser-logged-in session.

Current implementation strategy:

- Extract Chromium cookies from the local browser profile.
- Read Chromium's local cache to discover the current `Bookmarks` GraphQL descriptor.
- Fetch the live X web `main.*.js` bundle to extract the public bearer token.
- Replay that request with pagination and export the result.
- Render fetch progress on stderr, using a record-aware progress bar when the response exposes a total count.

## Install

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

## Usage

```bash
x-bookmark-export --browser chromium --profile Default --out bookmarks.json
```

Useful flags:

- `--keyring auto|basic|gnome|kwallet`
- `--max-pages 10`
- `--count 50`
- `--raw-pages-dir raw_pages`
- `--save-template bookmarks_query.json`
- `--load-template bookmarks_query.json`

## Notes

- Chromium cookie decryption is implemented locally and does not call external services.
- On Linux, decrypting `v11` cookies may require access to GNOME Keyring or KWallet.
- The Bookmarks query descriptor is read from the Chromium profile cache. If discovery fails, open `https://x.com/i/bookmarks` in Chromium once and retry.
