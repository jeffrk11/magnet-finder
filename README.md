# Magnet Finder + Stremito Stack

App de busca de filmes/séries (TMDB + Torrentio) que envia magnets para o Real-Debrid e importa os downloads concluídos direto no Radarr/Sonarr. Este repositório também versiona o `docker-compose.yml` da stack **stremito**, onde o Magnet Finder roda junto com o resto da automação de mídia.

## Fluxo

```
busca (TMDB) → streams (Torrentio) → magnet → rdt-client (Real-Debrid)
                                                     │
                                        poll_and_import (a cada 30s)
                                                     │
                                     manual-import no Radarr/Sonarr
                                                     │
                                              biblioteca → Jellyfin
```

O filtro de releases prioriza torrents BR/dual/legendado (`BR_PROVIDERS`) antes de listar o resto.

## Serviços da stack (`docker-compose.yml`)

| Serviço | Container | Porta | Papel |
|---|---|---|---|
| Magnet Finder | `magnet-finder` | 8888 | App deste repo — busca e dispara downloads |
| rdt-client | `rdt-client` | 6500 | Cliente Real-Debrid, baixa os magnets |
| Sonarr | `sonarr` | 8989 | Gestão de séries |
| Radarr | `radarr` | 7878 | Gestão de filmes |
| Prowlarr | `prowlarr` | 9696 | Gestor de indexers (não usado diretamente pelo Magnet Finder, que consulta o Torrentio) |
| Flaresolverr | `flaresolverr` | 8191 | Bypass de Cloudflare para indexers |
| Torrent Indexer | `torrent-indexer` (+ `torrent-indexer-redis`) | 7006 | Indexer extra próprio |
| Jellyfin | `jellyfin` | 8096 | Servidor de mídia |
| Jellyseerr | `jellyseerr` | 5055 | UI de pedidos de mídia |

Os volumes de mídia (`./media/{tv,movies,downloads}`) são compartilhados entre Sonarr/Radarr/Jellyfin — é assim que o `poll_and_import` do Magnet Finder entrega os downloads prontos do rdt-client para o import manual do Radarr/Sonarr.

## Rodando

### Stack completa (`docker-compose.yml`)

Requer um `.env` na raiz com:

```
PUID=1000
PGID=1000
TZ=Europe/Lisbon
```

```bash
docker compose up -d
```

### Só o Magnet Finder

Copie `.env.example` para `.env` e preencha as chaves (o `.env` não é versionado):

```bash
cp .env.example .env
```

```bash
docker compose up -d --build magnet-finder
```

## Endpoints principais

- `GET /` — UI de busca (`index.html`)
- `GET /status` — dashboard de downloads/import em andamento (`status.html`)
- `GET /api/search` — busca TMDB
- `GET /api/show/{tmdb_id}` — detalhes de um título
- `GET /api/torrents/movie/{imdb_id}` — streams de filme via Torrentio
- `GET /api/torrents/{imdb_id}/{season}/{episode}` — streams de episódio
- `POST /api/download/movie` / `POST /api/download` — envia magnet ao rdt-client e agenda o import
- `GET /api/status` — estado dos downloads/imports pendentes
