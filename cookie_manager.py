import os
import time
import threading
import logging
import shutil
import requests

# Set up logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

class CookieManager:
    def __init__(self, source_path='cookie', target_path='cookie.txt', interval_hours=1):
        self.source_path = source_path
        self.target_path = target_path
        self.interval = interval_hours * 3600
        self.worker_thread = None
        self.running = False
        self.fetch_url = os.environ.get('COOKIE_FETCH_URL')

    def start_hourly_worker(self):
        """Starts the background worker if not already running"""
        if not self.worker_thread or not self.worker_thread.is_alive():
            self.running = True
            self.worker_thread = threading.Thread(target=self._worker_loop, daemon=True)
            self.worker_thread.start()
            logger.info(f"Cookie hourly worker started. Interval: {self.interval}s")

    def _worker_loop(self):
        """Internal loop for the background worker"""
        while self.running:
            try:
                self.refresh_cookie()
            except Exception as e:
                logger.error(f"Error in cookie worker: {e}")
            time.sleep(self.interval)

    def refresh_cookie(self):
        """
        Main logic to fetch/update the cookie.txt file.
        1. Checks for a remote URL (COOKIE_FETCH_URL env var).
        2. Checks for a local file named 'cookie'.
        """
        updated = False

        # 1. Try fetching from URL if available
        if self.fetch_url:
            try:
                logger.info(f"Fetching cookie from URL: {self.fetch_url}")
                response = requests.get(self.fetch_url, timeout=30)
                if response.status_code == 200 and response.text.strip():
                    with open(self.target_path, 'w') as f:
                        f.write(response.text)
                    logger.info(f"Successfully updated {self.target_path} from URL")
                    updated = True
            except Exception as e:
                logger.error(f"Failed to fetch cookie from URL: {e}")

        # 2. Try copying from local 'cookie' file if it exists
        if not updated and os.path.exists(self.source_path):
            try:
                logger.info(f"Updating {self.target_path} from local source {self.source_path}")
                shutil.copy2(self.source_path, self.target_path)
                logger.info(f"Successfully updated {self.target_path} from {self.source_path}")
                updated = True
            except Exception as e:
                logger.error(f"Failed to copy cookie from {self.source_path}: {e}")

        if not updated:
            # logger.debug("No cookie update source found.")
            pass
            
        return updated

# Singleton instance
cookie_manager = CookieManager()
