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
    assert format_template('tracks/{item.artist} - {item.title} - {item.id}', item=track) == 'tracks/Zebra - Café.. 日本?  Song - 42.*'


def test_exact_example():
    track = fixture_track()
    track.artists = track.artists[:4]
    assert _track_artist_names(track) == ['Zebra', 'Alpha', 'Café']


@pytest.mark.parametrize("existing_name", ["42 - Old existing filename.flac", "Old existing filename - 42.flac"])
def test_skip_existing_file_reused_in_album_playlist_m3u(tmp_path, existing_name):
    track = fixture_track()
    old = tmp_path / 'tracks' / existing_name
    old.parent.mkdir()
    old.write_bytes(b'original audio and cue path')
    downloader = Downloader(Mock(), 3, Mock(), 'max', 'fhd', 'none', True, tmp_path, tmp_path)
    template = Path(format_template('tracks/{item.id} - {item.artist} - {item.title}', item=track))
    # A catalog restriction must not hide an already-owned local audio file.
    track.allowStreaming = False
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


def test_library_queue_starts_only_bounded_metadata_work():
    from tiddl.cli.commands.download.queue import run_resource_queue
    async def scenario():
        started, completed = [], []
        release = asyncio.Event()
        async def handle(resource):
            started.append(resource)
            await release.wait()
            completed.append(resource)
        queue = asyncio.create_task(run_resource_queue(range(500), handle, 3))
        await asyncio.sleep(0.01)
        assert started == [0, 1, 2]
        assert not completed
        release.set()
        await queue
        assert sorted(completed) == list(range(500))
    asyncio.run(scenario())


def test_queue_continues_after_unavailable_and_cancels_on_rate_limit():
    from tiddl.cli.commands.download.queue import run_resource_queue
    async def scenario():
        finished = []
        async def handle(resource):
            if resource == '404':
                return  # The ordinary API-error wrapper reports and skips it.
            if resource == '429':
                raise runner.RateLimitStop('fixture cooldown')
            await asyncio.sleep(0)
            finished.append(resource)
        await run_resource_queue(['404', 'valid', 'existing'], handle, 3)
        assert sorted(finished) == ['existing', 'valid']
        finished.clear()
        with pytest.raises(runner.RateLimitStop):
            await run_resource_queue(['429', 'must-not-start'], handle, 1)
        assert not finished
    asyncio.run(scenario())


def test_cli_interrupt_return_is_reported_as_incomplete(tmp_path, monkeypatch, capsys):
    import logging
    import tiddl.cli.app as cli
    monkeypatch.setattr(runner, 'ROOT', tmp_path)
    monkeypatch.setattr(runner, 'LOGS', tmp_path / 'logs')
    monkeypatch.setattr(runner, 'AUTH', tmp_path / 'auth')
    (tmp_path / 'auth').mkdir()
    monkeypatch.setattr(runner, 'preflight', lambda: None)
    monkeypatch.setattr(runner, 'install_http_guard', lambda: None)
    monkeypatch.setattr(runner, 'ensure_auth', lambda tee: None)
    monkeypatch.setattr(cli, 'app', lambda *args, **kwargs: 130)
    monkeypatch.setattr(sys, 'argv', ['run_library.py', '--track', '42'])
    logger = logging.getLogger('tiddl')
    old_handlers, old_level = logger.handlers[:], logger.level
    try:
        assert runner.main() == 130
    finally:
        logger.handlers = old_handlers
        logger.setLevel(old_level)
    output = capsys.readouterr().out
    assert 'Stopped by user' in output
    assert 'queue was not completed' in output
    assert 'Run ended.' not in output


@pytest.mark.parametrize("existing_template", [
    "tracks/{item.id} - {item.artist} - {item.title}",
    "tracks/{item.artist} - {item.title} - {item.id}",
])
def test_download_command_reuses_one_flac_across_library_sources(tmp_path, monkeypatch, existing_template):
    """Exercise the real command pipeline, rather than only its path helpers."""
    from datetime import datetime
    import hashlib
    import io
    from rich.console import Console
    from tiddl.cli.commands.download import download_callback
    from tiddl.cli.config import CONFIG
    from tiddl.cli.utils.resource import TidalResource
    from tiddl.core.api.exceptions import ApiError
    from tiddl.core.api.models import Album

    track = fixture_track()
    canonical = tmp_path / format_template(existing_template, item=track)
    canonical = canonical.with_suffix('.flac')
    canonical.parent.mkdir()
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','anullsrc=r=44100:cl=stereo',
                    '-t','0.05',str(canonical)],check=True)
    add_track_metadata(canonical, track)
    before = hashlib.sha256(canonical.read_bytes()).hexdigest()
    album = Album.model_construct(id=10,title='Fixture album',releaseDate=datetime(2026,1,1),
        artist=track.artist,artists=track.artists,type='ALBUM',
        mediaMetadata=Album.MediaMetadata(tags=['LOSSLESS']))
    playlist = SimpleNamespace(uuid='fixture',title='Fixture playlist',created='2026-01-01',
                               lastUpdated='2026-01-01',squareImage=None)
    api = Mock()
    def get_track(id):
        if str(id) == '999':
            raise ApiError(404,'0','Unavailable fixture track')
        return track
    api.get_track.side_effect = get_track
    api.get_album.return_value = album
    api.get_album_items_credits.return_value = SimpleNamespace(
        items=[SimpleNamespace(item=track,credits=[])],limit=1,totalNumberOfItems=1)
    api.get_playlist.return_value = playlist
    api.get_playlist_items.return_value = SimpleNamespace(
        items=[SimpleNamespace(item=track)],limit=1,totalNumberOfItems=1)
    monkeypatch.setattr(CONFIG.m3u,'save',True)
    monkeypatch.setattr(CONFIG.m3u,'allowed',['album','playlist'])
    monkeypatch.setattr(CONFIG.m3u.templates,'album','m3u/album/{album.title}')
    monkeypatch.setattr(CONFIG.m3u.templates,'playlist','m3u/playlist/{playlist.title}')
    for kind in ('track','album','playlist'):
        monkeypatch.setattr(CONFIG.templates,kind,'tracks/{item.artist} - {item.title} - {item.id}')
    console_text = io.StringIO()
    callbacks = []
    ctx = SimpleNamespace(params={},
        obj=SimpleNamespace(api=api,get_playback_api=None,console=Console(file=console_text),
            resources=[TidalResource(type=kind,id=id) for kind,id in
                [('track','999'),('track','42'),('album','10'),('playlist','fixture')]]),
        invoke=lambda *a,**k:None,call_on_close=callbacks.append)
    download_callback(ctx,DOWNLOAD_PATH=tmp_path,SCAN_PATH=tmp_path,THREADS_COUNT=3)
    callbacks[0]()
    assert 'Unavailable requests: 1; failed items/resources: 0' in console_text.getvalue()
    api.get_track_stream.assert_not_called()
    assert hashlib.sha256(canonical.read_bytes()).hexdigest() == before
    files = list((tmp_path/'m3u').rglob('*.m3u'))
    assert len(files) == 2
    assert all(file.read_text().splitlines()[-1] == str(canonical) for file in files)
    assert list((tmp_path/'tracks').glob('*.flac')) == [canonical]
