from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
import httpx
import asyncio
import os
import re
from pathlib import Path

import store
from release_parser import parse_release_path

# carrega .env se existir
env_file = Path(__file__).parent / ".env"
if env_file.exists():
    for line in env_file.read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())

app = FastAPI()

# hash -> {"type": "movie"|"tv", "id": radarr_movie_id|sonarr_series_id}; persistido em data/requests.json
pending_imports: dict = store.load()

TMDB_TOKEN = os.getenv("TMDB_TOKEN", "")
RDT_URL = os.getenv("RDT_URL", "http://rdt-client:6500")
SONARR_URL = os.getenv("SONARR_URL", "http://sonarr:8989")
SONARR_KEY = os.getenv("SONARR_KEY", "")
RADARR_URL = os.getenv("RADARR_URL", "http://radarr:7878")
RADARR_KEY = os.getenv("RADARR_KEY", "")
BR_PROVIDERS = os.getenv("BR_PROVIDERS", "comando,bludv")
TORBOX_TOKEN = os.getenv("TORBOX_TOKEN", "")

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


@app.on_event("startup")
async def startup():
    asyncio.create_task(poll_and_import())


async def poll_and_import():
    while True:
        await asyncio.sleep(30)
        if not pending_imports:
            continue
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                r = await client.get(f"{RDT_URL}/api/v2/torrents/info")
                if r.status_code != 200:
                    continue
                for torrent in r.json():
                    hash_ = (torrent.get("hash") or "").lower()
                    if hash_ not in pending_imports:
                        continue
                    if torrent.get("progress", 0) < 1:
                        continue
                    entry = pending_imports[hash_]
                    torrent_name = torrent.get("name", "")
                    if entry["type"] == "movie":
                        radarr_id = entry["id"]
                        folder = f"/downloads/movies-radarr/{torrent_name}" if torrent_name else "/downloads/movies-radarr"
                        scan = await client.get(
                            f"{RADARR_URL}/api/v3/manualimport",
                            headers={"X-Api-Key": RADARR_KEY},
                            params={"folder": folder},
                        )
                        if scan.status_code != 200:
                            continue
                        items = [i for i in scan.json() if i.get("path")]
                        if not items:
                            continue
                        await client.post(
                            f"{RADARR_URL}/api/v3/command",
                            headers={"X-Api-Key": RADARR_KEY},
                            json={
                                "name": "ManualImport",
                                "importMode": "auto",
                                "files": [{
                                    "path": i["path"],
                                    "movieId": radarr_id,
                                    "quality": i.get("quality", {"quality": {"id": 1}, "revision": {"version": 1}}),
                                    "languages": i.get("languages", [{"id": 1}]),
                                    "releaseGroup": i.get("releaseGroup", ""),
                                    "downloadId": hash_.upper(),
                                    "shouldOverrideExistingFiles": False,
                                } for i in items],
                            },
                        )
                        pending_imports.pop(hash_, None)
                        store.save(pending_imports)
                        print(f"Imported movie {radarr_id} ({torrent_name})")
                    else:
                        series_id = entry["id"]
                        entry["attempts"] = entry.get("attempts", 0) + 1
                        store.save(pending_imports)
                        folder = f"/downloads/tv-sonarr/{torrent_name}" if torrent_name else "/downloads/tv-sonarr"
                        scan = await client.get(
                            f"{SONARR_URL}/api/v3/manualimport",
                            headers={"X-Api-Key": SONARR_KEY},
                            params={"folder": folder, "filterExistingFiles": "true"},
                        )
                        if scan.status_code != 200:
                            continue
                        season_episode_ids: dict = {}
                        to_import = []
                        for i in scan.json():
                            if not i.get("path"):
                                continue
                            rel = i.get("relativePath") or i.get("name") or ""
                            season, episodes = parse_release_path(rel, torrent_name)
                            if season is None or not episodes:
                                print(f"Unrecognized episode file for series {series_id}: {rel}")
                                continue
                            if season not in season_episode_ids:
                                ep_r = await client.get(
                                    f"{SONARR_URL}/api/v3/episode",
                                    headers={"X-Api-Key": SONARR_KEY},
                                    params={"seriesId": series_id, "seasonNumber": season},
                                )
                                season_episode_ids[season] = {e["episodeNumber"]: e["id"] for e in ep_r.json()}
                            episode_ids = [season_episode_ids[season][e] for e in episodes if e in season_episode_ids[season]]
                            if not episode_ids:
                                continue
                            to_import.append({
                                "path": i["path"],
                                "seriesId": series_id,
                                "episodeIds": episode_ids,
                                "quality": i.get("quality", {"quality": {"id": 1}, "revision": {"version": 1}}),
                                "languages": i.get("languages", [{"id": 1}]),
                                "releaseGroup": i.get("releaseGroup", ""),
                                "downloadId": hash_.upper(),
                                "shouldOverrideExistingFiles": False,
                            })
                        if not to_import:
                            pending_imports.pop(hash_, None)
                            store.save(pending_imports)
                            if entry["attempts"] == 1:
                                print(f"FAILED importing series {series_id} ({torrent_name}): no episode recognized")
                            else:
                                print(f"Finished importing series {series_id} ({torrent_name})")
                            continue
                        await client.post(
                            f"{SONARR_URL}/api/v3/command",
                            headers={"X-Api-Key": SONARR_KEY},
                            json={
                                "name": "ManualImport",
                                "importMode": "auto",
                                "files": to_import,
                            },
                        )
                        print(f"Imported {len(to_import)} file(s) for series {series_id} ({torrent_name}), attempt {entry['attempts']}")
                        if entry["attempts"] >= 20:
                            pending_imports.pop(hash_, None)
                            store.save(pending_imports)
                            print(f"Giving up on series {series_id} ({torrent_name}) after {entry['attempts']} attempts")
        except Exception as e:
            print(f"Poll error: {e}")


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
                        "rootFolderPath": "/movies",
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
        if radarr_id:
            pending_imports[body.infoHash.lower()] = {"type": "movie", "id": radarr_id}
            store.save(pending_imports)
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
    async with httpx.AsyncClient(timeout=10) as client:
        rdt_task = client.get(f"{RDT_URL}/api/v2/torrents/info")
        sonarr_task = client.get(
            f"{SONARR_URL}/api/v3/queue",
            headers={"X-Api-Key": SONARR_KEY},
            params={"pageSize": 50},
        )
        rdt_r, sonarr_r = await asyncio.gather(rdt_task, sonarr_task, return_exceptions=True)

    torrents = []
    if not isinstance(rdt_r, Exception):
        for t in rdt_r.json():
            torrents.append({
                "name": t.get("name", ""),
                "progress": round(t.get("progress", 0) * 100, 1),
                "state": t.get("state", ""),
                "size": t.get("total_size", 0),
                "speed": t.get("dlspeed", 0),
            })

    queue = []
    if not isinstance(sonarr_r, Exception):
        for item in sonarr_r.json().get("records", []):
            queue.append({
                "title": item.get("title", ""),
                "status": item.get("status", ""),
                "tracked": item.get("trackedDownloadStatus", ""),
                "progress": round(item.get("sizeleft", 0) and (1 - item["sizeleft"] / item["size"]) * 100 if item.get("size") else 0, 1),
            })

    return {"torrents": torrents, "queue": queue}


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
                    "rootFolderPath": "/tv",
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
        if series_id:
            pending_imports[body.infoHash.lower()] = {"type": "tv", "id": series_id}
            store.save(pending_imports)
        return {"ok": True}
