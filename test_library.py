"""python -m unittest test_library — cruzamento Radarr/Sonarr/Jellyfin com respostas falsas."""
import asyncio
import unittest
from unittest import mock

import httpx

import library as lib

Q = {"quality": {"quality": {"name": "WEBDL-1080p"}}}
MOVIES = [
    {"id": 1, "title": "Cars 3", "year": 2017, "tmdbId": 10, "hasFile": True, "sizeOnDisk": 5,
     "added": "2026-01-01", "movieFile": {**Q, "dateAdded": "2026-02-02", "relativePath": "c.mkv", "languages": []}},
    {"id": 2, "title": "Sem nada", "tmdbId": 11, "hasFile": False, "sizeOnDisk": 0, "added": "2026-01-01"},
]
JF_MOVIES = [{"Id": "j1", "Name": "Carros 3", "ProviderIds": {"Tmdb": "10"}, "UserData": {"Played": True}}]


def season(n, have, total, size=0):
    return {"seasonNumber": n, "statistics": {"episodeFileCount": have, "totalEpisodeCount": total, "sizeOnDisk": size}}


SERIES = [{"id": 7, "title": "Dexter", "tvdbId": 70, "tmdbId": 71, "added": "2026-01-01",
           "seasons": [season(0, 0, 6), season(1, 3, 12, 30), season(2, 0, 12)],
           "statistics": {"episodeFileCount": 3, "sizeOnDisk": 30}}]
FILES = {7: [{**Q, "seasonNumber": 1, "dateAdded": "2026-03-03"}]}
JF_SERIES = [{"Id": "s1", "Name": "Dexter", "ProviderIds": {"Tvdb": "70"}}]


def episode(n, played, end=None):
    return {"SeriesId": "s1", "ParentIndexNumber": 1, "IndexNumber": n, "IndexNumberEnd": end, "UserData": {"Played": played}}


class Movies(unittest.TestCase):
    def test_cruza_com_o_jellyfin(self):
        cars, none = lib.build_movies(MOVIES, JF_MOVIES)
        self.assertEqual((cars["title"], cars["original"]), ("Carros 3", "Cars 3"))
        self.assertEqual((cars["watched"], cars["jellyfin_id"], cars["added"]), (True, "j1", "2026-02-02"))
        self.assertFalse(none["has_file"])
        self.assertIsNone(none["watched"])  # sem ficheiro não entra em "não vistos"

    def test_sem_jellyfin_nao_diz_que_nao_foi_visto(self):
        self.assertIsNone(lib.build_movies(MOVIES, None)[0]["watched"])


class Series(unittest.TestCase):
    def build(self, eps):
        return lib.build_series(SERIES, FILES, JF_SERIES, eps)[0]

    def test_temporadas_e_totais(self):
        s = self.build([episode(1, True), episode(2, False)])
        self.assertEqual([x["season"] for x in s["seasons"]], [1, 2])  # especiais vazios de fora
        self.assertEqual((s["have"], s["total"], s["watched_episodes"], s["watched"]), (3, 24, 1, False))
        self.assertEqual(s["seasons"][0]["quality"], "WEBDL-1080p")

    def test_ficheiro_com_varios_episodios(self):
        s = self.build([episode(1, True, end=2), episode(3, True)])
        self.assertEqual(s["watched_episodes"], 3)
        self.assertTrue(s["watched"])

    def test_sem_jellyfin(self):
        s = lib.build_series(SERIES, FILES, None, None)[0]
        self.assertIsNone(s["watched"])
        self.assertIsNone(s["watched_episodes"])


class Listing(unittest.TestCase):
    def test_uma_fonte_em_baixo_nao_leva_as_outras(self):
        def handler(req):
            if req.url.host == "radarr":
                if req.url.path.endswith("diskspace"):
                    return httpx.Response(200, json=[{"path": "/data", "freeSpace": 1, "totalSpace": 2}])
                return httpx.Response(200, json=MOVIES)
            return httpx.Response(500)

        real = httpx.AsyncClient
        with mock.patch.object(lib.httpx, "AsyncClient", lambda **k: real(transport=httpx.MockTransport(handler))):
            r = asyncio.run(lib.Library("http://sonarr", "", "http://radarr", "", "http://jf", "k").listing())
        self.assertEqual(r["errors"], ["Sonarr", "Jellyfin"])
        self.assertEqual(len(r["items"]), 2)
        self.assertEqual(r["disk"], {"free": 1, "total": 2})


if __name__ == "__main__":
    unittest.main()
