"""python -m unittest test_release_parser — casos tirados de releases reais."""
import unittest

from release_parser import looks_like_video, parse_release_path

DEXTER = "Dexter - Todas Temporada Completa 720p BDRip Bluray Dublado"


class SceneNames(unittest.TestCase):
    def test_sxxeyy(self):
        self.assertEqual(parse_release_path("President.Curtis.S01E05.1080p.WEB-DL.DUAL.5.1.mkv"), (1, [5]))

    def test_multi_episode(self):
        self.assertEqual(parse_release_path("Show.S02E01E02.720p.mkv"), (2, [1, 2]))
        self.assertEqual(parse_release_path("Show.S02E01-E02.720p.mkv"), (2, [1, 2]))

    def test_cross_format(self):
        self.assertEqual(parse_release_path("Show 3x07 Nome.mkv"), (3, [7]))

    def test_scene_wins_over_folder(self):
        self.assertEqual(parse_release_path("Season 9/Show.S02E03.mkv"), (2, [3]))


class BrTemporadaNames(unittest.TestCase):
    # Todo Mundo Odeia o Chris, releases BluDV e G1Filmes reais
    def test_t01e01(self):
        self.assertEqual(parse_release_path(
            "Todo.Mundo.Odeia.o.Chris.T01E01.WEB-DL.720p.Dublado - WWW.TORRRENTDOSFILMES.COM.mkv",
            "TMOC.S01.WEB-DL.720p.Dublado"), (1, [1]))

    def test_t01_dot_e01(self):
        self.assertEqual(parse_release_path(
            "1 Temporada/Todo.Mundo.Odeia.o.Chris.T01.E01.-.Todo.Mundo.Odeia.o.Episódio.Piloto.-.Dublado.avi"),
            (1, [1]))

    def test_t_multi_episode(self):
        self.assertEqual(parse_release_path("Show.T02E03E04.mkv"), (2, [3, 4]))

    def test_t_inside_word_is_not_season(self):
        # "Part1E2"/"Ant01E02" não podem virar temporada
        self.assertEqual(parse_release_path("Season 3/Ant01E02 - Nome.mkv"), (None, []))

    def test_saison(self):
        self.assertEqual(parse_release_path("Everybody Hate Chris - Saison 1 VFF/01.avi"), (1, [1]))


class ParenthesisEpisode(unittest.TestCase):
    # Um Maluco no Pedaço, releases Comando e "Todas as Temporadas" reais
    def test_temp01_torrent_and_trailing_number(self):
        self.assertEqual(parse_release_path(
            "Um.Maluco.No.Pedaco (1).mkv", "Um.Maluco.No.Pedaco.Temp01.NF.WEB-WWW.COMANDO4KFILMES.COM 480P"), (1, [1]))
        self.assertEqual(parse_release_path(
            "Um.Maluco.No.Pedaco (12).mkv", "Um.Maluco.No.Pedaco.Temp01.NF.WEB-WWW.COMANDO4KFILMES.COM 480P"), (1, [12]))

    def test_folder_and_1x_paren(self):
        self.assertEqual(parse_release_path(
            "Um Maluco no pedaço 1ª Temporada/Um maluco no pedaço 1x (1).avi",
            "Um Maluco no Pedaço - Todas as Temporadas - Dublado Pt-Br"), (1, [1]))

    def test_year_in_parens_is_not_episode(self):
        self.assertEqual(parse_release_path("Season 1/Filme (1990).mkv"), (None, []))

    def test_temporada_is_not_temp(self):
        self.assertEqual(parse_release_path("Show Temporada 3/(2).mkv"), (3, [2]))


class BrFolderNames(unittest.TestCase):
    def test_dexter_subfolder(self):
        self.assertEqual(
            parse_release_path("Dexter - 6ª Temporada Completa 720p/7 - Nebrasca.mkv", DEXTER), (6, [7]))

    def test_weird_spacing(self):
        self.assertEqual(
            parse_release_path("Dexter - 6ª Temporada Completa 720p/10  -Ricochet Rabbit.mkv", DEXTER), (6, [10]))

    def test_avi_and_1080p_folder(self):
        self.assertEqual(
            parse_release_path("Dexter - 8ª Temporada Completa 1080p/12 - Lembre-se dos Monstros - Final.mkv", DEXTER),
            (8, [12]))
        self.assertEqual(
            parse_release_path("Dexter - 4ª Temporada Completa 720p/3 - Cegado Pela Luz.avi", DEXTER), (4, [3]))

    def test_other_season_words(self):
        self.assertEqual(parse_release_path("Temporada 2/05 - Nome.mkv"), (2, [5]))
        self.assertEqual(parse_release_path("Season 3/E04 - Nome.mp4"), (3, [4]))
        self.assertEqual(parse_release_path("Show.S05.720p/01.mkv"), (5, [1]))

    def test_season_from_torrent_name(self):
        torrent = "Big Bang - A Teoria 2010 - 5ª Temporada Completa (720p) Acesse o ORIGINAL WWW.BLUDV.TV"
        self.assertEqual(parse_release_path("3 - Nome.mkv", torrent), (5, [3]))

    def test_year_is_not_a_season(self):
        self.assertEqual(parse_release_path("2010 Temporada/1 - Nome.mkv"), (None, []))


class Unrecognized(unittest.TestCase):
    def test_loose_file_in_multi_season_pack(self):
        # 4 episódios do Dexter estavam soltos na raiz: não dá para saber a temporada
        self.assertEqual(parse_release_path("2 - Era Uma Vez.mkv", DEXTER), (None, []))

    def test_resolution_is_not_an_episode(self):
        self.assertEqual(parse_release_path("Season 1/720p - Nome.mkv"), (None, []))
        self.assertEqual(parse_release_path("Season 1/1080p.mkv"), (None, []))

    def test_no_number(self):
        self.assertEqual(parse_release_path("Season 1/Nome.mkv"), (None, []))


class VideoDetection(unittest.TestCase):
    def test_extension_without_dot(self):
        self.assertTrue(looks_like_video("1 - Você émkv"))

    def test_junk(self):
        self.assertFalse(looks_like_video("www.BRSHARES.com.jpg", 50_000))
        self.assertFalse(looks_like_video("Mais Lançamentos.txt", 1_000))
        self.assertFalse(looks_like_video("Show.S01E01.sample.mkv"))


if __name__ == "__main__":
    unittest.main()
