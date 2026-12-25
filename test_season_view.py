import unittest

from season_view import build_season

PROV = ["comando", "bludv"]
KW = PROV + ["dual", "portugu", "legendad"]


def s(h, title="x"):
    return {"infoHash": h, "title": title, "name": "Torrentio"}


def build(by_ep):
    return build_season(by_ep, KW, PROV)


class SeasonView(unittest.TestCase):
    def test_pack_sai_dos_episodios(self):
        r = build({1: [s("PACK"), s("a")], 2: [s("pack"), s("b")], 3: [s("c")]})
        self.assertEqual([(p["infoHash"], p["episodes"]) for p in r["packs"]], [("pack", [1, 2])])
        self.assertEqual([[t["infoHash"] for t in e["torrents"]] for e in r["episodes"]],
                         [["a"], ["b"], ["c"]])

    def test_cinco_por_episodio_com_br_a_frente(self):
        streams = [s(f"n{i}") for i in range(9)] + [s("dual", "Dual Lat"), s("pt", "Dual 🇵🇹")]
        top = build({1: streams})["episodes"][0]["torrents"]
        self.assertEqual([t["infoHash"] for t in top], ["pt", "dual", "n0", "n1", "n2"])
        self.assertEqual([t["br"] for t in top], [True, True, False, False, False])

    def test_falha_diferente_de_vazio(self):
        r = build({1: None, 2: []})
        self.assertEqual([e["failed"] for e in r["episodes"]], [True, False])

    def test_repetidos_e_sem_hash(self):
        r = build({1: [s("a"), s("A"), {"title": "sem hash"}]})
        self.assertEqual(len(r["episodes"][0]["torrents"]), 1)

    def test_packs_mais_completos_primeiro(self):
        r = build({1: [s("p2"), s("p3")], 2: [s("p2"), s("p3")], 3: [s("p3")]})
        self.assertEqual([p["infoHash"] for p in r["packs"]], ["p3", "p2"])


if __name__ == "__main__":
    unittest.main()
