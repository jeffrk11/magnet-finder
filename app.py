from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
import httpx
import asyncio
import os
import re
from pathlib import Path

from pipeline import Pipeline, delete_torrent, new_request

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
    import urllib.request
    import json as jsonlib
    url = f"https://torrentio.strem.fun/{TORRENTIO_CONFIG}/stream/movie/{imdb_id}.json"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            streams = fill_info_hash(jsonlib.loads(r.read()).get("streams", []))
            br_keywords = BR_PROVIDERS.split(",") + ["dual", "portugu", "legendad"]
            def is_br(s):
                text = (s.get("title", "") + s.get("name", "")).lower()
                return any(kw in text for kw in br_keywords)
            return sorted(streams, key=lambda s: 0 if is_br(s) else 1)
    except Exception as e:
        print(f"DEBUG error: {e}")
        return []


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
    import urllib.request
    import json as jsonlib
    ep = episode if episode > 0 else 1
    url = f"https://torrentio.strem.fun/{TORRENTIO_CONFIG}/stream/series/{imdb_id}:{season}:{ep}.json"
    br_keywords = BR_PROVIDERS.split(",") + ["dual", "portugu", "legendad"]
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            streams = fill_info_hash(jsonlib.loads(r.read()).get("streams", []))
            def is_br(s):
                text = (s.get("title", "") + s.get("name", "")).lower()
                return any(kw in text for kw in br_keywords)
            return sorted(streams, key=lambda s: 0 if is_br(s) else 1)
    except Exception as e:
        print(f"DEBUG error: {e}")
        return []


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
