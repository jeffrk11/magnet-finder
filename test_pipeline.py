"""python -m unittest test_pipeline — funil completo contra rdt-client/Sonarr/Radarr/Jellyfin falsos."""
import asyncio
import json
import os
import tempfile
import unittest

os.environ["STATE_FILE"] = os.path.join(tempfile.mkdtemp(), "requests.json")

import httpx  # noqa: E402

import pipeline as pl  # noqa: E402

REAL_CLIENT = httpx.AsyncClient
HASH = "abc123"
TORRENT = "Dexter - Todas Temporada Completa 720p BDRip Bluray Dublado"


class Fake:
    """Estado mínimo das APIs, o suficiente para o fluxo."""

    def __init__(self, files, kind="tv"):
        self.kind = kind
        self.progress = 0.5
        self.state = None  # None = derivado do progress
        self.files = files                         # relativos à pasta do torrent
        self.has_file = set()                      # episodeIds (tv) ou {"movie"}
        self.jf = set()                            # (s, e) ou {"movie"}
        self.commands = {}
        self.sent = []
        self.refreshes = 0
        self.cmd_status = "completed"
        self.deleted = []
        self.torrent_present = True

    def eps(self):
        return [{"id": s * 100 + e, "seasonNumber": s, "episodeNumber": e, "hasFile": s * 100 + e in self.has_file}
                for s in (1, 2) for e in range(1, 4)]

    def handler(self, req: httpx.Request):
        p, q = req.url.path, req.url.params
        if p == "/api/v2/torrents/delete":
            self.deleted.append(dict(httpx.QueryParams(req.content.decode())))
            self.torrent_present = False
            return httpx.Response(200)
        if p == "/api/v2/torrents/info":
            if not self.torrent_present:
                return httpx.Response(200, json=[])
            return httpx.Response(200, json=[{"hash": HASH, "name": TORRENT, "progress": self.progress,
                                              "state": self.state or ("pausedUP" if self.progress >= 1 else "downloading"),
                                              "content_path": f"/data/downloads/tv-sonarr/{TORRENT}/"}])
        if p == "/api/v2/torrents/files":
            return httpx.Response(200, json=[{"name": f"{TORRENT}/{f}", "size": 500_000_000} for f in self.files]
                                  + [{"name": f"{TORRENT}/www.BRSHARES.com.jpg", "size": 1000}])
        if p == "/api/v3/manualimport":
            assert q["folder"] == f"/data/downloads/tv-sonarr/{TORRENT}", q["folder"]
            visible = [f for f in self.files if f.endswith((".mkv", ".mp4", ".avi"))]
            moved = {f for f in visible if self.moved(f)}
            return httpx.Response(200, json=[{"path": f"{q['folder']}/{f}", "relativePath": f, "size": 1}
                                             for f in visible if f not in moved])
        if p == "/api/v3/episode":
            return httpx.Response(200, json=self.eps())
        if p == "/api/v3/command" and req.method == "POST":
            body = json.loads(req.content)
            cid = len(self.commands) + 1
            self.commands[cid] = body
            self.sent.append(body)
            for f in body["files"]:
                self.has_file.update(f.get("episodeIds", [])) if "episodeIds" in f else self.has_file.add("movie")
            return httpx.Response(201, json={"id": cid})
        if p.startswith("/api/v3/command/"):
            return httpx.Response(200, json={"status": self.cmd_status, "message": "Completed"})
        if p.startswith("/api/v3/movie/"):
            return httpx.Response(200, json={"hasFile": "movie" in self.has_file})
        if p == "/Library/Refresh":
            self.refreshes += 1
            return httpx.Response(204)
        if p == "/Items":
            t = q["IncludeItemTypes"]
            if t == "Series":
                return httpx.Response(200, json={"Items": [{"Id": "jf1", "ProviderIds": {"Tvdb": "79349"}}]})
            if t == "Episode":
                return httpx.Response(200, json={"Items": [{"ParentIndexNumber": s, "IndexNumber": e}
                                                           for s, e in self.jf]})
            if t == "Movie":
                return httpx.Response(200, json={"Items": [{"ProviderIds": {"Tmdb": "42"}}] if self.jf else []})
        return httpx.Response(404, json={"path": p})

    def moved(self, f):
        return False


def make(fake, jf_key="k"):
    p = pl.Pipeline("http://rdt", "http://sonarr", "s", "http://radarr", "r", "http://jf", jf_key)
    p.db.clear()
    pl.httpx.AsyncClient = lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(fake.handler))
    return p


def run(p, n=1):
    for _ in range(n):
        asyncio.run(p.tick())


class Base(unittest.TestCase):
    def tearDown(self):
        pl.httpx.AsyncClient = REAL_CLIENT


class TvFunnel(Base):
    def test_full_funnel_br_names(self):
        fake = Fake([
            "Dexter - 1ª Temporada Completa 720p/1 - Piloto.mp4",
            "Dexter - 1ª Temporada Completa 720p/2 - Crocodilo.mp4",
            "Dexter - 2ª Temporada Completa 720p/1 - Nome.avi",
            "3 - Solto na raiz.mkv",          # sem temporada: não reconhecido
            "1 - Você émkv",                  # invisível para o Sonarr
        ])
        p = make(fake)
        p.add(pl.new_request(HASH, "tv", 14, tmdb_id=1405, tvdb_id=79349, title="Dexter"))

        run(p)
        r = p.db[HASH]
        self.assertEqual((r["stage"], r["progress"]), ("downloading", 50.0))

        fake.progress = 1
        run(p)  # completa → importing → scan + ManualImport enviado
        self.assertEqual(r["stage"], "importing")
        self.assertEqual(r["expected"], 3)
        self.assertEqual(sorted(f["episodeIds"][0] for f in fake.sent[0]["files"]), [101, 102, 201])
        self.assertEqual(len(r["unrecognized"]), 2)
        self.assertTrue(any("não vê" in u for u in r["unrecognized"]))

        run(p)  # comando terminou → conta 3/3 → imported + refresh Jellyfin
        self.assertEqual((r["stage"], r["imported"]), ("imported", 3))
        self.assertEqual(fake.refreshes, 1)
        self.assertEqual(r["jellyfin"], 0)

        fake.jf = {(1, 1), (1, 2)}
        run(p)
        self.assertEqual((r["stage"], r["jellyfin"]), ("imported", 2))
        fake.jf.add((2, 1))
        run(p)
        self.assertEqual(r["stage"], "available")
        self.assertEqual(len(fake.sent), 1)
        # havia ficheiros por reconhecer: o download fica
        self.assertEqual(r["cleanup"], "kept")
        self.assertEqual(fake.deleted, [])

    def test_promo_and_already_imported_are_not_warnings(self):
        # Big Bang real: 24 eps já importados (fora da pasta) + vídeo promocional pequeno
        fake = Fake(["Season 1/1 - A.mkv", "BLUDV.TV.mp4", "S01E03.ja.importado.mkv"])
        fake.progress = 1
        sizes = {"Season 1/1 - A.mkv": 500_000_000, "BLUDV.TV.mp4": 53_000_000}
        orig = fake.handler

        def handler(req):
            resp = orig(req)
            if req.url.path == "/api/v3/manualimport":
                items = [i for i in resp.json() if i["relativePath"] in sizes]
                for i in items:
                    i["size"] = sizes[i["relativePath"]]
                return httpx.Response(200, json=items)
            return resp
        fake.handler = handler
        p = make(fake)
        p.add(pl.new_request(HASH, "tv", 14, tvdb_id=79349))
        run(p)
        self.assertEqual(p.db[HASH]["unrecognized"], [])

    def test_waits_for_local_copy_after_real_debrid(self):
        # visto ao vivo: progress=1 com state=downloading, pasta ainda inexistente
        fake = Fake(["Season 1/1 - A.mkv"])
        fake.progress, fake.state = 1, "downloading"
        p = make(fake)
        p.add(pl.new_request(HASH, "tv", 14, tvdb_id=79349))
        run(p, 3)
        self.assertEqual(p.db[HASH]["stage"], "downloading")
        self.assertEqual(fake.sent, [])
        fake.state = "pausedUP"
        run(p)
        self.assertEqual(p.db[HASH]["stage"], "importing")

    def test_nothing_recognized_fails_loudly(self):
        fake = Fake(["Nome sem numero.mkv", "Outro.mkv"])
        fake.progress = 1
        p = make(fake)
        p.add(pl.new_request(HASH, "tv", 14, tvdb_id=79349, title="X"))
        run(p)
        r = p.db[HASH]
        self.assertEqual(r["stage"], "failed")
        self.assertEqual(r["failed_step"], 1)
        self.assertIn("nenhum dos 2", r["error"])
        self.assertEqual(fake.sent, [])

        # retry recomeça do zero
        fake.files = ["Season 1/1 - Nome.mkv"]
        p.retry(HASH)
        run(p, 3)
        self.assertEqual(r["stage"], "available" if fake.jf else "imported")

    def test_command_still_running_waits(self):
        fake = Fake(["Season 1/1 - A.mkv"])
        fake.progress = 1
        fake.cmd_status = "started"
        p = make(fake)
        p.add(pl.new_request(HASH, "tv", 14, tvdb_id=79349))
        run(p, 4)
        self.assertEqual(p.db[HASH]["stage"], "importing")
        self.assertEqual(len(fake.sent), 1)  # não reenvia enquanto o Sonarr trabalha

    def test_no_arr_id(self):
        fake = Fake(["Season 1/1 - A.mkv"])
        fake.progress = 1
        p = make(fake)
        p.add(pl.new_request(HASH, "tv", None))
        run(p)
        self.assertEqual(p.db[HASH]["stage"], "failed")
        self.assertIn("sem id", p.db[HASH]["error"])

    def test_without_jellyfin_key_ends_at_import(self):
        fake = Fake(["Season 1/1 - A.mkv"])
        fake.progress = 1
        p = make(fake, jf_key="")
        p.add(pl.new_request(HASH, "tv", 14, tvdb_id=79349))
        run(p, 2)
        self.assertEqual(p.db[HASH]["stage"], "available")
        self.assertIsNone(p.db[HASH]["jellyfin"])

    def test_legacy_state_format(self):
        r = pl._normalize(HASH, {"type": "movie", "id": 7})
        self.assertEqual((r["arr_id"], r["stage"], r["type"]), (7, "downloading", "movie"))


class Cleanup(Base):
    def _done(self, **fake_kw):
        fake = Fake(["Season 1/1 - A.mkv"])
        fake.progress = 1
        fake.jf = {(1, 1)}
        for k, v in fake_kw.items():
            setattr(fake, k, v)
        p = make(fake)
        p.add(pl.new_request(HASH, "tv", 14, tvdb_id=79349))
        return fake, p

    def test_cleans_when_everything_recognized(self):
        fake, p = self._done()
        run(p, 3)
        r = p.db[HASH]
        self.assertEqual((r["stage"], r["cleanup"]), ("available", "done"))
        self.assertEqual(fake.deleted, [{"hashes": HASH, "deleteFiles": "true"}])

    def test_no_delete_when_arr_already_removed_it(self):
        fake, p = self._done()
        run(p)  # ManualImport enviado
        fake.torrent_present = False  # o Sonarr importa e faz Remove Completed
        run(p, 2)
        self.assertEqual(p.db[HASH]["cleanup"], "done")
        self.assertEqual(fake.deleted, [])

    def test_manual_clean(self):
        fake = Fake(["Season 1/1 - A.mkv", "solto.mkv"])
        fake.progress = 1
        fake.jf = {(1, 1)}
        p = make(fake)
        p.add(pl.new_request(HASH, "tv", 14, tvdb_id=79349))
        run(p, 3)
        r = p.db[HASH]
        self.assertEqual(r["cleanup"], "kept")

        async def clean():
            async with pl.httpx.AsyncClient() as c:
                return await p.clean(c, r)
        self.assertTrue(asyncio.run(clean()))
        self.assertEqual((r["cleanup"], len(fake.deleted)), ("done", 1))


class MovieFunnel(Base):
    def test_movie_picks_largest_file(self):
        fake = Fake(["Filme.2024.1080p.mkv", "Extras/making.of.mkv"], kind="movie")
        fake.progress = 1
        sizes = {"Filme.2024.1080p.mkv": 9, "Extras/making.of.mkv": 1}
        orig = fake.handler

        def handler(req):
            resp = orig(req)
            if req.url.path == "/api/v3/manualimport":
                items = resp.json()
                for i in items:
                    i["size"] = sizes[i["relativePath"]]
                return httpx.Response(200, json=items)
            return resp
        fake.handler = handler
        p = make(fake)
        p.add(pl.new_request(HASH, "movie", 7, tmdb_id=42, title="Filme"))
        run(p, 2)
        r = p.db[HASH]
        self.assertEqual(r["stage"], "imported")
        self.assertEqual(len(fake.sent[0]["files"]), 1)
        self.assertTrue(fake.sent[0]["files"][0]["path"].endswith("Filme.2024.1080p.mkv"))
        self.assertEqual(fake.sent[0]["files"][0]["movieId"], 7)
        fake.jf = {"movie"}
        run(p)
        self.assertEqual(r["stage"], "available")


if __name__ == "__main__":
    unittest.main()
