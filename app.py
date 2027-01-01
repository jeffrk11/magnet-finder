from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel
from typing import Literal
import httpx
import asyncio
import json
import os
import re
import time
import urllib.request
from pathlib import Path

from library import Library
from pipeline import Pipeline, delete_torrent, new_request
from season_view import build_season

# carrega .env se existir
env_file = Path(__file__).parent / ".env"
if env_file.exists():
    for line in env_file.read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())

app = FastAPI()

TMDB_TOKEN = os.getenv("TMDB_TOKEN", "")
RDT_URL = os.getenv("RDT_URL", "http://rdt-client:6500")
SONARR_URL = os.getenv("SONARR_URL", "http://sonarr:8989")
SONARR_KEY = os.getenv("SONARR_KEY", "")
RADARR_URL = os.getenv("RADARR_URL", "http://radarr:7878")
RADARR_KEY = os.getenv("RADARR_KEY", "")
SONARR_ROOT = os.getenv("SONARR_ROOT", "/data/tv")
RADARR_ROOT = os.getenv("RADARR_ROOT", "/data/movies")
BR_PROVIDERS = os.getenv("BR_PROVIDERS", "comando,bludv")
TORBOX_TOKEN = os.getenv("TORBOX_TOKEN", "")
JELLYFIN_URL = os.getenv("JELLYFIN_URL", "http://jellyfin:8096")
JELLYFIN_KEY = os.getenv("JELLYFIN_KEY", "")

pipeline = Pipeline(RDT_URL, SONARR_URL, SONARR_KEY, RADARR_URL, RADARR_KEY, JELLYFIN_URL, JELLYFIN_KEY)
library = Library(SONARR_URL, SONARR_KEY, RADARR_URL, RADARR_KEY, JELLYFIN_URL, JELLYFIN_KEY)

TORRENTIO_CONFIG = "language=portuguese|sort=qualitysize"
if TORBOX_TOKEN:
    TORRENTIO_CONFIG += f"|torbox={TORBOX_TOKEN}"

HASH_IN_URL_RE = re.compile(r"/resolve/[^/]+/[^/]+/([a-fA-F0-9]{40})/")


def fill_info_hash(streams):
    for s in streams:
        if not s.get("infoHash"):
            m = HASH_IN_URL_RE.search(s.get("url", ""))
            if m:
                s["infoHash"] = m.group(1)
    return streams


BR_WORDS = [p.strip().lower() for p in BR_PROVIDERS.split(",") if p.strip()]
BR_KEYWORDS = BR_WORDS + ["dual", "portugu", "legendad"]


# O Torrentio limita pedidos (429) e uma temporada são dezenas: guardar por uns minutos evita
# repetir tudo ao voltar a uma temporada, e tentar de novo só busca os episódios que falharam.
CACHE_S = 600
CACHE_MAX = 100
stream_cache = {}  # path → (quando, streams)


async def get_streams(path):
    hit = stream_cache.get(path)
    if hit and time.monotonic() - hit[0] < CACHE_S:
        return hit[1]
    streams = await asyncio.to_thread(fetch_streams, path)
    stream_cache.pop(path, None)
    stream_cache[path] = (time.monotonic(), streams)
    while len(stream_cache) > CACHE_MAX:
        del stream_cache[next(iter(stream_cache))]
    return streams


def fetch_streams(path):
    """Streams do Torrentio. Bloqueante: usar get_streams."""
    url = f"https://torrentio.strem.fun/{TORRENTIO_CONFIG}/stream/{path}.json"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return fill_info_hash(json.loads(r.read()).get("streams", []))


async def br_first(path):
    try:
        streams = await get_streams(path)
    except Exception as e:
        print(f"Torrentio error ({path}): {e!r}")
        return []

    def is_br(s):
        text = (s.get("title", "") + s.get("name", "")).lower()
        return any(kw in text for kw in BR_KEYWORDS)
    return sorted(streams, key=lambda s: 0 if is_br(s) else 1)


class DownloadRequest(BaseModel):
    infoHash: str
    tmdbId: int | None = None
    tvdbId: int | None = None
    title: str = ""


@app.on_event("startup")
async def startup():
    asyncio.create_task(pipeline.run())


@app.get("/", response_class=HTMLResponse)
async def index():
    return open("index.html").read()


@app.get("/api/search")
async def search(q: str, type: str = "tv"):
    endpoint = "tv" if type == "tv" else "movie"
    async with httpx.AsyncClient() as client:
        r_pt, r_en = await asyncio.gather(
            client.get(
                f"https://api.themoviedb.org/3/search/{endpoint}",
                params={"query": q, "language": "pt-BR"},
                headers={"Authorization": f"Bearer {TMDB_TOKEN}"},
            ),
            client.get(
                f"https://api.themoviedb.org/3/search/{endpoint}",
                params={"query": q, "language": "en-US"},
                headers={"Authorization": f"Bearer {TMDB_TOKEN}"},
            ),
        )
        results_pt = r_pt.json().get("results", [])
        results_en = r_en.json().get("results", [])
        seen = {r["id"] for r in results_pt}
        merged = results_pt + [r for r in results_en if r["id"] not in seen]
        return {"results": merged, "type": type}


@app.get("/api/show/{tmdb_id}")
async def get_show(tmdb_id: int, type: str = "tv"):
    endpoint = "tv" if type == "tv" else "movie"
    async with httpx.AsyncClient() as client:
        r = await client.get(
            f"https://api.themoviedb.org/3/{endpoint}/{tmdb_id}",
            params={"append_to_response": "external_ids"},
            headers={"Authorization": f"Bearer {TMDB_TOKEN}"},
        )
        data = r.json()
        imdb_id = data.get("external_ids", {}).get("imdb_id")
        if type == "movie":
            return {"imdb_id": imdb_id, "seasons": []}
        return {
            "imdb_id": imdb_id,
            "tvdb_id": data.get("external_ids", {}).get("tvdb_id"),
            "seasons": [
                {"season_number": s["season_number"], "episode_count": s["episode_count"]}
                for s in data.get("seasons", [])
                if s["season_number"] > 0
            ],
        }


@app.get("/api/torrents/movie/{imdb_id}")
async def get_movie_torrents(imdb_id: str):
    return await br_first(f"movie/{imdb_id}")


@app.post("/api/download/movie")
async def download_movie(body: DownloadRequest):
    async with httpx.AsyncClient(timeout=15) as client:
        radarr_id = None
        if body.tmdbId:
            existing = await client.get(
                f"{RADARR_URL}/api/v3/movie",
                headers={"X-Api-Key": RADARR_KEY},
            )
            movies = {m["tmdbId"]: m["id"] for m in existing.json()}
            if body.tmdbId not in movies:
                r = await client.post(
                    f"{RADARR_URL}/api/v3/movie",
                    headers={"X-Api-Key": RADARR_KEY},
                    json={
                        "tmdbId": body.tmdbId,
                        "qualityProfileId": 1,
                        "rootFolderPath": RADARR_ROOT,
                        "monitored": True,
                        "addOptions": {"searchForMovie": False},
                    },
                )
                radarr_id = r.json().get("id")
            else:
                radarr_id = movies[body.tmdbId]

        magnet = f"magnet:?xt=urn:btih:{body.infoHash}"
        r = await client.post(
            f"{RDT_URL}/api/v2/torrents/add",
            data={"urls": magnet, "category": "movies-radarr"},
        )
        if r.status_code != 200:
            raise HTTPException(status_code=r.status_code, detail=r.text)
        pipeline.add(new_request(body.infoHash.lower(), "movie", radarr_id,
                                 tmdb_id=body.tmdbId, title=body.title))
        return {"ok": True}


@app.get("/api/torrents/{imdb_id}/{season}/{episode}")
async def get_torrents(imdb_id: str, season: int, episode: int):
    return await br_first(f"series/{imdb_id}:{season}:{max(episode, 1)}")


@app.get("/api/season/{imdb_id}/{season}")
async def get_season_torrents(imdb_id: str, season: int, episodes: int = Query(ge=1, le=300)):
    """Os melhores torrents de cada episódio da temporada, mais os packs que cobrem vários."""
    limit = asyncio.Semaphore(5)  # não martelar o Torrentio

    async def one(ep):
        path = f"series/{imdb_id}:{season}:{ep}"
        async with limit:
            for wait in (2, 5, None):
                try:
                    return ep, await get_streams(path)
                except Exception as e:
                    print(f"Torrentio error ({path}): {e!r}")
                    if wait:
                        await asyncio.sleep(wait)
        return ep, None

    found = dict(await asyncio.gather(*(one(ep) for ep in range(1, episodes + 1))))
    return build_season(found, BR_KEYWORDS, BR_WORDS)


@app.get("/biblioteca", response_class=HTMLResponse)
async def library_page():
    return open("library.html").read()


@app.get("/api/library")
async def get_library():
    return await library.listing()


@app.get("/api/library/poster/{kind}/{id_}")
async def get_poster(kind: Literal["movie", "tv"], id_: int):
    img = await library.poster(kind, id_)
    if img is None:
        raise HTTPException(status_code=404)
    return Response(img, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})


async def _delete_from_library(kind, id_, action):
    if pipeline.busy(kind, id_):
        raise HTTPException(status_code=409, detail="Há um download deste título em curso. Espera que acabe ou remove-o no Status.")
    try:
        return await action()
    except httpx.HTTPStatusError as e:
        code = e.response.status_code
        raise HTTPException(status_code=404 if code == 404 else 502,
                            detail="Este título já não existe." if code == 404 else f"O Radarr/Sonarr recusou ({code}).")
    except httpx.HTTPError:
        raise HTTPException(status_code=502, detail="O Radarr/Sonarr não respondeu. Confirma na lista se foi apagado.")


@app.delete("/api/library/{kind}/{id_}")
async def delete_title(kind: Literal["movie", "tv"], id_: int):
    await _delete_from_library(kind, id_, lambda: library.delete(kind, id_))
    return {"ok": True}


@app.delete("/api/library/tv/{id_}/season/{season}")
async def delete_season(id_: int, season: int):
    return {"ok": True, "deleted": await _delete_from_library("tv", id_, lambda: library.delete_season(id_, season))}


@app.get("/status", response_class=HTMLResponse)
async def status_page():
    return open("status.html").read()


@app.get("/api/status")
async def get_status():
    others, rdt_ok = [], True
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            torrents = await pipeline.rdt_torrents(client)
        for h, t in torrents.items():
            if h not in pipeline.db:
                others.append({
                    "hash": h,
                    "name": t.get("name", ""),
                    "progress": round(t.get("progress", 0) * 100, 1),
                    "state": t.get("state", ""),
                    "speed": t.get("dlspeed", 0),
                })
    except Exception as e:
        rdt_ok = False
        print(f"Status rdt-client error: {e!r}")
    return {"requests": pipeline.listing(), "others": others, "rdt_ok": rdt_ok, "jellyfin": bool(JELLYFIN_KEY)}


@app.post("/api/requests/{hash_}/retry")
async def retry_request(hash_: str):
    if not pipeline.retry(hash_.lower()):
        raise HTTPException(status_code=404)
    return {"ok": True}


@app.post("/api/requests/{hash_}/clean")
async def clean_request(hash_: str):
    r = pipeline.db.get(hash_.lower())
    if not r:
        raise HTTPException(status_code=404)
    async with httpx.AsyncClient(timeout=30) as client:
        ok = await pipeline.clean(client, r)
    pipeline.save()
    if not ok:
        raise HTTPException(status_code=502, detail="rdt-client não apagou o torrent")
    return {"ok": True}


@app.delete("/api/torrents/{hash_}")
async def delete_other_torrent(hash_: str):
    """Torrents do rdt-client que não são pedidos do magnet-finder (sobras antigas)."""
    async with httpx.AsyncClient(timeout=30) as client:
        await delete_torrent(client, RDT_URL, hash_.lower())
    return {"ok": True}


@app.delete("/api/requests/{hash_}")
async def delete_request(hash_: str):
    if not pipeline.remove(hash_.lower()):
        raise HTTPException(status_code=404)
    return {"ok": True}


@app.post("/api/download")
async def download(body: DownloadRequest):
    async with httpx.AsyncClient(timeout=15) as client:
        series_id = None
        if body.tvdbId:
            existing = await client.get(
                f"{SONARR_URL}/api/v3/series",
                headers={"X-Api-Key": SONARR_KEY},
            )
            series = {s["tvdbId"]: s["id"] for s in existing.json()}
            if body.tvdbId not in series:
                lookup = await client.get(
                    f"{SONARR_URL}/api/v3/series/lookup",
                    headers={"X-Api-Key": SONARR_KEY},
                    params={"term": f"tvdb:{body.tvdbId}"},
                )
                results = lookup.json()
                if not results:
                    raise HTTPException(status_code=404, detail="Series not found on TVDB")
                series_resource = results[0]
                series_resource.update({
                    "qualityProfileId": 1,
                    "languageProfileId": 1,
                    "rootFolderPath": SONARR_ROOT,
                    "monitored": True,
                    "seasonFolder": True,
                    "addOptions": {"searchForMissingEpisodes": False, "monitor": "none"},
                })
                r = await client.post(
                    f"{SONARR_URL}/api/v3/series",
                    headers={"X-Api-Key": SONARR_KEY},
                    json=series_resource,
                )
                if r.status_code not in (200, 201):
                    raise HTTPException(status_code=r.status_code, detail=r.text)
                series_id = r.json().get("id")
            else:
                series_id = series[body.tvdbId]

        magnet = f"magnet:?xt=urn:btih:{body.infoHash}"
        r = await client.post(
            f"{RDT_URL}/api/v2/torrents/add",
            data={"urls": magnet, "category": "tv-sonarr"},
        )
        if r.status_code != 200:
            raise HTTPException(status_code=r.status_code, detail=r.text)
        pipeline.add(new_request(body.infoHash.lower(), "tv", series_id,
                                 tmdb_id=body.tmdbId, tvdb_id=body.tvdbId, title=body.title))
        return {"ok": True}
