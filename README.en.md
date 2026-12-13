# SPtoMP3

[简体中文](README.md) | [English](README.en.md) | [日本語](README.ja.md)

SPtoMP3 is a local tool that turns a single music link into an MP3. It checks the title, artist, and duration to find the same recording whenever possible, then creates an MP3 with cover art and track metadata.

> This project is at an early stage. Matching or downloading may stop working when music platforms change.

## Features

- Supports Spotify, NetEase Cloud Music, YouTube Music, and links recognized by song.link
- Uses strict track checks and stops instead of downloading a likely wrong version
- Provides both a local web interface and a command-line interface
- Supports cover art, track metadata, and multiple MP3 quality settings
- Processes download jobs locally and does not operate a public music-hosting service

## Installation

Python 3, `ffmpeg`, and an internet connection are required.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Confirm that `ffmpeg` is installed:

```bash
ffmpeg -version
```

## Usage

On macOS, double-click `Start-DLDL.command` and paste a music link into the page that opens. Double-click `Stop-DLDL.command` when finished.

You can also use the command line:

```bash
python -m backend.cli "music link"
```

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
