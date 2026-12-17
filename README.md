# SHADOWX-DOWNLOADER

An advanced, fast, and light video & image downloader API and web application supporting 30+ social media platforms.

## Core Features
- **YouTube Engine**: Uses `pytubefix` as the primary YouTube downloader with seamless fallback to `yt-dlp`.
- **Pinterest Support**: Extract and download original high-resolution Pinterest images and pin videos.
- **30+ Supported Platforms**: Easily download videos/audio from YouTube, Pinterest, Facebook, Instagram, TikTok, Twitter/X, and more.
- **Flexible Formats**: Download as best quality MP4 video, original image, or high-quality MP3 audio extracts.
- **Direct Video Info API**: Fetch full metadata and streaming info easily using the `/dl?videoinfo=URL` endpoint.
- **Node.js & Python Code Integration**: Integration code examples included on-screen to embed into any external services.

## Local Setup & Run

### Prerequisites
- Python 3.10+
- `pytubefix`, `flask`, `requests`, `beautifulsoup4`
- `yt-dlp` executable (included in the workspace)

### Running the App
Install dependencies:
```bash
pip install flask requests pytubefix beautifulsoup4
```

Start the application:
```bash
python app.py
```
The server will start on `http://localhost:3000`.

## Production Deployment
The web interface is hosted and live at:
[https://shadowx-downloader.vercel.app/](https://shadowx-downloader.vercel.app/)


## Deploy on Vercel

Import this repository into Vercel and set the project name to
`shadowx-downloaderv2` (URL: https://shadowx-downloaderv2.vercel.app).
`vercel.json` routes all traffic to `api/index.py`, which serves the
Flask app. No build settings or environment variables are required.
