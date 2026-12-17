from flask import Flask, render_template, request, jsonify, send_file
import yt_dlp
import requests
import os
import re
import tempfile
from urllib.parse import urlparse, quote, unquote
import logging
from datetime import datetime
import json
import time
import subprocess
from cookie_manager import cookie_manager

# Set up logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Start hourly automated cookie refresh worker
# (skipped on Vercel serverless: no persistent process / read-only FS)
if not os.environ.get('VERCEL'):
    cookie_manager.start_hourly_worker()

# Ensure Deno and system bins are in the PATH for the python process
os.environ['PATH'] = f"/usr/local/bin:/usr/bin:/bin:/root/.deno/bin:{os.environ.get('PATH', '')}"

def get_cookie_file():
    """Find available Netscape cookie file"""
    for f in ['cookie.txt', 'youtube-cookies.txt', 'cookies.txt']:
        if os.path.exists(f):
            return f
    return None

# --- yt-dlp invocation (fixed by mueidmursalinrifat) ---
# The bundled ./yt-dlp file is not executable, and YouTube needs a JS
# runtime + PO-token provider or extraction fails. Resolve a working
# yt-dlp and add those args when they are available on this machine.
import shutil
import sys

def yt_dlp_cmd():
    """Return argv prefix for a working yt-dlp."""
    env_bin = os.environ.get('YT_DLP_BIN')
    if env_bin and shutil.which(env_bin):
        return [env_bin]
    # Prefer the known-working venv install on this machine
    venv_bin = os.path.expanduser('~/workspace/tools/ytdlp/bin/yt-dlp')
    if os.path.isfile(venv_bin) and os.access(venv_bin, os.X_OK):
        return [venv_bin]
    found = shutil.which('yt-dlp')
    if found:
        return [found]
    if os.path.isfile('./yt-dlp') and os.access('./yt-dlp', os.X_OK):
        return ['./yt-dlp']
    # Last resort: the yt_dlp package from requirements.txt
    return [sys.executable, '-m', 'yt_dlp']

def yt_dlp_extra_args():
    """Args YouTube extraction needs (JS runtime + PO token), if present."""
    args = []
    node = shutil.which('node') or ('/usr/bin/node' if os.path.exists('/usr/bin/node') else None)
    if node:
        args += ['--js-runtimes', f'node:{node}']
    bgutil = os.environ.get('BGUTIL_SCRIPT') or os.path.expanduser(
        '~/workspace/tools/bgutil/server/build/generate_once.js')
    if os.path.isfile(bgutil):
        args += ['--extractor-args',
                 f'youtubepot-bgutilscript:script_path={bgutil}']
    return args

app = Flask(__name__, template_folder='templates', static_folder='static')
app.config['SECRET_KEY'] = 'shadowx'
app.config['MAX_CONTENT_LENGTH'] = None

progress_store = {}

TARGET_URL = "https://cnvmp3.com/download_video_ucep.php"

@app.route("/yt", methods=["GET"])
def convert_youtube():
    # Extract query parameters
    youtube_url = request.args.get("url")
    quality_param = request.args.get("quality")
    title = request.args.get("title", "")

    if not youtube_url:
        return jsonify({"error": "Missing required query parameter 'url'"}), 400

    # Determine mode based on presence of the quality parameter
    if quality_param is None:
        # MP3 Only (formatValue: 1)
        format_value = 1
        quality = 4  # Default audio quality code (e.g., 128 kbps)
    else:
        # Video Only (formatValue: 0)
        format_value = 0
        try:
            quality = int(quality_param)  # e.g., 360, 480, 720, 1080
        except ValueError:
            return jsonify({"error": "Quality parameter must be an integer (e.g., 360, 720, 1080)"}), 400

    headers = {
        "accept": "*/*",
        "accept-language": "en-US,en;q=0.9",
        "content-type": "application/json",
        "priority": "u=1, i",
        "sec-ch-ua": '"Chromium";v="152", "Not?A_Brand";v="24", "Google Chrome";v="152"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
        "sec-fetch-dest": "empty",
        "sec-fetch-mode": "cors",
        "sec-fetch-site": "same-origin",
        "cookie": "_ga=GA1.1.511357285.1788294634; _ga_MF283RRQCW=GS2.1.s1788891825$o2$g1$t1788891858$j27$l0$h0",
        "Referer": "https://cnvmp3.com/v55",
        "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36",
    }

    payload = {
        "url": youtube_url,
        "quality": quality,
        "title": title,
        "formatValue": format_value,
    }

    try:
        response = requests.post(TARGET_URL, headers=headers, json=payload, timeout=30)
        
        try:
            return jsonify(response.json()), response.status_code
        except ValueError:
            return response.text, response.status_code

    except requests.exceptions.RequestException as e:
        return jsonify({"error": f"Upstream request failed: {str(e)}"}), 500

class SocialVideoDownloader:
    def __init__(self):
        # For Vercel/container runs, use /tmp directory
        self.output_dir = '/tmp'
        self.supported_platforms = {
            'youtube': [
                'youtube.com', 'youtu.be', 'm.youtube.com',
                'www.youtube.com', 'youtube-nocookie.com'
            ],
            'pinterest': [
                'pinterest.com', 'www.pinterest.com', 'pin.it',
                'pinterest.ca', 'pinterest.co.uk', 'in.pinterest.com'
            ],
            'tiktok': [
                'tiktok.com', 'www.tiktok.com', 'm.tiktok.com',
                'vm.tiktok.com', 'vt.tiktok.com'
            ],
            'instagram': [
                'instagram.com', 'www.instagram.com', 'instagr.am',
                'm.instagram.com'
            ],
            'facebook': [
                'facebook.com', 'www.facebook.com', 'm.facebook.com',
                'fb.watch', 'fb.com'
            ],
            'twitter': [
                'twitter.com', 'www.twitter.com', 'mobile.twitter.com',
                'x.com', 'www.x.com'
            ],
            'reddit': [
                'reddit.com', 'www.reddit.com', 'm.reddit.com',
                'redd.it', 'v.redd.it'
            ],
            'vimeo': [
                'vimeo.com', 'www.vimeo.com', 'player.vimeo.com'
            ],
            'dailymotion': [
                'dailymotion.com', 'www.dailymotion.com', 'dai.ly'
            ],
            'twitch': [
                'twitch.tv', 'www.twitch.tv', 'clips.twitch.tv'
            ],
            'linkedin': [
                'linkedin.com', 'www.linkedin.com', 'lnkd.in'
            ],
            'snapchat': [
                'snapchat.com', 'www.snapchat.com', 'story.snapchat.com'
            ],
            'likee': [
                'likee.com', 'www.likee.com', 'likee.video'
            ],
            'sharechat': [
                'sharechat.com', 'www.sharechat.com', 'sharechat.in'
            ],
            'moj': [
                'mojapp.in', 'www.mojapp.in'
            ],
            'roposo': [
                'roposo.com', 'www.roposo.com'
            ],
            'chingari': [
                'chingari.io', 'www.chingari.io'
            ],
            'mitron': [
                'mitron.tv', 'www.mitron.tv'
            ],
            'mxtakatak': [
                'mxtakatak.com', 'www.mxtakatak.com'
            ],
            'triller': [
                'triller.co', 'www.triller.co', 'triller.com'
            ],
            'kwai': [
                'kwai.com', 'www.kwai.com'
            ],
            'threads': [
                'threads.net', 'www.threads.net'
            ],
            'telegram': [
                't.me', 'telegram.me', 'telegram.org'
            ],
            'discord': [
                'discord.com', 'www.discord.com', 'discord.gg'
            ],
            'rumble': [
                'rumble.com', 'www.rumble.com'
            ],
            'bitchute': [
                'bitchute.com', 'www.bitchute.com'
            ],
            'odysee': [
                'odysee.com', 'www.odysee.com'
            ],
            'lbry': [
                'lbry.tv', 'www.lbry.tv'
            ],
            'twitter_space': [
                'twitter.com/i/spaces', 'x.com/i/spaces'
            ],
            'kick': [
                'kick.com', 'www.kick.com'
            ],
            'trovo': [
                'trovo.live', 'www.trovo.live'
            ]
        }
        os.makedirs(self.output_dir, exist_ok=True)
        self.download_stats = {
            'total_downloads': 0,
            'successful_downloads': 0,
            'failed_downloads': 0,
            'platform_stats': {}
        }
    
    def safe_filename(self, filename):
        """Create a safe filename by removing special characters"""
        safe = re.sub(r'[^\w\s\-\.\(\)\[\]&+#@!~]', '', filename)
        safe = re.sub(r'\s+', ' ', safe).strip()
        if not safe:
            safe = 'media_download'
        if not safe.endswith(('.mp4', '.m4a', '.mp3', '.webm', '.jpg', '.png', '.webp', '.jpeg')):
            safe = safe + '.mp4'
        return safe
    
    def normalize_url(self, url):
        """Normalize URL with all possible formats"""
        url = url.strip()
        
        if 'fb.watch' in url:
            url = url.replace('fb.watch', 'facebook.com/watch')
        if 'instagr.am' in url:
            url = url.replace('instagr.am', 'instagram.com')
        if 'x.com' in url:
            url = url.replace('x.com', 'twitter.com')
        if 'tiktok.com' in url and '/v/' in url:
            url = url.replace('/v/', '/video/')
        if 'youtube.com' in url or 'youtu.be' in url:
            yt_match = re.search(r'(?:v=|\/shorts\/|\/embed\/|youtu\.be\/|\/v\/|\/e\/)([a-zA-Z0-9_-]{11})', url)
            if yt_match:
                url = f'https://www.youtube.com/watch?v={yt_match.group(1)}'
        
        if not url.startswith(('http://', 'https://')):
            url = 'https://' + url
        
        return url
    
    def get_platform(self, url):
        """Get platform from URL"""
        try:
            url = self.normalize_url(url)
            domain = urlparse(url).netloc.lower()
            
            for platform, domains in self.supported_platforms.items():
                for supported_domain in domains:
                    if supported_domain in domain:
                        return platform
            clean_domain = re.sub(r'^www\.', '', domain).split('.')[0]
            return clean_domain if clean_domain else 'generic'
        except:
            return 'generic'
    
    def validate_url(self, url):
        """Validate URL for yt-dlp"""
        try:
            url = self.normalize_url(url)
            parsed = urlparse(url)
            return bool(parsed.scheme in ('http', 'https') and parsed.netloc)
        except:
            return False

    def format_size(self, bytes_val):
        """Format bytes to human-readable string"""
        if not bytes_val or bytes_val <= 0:
            return 'Unknown size'
        if bytes_val >= 1024 * 1024 * 1024:
            return f"{bytes_val / (1024**3):.2f} GB"
        elif bytes_val >= 1024 * 1024:
            return f"{bytes_val / (1024**2):.1f} MB"
        elif bytes_val >= 1024:
            return f"{bytes_val / 1024:.0f} KB"
        return f"{bytes_val} B"

    def extract_qualities(self, info):
        """Extract available video/audio resolutions and estimated file sizes"""
        formats = info.get('formats', [])
        duration = info.get('duration') or 0
        
        # Determine best audio size & bitrate
        audio_formats = [f for f in formats if f.get('vcodec') == 'none' and f.get('acodec') != 'none']
        best_audio_size = 0
        best_audio_tbr = 0
        if audio_formats:
            audio_formats.sort(key=lambda x: (x.get('filesize') or x.get('filesize_approx') or 0, x.get('tbr') or 0), reverse=True)
            best_audio = audio_formats[0]
            best_audio_size = best_audio.get('filesize') or best_audio.get('filesize_approx') or 0
            best_audio_tbr = best_audio.get('tbr') or 128
            if not best_audio_size and duration and best_audio_tbr:
                best_audio_size = int(best_audio_tbr * 1024 / 8 * duration)

        # Group video formats by standard heights
        video_formats = [f for f in formats if f.get('height')]
        height_map = {}
        for f in video_formats:
            h = f.get('height')
            if not h:
                continue
            if h >= 2160: standard_h = 2160
            elif h >= 1440: standard_h = 1440
            elif h >= 1080: standard_h = 1080
            elif h >= 720: standard_h = 720
            elif h >= 480: standard_h = 480
            elif h >= 360: standard_h = 360
            elif h >= 240: standard_h = 240
            else: standard_h = 144
            
            f_size = f.get('filesize') or f.get('filesize_approx') or 0
            if not f_size and duration and f.get('tbr'):
                try:
                    f_size = int(float(f.get('tbr')) * 1024 / 8 * duration)
                except (ValueError, TypeError):
                    f_size = 0
                
            if f.get('acodec') == 'none' and best_audio_size:
                total_size = f_size + best_audio_size
            else:
                total_size = f_size
                
            if standard_h not in height_map or total_size > height_map[standard_h]['size']:
                height_map[standard_h] = {
                    'height': standard_h,
                    'size': total_size,
                    'ext': f.get('ext', 'mp4')
                }

        labels = {
            2160: '4K Ultra HD (2160p)',
            1440: '2K Quad HD (1440p)',
            1080: '1080p Full HD',
            720: '720p HD',
            480: '480p SD',
            360: '360p Medium',
            240: '240p Low',
            144: '144p Mobile'
        }
        
        qualities = []
        # Sort heights in descending order
        sorted_heights = sorted(height_map.keys(), reverse=True)
        
        for h in sorted_heights:
            entry = height_map[h]
            size_str = self.format_size(entry['size']) if entry['size'] > 0 else 'N/A'
            qualities.append({
                'id': str(h),
                'label': labels.get(h, f'{h}p'),
                'resolution': f'{h}p',
                'size': size_str,
                'size_bytes': entry['size'],
                'type': 'video'
            })
            
        if not qualities:
            # For YouTube, if we have no formats (metadata block), return standard options
            if info.get('platform') == 'YouTube' or 'youtube' in info.get('url', '').lower():
                return [
                    {'id': '1080', 'label': '1080p Full HD', 'resolution': '1080p', 'size': 'High Quality', 'size_bytes': 0, 'type': 'video'},
                    {'id': '720', 'label': '720p HD', 'resolution': '720p', 'size': 'HD Quality', 'size_bytes': 0, 'type': 'video'}, 
                    {'id': '480', 'label': '480p SD', 'resolution': '480p', 'size': 'Standard', 'size_bytes': 0, 'type': 'video'},
                    {'id': '360', 'label': '360p Medium', 'resolution': '360p', 'size': 'Medium', 'size_bytes': 0, 'type': 'video'},
                    {'id': 'audio', 'label': 'Audio Only (MP3)', 'resolution': 'Audio', 'size': 'MP3 Audio', 'size_bytes': 0, 'type': 'audio'}
                ]
                
            single_size = info.get('filesize') or info.get('filesize_approx') or 0
            qualities.append({
                'id': 'best',
                'label': 'Best Quality (Original)',
                'resolution': 'Best',
                'size': self.format_size(single_size) if single_size else 'Best available',
                'size_bytes': single_size,
                'type': 'video'
            })
        else:
            best_q = qualities[0]
            qualities.insert(0, {
                'id': 'best',
                'label': f'Best Quality ({best_q["resolution"]})',
                'resolution': 'Best',
                'size': best_q['size'],
                'size_bytes': best_q['size_bytes'],
                'type': 'video'
            })

        # Add audio option
        qualities.append({
            'id': 'audio',
            'label': 'Audio Only (MP3/M4A)',
            'resolution': 'Audio',
            'size': self.format_size(best_audio_size) if best_audio_size else 'Standard',
            'size_bytes': best_audio_size,
            'type': 'audio'
        })
        
        return qualities

    def get_video_info(self, url):
        """Get media metadata using yt-search for YouTube, or direct yt-dlp for others"""
        try:
            url = self.normalize_url(url)
            platform = self.get_platform(url)
            
            cookie_file = get_cookie_file()
            
            base_cmd = yt_dlp_cmd() + [
                '--dump-json',
                '--no-playlist',
                '--no-check-certificates',
                '--socket-timeout', '30',
                '--geo-bypass',
                '--no-cache-dir',
                '--impersonate', 'chrome',
                '--user-agent', 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            ] + yt_dlp_extra_args()
            if cookie_file:
                base_cmd.extend(['--cookies', cookie_file])
            
            info = None
            
            # Use ytsearch1 for YouTube metadata extraction as requested ("use yt-search to get info")
            if platform == 'youtube':
                yt_match = re.search(r'(?:v=|\/shorts\/|\/embed\/|youtu\.be\/|\/v\/|\/e\/)([a-zA-Z0-9_-]{11})', url)
                video_id = yt_match.group(1) if yt_match else 'unknown'
                
                logger.info(f"Using ytsearch1 to get metadata for YouTube: {video_id}")
                search_cmd = base_cmd + [f"ytsearch1:{video_id}"]
                search_res = subprocess.run(search_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=45)
                
                if search_res.returncode == 0 and search_res.stdout.strip():
                    try:
                        info = json.loads(search_res.stdout.strip().split('\n')[0])
                    except json.JSONDecodeError:
                        pass
                
                # Fallback to oEmbed if yt-search fails
                title = 'YouTube Video'
                uploader = 'YouTube'
                thumbnail = f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg" if video_id != 'unknown' else ''
                duration_str = 'N/A'
                view_str = 'N/A'
                
                # Attempt to extract duration and views directly from YouTube search HTML
                try:
                    search_html = requests.get(f"https://www.youtube.com/results?search_query={video_id}", headers={'User-Agent': 'Mozilla/5.0'}, timeout=10).text
                    m_length = re.search(r'\"lengthText\":\{\"accessibility\":\{\"accessibilityData\":\{\"label\":\"[^\"]+\"\}\},\"simpleText\":\"([^\"]+)\"\}', search_html)
                    if m_length:
                        duration_str = m_length.group(1)
                    m_view = re.search(r'\"viewCountText\":\{\"simpleText\":\"([^\"]+)\"\}', search_html)
                    if m_view:
                        view_str = m_view.group(1)
                except Exception as e:
                    pass # logger.debug(f"Failed to scrape YouTube search page: {e}")
                
                if not info:
                    pass # logger.debug(f"yt-search failed for YouTube, trying oEmbed fallback: {url}")
                    try:
                        oembed_url = f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={video_id}&format=json"
                        o_res = requests.get(oembed_url, timeout=10)
                        if o_res.status_code == 200:
                            o_data = o_res.json()
                            title = o_data.get('title', title)
                            uploader = o_data.get('author_name', uploader)
                            thumbnail = o_data.get('thumbnail_url', thumbnail)
                            # Create a minimal info object so it doesn't fall through to API fallback
                            info = {
                                'id': video_id,
                                'title': title,
                                'uploader': uploader,
                                'thumbnail': thumbnail,
                                'duration': None,  # Will be handled by the formatting section
                                'view_count': None,
                                'duration_str': duration_str,
                                'view_count_str': view_str,
                                'formats': [],
                                'platform': 'YouTube',
                                'url': url
                            }
                    except Exception as e:
                        pass # logger.debug(f"oEmbed fallback failed: {str(e)}")

                if not info:
                    pass # logger.debug(f"yt-search and oEmbed failed, attempting external API info fallback: {url}")
                    api_result = self.download_youtube_via_api(url)
                    
                    if api_result['success']:
                        video_info = {
                            'id': video_id,
                            'title': api_result.get('title', title),
                            'duration': duration_str,
                            'uploader': api_result.get('uploader', uploader),
                            'view_count': view_str,
                            'thumbnail': thumbnail,
                            'platform': 'YouTube',
                            'url': url,
                            'description': 'Information retrieved via external API.',
                            'upload_date': '',
                            'likes': 0,
                            'was_live': False,
                            'downloader_engine': 'external-api',
                            'qualities': [
                                {'id': '1080', 'label': '1080p Full HD', 'resolution': '1080p', 'size': 'High Quality', 'size_bytes': 0, 'type': 'video'},
                                {'id': '720', 'label': '720p HD', 'resolution': '720p', 'size': 'HD Quality', 'size_bytes': 0, 'type': 'video'}, 
                                {'id': '480', 'label': '480p SD', 'resolution': '480p', 'size': 'Standard', 'size_bytes': 0, 'type': 'video'},
                                {'id': '360', 'label': '360p Medium', 'resolution': '360p', 'size': 'Medium', 'size_bytes': 0, 'type': 'video'},
                                {'id': 'audio', 'label': 'Audio Only (MP3)', 'resolution': 'Audio', 'size': 'MP3 Audio', 'size_bytes': 0, 'type': 'audio'}
                            ]
                        }
                        return {'success': True, 'info': video_info}
                    
                    err_msg = search_res.stderr.strip() or "Failed to extract YouTube metadata"
                    return {'success': False, 'error': err_msg}

            else:
                # Direct metadata extraction for other platforms
                cmd = base_cmd + [url]
                logger.info(f"Extracting metadata using yt-dlp: {' '.join(cmd)}")
                res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=45)
                
                if res.returncode == 0 and res.stdout.strip():
                    try:
                        info = json.loads(res.stdout.strip().split('\n')[0])
                    except json.JSONDecodeError:
                        pass
                
                if not info:
                    err_msg = res.stderr.strip() or f"yt-dlp failed with exit code {res.returncode}"
                    return {'success': False, 'error': err_msg}
                
            # If YouTube and missing duration/views (e.g. from ytsearch1 omitting them)
            if platform == 'youtube' and (not info.get('duration') or not info.get('view_count')):
                video_id = info.get('id')
                if video_id and video_id != 'unknown':
                    try:
                        search_html = requests.get(f"https://www.youtube.com/results?search_query={video_id}", headers={'User-Agent': 'Mozilla/5.0'}, timeout=10).text
                        if not info.get('duration'):
                            m_length = re.search(r'\"lengthText\":\{\"accessibility\":\{\"accessibilityData\":\{\"label\":\"[^\"]+\"\}\},\"simpleText\":\"([^\"]+)\"\}', search_html)
                            if m_length:
                                info['duration_str'] = m_length.group(1)
                        if not info.get('view_count'):
                            m_view = re.search(r'\"viewCountText\":\{\"simpleText\":\"([^\"]+)\"\}', search_html)
                            if m_view:
                                info['view_count_str'] = m_view.group(1)
                    except Exception as e:
                        pass # logger.debug(f"Failed to scrape YouTube search page for missing yt-dlp stats: {e}")

            # Duration formatting
            duration = info.get('duration')
            if duration:
                minutes = int(duration) // 60
                seconds = int(duration) % 60
                duration_str = f"{minutes}:{seconds:02d}"
            else:
                duration_str = info.get('duration_str', 'N/A')
                
            # View count formatting
            view_count = info.get('view_count')
            if view_count is not None and isinstance(view_count, (int, float)) and view_count > 0:
                if view_count >= 1000000:
                    view_str = f"{view_count/1000000:.1f}M views"
                elif view_count >= 1000:
                    view_str = f"{view_count/1000:.1f}K views"
                else:
                    view_str = f"{int(view_count)} views"
            else:
                view_str = info.get('view_count_str', 'N/A')
                
            # Thumbnail selection
            thumbnail = info.get('thumbnail')
            if not thumbnail and info.get('thumbnails'):
                thumbnail = info.get('thumbnails')[-1].get('url', '')
                
            video_info = {
                'id': info.get('id', ''),
                'title': info.get('title', 'Unknown'),
                'duration': duration_str,
                'uploader': info.get('uploader') or info.get('channel') or info.get('creator') or 'Unknown',
                'view_count': view_str,
                'thumbnail': thumbnail or '',
                'platform': platform if platform != 'unknown' else info.get('extractor_key', 'unknown').lower(),
                'url': url,
                'description': (info.get('description') or '')[:250],
                'upload_date': info.get('upload_date', ''),
                'likes': info.get('like_count', 0),
                'was_live': info.get('was_live', False),
                'downloader_engine': 'yt-dlp',
                'qualities': self.extract_qualities(info)
            }
            return {'success': True, 'info': video_info}
            
        except subprocess.TimeoutExpired:
            return {'success': False, 'error': 'Metadata extraction timed out'}
        except Exception as e:
            logger.error(f"Error getting video info: {str(e)}")
            return {'success': False, 'error': str(e)}
    
    def download_youtube_via_api(self, url, quality_param='720', title=''):
        """Download YouTube videos using external API with optional database logging"""
        # Determine format and quality value
        if quality_param is None or quality_param == 'audio':
            # MP3 Only (formatValue: 1)
            format_value = 1
            quality = 4  # Default audio quality code
        else:
            # Video Only (formatValue: 0)
            format_value = 0
            try:
                # Map 'best' or other strings to a default integer quality if needed
                if str(quality_param).isdigit():
                    quality = int(quality_param)
                else:
                    quality = 720 # Default
            except ValueError:
                quality = 720

        headers = {
            "accept": "*/*",
            "accept-language": "en-US,en;q=0.9",
            "content-type": "application/json",
            "priority": "u=1, i",
            "sec-ch-ua": '"Chromium";v="152", "Not?A_Brand";v="24", "Google Chrome";v="152"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"Windows"',
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin",
            "cookie": "_ga=GA1.1.511357285.1788294634; _ga_MF283RRQCW=GS2.1.s1788891825$o2$g1$t1788891858$j27$l0$h0",
            "Referer": "https://cnvmp3.com/v55",
            "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36",
        }

        payload = {
            "url": url,
            "quality": quality,
            "title": title,
            "formatValue": format_value,
        }

        try:
            # Step 1: Initiate conversion
            target_url = "https://cnvmp3.com/download_video_ucep.php"
            response = None
            for attempt in range(3):
                try:
                    response = requests.post(target_url, headers=headers, json=payload, timeout=30)
                    if response.status_code == 200:
                        break
                except Exception as e:
                    if attempt == 2:
                        raise e
                    import time
                    time.sleep(1.5)
            
            if response and response.status_code == 200:
                data = response.json()
                download_link = data.get('url') or data.get('link') or data.get('download_link')
                
                if download_link:
                    # Step 2: Log/Insert to database as requested
                    yt_id_match = re.search(r'(?:v=|\/shorts\/|\/embed\/|youtu\.be\/|\/v\/|\/e\/)([a-zA-Z0-9_-]{11})', url)
                    video_id = yt_id_match.group(1) if yt_id_match else 'unknown'
                    
                    db_payload = {
                        "youtube_id": video_id,
                        "server_path": download_link,
                        "quality": quality,
                        "title": title or data.get('title', 'video'),
                        "formatValue": format_value
                    }
                    try:
                        requests.post("https://cnvmp3.com/insert_to_database.php", headers=headers, json=db_payload, timeout=10)
                    except:
                        pass

                    final_title = title or data.get('title') or 'YouTube Video'
                    if final_title == 'video':
                        final_title = title or 'YouTube Video'
                    ext = '.mp3' if format_value == 1 else '.mp4'
                    
                    filesize = 0
                    try:
                        head_res = requests.head(download_link, timeout=5, allow_redirects=True)
                        if 'Content-Length' in head_res.headers:
                            filesize = int(head_res.headers['Content-Length'])
                    except Exception as e:
                        pass

                    if not title and data.get('title') in (None, '', 'video'):
                        try:
                            if video_id != 'unknown':
                                logger.info(f"Oembed fallback fetching for {video_id}")
                                o_res = requests.get(f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={video_id}&format=json", timeout=5)
                                if o_res.status_code == 200:
                                    scraped = o_res.json().get('title')
                                    logger.info(f"Oembed returned {scraped}")
                                    if scraped:
                                        title = scraped
                                else:
                                    logger.info(f"Oembed status {o_res.status_code}")
                        except Exception as e:
                            logger.error(f"Oembed error: {e}")
                            
                    final_title = title or data.get('title') or 'YouTube Video'
                    if final_title == 'video':
                        final_title = 'YouTube Video'
                    
                    return {
                        'success': True,
                        'is_external': True,
                        'download_url': download_link,
                        'filename': final_title + ext,
                        'original_filename': final_title + ext,
                        'filesize': filesize,
                        'platform': 'youtube',
                        'title': final_title,
                        'uploader': 'YouTube',
                        'duration': 'N/A',
                        'view_count': 'N/A',
                        'thumbnail': f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg" if video_id != 'unknown' else ''
                    }
                else:
                    return {'success': False, 'error': f"API response missing download link: {data}"}
            else:
                return {'success': False, 'error': f"API returned status code {response.status_code}"}

        except Exception as e:
            return {'success': False, 'error': f"API request failed: {str(e)}"}

    def download_video(self, url, quality='best', audio_only=False, download_id=None):
        """Download video or audio using external API for YouTube, or yt-dlp for others"""
        try:
            url = self.normalize_url(url)
            platform = self.get_platform(url)
            
            # YouTube: yt-dlp first (fixed), external API only as fallback
            # if the yt-dlp path below fails.

            self.download_stats['total_downloads'] += 1
            if platform not in self.download_stats['platform_stats']:
                self.download_stats['platform_stats'][platform] = 0
            self.download_stats['platform_stats'][platform] += 1
            
            output_template = os.path.join(self.output_dir, '%(id)s.%(ext)s')
            cookie_file = get_cookie_file()
            
            cmd = yt_dlp_cmd() + [
                '--no-playlist',
                '--no-check-certificates',
                '--socket-timeout', '30',
                '--geo-bypass',
                '--no-cache-dir',
                '--impersonate', 'chrome',
                '--user-agent', 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            ] + yt_dlp_extra_args()
            if cookie_file:
                cmd.extend(['--cookies', cookie_file])
                
            cmd.extend(['-o', output_template])
            
            if audio_only or quality == 'audio':
                cmd.extend(['-f', 'bestaudio[ext=m4a]/bestaudio/best'])
            elif str(quality).isdigit():
                h = int(quality)
                cmd.extend(['-f', f'bestvideo[height<={h}][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<={h}]+bestaudio/best[height<={h}]/best'])
            elif quality == 'best':
                cmd.extend(['-f', 'bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best[ext=mp4]/best'])
            else:
                cmd.extend(['-f', 'bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best'])
            
            cmd.extend(['--print-json', url])
            
            logger.info(f"Executing yt-dlp download: {' '.join(cmd)}")
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
            
            result_json = None
            last_lines = []
            
            for line in iter(proc.stdout.readline, ''):
                line_str = line.strip()
                if not line_str:
                    continue
                last_lines.append(line_str)
                if len(last_lines) > 20:
                    last_lines.pop(0)
                
                # Check if it's progress info
                if '[download]' in line_str:
                    percent_match = re.search(r'\[download\]\s+(\d+(?:\.\d+)?)%', line_str)
                    if percent_match:
                        percent = float(percent_match.group(1))
                        speed = 'N/A'
                        eta = 'N/A'
                        
                        speed_match = re.search(r'at\s+(\d+(?:\.\d+)?(?:k|M|G)?i?B/s)', line_str)
                        if speed_match:
                            speed = speed_match.group(1)
                            
                        eta_match = re.search(r'ETA\s+([\d:]+)', line_str)
                        if eta_match:
                            eta = eta_match.group(1)
                            
                        if download_id:
                            progress_store[download_id] = {
                                'percent': percent,
                                'status': 'downloading',
                                'speed': speed,
                                'eta': eta
                            }
                            
                # Check if it's the JSON result line
                if line_str.startswith('{') and line_str.endswith('}'):
                    try:
                        result_json = json.loads(line_str)
                    except json.JSONDecodeError:
                        pass
            
            proc.wait()
            if proc.returncode != 0:
                err_summary = "\n".join(last_lines[-5:]) if last_lines else f"yt-dlp exited with code {proc.returncode}"
                err_lines = [l for l in last_lines if 'ERROR:' in l]
                if err_lines:
                    err_summary = err_lines[0]
                
                if download_id:
                    progress_store[download_id] = {
                        'percent': 0.0,
                        'status': 'failed',
                        'speed': 'N/A',
                        'eta': 'N/A',
                        'error': err_summary
                    }
                if platform == 'youtube':
                    logger.info("yt-dlp failed for YouTube, trying external API fallback")
                    api_result = self.download_youtube_via_api(
                        url, quality_param=quality if not audio_only else 'audio')
                    if api_result['success']:
                        self.download_stats['successful_downloads'] += 1
                        return api_result
                    err_summary = f"yt-dlp: {err_summary} | external API: {api_result.get('error')}"
                self.download_stats['failed_downloads'] += 1
                return {'success': False, 'error': err_summary}
            
            if download_id:
                progress_store[download_id] = {
                    'percent': 100.0,
                    'status': 'completed',
                    'speed': 'N/A',
                    'eta': '00:00'
                }
            
            result = result_json or {}
            video_id = result.get('id')
            original_title = result.get('title', 'downloaded_media')
            
            files = [f for f in os.listdir(self.output_dir) if os.path.isfile(os.path.join(self.output_dir, f))]
            if not files:
                self.download_stats['failed_downloads'] += 1
                return {'success': False, 'error': 'No file was generated by yt-dlp'}
                
            if video_id:
                matching_files = [f for f in files if video_id in f]
                if matching_files:
                    filename = matching_files[0]
                else:
                    files.sort(key=lambda x: os.path.getctime(os.path.join(self.output_dir, x)), reverse=True)
                    filename = files[0]
            else:
                files.sort(key=lambda x: os.path.getctime(os.path.join(self.output_dir, x)), reverse=True)
                filename = files[0]
            
            filepath = os.path.join(self.output_dir, filename)
            filesize = os.path.getsize(filepath) if os.path.exists(filepath) else 0
            clean_title = re.sub(r'[^\w\s\-\.\(\)]', '', original_title).strip() or 'media'
            clean_title = clean_title[:100]
            ext = filename.split('.')[-1] if '.' in filename else ('m4a' if audio_only else 'mp4')
            
            self.download_stats['successful_downloads'] += 1
            
            duration = result.get('duration')
            if duration:
                minutes = int(duration) // 60
                seconds = int(duration) % 60
                duration_str = f"{minutes}:{seconds:02d}"
            else:
                duration_str = 'N/A'
                
            view_count = result.get('view_count')
            if view_count is not None and isinstance(view_count, (int, float)):
                if view_count >= 1000000:
                    view_str = f"{view_count/1000000:.1f}M views"
                elif view_count >= 1000:
                    view_str = f"{view_count/1000:.1f}K views"
                else:
                    view_str = f"{int(view_count)} views"
            else:
                view_str = 'N/A'
            
            thumbnail = result.get('thumbnail')
            if not thumbnail and result.get('thumbnails'):
                thumbnail = result.get('thumbnails')[-1].get('url', '')
                
            return {
                'success': True,
                'filename': filename,
                'original_filename': f"{clean_title}.{ext}",
                'filepath': filepath,
                'filesize': filesize,
                'title': clean_title,
                'video_id': video_id or filename,
                'platform': platform if platform != 'unknown' else result.get('extractor_key', 'unknown').lower(),
                'download_time': datetime.now().isoformat(),
                'thumbnail': thumbnail or '',
                'duration': duration_str,
                'uploader': result.get('uploader') or result.get('channel') or 'Unknown',
                'view_count': view_str,
                'description': (result.get('description') or '')[:250],
                'was_live': result.get('was_live', False),
                'downloader_engine': 'yt-dlp'
            }
                
        except Exception as e:
            self.download_stats['failed_downloads'] += 1
            logger.error(f"Error in yt-dlp download: {str(e)}")
            return {'success': False, 'error': str(e)}
    
    def cleanup_old_files(self, max_age_hours=1):
        """Clean up files older than max_age_hours"""
        try:
            current_time = time.time()
            for filename in os.listdir(self.output_dir):
                filepath = os.path.join(self.output_dir, filename)
                if os.path.isfile(filepath):
                    file_age = current_time - os.path.getctime(filepath)
                    if file_age > max_age_hours * 3600:
                        os.remove(filepath)
                        logger.info(f"Cleaned up old file: {filename}")
        except Exception as e:
            logger.error(f"Error during cleanup: {str(e)}")

# Create downloader instance
downloader = SocialVideoDownloader()

def authenticate_request(request):
    """Check API key authentication"""
    api_key = request.args.get('key')
    if api_key == 'shadowx':
        return True
    return False

@app.route('/')
def index():
    """Main page"""
    return render_template('index.html')

# API Endpoints
@app.route('/dl', methods=['GET'])
def download_api():
    """API endpoint for downloading videos/images with simplified response"""
    try:
        # Check if videoinfo parameter is present
        videoinfo_url = request.args.get('videoinfo', '').strip()
        if videoinfo_url:
            if request.args.get('key') and not authenticate_request(request):
                return jsonify({
                    "Author": "Mueid Mursalin Rifat",
                    "Status": False,
                    "success": False,
                    "error": "Invalid API key",
                    "contact_developer": "If showing any problem contact dev: https://www.facebook.com/mueid.mursalin.rifat1",
                    "if showing any problem contract dev": "https://www.facebook.com/mueid.mursalin.rifat1"
                }), 401
                
            if not downloader.validate_url(videoinfo_url):
                return jsonify({
                    "Author": "Mueid Mursalin Rifat",
                    "Status": False,
                    "success": False,
                    "error": "Unsupported platform or invalid URL",
                    "contact_developer": "If showing any problem contact dev: https://www.facebook.com/mueid.mursalin.rifat1",
                    "if showing any problem contract dev": "https://www.facebook.com/mueid.mursalin.rifat1"
                }), 400
                
            result = downloader.get_video_info(videoinfo_url)
            if result.get('success'):
                info = result.get('info', {})
                return jsonify({
                    "Author": "Mueid Mursalin Rifat",
                    "Status": "Success",
                    "success": True,
                    "platform": result.get('platform') or info.get('platform', 'unknown'),
                    "title": info.get('title', 'Unknown'),
                    "uploader": info.get('uploader', 'Unknown'),
                    "duration": str(info.get('duration', 'Unknown')),
                    "views": str(info.get('view_count', 'Unknown')),
                    "view_count": str(info.get('view_count', 'Unknown')),
                    "thumbnail": info.get('thumbnail', ''),
                    "qualities": info.get('qualities', []),
                    "contact_developer": "If showing any problem contact dev: https://www.facebook.com/mueid.mursalin.rifat1",
                    "if showing any problem contract dev": "https://www.facebook.com/mueid.mursalin.rifat1"
                })
            else:
                return jsonify({
                    "Author": "Mueid Mursalin Rifat",
                    "Status": False,
                    "success": False,
                    "error": result.get('error', 'Failed to retrieve media info'),
                    "contact_developer": "If showing any problem contact dev: https://www.facebook.com/mueid.mursalin.rifat1",
                    "if showing any problem contract dev": "https://www.facebook.com/mueid.mursalin.rifat1"
                }), 500

        # Regular download flow
        if not authenticate_request(request):
            return jsonify({
                "Author": "Mueid Mursalin Rifat",
                "Status": False,
                "success": False,
                "error": "Invalid API key",
                "contact_developer": "If showing any problem contact dev: https://www.facebook.com/mueid.mursalin.rifat1",
                "if showing any problem contract dev": "https://www.facebook.com/mueid.mursalin.rifat1"
            }), 401
        
        # Get parameters
        url = request.args.get('url', '').strip()
        if not url:
            return jsonify({
                "Author": "Mueid Mursalin Rifat",
                "Status": False,
                "success": False,
                "error": "No URL provided",
                "contact_developer": "If showing any problem contact dev: https://www.facebook.com/mueid.mursalin.rifat1",
                "if showing any problem contract dev": "https://www.facebook.com/mueid.mursalin.rifat1"
            }), 400
        
        if not downloader.validate_url(url):
            return jsonify({
                "Author": "Mueid Mursalin Rifat",
                "Status": False,
                "success": False,
                "error": "Unsupported platform",
                "contact_developer": "If showing any problem contact dev: https://www.facebook.com/mueid.mursalin.rifat1",
                "if showing any problem contract dev": "https://www.facebook.com/mueid.mursalin.rifat1"
            }), 400
        
        quality = request.args.get('quality', 'best')
        type_param = request.args.get('type', '').lower().strip()
        audio_only = request.args.get('audio_only', 'false').lower() == 'true'
        
        if type_param == 'audio':
            audio_only = True
        elif type_param == 'video':
            audio_only = False
            
        download_result = downloader.download_video(url, quality, audio_only)
        
        if download_result['success']:
            response = {
                "Author": "Mueid Mursalin Rifat",
                "Status": "Success",
                "success": True,
                "Download url": f"{request.host_url.rstrip('/')}/download_file/{quote(download_result['filename'])}?name={quote(download_result['original_filename'])}",
                "download_url": f"{request.host_url.rstrip('/')}/download_file/{quote(download_result['filename'])}?name={quote(download_result['original_filename'])}",
                "platform": download_result.get('platform', 'unknown'),
                "title": download_result.get('title', 'Unknown'),
                "uploader": download_result.get('uploader', 'Unknown'),
                "duration": str(download_result.get('duration', 'Unknown')),
                "views": str(download_result.get('view_count', 'Unknown')),
                "view_count": str(download_result.get('view_count', 'Unknown')),
                "contact_developer": "If showing any problem contact dev: https://www.facebook.com/mueid.mursalin.rifat1",
                "if showing any problem contract dev": "https://www.facebook.com/mueid.mursalin.rifat1",
                "download": {
                    "url": f"/download_file/{quote(download_result['filename'])}?name={quote(download_result['original_filename'])}",
                    "filename": download_result['original_filename'],
                    "filesize_bytes": download_result['filesize'],
                    "filesize_mb": round(download_result['filesize'] / (1024 * 1024), 2),
                    "platform": download_result.get('platform', 'unknown'),
                    "download_time": download_result.get('download_time', '')
                }
            }
            return jsonify(response)
        else:
            return jsonify({
                "Author": "Mueid Mursalin Rifat",
                "Status": False,
                "success": False,
                "error": download_result.get('error', 'Download failed'),
                "contact_developer": "If showing any problem contact dev: https://www.facebook.com/mueid.mursalin.rifat1",
                "if showing any problem contract dev": "https://www.facebook.com/mueid.mursalin.rifat1"
            }), 500
            
    except Exception as e:
        return jsonify({
            "Author": "Mueid Mursalin Rifat",
            "Status": False,
            "success": False,
            "error": str(e),
            "contact_developer": "If showing any problem contact dev: https://www.facebook.com/mueid.mursalin.rifat1",
            "if showing any problem contract dev": "https://www.facebook.com/mueid.mursalin.rifat1"
        }), 500

@app.route('/getinfo', methods=['GET'])
def get_info_api():
    """API endpoint for getting video or media information"""
    try:
        if not authenticate_request(request):
            return jsonify({
                "Author": "Mueid Mursalin Rifat",
                "Status": False,
                "success": False,
                "error": "Invalid API key",
                "contact_developer": "If showing any problem contact dev: https://www.facebook.com/mueid.mursalin.rifat1",
                "if showing any problem contract dev": "https://www.facebook.com/mueid.mursalin.rifat1"
            }), 401
        
        url = request.args.get('url', '').strip()
        if not url:
            return jsonify({
                "Author": "Mueid Mursalin Rifat",
                "Status": False,
                "success": False,
                "error": "No URL provided",
                "contact_developer": "If showing any problem contact dev: https://www.facebook.com/mueid.mursalin.rifat1",
                "if showing any problem contract dev": "https://www.facebook.com/mueid.mursalin.rifat1"
            }), 400
        
        if not downloader.validate_url(url):
            return jsonify({
                "Author": "Mueid Mursalin Rifat",
                "Status": False,
                "success": False,
                "error": "Unsupported platform",
                "contact_developer": "If showing any problem contact dev: https://www.facebook.com/mueid.mursalin.rifat1",
                "if showing any problem contract dev": "https://www.facebook.com/mueid.mursalin.rifat1"
            }), 400
        
        result = downloader.get_video_info(url)
        if result.get('success'):
            video_info = result.get('info', {})
            return jsonify({
                "Author": "Mueid Mursalin Rifat",
                "Status": "Success",
                "success": True,
                "platform": video_info.get('platform', 'unknown'),
                "title": video_info.get('title', 'Unknown'),
                "uploader": video_info.get('uploader', 'Unknown'),
                "duration": video_info.get('duration', 'Unknown'),
                "views": video_info.get('view_count', 'Unknown'),
                "view_count": video_info.get('view_count', 'Unknown'),
                "thumbnail": video_info.get('thumbnail', ''),
                "qualities": video_info.get('qualities', []),
                "contact_developer": "If showing any problem contact dev: https://www.facebook.com/mueid.mursalin.rifat1",
                "if showing any problem contract dev": "https://www.facebook.com/mueid.mursalin.rifat1"
            })
        else:
            return jsonify({
                "Author": "Mueid Mursalin Rifat",
                "Status": False,
                "success": False,
                "error": result.get('error', 'Failed to retrieve media info'),
                "contact_developer": "If showing any problem contact dev: https://www.facebook.com/mueid.mursalin.rifat1",
                "if showing any problem contract dev": "https://www.facebook.com/mueid.mursalin.rifat1"
            }), 500
            
    except Exception as e:
        return jsonify({
            "Author": "Mueid Mursalin Rifat",
            "Status": False,
            "success": False,
            "error": str(e),
            "contact_developer": "If showing any problem contact dev: https://www.facebook.com/mueid.mursalin.rifat1",
            "if showing any problem contract dev": "https://www.facebook.com/mueid.mursalin.rifat1"
        }), 500

@app.route('/health', methods=['GET'])
def health_api():
    """Health check endpoint"""
    return jsonify({
        'status': 'healthy',
        'service': 'SHADOWX-DOWNLOADER',
        'timestamp': datetime.now().isoformat(),
        'version': '3.4.0',
        'downloader_engine': 'yt-dlp',
        'supported_platforms': list(downloader.supported_platforms.keys()),
        'total_platforms': len(downloader.supported_platforms)
    })

@app.route('/status', methods=['GET'])
def status_api():
    """Status endpoint with statistics"""
    downloader.cleanup_old_files()
    
    try:
        files = os.listdir(downloader.output_dir)
        file_count = len(files)
        total_size = sum(os.path.getsize(os.path.join(downloader.output_dir, f)) for f in files)
    except:
        file_count = 0
        total_size = 0
    
    return jsonify({
        'status': 'running',
        'timestamp': datetime.now().isoformat(),
        'statistics': {
            'total_downloads': downloader.download_stats['total_downloads'],
            'successful_downloads': downloader.download_stats['successful_downloads'],
            'failed_downloads': downloader.download_stats['failed_downloads'],
            'success_rate': f"{(downloader.download_stats['successful_downloads'] / downloader.download_stats['total_downloads'] * 100):.1f}%" if downloader.download_stats['total_downloads'] > 0 else "0%",
            'platform_distribution': downloader.download_stats['platform_stats'],
            'cache': {
                'files_count': file_count,
                'total_size_mb': round(total_size / (1024 * 1024), 2)
            }
        },
        'downloader_engine': 'yt-dlp'
    })

@app.route('/get_info', methods=['POST'])
def get_info():
    """Get media information"""
    try:
        data = request.get_json()
        if not data:
            return jsonify({
                'success': False, 
                'error': 'No data provided',
                'Author': 'Mueid Mursalin Rifat',
                'Status': False
            })
        
        url = data.get('url', '').strip()
        if not url:
            return jsonify({
                'success': False, 
                'error': 'No URL provided',
                'Author': 'Mueid Mursalin Rifat',
                'Status': False
            })
        
        if not downloader.validate_url(url):
            return jsonify({
                'success': False, 
                'error': 'Unsupported platform',
                'Author': 'Mueid Mursalin Rifat',
                'Status': False
            })
        
        result = downloader.get_video_info(url)
        result['Author'] = 'Mueid Mursalin Rifat'
        result['Status'] = 'Success' if result.get('success') else False
        result['contact_developer'] = 'If showing any problem contact dev: https://www.facebook.com/mueid.mursalin.rifat1'
        result['if showing any problem contract dev'] = 'https://www.facebook.com/mueid.mursalin.rifat1'
        return jsonify(result)
    except Exception as e:
        return jsonify({
            'success': False, 
            'error': str(e),
            'Author': 'Mueid Mursalin Rifat',
            'Status': False,
            'contact_developer': 'If showing any problem contact dev: https://www.facebook.com/mueid.mursalin.rifat1',
            'if showing any problem contract dev': 'https://www.facebook.com/mueid.mursalin.rifat1'
        })

@app.route('/download_progress/<download_id>', methods=['GET'])
def download_progress(download_id):
    """Get real-time download progress"""
    progress = progress_store.get(download_id, {
        'percent': 0.0,
        'status': 'queued',
        'speed': 'N/A',
        'eta': 'N/A'
    })
    return jsonify(progress)

@app.route('/download', methods=['POST'])
def download():
    """Download video or image"""
    try:
        data = request.get_json()
        if not data:
            return jsonify({
                'success': False, 
                'error': 'No data provided',
                'Author': 'Mueid Mursalin Rifat',
                'Status': False
            })
        
        url = data.get('url', '').strip()
        if not url:
            return jsonify({
                'success': False, 
                'error': 'No URL provided',
                'Author': 'Mueid Mursalin Rifat',
                'Status': False
            })
        
        if not downloader.validate_url(url):
            return jsonify({
                'success': False, 
                'error': 'Unsupported platform',
                'Author': 'Mueid Mursalin Rifat',
                'Status': False
            })
        
        quality = data.get('quality', 'best')
        audio_only = data.get('audio_only', False)
        download_id = data.get('download_id')
        
        if download_id:
            progress_store[download_id] = {
                'percent': 0.0,
                'status': 'starting',
                'speed': 'N/A',
                'eta': 'N/A'
            }
        
        result = downloader.download_video(url, quality, audio_only, download_id=download_id)
        
        if result['success']:
            # For external APIs (like YouTube bypass), we use the provided download_url directly
            if result.get('is_external'):
                final_download_url = result['download_url']
            else:
                final_download_url = f"{request.host_url.rstrip('/')}/download_file/{quote(result['filename'])}?name={quote(result['original_filename'])}"

            return jsonify({
                'success': True,
                'Author': 'Mueid Mursalin Rifat',
                'Status': 'Success',
                'Download url': final_download_url,
                'download_url': final_download_url,
                'filename': result['filename'],
                'display_name': result['original_filename'],
                'filesize_bytes': result['filesize'],
                'filesize_mb': round(result['filesize'] / (1024 * 1024), 2) if result['filesize'] > 0 else 0,
                'platform': result.get('platform', 'unknown'),
                'download_time': result.get('download_time', ''),
                'title': result.get('title', 'Unknown'),
                'uploader': result.get('uploader', 'Unknown'),
                'duration': result.get('duration', 'Unknown'),
                'views': result.get('view_count', 'Unknown'),
                'view_count': result.get('view_count', 'Unknown'),
                'contact_developer': 'If showing any problem contact dev: https://www.facebook.com/mueid.mursalin.rifat1',
                'if showing any problem contract dev': 'https://www.facebook.com/mueid.mursalin.rifat1'
            })
        else:
            return jsonify({
                'success': False, 
                'error': result['error'],
                'Author': 'Mueid Mursalin Rifat',
                'Status': False,
                'contact_developer': 'If showing any problem contact dev: https://www.facebook.com/mueid.mursalin.rifat1',
                'if showing any problem contract dev': 'https://www.facebook.com/mueid.mursalin.rifat1'
            })
    except Exception as e:
        return jsonify({
            'success': False, 
            'error': str(e),
            'Author': 'Mueid Mursalin Rifat',
            'Status': False,
            'contact_developer': 'If showing any problem contact dev: https://www.facebook.com/mueid.mursalin.rifat1',
            'if showing any problem contract dev': 'https://www.facebook.com/mueid.mursalin.rifat1'
        })

@app.route('/download_file/<path:filename>')
def download_file(filename):
    """Serve downloaded file"""
    try:
        filename = unquote(filename)
        filepath = os.path.join(downloader.output_dir, filename)
        
        if os.path.exists(filepath):
            display_name = request.args.get('name', filename)
            if display_name != filename:
                display_name = unquote(display_name)
            
            safe_display_name = downloader.safe_filename(display_name)
            
            return send_file(
                filepath,
                as_attachment=True,
                download_name=safe_display_name,
                mimetype='application/octet-stream'
            )
        else:
            files = os.listdir(downloader.output_dir)
            if files:
                files.sort(key=lambda x: os.path.getctime(os.path.join(downloader.output_dir, x)), reverse=True)
                latest_file = files[0]
                filepath = os.path.join(downloader.output_dir, latest_file)
                
                if os.path.exists(filepath):
                    return send_file(
                        filepath,
                        as_attachment=True,
                        download_name=downloader.safe_filename(latest_file),
                        mimetype='application/octet-stream'
                    )
            
            return jsonify({'success': False, 'error': 'File not found'}), 404
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', 3000)))
