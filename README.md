# StreamVault — All-in-One Video Downloader

A modern, mobile-first (iPhone Safari optimized) web application for inspecting and downloading authorized **YouTube**, **Facebook**, and **TikTok** videos in MP4 format.

## Features
- **Platform Auto-Detection**: Automatically detects YouTube, Facebook, and TikTok links as you type or paste.
- **Paste Link & Clear**: One-tap clipboard paste and clear controls.
- **Metadata Preview**: Displays video thumbnail, title, creator, and duration when available (including official oEmbed fallback).
- **MP4 Quality Selection**: Lists available non-DRM MP4 qualities (H.264 + AAC for iPhone Safari compatibility).
- **Real-Time Download Progress**: Streams MP4s with live progress percentage and MB counter.
- **Local Download History**: Saves recent downloads in `localStorage` with a one-tap **Clear History** button.
- **Compliant by Design**: Never bypasses DRM, login walls, or platform restrictions; displays clear, honest messages when a link cannot be downloaded.

## Local Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
# Ensure ffmpeg is installed (e.g., sudo apt install ffmpeg / brew install ffmpeg)
uvicorn app:app --host 0.0.0.0 --port 8000
```

Open `http://localhost:8000` in your browser.

## Deploying Online

### Option 1: Render / Railway / Fly.io (Recommended — Docker)
1. Push this folder to a GitHub repository.
2. Create a new **Web Service** on [Render](https://render.com) or [Railway](https://railway.app) using the included `Dockerfile`.
3. Set the service port to `8000` (Render/Railway automatically route HTTPS traffic to it).
4. Note: HTTPS is required on the public internet for iPhone Safari's `navigator.clipboard.readText()` Paste button and smooth PWA behavior—Render, Railway, and Fly.io provide free SSL automatically.

### Option 2: Ubuntu VPS + Nginx + Let's Encrypt
1. Install Python 3.12, `ffmpeg`, and `nginx`.
2. Run `uvicorn app:app --host 127.0.0.1 --port 8000` under `systemd`.
3. Configure Nginx as an HTTPS reverse proxy (via `certbot`) pointing to `http://127.0.0.1:8000`, with `proxy_read_timeout 300s;` for larger MP4 streams.

## Telegram Bot Integration (StreamVault Voice Bot)

Set the following environment variables on Render:

- `TELEGRAM_BOT_TOKEN` — Bot token from `@BotFather` (never commit to GitHub)
- `TELEGRAM_BOT_USERNAME` — `StreamVaultVoiceBot`
- `TELEGRAM_WEBHOOK_SECRET` — Random secret string for `X-Telegram-Bot-Api-Secret-Token`
- `TELEGRAM_WEBHOOK_BASE_URL` — `https://streamvault-video-downloader.onrender.com`
- `TELEGRAM_ALLOWED_USER_IDS` *(optional)* — Comma-separated Telegram numeric user IDs to restrict access
