#!/usr/bin/env python3
"""Finder entry point. Never start a full download during installation checks."""
import argparse
import contextlib
import fcntl
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

ROOT = Path(__file__).resolve().parent
# Resolve source imports from this installation, even after the folder is moved.
sys.path.insert(0, str(ROOT / 'source'))
DEST = Path('/Volumes/StudioDrive/tiddl')
LOGS = ROOT / 'logs'
AUTH = Path(os.environ.get('TIDDL_PATH', str(Path.home() / '.tiddl')))


class RateLimitStop(BaseException):
    """Must escape upstream handlers that continue after ordinary API errors."""


def preflight(mount=Path('/Volumes/StudioDrive'), destination=DEST):
    if not mount.is_mount():
        raise RuntimeError(f'StudioDrive is not mounted at {mount}. Connect the drive and try again.')
    for folder in (destination, destination / 'tracks', destination / 'm3u'):
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=folder) as probe:
            probe.write(b'tiddl write check')
            probe.flush()
            os.fsync(probe.fileno())
    if not shutil.which('ffmpeg'):
        raise RuntimeError('FFmpeg is missing from the launcher PATH.')


class SafeTee:
    def __init__(self, terminal, log):
        self.terminal, self.log = terminal, log
        self.log_enabled = True
        self.secrets = []
        if (AUTH / 'auth.json').exists():
            data = json.loads((AUTH / 'auth.json').read_text())
            self.secrets = [str(v) for k, v in data.items()
                            if ('token' in k.lower()) and isinstance(v, str) and v]

    def write(self, value):
        for secret in self.secrets:
            value = value.replace(secret, '[REDACTED]')
        value = re.sub(r'(?i)(Bearer\s+)[\w.\-]+', r'\1[REDACTED]', value)
        self.terminal.write(value)
        self.terminal.flush()
        if self.log_enabled:
            self.log.write(value)
            self.log.flush()
        return len(value)

    def flush(self):
        self.terminal.flush()
        self.log.flush()

    def isatty(self):
        return self.terminal.isatty()

    @property
    def encoding(self):
        return 'utf-8'


def install_http_guard():
    import requests
    import aiohttp
    state = ROOT / '.rate-limit.json'
    if state.exists():
        until = json.loads(state.read_text())['until']
        if until > time.time():
            raise RateLimitStop(f'TIDAL cooldown is active until {datetime.fromtimestamp(until).astimezone().isoformat(timespec="seconds")}. No requests sent.')

    def check(response):
        if response.status_code != 429:
            return
        retry = response.headers.get('Retry-After', '')
        try:
            seconds = max(1, int(retry))
        except ValueError:
            try:
                seconds = max(1, parsedate_to_datetime(retry).timestamp() - time.time())
            except (ValueError, TypeError):
                seconds = 900
        until = time.time() + seconds
        state.write_text(json.dumps({'until': until}))
        raise RateLimitStop(f'TIDAL returned HTTP 429. Run stopped. Wait at least {int(seconds)} seconds before another run.')

    original = requests.sessions.Session.request

    def request(session, *args, **kwargs):
        kwargs.setdefault('timeout', (15, 90))
        response = original(session, *args, **kwargs)
        check(response)
        return response

    requests.sessions.Session.request = request
    original_start = aiohttp.ClientResponse.start

    async def start(response, *args, **kwargs):
        result = await original_start(response, *args, **kwargs)
        if response.status == 429:
            class Reply:
                status_code = 429
                headers = response.headers
            check(Reply())
        return result

    aiohttp.ClientResponse.start = start


def ensure_auth(tee):
    from tiddl.cli.utils.auth.core import load_auth_data, save_auth_data, AuthData
    from tiddl.core.auth import AuthAPI
    from tiddl.cli.commands.auth import login
    from requests.exceptions import HTTPError
    auth = load_auth_data()
    needs_login = not (auth.token and auth.refresh_token and auth.user_id and auth.country_code)
    if not needs_login and auth.expires_at < time.time() + 600:
        try:
            reply = AuthAPI().refresh_token(auth.refresh_token)
            auth.token = reply.access_token
            auth.refresh_token = reply.refresh_token or auth.refresh_token
            auth.expires_at = int(time.time()) + reply.expires_in
            save_auth_data(auth)
        except HTTPError as error:
            if error.response is None or error.response.status_code not in (400, 401):
                raise
            needs_login = True
    if needs_login:
        if not sys.stdin.isatty():
            raise RuntimeError('TIDAL login is required. Start the launcher in Terminal to log in.')
        save_auth_data(AuthData())
        tee.log_enabled = False
        try:
            login(NO_BROWSER=True)
        finally:
            tee.log_enabled = True
        if not load_auth_data().token:
            raise RuntimeError('TIDAL login was not completed.')


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--check', action='store_true', help='Local checks only; no TIDAL requests')
    group.add_argument('--track', type=int, help='Download only this one TIDAL track')
    group.add_argument('--resources', nargs='+', help='Bounded verification resources, e.g. album/123')
    args = parser.parse_args()
    os.umask(0o077)
    LOGS.mkdir(parents=True, exist_ok=True)
    lock = (ROOT / '.download.lock').open('a+')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        message = 'Another library download is running. Wait for that run to end.'
        rejected = LOGS / (datetime.now().strftime('download-%Y%m%d-%H%M%S') + f'-{os.getpid()}.log')
        rejected.write_text(message + '\n')
        print(message)
        print(f'Log: {rejected}')
        return 1
    # Also coordinate with the old StudioDrive launcher, without deleting stale locks.
    legacy_lock = AUTH / 'download.lock'
    owns_legacy_lock = False
    name = datetime.now().strftime('download-%Y%m%d-%H%M%S') + f'-{os.getpid()}.log'
    with (LOGS / name).open('x', encoding='utf-8') as log:
        tee = SafeTee(sys.stdout, log)
        with contextlib.redirect_stdout(tee), contextlib.redirect_stderr(tee):
            try:
                print(f'Log: {LOGS / name}')
                preflight()
                if args.check:
                    print('Local check passed: StudioDrive is mounted; tracks and M3U destinations are writable; FFmpeg is available. No downloads started.')
                    return 0
                try:
                    legacy_lock.mkdir()
                    owns_legacy_lock = True
                except FileExistsError:
                    raise RuntimeError(f'Old launcher lock exists: {legacy_lock}. Check for an old download before removing this lock.')
                os.environ['TIDDL_PATH'] = str(AUTH)
                os.environ['TIDDL_LOG_DIR'] = str(LOGS)
                install_http_guard()
                from tiddl.cli.config import CONFIG
                CONFIG.debug = False
                CONFIG.download.rewrite_metadata = False
                CONFIG.download.update_mtime = False
                from tiddl.cli.app import app
                logger = logging.getLogger('tiddl')
                for handler in logger.handlers[:]:
                    logger.removeHandler(handler)
                    handler.close()
                handler = logging.StreamHandler(tee)
                logger.addHandler(handler)
                logger.setLevel(logging.WARNING)
                ensure_auth(tee)
                if args.track:
                    commands = ['download', 'url', f'track/{args.track}']
                elif args.resources:
                    commands = ['download', 'url', *args.resources]
                else:
                    commands = ['download', 'fav', '-t', 'track', '-t', 'album', '-t', 'playlist']
                print('Starting tiddl: maximum quality, stereo, skip existing files. Press Control-C to stop.')
                result = app(commands, standalone_mode=False)
                if isinstance(result, int) and result != 0:
                    if result == 130:
                        print('Stopped by user. The library queue was not completed.')
                    else:
                        print(f'Download run reported errors (status {result}). Review the totals and log above.')
                    return result
                print('Queue finished. Review the download, unavailable-request and failure totals above.')
                return 0
            except RateLimitStop as error:
                print(str(error))
                return 75
            except KeyboardInterrupt:
                print('Stopped by user. Existing completed files remain in place.')
                return 130
            except Exception as error:
                # Never print response bodies, request headers, or local variables.
                if isinstance(error, (OSError, RuntimeError)):
                    print(f'ERROR: {error}')
                else:
                    print(f'ERROR: {type(error).__name__}. Run stopped. Check the login, network, and messages above.')
                return 1
            finally:
                if owns_legacy_lock:
                    legacy_lock.rmdir()


if __name__ == '__main__':
    sys.exit(main())
