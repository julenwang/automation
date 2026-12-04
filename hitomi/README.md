# hitomi

Async manga/gallery downloader for `hitomi.la`.

## Setup

```bash
cd hitomi
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Usage

```bash
# Download by gallery ID or URL (default output: ~/Downloads/<title>/)
.venv/bin/python -m src.downloader 3123456
.venv/bin/python -m src.downloader "https://hitomi.la/manga/example-3123456.html"

# Specify custom output directory and image format
.venv/bin/python -m src.downloader 3123456 -o /Volumes/DownloadsRAID0 --format webp
```
