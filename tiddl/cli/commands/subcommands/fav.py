import typer
from datetime import datetime
from pydantic import BaseModel
from typing import cast
from typing_extensions import Annotated

from tiddl.cli.ctx import Context
from tiddl.cli.utils.resource import ResourceTypeLiteral, TidalResource


fav_subcommand = typer.Typer()


class FavoriteTracksPage(BaseModel):
    class Entry(BaseModel):
        created: datetime
        item: dict

    items: list[Entry]
    totalNumberOfItems: int
    limit: int


def newest_favorite_track_ids(api):
    entries = []
    offset = 0
    while True:
        page = api.client.fetch(
            FavoriteTracksPage, f"users/{api.user_id}/favorites/tracks",
            {"countryCode": api.country_code, "limit": 100, "offset": offset,
             "order": "DATE", "orderDirection": "DESC"}, expire_after=0,
        )
        entries.extend(page.items)
        offset += len(page.items)
        if offset >= page.totalNumberOfItems:
            break
        if not page.items:
            raise ValueError("TIDAL returned an incomplete favorites page")
    return list(dict.fromkeys(str(e.item["id"]) for e in
                             sorted(entries, key=lambda e: e.created, reverse=True)))


class SavedPlaylistsPage(BaseModel):
    items: list[dict]
    totalNumberOfItems: int


def saved_playlist_ids(api):
    """Include both saved and owned playlists; favorite IDs omit owned lists.

    Endpoint also used by EbbLabs/python-tidal tidalapi/user.py.
    """
    ids = []
    offset = 0
    while True:
        page = api.client.fetch(
            SavedPlaylistsPage, f"users/{api.user_id}/playlistsAndFavoritePlaylists",
            {"countryCode": api.country_code, "limit": 50, "offset": offset},
            expire_after=0,
        )
        ids.extend(entry["playlist"]["uuid"] for entry in page.items)
        offset += len(page.items)
        if offset >= page.totalNumberOfItems:
            break
        if not page.items:
            raise ValueError("TIDAL returned an incomplete saved playlists page")
    return list(dict.fromkeys(ids))


@fav_subcommand.command()
def fav(
    ctx: Context,
    TYPES: Annotated[
        list[str],
        typer.Option(
            "-t",
            "--types",
            metavar="<resource>",
            help="Narrow resource types, usage: -t track -t album etc. Available resources: track, video, album, playlist, artist.",
        ),
    ] = ["track", "video", "album", "playlist", "artist"],
):
    """
    Get your Tidal favorites. You can narrow them to any type of your choice.
    """

    favorites = ctx.obj.api.get_favorites()
    favorites_dict = favorites.model_dump()

    stats: dict[ResourceTypeLiteral, int] = dict()

    for resource_type in cast(list[ResourceTypeLiteral], TYPES):
        resources = (newest_favorite_track_ids(ctx.obj.api) if resource_type == "track"
                     else favorites_dict[resource_type.upper()])
        if resource_type == "playlist":
            resources = list(dict.fromkeys([*resources, *saved_playlist_ids(ctx.obj.api)]))

        stats[resource_type] = len(resources)

        for resource_id in resources:
            ctx.obj.resources.append(TidalResource(id=resource_id, type=resource_type))

    ctx.obj.console.print(f"[green]Loaded {len(ctx.obj.resources)} resources")

    for resource_type, count in stats.items():
        ctx.obj.console.print(f"{resource_type.title()}s: {count}")
