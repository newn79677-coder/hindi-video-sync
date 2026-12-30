# Hindi Video Sync Studio (Railway App)

Fast, CPU-only web app (no GPU / Whisper needed) that takes:
1. Chinese Video (`.mp4` / `.mkv` / `.mov`)
2. Hindi SRT (`.srt`)
3. Hindi Audio Clips (`.zip` with one MP3/WAV per SRT line, naturally sorted)

It cuts each video clip by its SRT timestamp, slows down or speeds up (`setpts`) to match the Hindi audio clip duration, and merges everything into a downloadable MP4.

## Deploy to Railway (3 Steps)

1. **Create a GitHub Repo**: Upload all files from this folder (`app.py`, `sync_engine.py`, `static/index.html`, `requirements.txt`, `Dockerfile`, `railway.json`) to a new GitHub repository.
2. **Deploy on Railway**:
   - Go to [railway.app](https://railway.app) → **New Project** → **Deploy from GitHub repo**
   - Select your repo. Railway detects `Dockerfile` automatically and installs `ffmpeg` + Python dependencies.
3. **Generate Public URL**:
   - Open your service → **Settings** → **Networking** → **Generate Domain**
   - Open that URL on your mobile or desktop browser and start syncing!

## Local Test
```bash
pip install -r requirements.txt
uvicorn app:app --reload
```
