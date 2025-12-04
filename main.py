"""
YouTube Downloader Service
A dedicated Python microservice for downloading YouTube videos
Uses Yout.com API as primary method, with yt-dlp as fallback
Supports async "fire and forget" downloads with job status polling
"""

import os
import tempfile
import shutil
import base64
import requests
import asyncio
import uuid
from pathlib import Path
from typing import Optional, Dict
from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel, HttpUrl
import yt_dlp
import logging
from datetime import datetime
from enum import Enum

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

app = FastAPI(
    title="YouTube Downloader Service",
    description="Python microservice for downloading YouTube videos",
    version="3.0.0"
)

# Configuration
TEMP_DIR = os.getenv('TEMP_AUDIO_DIR', '/tmp/youtube-downloads')
COOKIES_FILE = os.getenv('YOUTUBE_COOKIES_FILE', '/etc/youtube/cookies.txt')
MAX_VIDEO_LENGTH = int(os.getenv('MAX_VIDEO_LENGTH_SECONDS', '7200'))
YOUT_API_KEY = os.getenv('YOUT_API_KEY', '')

# Ensure temp directory exists
Path(TEMP_DIR).mkdir(parents=True, exist_ok=True)

# Job status enum
class JobStatus(str, Enum):
    PENDING = "pending"
    DOWNLOADING = "downloading"
    COMPLETED = "completed"
    FAILED = "failed"

# In-memory job storage (for simplicity - could use Redis for persistence)
download_jobs: Dict[str, dict] = {}

class DownloadRequest(BaseModel):
    url: HttpUrl
    format: str = 'm4a'  # m4a, mp3, wav
    extract_audio: bool = True

class AsyncDownloadRequest(BaseModel):
    url: HttpUrl
    video_id: str
    format: str = 'mp3'

class VideoInfo(BaseModel):
    video_id: str
    title: str
    duration: int
    thumbnail: Optional[str] = None

class JobStatusResponse(BaseModel):
    job_id: str
    status: str
    video_id: str
    file_path: Optional[str] = None
    error: Optional[str] = None
    created_at: str
    updated_at: str

@app.get("/health")
async def health_check():
    """Health check endpoint"""
    return {
        "status": "healthy",
        "service": "youtube-downloader",
        "version": "3.0.0",
        "yt_dlp_version": yt_dlp.version.__version__,
        "yout_api_configured": bool(YOUT_API_KEY),
        "active_jobs": len([j for j in download_jobs.values() if j["status"] in [JobStatus.PENDING, JobStatus.DOWNLOADING]])
    }

def download_via_yout_api(url: str, output_dir: str, title: str = "audio") -> Optional[str]:
    """
    Download audio using Yout.com API
    Returns the path to the downloaded file, or None if failed
    """
    if not YOUT_API_KEY:
        logger.warning("Yout.com API key not configured")
        return None

    try:
        # Base64 encode the URL as required by the API
        encoded_url = base64.b64encode(url.encode()).decode()

        # Prepare the request - matching Yout.com API docs exactly
        api_url = "https://dvr.yout.com/mp3"
        headers = {"Authorization": YOUT_API_KEY}

        # Use form data as per API docs
        payload = {
            "video_url": encoded_url,
            "start_time": False,
            "end_time": False,
            "title": title,
            "artist": "YouTube",
            "audio_quality": "128k"
        }

        logger.info(f"Downloading via Yout.com API: {url}")
        logger.info(f"  Encoded URL: {encoded_url[:50]}...")

        # Make the request with a longer timeout for video processing
        response = requests.post(api_url, headers=headers, data=payload, timeout=600)

        if response.status_code == 200:
            content_length = len(response.content)
            logger.info(f"Yout.com response size: {content_length} bytes ({content_length/1024:.1f} KB)")

            # Validate minimum file size (at least 100KB for any real audio)
            MIN_AUDIO_SIZE = 100 * 1024  # 100 KB
            if content_length < MIN_AUDIO_SIZE:
                # Check if it's an error message instead of audio
                try:
                    error_text = response.content[:500].decode('utf-8', errors='ignore')
                    logger.error(f"Yout.com returned too small file ({content_length} bytes). Content preview: {error_text[:200]}")
                except:
                    logger.error(f"Yout.com returned too small file ({content_length} bytes)")
                return None

            # Check for MP3 magic bytes (ID3 tag or MP3 frame sync)
            content_start = response.content[:10]
            is_id3 = content_start[:3] == b'ID3'  # ID3v2 tag
            is_mp3_frame = content_start[:2] == b'\xff\xfb' or content_start[:2] == b'\xff\xfa'  # MP3 frame sync

            if not is_id3 and not is_mp3_frame:
                # Check if it's HTML or JSON error
                try:
                    content_preview = response.content[:200].decode('utf-8', errors='ignore')
                    if '<html' in content_preview.lower() or '{' in content_preview[:5]:
                        logger.error(f"Yout.com returned non-audio content: {content_preview[:100]}")
                        return None
                except:
                    pass
                logger.warning(f"File doesn't start with MP3 header (starts with: {content_start[:5]})")

            # Save the MP3 file
            output_path = os.path.join(output_dir, f"{title}.mp3")
            with open(output_path, 'wb') as f:
                f.write(response.content)

            logger.info(f"Yout.com download complete: {output_path} ({content_length/1024/1024:.1f} MB)")
            return output_path
        else:
            logger.error(f"Yout.com API error: {response.status_code} - {response.text}")
            return None

    except requests.exceptions.Timeout:
        logger.error("Yout.com API request timed out")
        return None
    except Exception as e:
        logger.error(f"Yout.com API error: {str(e)}")
        return None

def download_via_ytdlp(url: str, output_dir: str, audio_format: str = 'm4a') -> Optional[str]:
    """
    Download audio using yt-dlp (fallback method)
    Returns the path to the downloaded file, or None if failed
    """
    try:
        ydl_opts = {
            'format': 'bestaudio/best',
            'outtmpl': f'{output_dir}/%(id)s.%(ext)s',
            'quiet': False,
            'no_warnings': False,
            'extract_flat': False,
            'ignoreerrors': False,
            'postprocessors': [{
                'key': 'FFmpegExtractAudio',
                'preferredcodec': audio_format,
                'preferredquality': '192',
            }]
        }

        # Add cookies if file exists
        if os.path.exists(COOKIES_FILE):
            cookies_copy = os.path.join(output_dir, 'cookies.txt')
            shutil.copy(COOKIES_FILE, cookies_copy)
            ydl_opts['cookiefile'] = cookies_copy
            logger.info(f"Using cookies from: {COOKIES_FILE}")

        # Add anti-bot headers
        ydl_opts['http_headers'] = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Accept-Language': 'en-us,en;q=0.5',
        }

        # Use ios client
        ydl_opts['extractor_args'] = {
            'youtube': {
                'player_client': ['ios'],
                'player_skip': ['webpage', 'configs', 'mweb'],
            }
        }

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download([url])

            # Find the downloaded file
            files = list(Path(output_dir).glob('*'))
            audio_files = [f for f in files if f.suffix in ['.m4a', '.mp3', '.wav', '.webm', '.opus']]
            if audio_files:
                return str(audio_files[0])
            return None

    except Exception as e:
        logger.error(f"yt-dlp download error: {str(e)}")
        return None

def do_download_sync(job_id: str, url: str, video_id: str, audio_format: str = 'mp3'):
    """
    Synchronous download function to be run in background thread
    """
    job = download_jobs.get(job_id)
    if not job:
        logger.error(f"Job {job_id} not found")
        return

    # Create persistent directory for this download (not tempfile)
    download_dir = os.path.join(TEMP_DIR, f"job_{job_id}")
    Path(download_dir).mkdir(parents=True, exist_ok=True)

    try:
        job["status"] = JobStatus.DOWNLOADING
        job["updated_at"] = datetime.utcnow().isoformat()

        logger.info(f"[Job {job_id}] Starting download for video: {video_id}")

        # Get video title for the filename
        title = video_id
        try:
            ydl_opts = {
                'quiet': True,
                'skip_download': True,
                'ignore_no_formats_error': True,
                'extract_flat': 'in_playlist',
            }
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=False)
                title = info.get('title', video_id)
        except Exception as e:
            logger.warning(f"[Job {job_id}] Could not get video info: {e}")

        output_path = None

        # Try Yout.com API first
        if YOUT_API_KEY:
            logger.info(f"[Job {job_id}] Trying Yout.com API...")
            output_path = download_via_yout_api(url, download_dir, title)

        # Fall back to yt-dlp
        if not output_path:
            logger.info(f"[Job {job_id}] Falling back to yt-dlp...")
            output_path = download_via_ytdlp(url, download_dir, audio_format)

        if output_path:
            # Move to final location with video_id as filename
            final_path = os.path.join(TEMP_DIR, f"{video_id}.mp3")
            shutil.move(output_path, final_path)

            # Cleanup download directory
            shutil.rmtree(download_dir, ignore_errors=True)

            job["status"] = JobStatus.COMPLETED
            job["file_path"] = final_path
            job["updated_at"] = datetime.utcnow().isoformat()

            logger.info(f"[Job {job_id}] Download completed: {final_path}")
        else:
            job["status"] = JobStatus.FAILED
            job["error"] = "Download failed - both Yout.com API and yt-dlp failed"
            job["updated_at"] = datetime.utcnow().isoformat()

            # Cleanup
            shutil.rmtree(download_dir, ignore_errors=True)

            logger.error(f"[Job {job_id}] Download failed")

    except Exception as e:
        job["status"] = JobStatus.FAILED
        job["error"] = str(e)
        job["updated_at"] = datetime.utcnow().isoformat()

        # Cleanup
        shutil.rmtree(download_dir, ignore_errors=True)

        logger.error(f"[Job {job_id}] Unexpected error: {str(e)}")

@app.post("/download/async")
async def start_async_download(request: AsyncDownloadRequest):
    """
    Start an async download job (fire and forget)
    Returns immediately with a job_id to poll for status
    """
    url = str(request.url)
    video_id = request.video_id
    audio_format = request.format

    # Check if we already have a completed job for this video_id
    for job_id, job in download_jobs.items():
        if job["video_id"] == video_id:
            if job["status"] == JobStatus.COMPLETED and job.get("file_path"):
                # Check if file still exists
                if os.path.exists(job["file_path"]):
                    logger.info(f"Found existing completed job for {video_id}: {job_id}")
                    return {"job_id": job_id, "status": job["status"], "message": "Using cached download"}
            elif job["status"] in [JobStatus.PENDING, JobStatus.DOWNLOADING]:
                logger.info(f"Found existing in-progress job for {video_id}: {job_id}")
                return {"job_id": job_id, "status": job["status"], "message": "Download already in progress"}

    # Create new job
    job_id = str(uuid.uuid4())[:8]
    now = datetime.utcnow().isoformat()

    download_jobs[job_id] = {
        "job_id": job_id,
        "video_id": video_id,
        "url": url,
        "status": JobStatus.PENDING,
        "file_path": None,
        "error": None,
        "created_at": now,
        "updated_at": now
    }

    logger.info(f"Created async download job {job_id} for video: {video_id}")

    # Start download in background thread (not async - because requests is blocking)
    import threading
    thread = threading.Thread(
        target=do_download_sync,
        args=(job_id, url, video_id, audio_format),
        daemon=True
    )
    thread.start()

    return {
        "job_id": job_id,
        "status": JobStatus.PENDING,
        "message": "Download started"
    }

@app.get("/download/status/{job_id}")
async def get_download_status(job_id: str):
    """
    Get status of an async download job
    """
    job = download_jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job {job_id} not found")

    return JobStatusResponse(
        job_id=job["job_id"],
        status=job["status"],
        video_id=job["video_id"],
        file_path=job.get("file_path"),
        error=job.get("error"),
        created_at=job["created_at"],
        updated_at=job["updated_at"]
    )

@app.get("/download/file/{job_id}")
async def get_download_file(job_id: str):
    """
    Get the downloaded file for a completed job
    """
    job = download_jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job {job_id} not found")

    if job["status"] != JobStatus.COMPLETED:
        raise HTTPException(
            status_code=400,
            detail=f"Job is not completed. Status: {job['status']}"
        )

    file_path = job.get("file_path")
    if not file_path or not os.path.exists(file_path):
        raise HTTPException(status_code=404, detail="Downloaded file not found")

    return FileResponse(
        path=file_path,
        filename=os.path.basename(file_path),
        media_type='audio/mpeg'
    )

@app.delete("/download/job/{job_id}")
async def delete_job(job_id: str):
    """
    Delete a job and its associated file
    """
    job = download_jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job {job_id} not found")

    # Delete file if exists
    file_path = job.get("file_path")
    if file_path and os.path.exists(file_path):
        try:
            os.remove(file_path)
            logger.info(f"Deleted file: {file_path}")
        except Exception as e:
            logger.error(f"Failed to delete file {file_path}: {e}")

    # Remove job
    del download_jobs[job_id]

    return {"message": f"Job {job_id} deleted"}

# Keep the synchronous download endpoint for backward compatibility
@app.post("/download", response_class=FileResponse)
async def download_audio(request: DownloadRequest):
    """
    Download audio from YouTube video (synchronous)
    Tries Yout.com API first, falls back to yt-dlp
    Returns the audio file directly
    """
    url = str(request.url)
    logger.info(f"Sync download request for: {url}")

    # Create unique temp directory for this download
    download_dir = tempfile.mkdtemp(dir=TEMP_DIR)
    output_path = None

    try:
        # First, try to get video info for the title
        title = "audio"
        try:
            ydl_opts = {
                'quiet': True,
                'skip_download': True,
                'ignore_no_formats_error': True,
                'extract_flat': 'in_playlist',
            }
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=False)
                title = info.get('title', 'audio')
                duration = info.get('duration', 0)

                # Check duration
                if duration > MAX_VIDEO_LENGTH:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Video duration ({duration}s) exceeds maximum allowed ({MAX_VIDEO_LENGTH}s)"
                    )
        except HTTPException:
            raise
        except Exception as e:
            logger.warning(f"Could not get video info: {e}")

        # Try Yout.com API first (primary method)
        if YOUT_API_KEY:
            logger.info("Trying Yout.com API...")
            output_path = download_via_yout_api(url, download_dir, title)

        # Fall back to yt-dlp if Yout.com failed
        if not output_path:
            logger.info("Falling back to yt-dlp...")
            output_path = download_via_ytdlp(url, download_dir, request.format)

        if not output_path:
            raise HTTPException(
                status_code=500,
                detail="Download failed - both Yout.com API and yt-dlp failed"
            )

        logger.info(f"Download complete: {output_path}")

        # Return the file
        return FileResponse(
            path=output_path,
            filename=os.path.basename(output_path),
            media_type='audio/mpeg',
            background=BackgroundTask(cleanup_download_dir, download_dir)
        )

    except HTTPException:
        cleanup_download_dir(download_dir)
        raise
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
        # For info only, use minimal options to avoid format issues
        ydl_opts = {
            'quiet': True,
            'no_warnings': True,
            'skip_download': True,
            'ignoreerrors': False,
            'ignore_no_formats_error': True,
            'extract_flat': 'in_playlist',
        }

        # Add cookies if available - copy to writable location
        if os.path.exists(COOKIES_FILE):
            cookies_copy = os.path.join(temp_dir, 'cookies.txt')
            shutil.copy(COOKIES_FILE, cookies_copy)
            ydl_opts['cookiefile'] = cookies_copy
            logger.info(f"Using cookies from: {cookies_copy}")

        # Add anti-bot headers
        ydl_opts['http_headers'] = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Accept-Language': 'en-us,en;q=0.5',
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
    logger.info("YouTube Downloader Service v3.0 (Async)")
    logger.info(f"  yt-dlp version: {yt_dlp.version.__version__}")
    logger.info(f"  Temp directory: {TEMP_DIR}")
    logger.info(f"  Cookies file: {COOKIES_FILE}")
    logger.info(f"  Cookies available: {os.path.exists(COOKIES_FILE)}")
    logger.info(f"  Yout.com API: {'Configured' if YOUT_API_KEY else 'Not configured'}")
    logger.info(f"  Max video length: {MAX_VIDEO_LENGTH}s")
    logger.info("=" * 50)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=3017)
