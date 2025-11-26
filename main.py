"""
YouTube Downloader Service
A dedicated Python microservice for downloading YouTube videos using yt-dlp
Handles cookies, anti-bot measures, and returns audio files
"""

import os
import tempfile
import shutil
from pathlib import Path
from typing import Optional
from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel, HttpUrl
import yt_dlp
import logging

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

app = FastAPI(
    title="YouTube Downloader Service",
    description="Python microservice for downloading YouTube videos with yt-dlp",
    version="1.0.0"
)

# Configuration
TEMP_DIR = os.getenv('TEMP_AUDIO_DIR', '/tmp/youtube-downloads')
COOKIES_FILE = os.getenv('YOUTUBE_COOKIES_FILE', '/etc/youtube/cookies.txt')
MAX_VIDEO_LENGTH = int(os.getenv('MAX_VIDEO_LENGTH_SECONDS', '7200'))

# Ensure temp directory exists
Path(TEMP_DIR).mkdir(parents=True, exist_ok=True)

class DownloadRequest(BaseModel):
    url: HttpUrl
    format: str = 'm4a'  # m4a, mp3, wav
    extract_audio: bool = True

class VideoInfo(BaseModel):
    video_id: str
    title: str
    duration: int
    thumbnail: Optional[str] = None

@app.get("/health")
async def health_check():
    """Health check endpoint"""
    return {
        "status": "healthy",
        "service": "youtube-downloader",
        "yt_dlp_version": yt_dlp.version.__version__
    }

@app.post("/download", response_class=FileResponse)
async def download_audio(request: DownloadRequest):
    """
    Download audio from YouTube video
    Returns the audio file directly
    """
    url = str(request.url)
    logger.info(f"Download request for: {url}")

    # Create unique temp directory for this download
    download_dir = tempfile.mkdtemp(dir=TEMP_DIR)
    output_path = None

    try:
        # yt-dlp options
        ydl_opts = {
            'format': 'bestaudio/best',
            'outtmpl': f'{download_dir}/%(id)s.%(ext)s',
            'quiet': False,
            'no_warnings': False,
            'extract_flat': False,
            'ignoreerrors': False,
        }

        # Add audio extraction if requested
        if request.extract_audio:
            ydl_opts['postprocessors'] = [{
                'key': 'FFmpegExtractAudio',
                'preferredcodec': request.format,
                'preferredquality': '192',
            }]

        # Add cookies if file exists
        if os.path.exists(COOKIES_FILE):
            # Copy cookies to writable location
            cookies_copy = os.path.join(download_dir, 'cookies.txt')
            shutil.copy(COOKIES_FILE, cookies_copy)
            ydl_opts['cookiefile'] = cookies_copy
            logger.info(f"Using cookies from: {COOKIES_FILE}")
        else:
            logger.warning("No cookies file found - may encounter bot detection")

        # Add anti-bot headers
        ydl_opts['http_headers'] = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Accept-Language': 'en-us,en;q=0.5',
            'Sec-Fetch-Mode': 'navigate',
        }

        # Use mobile client to avoid bot detection
        ydl_opts['extractor_args'] = {
            'youtube': {
                'player_client': ['android', 'web']
            }
        }

        # Add sleep intervals to avoid rate limiting
        ydl_opts['sleep_interval'] = 1
        ydl_opts['max_sleep_interval'] = 3

        # Download the video
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            logger.info("Extracting video info...")
            info = ydl.extract_info(url, download=False)

            # Check duration
            duration = info.get('duration', 0)
            if duration > MAX_VIDEO_LENGTH:
                raise HTTPException(
                    status_code=400,
                    detail=f"Video duration ({duration}s) exceeds maximum allowed ({MAX_VIDEO_LENGTH}s)"
                )

            logger.info(f"Downloading: {info.get('title', 'Unknown')}")
            logger.info(f"Duration: {duration}s")

            # Download the video
            ydl.download([url])

            # Find the downloaded file
            files = list(Path(download_dir).glob('*'))
            if not files:
                raise HTTPException(status_code=500, detail="Download failed - no file created")

            output_path = str(files[0])
            logger.info(f"Download complete: {output_path}")

            # Return the file
            return FileResponse(
                path=output_path,
                filename=os.path.basename(output_path),
                media_type='audio/mpeg',
                background=BackgroundTask(cleanup_download_dir, download_dir)
            )

    except yt_dlp.utils.DownloadError as e:
        logger.error(f"yt-dlp download error: {str(e)}")
        cleanup_download_dir(download_dir)

        error_msg = str(e)
        if 'Sign in to confirm' in error_msg or 'bot' in error_msg.lower():
            raise HTTPException(
                status_code=403,
                detail="YouTube bot detection triggered - cookies may be invalid or expired"
            )
        else:
            raise HTTPException(status_code=500, detail=f"Download failed: {error_msg}")

    except Exception as e:
        logger.error(f"Unexpected error: {str(e)}")
        cleanup_download_dir(download_dir)
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/info", response_model=VideoInfo)
async def get_video_info(request: DownloadRequest):
    """
    Get video information without downloading
    """
    url = str(request.url)
    logger.info(f"Info request for: {url}")

    # Create temp directory for cookies copy (yt-dlp may try to update cookies)
    temp_dir = tempfile.mkdtemp(dir=TEMP_DIR)

    try:
        ydl_opts = {
            'quiet': True,
            'no_warnings': True,
            'extract_flat': False,
        }

        # Add cookies if available - copy to writable location
        if os.path.exists(COOKIES_FILE):
            cookies_copy = os.path.join(temp_dir, 'cookies.txt')
            shutil.copy(COOKIES_FILE, cookies_copy)
            ydl_opts['cookiefile'] = cookies_copy
            logger.info(f"Using cookies from: {cookies_copy}")

        # Add anti-bot headers
        ydl_opts['http_headers'] = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Accept-Language': 'en-us,en;q=0.5',
            'Sec-Fetch-Mode': 'navigate',
        }

        # Use mobile client to avoid bot detection
        ydl_opts['extractor_args'] = {
            'youtube': {
                'player_client': ['android', 'web']
            }
        }

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)

            return VideoInfo(
                video_id=info.get('id', ''),
                title=info.get('title', 'Unknown'),
                duration=info.get('duration', 0),
                thumbnail=info.get('thumbnail')
            )

    except yt_dlp.utils.DownloadError as e:
        logger.error(f"yt-dlp error: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    except Exception as e:
        logger.error(f"Unexpected error: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        # Clean up temp directory
        cleanup_download_dir(temp_dir)

def cleanup_download_dir(dir_path: str):
    """Clean up download directory"""
    try:
        if os.path.exists(dir_path):
            shutil.rmtree(dir_path)
            logger.info(f"Cleaned up: {dir_path}")
    except Exception as e:
        logger.error(f"Failed to cleanup {dir_path}: {str(e)}")

@app.on_event("startup")
async def startup_event():
    logger.info("=" * 50)
    logger.info("YouTube Downloader Service")
    logger.info(f"  yt-dlp version: {yt_dlp.version.__version__}")
    logger.info(f"  Temp directory: {TEMP_DIR}")
    logger.info(f"  Cookies file: {COOKIES_FILE}")
    logger.info(f"  Cookies available: {os.path.exists(COOKIES_FILE)}")
    logger.info(f"  Max video length: {MAX_VIDEO_LENGTH}s")
    logger.info("=" * 50)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=3017)
