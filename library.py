"""Biblioteca: o que existe no servidor, juntando Radarr, Sonarr e Jellyfin.

O Radarr/Sonarr dizem o que há no disco (tamanho, qualidade, episódios); o Jellyfin só
acrescenta o nome em português, o que já foi visto e o id para abrir o título. Cada fonte pode
falhar sem levar as outras: o nome dela vai em `errors` e a página avisa.
"""
import asyncio
from collections import Counter

import httpx


def _quality(f):
    return ((f.get("quality") or {}).get("quality") or {}).get("name") or ""


def _index(items, *providers):
    """{(provider, id): item}, para cruzar pelo id do TMDB/TVDB."""
    out = {}
    for i in items:
        ids = i.get("ProviderIds") or {}
        for p in providers:
            if ids.get(p):
                out[(p, str(ids[p]))] = i
    return out


def _names(title, jf):
    name = (jf or {}).get("Name") or title
    return {"title": name, "original": title if title != name else ""}


def build_movies(movies, jf_movies):
    """jf_movies None = Jellyfin indisponível: `watched` fica None (não se sabe)."""
    by_id = _index(jf_movies or [], "Tmdb")
    out = []
    for m in movies:
        f = m.get("movieFile") or {}
        jf = by_id.get(("Tmdb", str(m.get("tmdbId"))))
        has = bool(m.get("hasFile"))
        out.append({
            "kind": "movie", "id": m["id"], **_names(m["title"], jf), "year": m.get("year"),
            "size": m.get("sizeOnDisk") or 0, "has_file": has,
            "quality": _quality(f), "languages": [x["name"] for x in f.get("languages") or []],
            "file": f.get("relativePath") or "",
            "added": f.get("dateAdded") or m.get("added") or "",
            "watched": None if jf_movies is None or not has else bool(jf and jf["UserData"]["Played"]),
            "jellyfin_id": jf["Id"] if jf else None,
        })
    return out


def _episode_span(e):
    """Um ficheiro pode trazer vários episódios (S01E01-E02)."""
    first = e.get("IndexNumber")
    return () if first is None else range(first, (e.get("IndexNumberEnd") or first) + 1)


def build_series(series, files_by_series, jf_series, jf_episodes):
    """files_by_series: {id do Sonarr: [episodefile]}. jf_* None = Jellyfin indisponível."""
    jf_ok = jf_series is not None and jf_episodes is not None
    by_id = _index(jf_series or [], "Tvdb", "Tmdb")
    seen = {}  # (id da série no Jellyfin, temporada) → episódios vistos
    for e in jf_episodes or []:
        if (e.get("UserData") or {}).get("Played"):
            seen.setdefault((e.get("SeriesId"), e.get("ParentIndexNumber")), set()).update(_episode_span(e))

    out = []
    for s in series:
        jf = by_id.get(("Tvdb", str(s.get("tvdbId")))) or by_id.get(("Tmdb", str(s.get("tmdbId"))))
        files = files_by_series.get(s["id"], [])
        seasons = []
        for se in s.get("seasons") or []:
            st, n = se.get("statistics") or {}, se["seasonNumber"]
            have = st.get("episodeFileCount") or 0
            if n == 0 and not have:
                continue  # especiais que não temos só fazem ruído
            qualities = Counter(_quality(f) for f in files if f.get("seasonNumber") == n)
            # contado pelo Jellyfin; nunca mais do que os episódios que estão no disco
            watched = min(len(seen.get((jf["Id"], n), ())), have) if jf_ok and jf else (0 if jf_ok else None)
            seasons.append({"season": n, "have": have, "total": st.get("totalEpisodeCount") or 0,
                            "size": st.get("sizeOnDisk") or 0, "watched": watched,
                            "quality": qualities.most_common(1)[0][0] if qualities else ""})
        st = s.get("statistics") or {}
        have = st.get("episodeFileCount") or 0
        n_seen = sum(x["watched"] for x in seasons) if jf_ok else None
        qualities = Counter(_quality(f) for f in files)
        out.append({
            "kind": "tv", "id": s["id"], **_names(s["title"], jf), "year": s.get("year"),
            "size": st.get("sizeOnDisk") or 0, "has_file": have > 0,
            "have": have, "total": sum(x["total"] for x in seasons if x["season"] > 0),
            "quality": qualities.most_common(1)[0][0] if qualities else "",
            "added": max((f.get("dateAdded") or "" for f in files), default="") or s.get("added") or "",
            "watched_episodes": n_seen,
            "watched": None if not jf_ok or not have else n_seen >= have,
            "jellyfin_id": jf["Id"] if jf else None, "seasons": seasons,
        })
    return out


class Library:
    def __init__(self, sonarr_url, sonarr_key, radarr_url, radarr_key, jf_url, jf_key):
        self.arr = {"tv": (sonarr_url, {"X-Api-Key": sonarr_key}),
                    "movie": (radarr_url, {"X-Api-Key": radarr_key})}
        self.jf = jf_url
        self.jf_h = {"Authorization": f'MediaBrowser Token="{jf_key}"'} if jf_key else None

    async def _arr(self, c, kind, path, **params):
        url, h = self.arr[kind]
        r = await c.get(f"{url}/api/v3/{path}", headers=h, params=params)
        r.raise_for_status()
        return r.json()

    async def _series(self, c):
        series = await self._arr(c, "tv", "series")
        ids = [s["id"] for s in series if (s.get("statistics") or {}).get("episodeFileCount")]
        files = await asyncio.gather(*(self._arr(c, "tv", "episodefile", seriesId=i) for i in ids))
        return series, dict(zip(ids, files))

    async def _jellyfin(self, c):
        """Filmes, séries e episódios com o estado "visto" do administrador (só há um utilizador)."""
        if not self.jf_h:
            raise RuntimeError("sem JELLYFIN_KEY")

        async def get(path, **params):
            r = await c.get(f"{self.jf}{path}", headers=self.jf_h, params=params)
            r.raise_for_status()
            return r.json()

        users = await get("/Users")
        user = next((u for u in users if u["Policy"]["IsAdministrator"]), users[0])["Id"]

        async def items(kind):
            return (await get(f"/Users/{user}/Items", Recursive="true", IncludeItemTypes=kind,
                              Fields="ProviderIds", IsMissing="false"))["Items"]

        return await asyncio.gather(items("Movie"), items("Series"), items("Episode"))

    async def listing(self):
        async with httpx.AsyncClient(timeout=20) as c:
            movies, series, jf, disks = await asyncio.gather(
                self._arr(c, "movie", "movie"), self._series(c), self._jellyfin(c),
                self._arr(c, "movie", "diskspace"), return_exceptions=True)
        errors = []
        for name, res in (("Radarr", movies), ("Sonarr", series), ("Jellyfin", jf)):
            if isinstance(res, Exception):
                print(f"Library {name} error: {res!r}")
                errors.append(name)
        jf_movies, jf_series, jf_episodes = (None,) * 3 if isinstance(jf, Exception) else jf
        items = []
        if not isinstance(movies, Exception):
            items += build_movies(movies, jf_movies)
        if not isinstance(series, Exception):
            items += build_series(*series, jf_series, jf_episodes)
        disk = None
        if not isinstance(disks, Exception) and disks:
            d = next((x for x in disks if x["path"] == "/data"), disks[0])
            disk = {"free": d["freeSpace"], "total": d["totalSpace"]}
        return {"items": items, "disk": disk, "errors": errors}

    async def _call(self, c, method, kind, path, **kw):
        url, h = self.arr[kind]
        r = await c.request(method, f"{url}/api/v3/{path}", headers=h, **kw)
        r.raise_for_status()
        return r

    async def delete(self, kind, id_):
        """Tira o título do Radarr/Sonarr e apaga os ficheiros. Definitivo (a reciclagem está desligada).
        Num título sem ficheiros só sai da lista: se houver algo na pasta que o Radarr/Sonarr não
        reconheceu, fica lá em vez de desaparecer sem ninguém saber."""
        what = "movie" if kind == "movie" else "series"
        async with httpx.AsyncClient(timeout=60) as c:
            item = await self._arr(c, kind, f"{what}/{id_}")
            has = item.get("hasFile") if kind == "movie" else (item.get("statistics") or {}).get("episodeFileCount")
            await self._call(c, "DELETE", kind, f"{what}/{id_}", params={"deleteFiles": "true" if has else "false"})
            print(f"Deleted {kind} {item.get('title')} (files: {bool(has)})")
            await self._refresh_jellyfin(c)

    async def delete_season(self, id_, season):
        """Apaga os ficheiros de uma temporada; a série continua na lista. Devolve quantos apagou."""
        async with httpx.AsyncClient(timeout=60) as c:
            files = await self._arr(c, "tv", "episodefile", seriesId=id_)
            ids = [f["id"] for f in files if f.get("seasonNumber") == season]
            if not ids:
                return 0
            # primeiro deixa de vigiar a temporada, senão o Sonarr podia voltar a descarregá-la
            series = await self._arr(c, "tv", f"series/{id_}")
            for s in series["seasons"]:
                if s["seasonNumber"] == season:
                    s["monitored"] = False
            await self._call(c, "PUT", "tv", f"series/{id_}", json=series)
            await self._call(c, "DELETE", "tv", "episodefile/bulk", json={"episodeFileIds": ids})
            print(f"Deleted {series.get('title')} season {season}: {len(ids)} files")
            await self._refresh_jellyfin(c)
        return len(ids)

    async def _refresh_jellyfin(self, c):
        """Para o título sair do Jellyfin. Se falhar, sai no próximo scan: o apagar já está feito."""
        if not self.jf_h:
            return
        try:
            await c.post(f"{self.jf}/Library/Refresh", headers=self.jf_h)
        except httpx.HTTPError as e:
            print(f"Jellyfin refresh error: {e!r}")

    async def poster(self, kind, id_):
        """Capa já reduzida que o Radarr/Sonarr guardam; None se não houver."""
        url, h = self.arr[kind]
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.get(f"{url}/api/v3/mediacover/{id_}/poster-500.jpg", headers=h)
        return r.content if r.status_code == 200 else None
