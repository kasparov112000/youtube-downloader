# YouTube Downloader Service

A dedicated Python microservice for downloading YouTube videos using yt-dlp. This service handles cookies, anti-bot measures, and provides a clean API for downloading YouTube audio.

## Features

- ✅ FastAPI-based REST API
- ✅ yt-dlp integration with latest version
- ✅ Cookie support for authentication
- ✅ Anti-bot headers and mobile client extraction
- ✅ Audio extraction (m4a, mp3, wav)
- ✅ Video info endpoint
- ✅ Health check endpoint
- ✅ Docker containerized
- ✅ Kubernetes ready

## API Endpoints

### POST /download
Download audio from YouTube video

**Request:**
```json
{
  "url": "https://www.youtube.com/watch?v=VIDEO_ID",
  "format": "m4a",
  "extract_audio": true
}
```

**Response:** Audio file (binary)

### POST /info
Get video information without downloading

**Request:**
```json
{
  "url": "https://www.youtube.com/watch?v=VIDEO_ID"
}
```

**Response:**
```json
{
  "video_id": "VIDEO_ID",
  "title": "Video Title",
  "duration": 123,
  "thumbnail": "https://..."
}
```

### GET /health
Health check endpoint

**Response:**
```json
{
  "status": "healthy",
  "service": "youtube-downloader",
  "yt_dlp_version": "2024.11.18"
}
```

## Environment Variables

- `TEMP_AUDIO_DIR`: Temporary directory for downloads (default: `/tmp/youtube-downloads`)
- `YOUTUBE_COOKIES_FILE`: Path to YouTube cookies file (default: `/etc/youtube/cookies.txt`)
- `MAX_VIDEO_LENGTH_SECONDS`: Maximum video duration in seconds (default: `7200`)

## Local Development

1. Install dependencies:
```bash
pip install -r requirements.txt
```

2. Run the service:
```bash
python main.py
```

3. Test the API:
```bash
curl -X POST http://localhost:3017/info \
  -H "Content-Type: application/json" \
  -d '{"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"}'
```

## Docker Build

```bash
docker build -t youtube-downloader .
docker run -p 3017:3017 youtube-downloader
```

## Kubernetes Deployment

See `helm/` directory for Kubernetes deployment configuration.

## Why a Separate Python Service?

- yt-dlp is a Python tool that works best in a Python environment
- Running yt-dlp from Node.js adds unnecessary complexity
- Better cookie and authentication handling in Python
- Easier to update yt-dlp versions
- Isolates YouTube download concerns from main transcription service
