# SPtoMP3

[简体中文](README.md) | [English](README.en.md) | [日本語](README.ja.md)

SPtoMP3 is a local single-track downloader. It checks the title, artist, version, duration and available recording IDs (ISRC). Spotify links default to original audio. MP3 conversion is optional.

> This project is at an early stage. Matching or downloading may stop working when music platforms change.

## Features

- Supports Spotify, NetEase Cloud Music, YouTube Music, and links recognized by song.link
- Uses strict track checks and stops instead of downloading a likely wrong version
- Provides both a local web interface and a command-line interface
- Supports cover art, track metadata, and multiple MP3 quality settings
- Processes download jobs locally and does not operate a public music-hosting service

## Installation

Python 3, `ffmpeg`, `ffprobe`, and an internet connection are required.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Confirm that `ffmpeg` is installed:

```bash
ffmpeg -version
ffprobe -version
```

## Usage

On macOS, double-click `Start-DLDL.command` and paste a music link into the page that opens. Double-click `Stop-DLDL.command` when finished.

You can also use the command line:

```bash
python -m backend.cli "music link"
```

## Audio quality and formats

- **Spotify links** automatically look for a 320 kbps MP3 or lossless file. When neither is available, the app compares matching authorized files and available streams, preferring the higher measured bitrate. It shows the source, codec and bitrate. AAC, Opus or other streams can be retagged or remuxed without re-encoding. Comparing multiple temporary downloads takes extra time and bandwidth. Bitrates across different codecs do not predict listening quality.
- **Use `--native`** to stop if no qualifying file is found. The app checks every MP3 frame at 44.1 or 48 kHz. FLAC, ALAC and linear PCM must be at least 16-bit and 44.1 kHz. Qualifying files are copied byte for byte, checked with SHA-256 and decoded in full. The file format cannot establish the upstream mastering history.
- **Use `--mp3`** to allow conversion, the default for other platforms. Smart mode copies existing MP3 audio where possible. Raising the bitrate does not restore lost detail. Use `--original` to keep the matched stream on other platforms.

### Sources

Spotify identifies the recording. After checking authorized files, the app searches public downloads from [Audius](https://help.audius.co/product/editing-your-release), [Wikimedia Commons](https://commons.wikimedia.org/), [Incompetech](https://incompetech.com/music/royalty-free/licenses/) and [Scott Buckley](https://www.scottbuckley.com.au/library/) using track and artist details. Personal mode also checks non-premium [Free To Use tracks](https://freetouse.com/api). For Spotify links it checks NetEase Music for a free download with the same album, artist credits, title and duration. Trial access and catalog quality labels alone do not qualify. Check each source's licensing and credit requirements, including the [Free To Use license](https://freetouse.com/license). Commercial releases may have no public high-quality download.

- **Personal library** searches only the directory and subdirectories you explicitly set in `SPTOMP3_AUTHORIZED_AUDIO_DIR`. Shared mode and symlinks are excluded. Use authorized files with the title or ISRC in the filename and title and artist tags. Duration must match. An exact album, title and artist match is required when the file lacks an ISRC.
- **Authorized sources.** Set `SPTOMP3_AUTHORIZED_PROVIDER_MANIFEST` to a local JSON file. Each item in its `tracks` array needs `title`, `artist`, `duration_seconds`, either `file_path` or `audio_url`, and `download_authorized` set to the boolean `true`. Optional fields include `album` and `isrc`. Lossless audio wins ties between equally verified local files. Direct HTTP files are limited to 1 GiB per track. An interrupted transfer restarts once if time remains.

## Project structure

```text
backend/       Track identification, matching, and downloading
frontend/      Web interface
tools/         Service, preview, and test utilities
tests/         Automated tests
data/          Local cache and logs; not committed to GitHub
downloads/     Downloaded files; not committed to GitHub
```

Run the tests:

```bash
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests
```

## License

This project is available under the [MIT License](LICENSE). You may use, modify, and redistribute the code while keeping the copyright and license notices. Third-party dependencies remain subject to their own licenses.

## Copyright and disclaimer

Use this project only with content that you own, are authorized to use, or are legally permitted to download and convert. You are responsible for confirming your rights and for complying with applicable laws and platform terms of service.

This project does not bypass DRM, download audio directly from Spotify, or provide or host copyrighted music files. It is not affiliated with, authorized by, or endorsed by Spotify, YouTube, YouTube Music, NetEase Cloud Music, SoundCloud, Deezer, song.link, or any other referenced platform. All names and trademarks belong to their respective owners.

The software is provided “as is,” without any guarantee of availability, accuracy, or fitness for a particular purpose. The authors and contributors are not responsible for losses, account issues, copyright disputes, or other consequences arising from its use.
