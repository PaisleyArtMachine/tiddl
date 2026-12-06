import asyncio
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import subprocess
import sys

import pytest
from mutagen.flac import FLAC
from tiddl.core.api.models import Track
from tiddl.core.metadata.track import add_track_metadata, _track_artist_names
from tiddl.core.utils.format import format_template
from tiddl.core.utils.m3u import save_tracks_to_m3u
from tiddl.cli.commands.download.downloader import Downloader
from tiddl.cli.commands.subcommands.fav import newest_favorite_track_ids, FavoriteTracksPage

spec = importlib.util.spec_from_file_location('mac_runner', Path(__file__).parents[1] / 'macos/run_library.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def fixture_track():
    artist = lambda id, name: Track.Artist(id=id, name=name, type='MAIN')
    return Track.model_construct(
        id=42, title='Café.. 日本?  Song', version=None, trackNumber=1, volumeNumber=1,
        copyright=None, artist=artist(2, 'Zebra'),
        artists=[artist(1, 'Alpha'), artist(2, 'Zebra'), artist(3, 'Café'),
                 artist(1, 'Alpha'), artist(4, '日本 & O’Neil')],
        album=Track.Album(id=10, title='Album'), isrc='TEST123', bpm=None,
        allowStreaming=True, audioQuality='LOSSLESS', audioModes=['STEREO'],
        mediaMetadata=Track.MediaMetadata(tags=['LOSSLESS']), duration=1,
    )


def test_real_flac_credits_and_filename(tmp_path):
    track = fixture_track()
    path = tmp_path / 'fixture.flac'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo',
                    '-t', '0.05', str(path)], check=True)
    add_track_metadata(path, track, album_artist='Wrong Album Artist')
    tags = FLAC(path)
    assert tags['artist'] == ['Zebra', 'Alpha', 'Café', '日本 & O’Neil']
    assert tags['albumartist'] == ['Zebra']
    assert format_template('tracks/{item.id} - {item.artist} - {item.title}', item=track) == 'tracks/42 - Zebra - Café.. 日本?  Song.*'


def test_exact_example():
    track = fixture_track()
    track.artists = track.artists[:4]
    assert _track_artist_names(track) == ['Zebra', 'Alpha', 'Café']


def test_skip_existing_file_reused_in_album_playlist_m3u(tmp_path):
    track = fixture_track()
    old = tmp_path / 'tracks/42 - Old existing filename.flac'
    old.parent.mkdir()
    old.write_bytes(b'original audio and cue path')
    downloader = Downloader(Mock(), 3, Mock(), 'max', 'fhd', 'none', True, tmp_path, tmp_path)
    template = Path(format_template('tracks/{item.id} - {item.artist} - {item.title}', item=track))
    first = asyncio.run(downloader.download(track, template))
    second = asyncio.run(downloader.download(track, template))
    assert first == second == (old, False)
    for kind in ('album', 'playlist'):
        target = tmp_path / 'm3u' / kind / 'fixture'
        save_tracks_to_m3u([(first[0], track)], target)
        lines = target.with_suffix('.m3u').read_text().splitlines()
        assert lines[-1] == str(old)
        assert Path(lines[-1]).exists()
    assert old.read_bytes() == b'original audio and cue path'
    downloader.api.get_track_stream.assert_not_called()


def test_newest_favorites_paginate_and_sort():
    def page(entries, total):
        return FavoriteTracksPage.model_validate(dict(items=entries, totalNumberOfItems=total, limit=2))
    def entry(id, day):
        return dict(created=f'2026-12-{day:02}T00:00:00Z', item={'id': id})
    client = Mock()
    client.fetch.side_effect = [page([entry(1,1), entry(3,3)],3), page([entry(2,2)],3)]
    assert newest_favorite_track_ids(SimpleNamespace(client=client, user_id='fixture', country_code='US')) == ['3','2','1']
    assert client.fetch.call_args_list[1].args[2]['offset'] == 2


def test_disconnected_drive_stops_before_writes(tmp_path):
    with pytest.raises(RuntimeError, match='not mounted'):
        runner.preflight(tmp_path, tmp_path / 'must-not-exist')
    assert not (tmp_path / 'must-not-exist').exists()


def test_429_stops_without_retry_and_persists_cooldown(tmp_path, monkeypatch):
    import requests
    import aiohttp
    monkeypatch.setattr(runner, 'ROOT', tmp_path)
    request = Mock(return_value=SimpleNamespace(status_code=429, headers={'Retry-After':'120'}))
    monkeypatch.setattr(requests.sessions.Session, 'request', request)
    # Restore the async hook after test, too.
    monkeypatch.setattr(aiohttp.ClientResponse, 'start', aiohttp.ClientResponse.start)
    runner.install_http_guard()
    with pytest.raises(runner.RateLimitStop, match='429'):
        requests.get('https://fixture.invalid')
    assert request.call_count == 1
    assert json.loads((tmp_path / '.rate-limit.json').read_text())['until'] > runner.time.time() + 115
    with pytest.raises(runner.RateLimitStop, match='cooldown'):
        runner.install_http_guard()
    assert request.call_count == 1


def test_404_not_retried_or_logged_as_raw_body():
    from tiddl.core.api.client import TidalClient
    from tiddl.core.api.exceptions import ApiError
    client = object.__new__(TidalClient)
    client.session = Mock()
    client.on_token_expiry = None
    client.session.get.return_value = SimpleNamespace(status_code=404, from_cache=False)
    with pytest.raises(ApiError) as caught:
        client.fetch(Track, 'tracks/unavailable')
    assert caught.value.status == 404
    assert client.session.get.call_count == 1


def test_log_redacts_existing_tokens(tmp_path, monkeypatch):
    import io
    monkeypatch.setattr(runner, 'AUTH', tmp_path)
    (tmp_path / 'auth.json').write_text(json.dumps({'token':'secret-access-value', 'refresh_token':'secret-refresh-value'}))
    terminal, log = io.StringIO(), io.StringIO()
    runner.SafeTee(terminal, log).write('secret-access-value secret-refresh-value Bearer secret-other-value')
    assert 'secret-' not in log.getvalue()
    assert log.getvalue().count('[REDACTED]') == 3


def test_saved_and_owned_playlists_paginate_and_deduplicate():
    from tiddl.cli.commands.subcommands.fav import saved_playlist_ids, SavedPlaylistsPage
    def page(ids):
        return SavedPlaylistsPage(items=[{'playlist':{'uuid':id}} for id in ids], totalNumberOfItems=3)
    client=Mock()
    client.fetch.side_effect=[page(['owned','saved']),page(['owned'])]
    assert saved_playlist_ids(SimpleNamespace(client=client,user_id='fixture',country_code='US')) == ['owned','saved']
    assert client.fetch.call_args_list[1].args[2]['offset'] == 2


def test_rate_limit_escapes_queue_continue_handlers():
    completed=[]
    async def queued_download():
        try:
            raise runner.RateLimitStop('429 fixture')
        except Exception:
            completed.append('incorrectly swallowed')
    async def run():
        await asyncio.gather(queued_download())
    with pytest.raises(runner.RateLimitStop):
        asyncio.run(run())
    assert not completed


def test_overlapping_launch_stops_before_preflight(tmp_path):
    import fcntl
    with (tmp_path / '.download.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        code = ("import importlib.util; from pathlib import Path; "
                f"s=importlib.util.spec_from_file_location('runner',{runner.__file__!r}); "
                "m=importlib.util.module_from_spec(s); s.loader.exec_module(m); "
                f"m.ROOT=Path({str(tmp_path)!r}); m.LOGS=m.ROOT/'logs'; "
                "raise SystemExit(m.main())")
        result=subprocess.run([sys.executable, '-c', code, '--check'],capture_output=True,text=True)
        assert result.returncode==1
        assert 'Another library download is running' in result.stdout
        assert 'Local check passed' not in result.stdout


def test_launcher_resolves_moved_folder_with_spaces(tmp_path):
    import shutil
    moved = tmp_path / 'Moved Matt Documents' / 'tiddl'
    moved.mkdir(parents=True)
    macos = Path(__file__).parents[1] / 'macos'
    for name in ('Download-Library.command', 'run_library.py'):
        shutil.copy2(macos / name, moved / name)
    (moved / '.venv').symlink_to(Path(sys.prefix), target_is_directory=True)
    (moved / 'source').symlink_to(Path(__file__).parents[1], target_is_directory=True)
    result = subprocess.run(['/bin/zsh', str(moved / 'Download-Library.command'), '--check'],
                            cwd='/', capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'Local check passed' in result.stdout
    assert str(moved / 'logs') in result.stdout
    assert list((moved / 'logs').glob('download-*.log'))
