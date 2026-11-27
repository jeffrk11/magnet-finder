"""Descobre (temporada, episódios) a partir do caminho de um ficheiro dentro de um torrent.

Ordem de tentativas:
1. Padrão de cena no nome do ficheiro: S06E07, S06E07E08, S06E07-E08,
   e a variante BR T06E07 / T06.E07.
2. Padrão 6x07 no nome do ficheiro.
3. Formato comum em releases BR, sem SxxEyy:
       "Dexter - 6ª Temporada Completa 720p/7 - Nebrasca.mkv"
   A temporada vem da pasta mais próxima que a indique (ou do nome do torrent)
   e o episódio do número no início do nome do ficheiro, ou entre parênteses
   no fim ("Um.Maluco.No.Pedaco (7).mkv").

Se não houver forma segura de saber, devolve (None, []) — quem chama trata isso
como "não reconhecido" em vez de adivinhar.
"""
import re

# S01E02 (cena) ou T01E02 / T01.E02 (BR: T de Temporada); aceita E02E03 / E02-E03
SCENE_RE = re.compile(r"(?<![A-Za-z0-9])[SsTt](\d{1,3})((?:[-_. ]?[Ee]\d{1,3})+)(?![0-9])")
CROSS_RE = re.compile(r"(?<!\d)(\d{1,2})x(\d{2,3})(?!\d)")

SEASON_RES = [
    re.compile(r"(?<!\d)(\d{1,2})\s*[ªºa°]?\s*temporada", re.I),   # 6ª Temporada
    re.compile(r"temporada\s*(\d{1,2})(?!\d)", re.I),               # Temporada 6
    re.compile(r"(?:season|saison)\s*(\d{1,2})(?!\d)", re.I),      # Season 6 / Saison 6
    re.compile(r"(?:^|[\s._\-\[(])S(\d{1,2})(?=$|[\s._\-\])])", re.I),  # Show.S06.720p
    re.compile(r"(?:^|[\s._\-\[(])Temp\.?\s*(\d{1,2})(?!\d)", re.I),      # Show.Temp01
]

# "Nome (7)" / "Nome 1x (7)" — número entre parênteses no fim (anos têm 4 dígitos, não contam)
TRAILING_EP_RE = re.compile(r"\((\d{1,3})\)\s*$")

# "7 - Nome", "07. Nome", "E07 - Nome", "Ep 7 Nome", "Episódio 7 - Nome"
LEADING_EP_RE = re.compile(
    r"^\s*(?:E|EP\.?|Epis[oó]dio)?\s*(\d{1,3})(?!\d)\s*(?:[-–._ ]|$)", re.I
)

VIDEO_EXTS = ("mkv", "mp4", "avi", "m4v", "ts", "wmv", "mov")


def _stem(filename: str) -> str:
    """Nome sem extensão; aceita extensão sem ponto ('Você émkv')."""
    low = filename.lower()
    for ext in VIDEO_EXTS + ("srt",):
        if low.endswith("." + ext):
            return filename[: -len(ext) - 1]
        if low.endswith(ext) and len(filename) > len(ext):
            return filename[: -len(ext)]
    return filename


def _season_from(text: str):
    for rx in SEASON_RES:
        m = rx.search(text)
        if m:
            return int(m.group(1))
    return None


def parse_episodes(name: str):
    """Só o padrão de cena (SxxEyy). Mantido para compatibilidade."""
    m = SCENE_RE.search(name)
    if not m:
        return None, []
    season = int(m.group(1))
    episodes = [int(e) for e in re.findall(r"[Ee](\d{1,3})", m.group(2))]
    return season, episodes


def parse_release_path(relative_path: str, torrent_name: str = ""):
    parts = [p for p in re.split(r"[\\/]", relative_path) if p]
    if not parts:
        return None, []
    filename = parts[-1]

    season, eps = parse_episodes(filename)
    if season is not None and eps:
        return season, eps

    m = CROSS_RE.search(filename)
    if m:
        return int(m.group(1)), [int(m.group(2))]

    stem = _stem(filename)
    m = LEADING_EP_RE.match(stem) or TRAILING_EP_RE.search(stem)
    if not m:
        return None, []
    episode = int(m.group(1))

    # pasta mais próxima primeiro; o nome do torrent é o último recurso
    for context in list(reversed(parts[:-1])) + [torrent_name]:
        season = _season_from(context)
        if season is not None:
            return season, [episode]
    return None, []


def has_video_ext(filename: str) -> bool:
    return filename.lower().endswith(tuple("." + e for e in VIDEO_EXTS))


def looks_like_video(filename: str, size: int = 0) -> bool:
    """Para achar ficheiros que o Sonarr/Radarr não veem (ex.: extensão sem ponto)."""
    low = filename.lower()
    if "sample" in low:
        return False
    if any(low.endswith(ext) for ext in VIDEO_EXTS):
        return True
    return size > 100 * 1024 * 1024
