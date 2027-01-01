"""Funil de cada pedido: Real-Debrid → Sonarr/Radarr → Jellyfin.

Cada pedido (chave = infoHash) passa por etapas:
  downloading → importing → imported → available
e pode parar em failed com o motivo em `error`. Nada sai da lista em silêncio:
pedidos disponíveis somem passados KEEP_AVAILABLE_DAYS, os falhados ficam até
serem removidos ou tentados de novo pela página /status.

"Importado" é verificado de facto (episódios com ficheiro no Sonarr, filme com
ficheiro no Radarr), não basta o ManualImport ter sido enviado.
"""
import asyncio
import os
import time

import httpx

import store
from release_parser import has_video_ext, looks_like_video, parse_release_path

ACTIVE = ("downloading", "importing", "imported")
MAX_IMPORT_ATTEMPTS = 3
KEEP_AVAILABLE_DAYS = 7
RD_GRACE_S = 600            # tempo para o torrent aparecer no rdt-client
JF_REFRESH_EVERY_S = 900    # repetir o pedido de scan ao Jellyfin
JF_GIVE_UP_S = 24 * 3600    # importado mas fora do Jellyfin há mais que isto → falhou
POLL_S = 30

# Caminho dos downloads como o rdt-client os reporta e como o Sonarr/Radarr os veem.
# Com ./media montado como /data nos três são iguais (moves = rename/hardlink);
# só divergem num layout com binds separados (ex.: ARR_DOWNLOAD_ROOT=/downloads).
RDT_DOWNLOAD_ROOT = os.getenv("RDT_DOWNLOAD_ROOT", "/data/downloads")
ARR_DOWNLOAD_ROOT = os.getenv("ARR_DOWNLOAD_ROOT", "/data/downloads")

DEFAULT_QUALITY = {"quality": {"id": 1}, "revision": {"version": 1}}


# Estados (formato qBittorrent) em que o rdt-client ainda está a trazer ficheiros para o disco.
# Atenção: progress=1 só quer dizer que o Real-Debrid acabou; a cópia local vem depois.
STILL_LOCAL = {"downloading", "metaDL", "allocating", "moving", "checkingResumeData", "missingFiles"}


def rdt_finished(t) -> bool:
    state = t.get("state", "")
    return t.get("progress", 0) >= 1 and not (state in STILL_LOCAL or state.endswith("DL"))


def _basename(path: str) -> str:
    return path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


def _drop_promos(unrecognized, recognized_sizes):
    """Tira vídeos promocionais do pack (ex.: 'BLUDV.TV.mp4', 53 MB entre episódios de 500 MB).

    Só quando há episódios reconhecidos para comparar; senão lista tudo.
    """
    if not recognized_sizes:
        return [rel for rel, _ in unrecognized]
    median = sorted(recognized_sizes)[len(recognized_sizes) // 2]
    return [rel for rel, size in unrecognized if size >= 0.2 * median]


def new_request(hash_, type_, arr_id, tmdb_id=None, tvdb_id=None, title=""):
    t = time.time()
    return {
        "hash": hash_, "type": type_, "arr_id": arr_id,
        "tmdb_id": tmdb_id, "tvdb_id": tvdb_id, "title": title or "",
        "stage": "downloading", "created": t, "updated": t,
        "progress": 0, "rd_state": "", "torrent_name": "", "content_path": "",
        "attempts": 0, "command_id": None, "import_msg": "",
        "targets": [], "target_se": [], "expected": 0, "imported": 0,
        "jellyfin": None, "imported_at": None, "jf_refresh_at": 0,
        "unrecognized": [], "error": None, "failed_step": None,
        "cleanup": None,  # None | "done" | "kept" | "error"
    }


def _normalize(hash_, r):
    """Aceita o formato antigo {"type", "id"} da fila em memória."""
    base = new_request(hash_, r.get("type", "tv"), r.get("arr_id", r.get("id")))
    base.update({k: v for k, v in r.items() if k != "id"})
    return base


class Pipeline:
    def __init__(self, rdt_url, sonarr_url, sonarr_key, radarr_url, radarr_key, jf_url="", jf_key=""):
        self.rdt = rdt_url
        self.arr = {
            "tv": (sonarr_url, {"X-Api-Key": sonarr_key}),
            "movie": (radarr_url, {"X-Api-Key": radarr_key}),
        }
        self.jf = jf_url
        self.jf_h = {"Authorization": f'MediaBrowser Token="{jf_key}"'} if jf_key else None
        self.db = {h: _normalize(h, r) for h, r in store.load().items()}

    # ---------- estado ----------

    def save(self):
        store.save(self.db)

    def add(self, r):
        self.db[r["hash"]] = r
        self.save()

    def remove(self, hash_):
        if self.db.pop(hash_, None) is not None:
            self.save()
            return True
        return False

    def retry(self, hash_):
        r = self.db.get(hash_)
        if not r:
            return False
        # volta a confirmar o download e repete o import do zero
        r.update(stage="downloading", attempts=0, command_id=None, error=None,
                 import_msg="", unrecognized=[], failed_step=None, updated=time.time())
        self.save()
        return True

    def _set(self, r, **kw):
        r.update(kw)
        r["updated"] = time.time()

    def _fail(self, r, msg):
        print(f"FAILED {r['type']} {r['title'] or r['torrent_name']}: {msg}")
        step = ACTIVE.index(r["stage"]) if r["stage"] in ACTIVE else 0
        self._set(r, stage="failed", failed_step=step, error=msg, command_id=None)

    def _prune(self):
        limit = time.time() - KEEP_AVAILABLE_DAYS * 86400
        old = [h for h, r in self.db.items() if r["stage"] == "available" and r["updated"] < limit]
        for h in old:
            del self.db[h]

    def listing(self):
        return sorted(self.db.values(), key=lambda r: r["created"], reverse=True)

    # ---------- loop ----------

    async def run(self):
        while True:
            await asyncio.sleep(POLL_S)
            try:
                await self.tick()
            except Exception as e:
                print(f"Poll error: {e!r}")

    async def tick(self):
        self._prune()
        active = [r for r in self.db.values() if r["stage"] in ACTIVE]
        if not active:
            return
        async with httpx.AsyncClient(timeout=30) as c:
            torrents = await self.rdt_torrents(c)
            for r in active:
                try:
                    await self.step(c, r, torrents)
                except Exception as e:
                    print(f"Step error {r['hash']}: {e!r}")
                    self._set(r, import_msg=f"erro temporário: {e!r}")
        self.save()

    async def rdt_torrents(self, c):
        resp = await c.get(f"{self.rdt}/api/v2/torrents/info")
        resp.raise_for_status()
        return {(t.get("hash") or "").lower(): t for t in resp.json()}

    async def step(self, c, r, torrents):
        t = torrents.get(r["hash"])
        if r["stage"] == "downloading":
            if not t:
                if time.time() - r["created"] > RD_GRACE_S:
                    self._fail(r, "o torrent não aparece no rdt-client")
                return
            self._set(r, progress=round(t.get("progress", 0) * 100, 1), rd_state=t.get("state", ""),
                      torrent_name=t.get("name", ""), content_path=t.get("content_path", ""))
            if not rdt_finished(t):
                return
            if not r["arr_id"]:
                self._fail(r, "baixado, mas sem id no Sonarr/Radarr — importar à mão")
                return
            self._set(r, stage="importing")

        if r["stage"] == "importing":
            if r["type"] == "tv":
                await self.import_tv(c, r, t)
            else:
                await self.import_movie(c, r, t)

        if r["stage"] == "imported":
            await self.check_jellyfin(c, r)

    def busy(self, type_, arr_id):
        """Há um pedido deste título ainda a descarregar ou a importar?"""
        return any(r["type"] == type_ and r["arr_id"] == arr_id and r["stage"] in ACTIVE for r in self.db.values())

    # ---------- Sonarr / Radarr ----------

    def _folder(self, r, t):
        cp = (t or {}).get("content_path") or r.get("content_path") or ""
        if cp:
            cp = cp.rstrip("/")
            if cp.startswith(RDT_DOWNLOAD_ROOT):
                cp = ARR_DOWNLOAD_ROOT + cp[len(RDT_DOWNLOAD_ROOT):]
            return cp
        cat = "tv-sonarr" if r["type"] == "tv" else "movies-radarr"
        return f"{ARR_DOWNLOAD_ROOT}/{cat}/{r['torrent_name']}".rstrip("/")

    async def _command_running(self, c, r):
        """True se o ManualImport anterior ainda corre. Quando acaba, limpa command_id."""
        if not r["command_id"]:
            return False
        url, h = self.arr[r["type"]]
        cmd = (await c.get(f"{url}/api/v3/command/{r['command_id']}", headers=h)).json()
        status = cmd.get("status", "")
        if status in ("queued", "started"):
            self._set(r, import_msg=cmd.get("message") or status)
            return True
        self._set(r, command_id=None, import_msg=cmd.get("message") or status)
        return False

    async def _scan(self, c, r, t):
        url, h = self.arr[r["type"]]
        params = {"folder": self._folder(r, t)}
        if r["type"] == "tv":
            params["filterExistingFiles"] = "true"
        resp = await c.get(f"{url}/api/v3/manualimport", headers=h, params=params)
        if resp.status_code != 200:
            raise RuntimeError(f"scan {resp.status_code}: {resp.text[:200]}")
        return [i for i in resp.json() if i.get("path")]

    async def _invisible_files(self, c, hash_, seen):
        """Vídeos que o Sonarr/Radarr não conseguem ver: sem extensão de vídeo (ex.: 'Você émkv').

        Um .mkv/.mp4 em falta no scan não conta: ou já foi importado (saiu da pasta) ou o
        filterExistingFiles escondeu-o — avisar disso seria falso positivo.
        """
        try:
            resp = await c.get(f"{self.rdt}/api/v2/torrents/files", params={"hash": hash_})
            files = resp.json() if resp.status_code == 200 else []
        except (httpx.HTTPError, ValueError):
            return []
        out = []
        for f in files:
            name = _basename(f.get("name", ""))
            if name not in seen and not has_video_ext(name) and looks_like_video(name, f.get("size", 0)):
                out.append(f"{name} (o Sonarr/Radarr não vê este ficheiro)")
        return out

    async def _send_import(self, c, r, files):
        url, h = self.arr[r["type"]]
        resp = await c.post(f"{url}/api/v3/command", headers=h,
                            json={"name": "ManualImport", "importMode": "auto", "files": files})
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"ManualImport {resp.status_code}: {resp.text[:200]}")
        self._set(r, command_id=resp.json().get("id"), import_msg="enviado", error=None)

    def _file_fields(self, r, item):
        return {
            "path": item["path"],
            "quality": item.get("quality", DEFAULT_QUALITY),
            "languages": item.get("languages", [{"id": 1}]),
            "releaseGroup": item.get("releaseGroup", ""),
            "downloadId": r["hash"].upper(),
            "shouldOverrideExistingFiles": False,
        }

    async def _sonarr_episodes(self, c, series_id):
        url, h = self.arr["tv"]
        resp = await c.get(f"{url}/api/v3/episode", headers=h, params={"seriesId": series_id})
        resp.raise_for_status()
        return resp.json()

    async def import_tv(self, c, r, t):
        if await self._command_running(c, r):
            return
        sid = r["arr_id"]
        episodes = await self._sonarr_episodes(c, sid)

        if r["attempts"]:  # já houve um import: ver o que entrou de facto
            have = {e["id"] for e in episodes if e.get("hasFile")}
            self._set(r, imported=sum(1 for i in r["targets"] if i in have))
            if r["expected"] and r["imported"] >= r["expected"]:
                await self._mark_imported(c, r)
                return
            if r["attempts"] >= MAX_IMPORT_ATTEMPTS:
                self._fail(r, f"o Sonarr importou {r['imported']}/{r['expected']} episódios"
                              f" ({r['import_msg'] or 'sem mensagem'})")
                return

        items = await self._scan(c, r, t)
        by_se = {(e["seasonNumber"], e["episodeNumber"]): e["id"] for e in episodes}
        targets, target_se = set(r["targets"]), {tuple(x) for x in r["target_se"]}
        to_import, unrecognized, seen = [], [], set()
        sizes = {}

        for item in items:
            rel = item.get("relativePath") or item.get("name") or ""
            seen.add(_basename(rel))
            if "sample" in rel.lower():
                continue
            season, nums = parse_release_path(rel, r["torrent_name"])
            se = [(season, n) for n in nums if (season, n) in by_se] if season is not None else []
            if not se and (item.get("series") or {}).get("id") == sid and item.get("episodes"):
                # o nosso parser não soube, mas o Sonarr sim
                se = [(e["seasonNumber"], e["episodeNumber"]) for e in item["episodes"]]
            if not se:
                unrecognized.append((rel, item.get("size", 0)))
                continue
            sizes[rel] = item.get("size", 0)
            ids = [by_se[x] for x in se if x in by_se]
            to_import.append({**self._file_fields(r, item), "seriesId": sid, "episodeIds": ids})
            targets.update(ids)
            target_se.update(se)

        unrecognized = _drop_promos(unrecognized, list(sizes.values()))
        first = r["attempts"] == 0
        if first:
            unrecognized += await self._invisible_files(c, r["hash"], seen)
            self._set(r, unrecognized=unrecognized)
        self._set(r, attempts=r["attempts"] + 1, targets=sorted(targets),
                  target_se=[list(x) for x in sorted(target_se)], expected=len(targets))

        if to_import:
            await self._send_import(c, r, to_import)
        elif first:
            self._fail(r, f"nenhum dos {len(items)} ficheiros foi reconhecido como episódio")
        # sem nada novo para importar numa repetição: o próximo tick reconta e decide

    async def _radarr_has_file(self, c, movie_id):
        url, h = self.arr["movie"]
        resp = await c.get(f"{url}/api/v3/movie/{movie_id}", headers=h)
        return resp.status_code == 200 and bool(resp.json().get("hasFile"))

    async def import_movie(self, c, r, t):
        if await self._command_running(c, r):
            return
        mid = r["arr_id"]
        if r["attempts"]:
            if await self._radarr_has_file(c, mid):
                self._set(r, imported=1)
                await self._mark_imported(c, r)
                return
            if r["attempts"] >= MAX_IMPORT_ATTEMPTS:
                self._fail(r, f"o Radarr não importou o filme ({r['import_msg'] or 'sem mensagem'})")
                return

        items = [i for i in await self._scan(c, r, t) if "sample" not in i["path"].lower()]
        first = r["attempts"] == 0
        self._set(r, attempts=r["attempts"] + 1, expected=1)
        if first:
            seen = {_basename(i.get("relativePath") or i["path"]) for i in items}
            self._set(r, unrecognized=await self._invisible_files(c, r["hash"], seen))
        if not items:
            if first:
                self._fail(r, f"nenhum ficheiro de vídeo em {self._folder(r, t)}")
            return
        main = max(items, key=lambda i: i.get("size", 0))  # o filme, não extras
        await self._send_import(c, r, [{**self._file_fields(r, main), "movieId": mid}])

    async def _mark_imported(self, c, r):
        self._set(r, stage="imported", imported_at=time.time(), error=None, command_id=None)
        print(f"Imported {r['type']} {r['title'] or r['torrent_name']}: {r['imported']}/{r['expected']}")
        await self._jellyfin_refresh(c, r)

    # ---------- Jellyfin ----------

    async def _jellyfin_refresh(self, c, r):
        if not self.jf_h:
            return
        r["jf_refresh_at"] = time.time()
        try:
            await c.post(f"{self.jf}/Library/Refresh", headers=self.jf_h)
        except httpx.HTTPError as e:
            print(f"Jellyfin refresh error: {e!r}")

    async def _jf_items(self, c, **params):
        resp = await c.get(f"{self.jf}/Items", headers=self.jf_h, params={"Recursive": "true", **params})
        resp.raise_for_status()
        return resp.json().get("Items", [])

    async def jellyfin_count(self, c, r):
        if r["type"] == "movie":
            movies = await self._jf_items(c, IncludeItemTypes="Movie", Fields="ProviderIds")
            return int(any((m.get("ProviderIds") or {}).get("Tmdb") == str(r["tmdb_id"]) for m in movies))

        def same_show(s):
            ids = s.get("ProviderIds") or {}
            return (r["tvdb_id"] and ids.get("Tvdb") == str(r["tvdb_id"])) or \
                   (r["tmdb_id"] and ids.get("Tmdb") == str(r["tmdb_id"]))

        shows = [s for s in await self._jf_items(c, IncludeItemTypes="Series", Fields="ProviderIds") if same_show(s)]
        have = set()
        for show in shows:
            for e in await self._jf_items(c, IncludeItemTypes="Episode", ParentId=show["Id"], IsMissing="false"):
                if e.get("IndexNumber") is None:
                    continue
                last = e.get("IndexNumberEnd") or e["IndexNumber"]
                have.update((e.get("ParentIndexNumber"), n) for n in range(e["IndexNumber"], last + 1))
        return sum(1 for s, n in r["target_se"] if (s, n) in have)

    async def check_jellyfin(self, c, r):
        if not self.jf_h:
            self._set(r, jellyfin=None)  # sem chave: o funil acaba no import
            await self._mark_available(c, r)
            return
        n = await self.jellyfin_count(c, r)
        r["jellyfin"] = n
        if n >= r["expected"]:
            print(f"Available in Jellyfin: {r['title'] or r['torrent_name']}")
            await self._mark_available(c, r)
        elif time.time() - (r["imported_at"] or 0) > JF_GIVE_UP_S:
            self._fail(r, f"importado, mas só {n}/{r['expected']} apareceram no Jellyfin em 24h")
        elif time.time() - r["jf_refresh_at"] > JF_REFRESH_EVERY_S:
            await self._jellyfin_refresh(c, r)

    # ---------- limpeza do download ----------

    async def _mark_available(self, c, r):
        self._set(r, stage="available")
        if r["unrecognized"]:
            # ainda há ficheiros por tratar à mão: não apagar o download
            self._set(r, cleanup="kept")
            return
        await self.clean(c, r)

    async def clean(self, c, r):
        """Apaga torrent + ficheiros no rdt-client. Normalmente o Sonarr/Radarr já o fizeram
        (Remove Completed); isto é a rede de segurança."""
        try:
            info = await self.rdt_torrents(c)
            if r["hash"] in info:
                await delete_torrent(c, self.rdt, r["hash"])
                print(f"Cleaned download {r['torrent_name']}")
            self._set(r, cleanup="done")
            return True
        except httpx.HTTPError as e:
            print(f"Cleanup error {r['hash']}: {e!r}")
            self._set(r, cleanup="error")
            return False


async def delete_torrent(c, rdt_url, hash_):
    # o rdt-client demora a responder a deletes (>5s observado)
    resp = await c.post(f"{rdt_url}/api/v2/torrents/delete",
                        data={"hashes": hash_, "deleteFiles": "true"}, timeout=120)
    resp.raise_for_status()
