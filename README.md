# Magnet Finder + Stremito Stack

App de busca de filmes/séries (TMDB + Torrentio) que envia magnets para o Real-Debrid e importa os downloads concluídos direto no Radarr/Sonarr. Este repositório também versiona o `docker-compose.yml` da stack **stremito**, onde o Magnet Finder roda junto com o resto da automação de mídia.

## Fluxo

```
busca (TMDB) → streams (Torrentio) → magnet → rdt-client (Real-Debrid)
                                                     │
                                  pipeline.py (a cada 30s, por pedido)
                                                     │
                       ManualImport no Sonarr/Radarr (confirmado pela contagem real)
                                                     │
                         pedido de scan ao Jellyfin → confirma que o título aparece
```

O filtro de releases prioriza torrents BR/dual/legendado (`BR_PROVIDERS`) antes de listar o resto.

### Funil de cada pedido (`/status`)

`downloading → importing → imported → available`, ou `failed` com o motivo.

- **Real-Debrid**: progresso no rdt-client.
- **Sonarr/Radarr**: o scan de import manual da pasta do torrent; cada ficheiro é ligado a
  episódios por `release_parser.py` (SxxEyy, 6x07, ou formato BR `6ª Temporada/7 - Nome.mkv`).
  Ficheiros que não dá para identificar, ou que o Sonarr não vê (extensão sem ponto), aparecem
  como "não reconhecidos" no cartão. Só passa à etapa seguinte quando os episódios têm ficheiro
  de facto.
- **Jellyfin**: depois do import pede um scan da biblioteca e conta os episódios/filme pelo id
  TVDB/TMDB. Sem `JELLYFIN_KEY` o funil acaba no import.

Os pedidos ficam em `data/requests.json` (sobrevivem a reinícios). Disponíveis somem da lista
após 7 dias; falhados ficam até "Tentar de novo" ou "Remover".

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

Sonarr e Radarr montam `./media` inteiro como `/data` (downloads em `/data/downloads`, séries em
`/data/tv`, filmes em `/data/movies`). Estando no mesmo bind, o import é um rename/hardlink
instantâneo em vez de uma cópia — e não precisa do dobro do espaço em disco. O rdt-client grava em
`/data/downloads` (mesmo caminho), por isso não há remote path mapping. O Jellyfin monta só
`tv`/`movies`. Caminhos configuráveis no `.env`: `SONARR_ROOT`, `RADARR_ROOT`, `ARR_DOWNLOAD_ROOT`.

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
- `GET /api/season/{imdb_id}/{season}?episodes=N` — "Episódio a episódio": os 5 melhores de cada episódio (BR primeiro) e, à parte, os packs que cobrem vários
- `POST /api/download/movie` / `POST /api/download` — envia magnet ao rdt-client e agenda o import
- `GET /api/status` — pedidos com a etapa do funil + outros torrents do rdt-client
- `POST /api/requests/{hash}/retry` / `DELETE /api/requests/{hash}` — repetir ou tirar um pedido da lista

## Testes

```bash
python -m unittest test_release_parser test_pipeline test_season_view
```
