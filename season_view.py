"""Junta os streams de todos os episódios de uma temporada numa só resposta.

O Torrentio devolve, para cada episódio, tanto os torrents só desse episódio como os
packs que o contêm. Um infoHash que aparece em vários episódios é um pack: vai para uma
lista à parte (com os episódios que cobre), senão os mesmos packs ocupavam as poucas
vagas de todos os episódios.
"""

PER_EPISODE = 5
MAX_PACKS = 5
PT_FLAGS = ("🇵🇹", "🇧🇷")


def rank(stream, br_keywords, providers):
    """0 = português de facto, 1 = passa no filtro BR (ex.: 'dual' genérico), 2 = resto."""
    text = (stream.get("title", "") + stream.get("name", "")).lower()
    if not any(kw in text for kw in br_keywords):
        return 2
    pt = any(f in text for f in PT_FLAGS) or any(p in text for p in providers) or "portugu" in text
    return 0 if pt else 1


def _item(stream, r):
    return {"infoHash": stream["infoHash"].lower(), "name": stream.get("name", ""),
            "title": stream.get("title", ""), "br": r < 2}


def _top(items, limit):
    """Os `limit` primeiros. Com os BR à frente, servem também para o filtro "só BR"."""
    return [item for _, item in sorted(items, key=lambda x: x[0])[:limit]]


def build_season(by_episode, br_keywords, providers):
    """by_episode: {episódio: [streams] ou None se a busca falhou}."""
    covers = {}
    for ep, streams in by_episode.items():
        for s in streams or []:
            if s.get("infoHash"):
                covers.setdefault(s["infoHash"].lower(), set()).add(ep)

    packs, episodes = {}, []
    for ep, streams in sorted(by_episode.items()):
        singles, seen = [], set()
        for s in streams or []:
            h = (s.get("infoHash") or "").lower()
            if not h or h in seen:
                continue
            seen.add(h)
            r = rank(s, br_keywords, providers)
            if len(covers[h]) == 1:
                singles.append((r, _item(s, r)))
            elif h not in packs:
                packs[h] = ((r, -len(covers[h])), {**_item(s, r), "episodes": sorted(covers[h])})
        episodes.append({"episode": ep, "failed": streams is None,
                         "torrents": _top(singles, PER_EPISODE)})
    return {"packs": _top(packs.values(), MAX_PACKS), "episodes": episodes}
