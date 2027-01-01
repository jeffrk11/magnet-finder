# Magnet Finder

App de busca de filmes/séries (TMDB + Torrentio) que envia magnets para o Real-Debrid e importa os downloads concluídos direto no Radarr/Sonarr. Fala com a stack **stremito** (Sonarr, Radarr, rdt-client, Jellyfin), que vive no repo `server-infra`.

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

## Pastas de mídia

Sonarr e Radarr montam `./media` inteiro como `/data` (downloads em `/data/downloads`, séries em
`/data/tv`, filmes em `/data/movies`). Estando no mesmo bind, o import é um rename/hardlink
instantâneo em vez de uma cópia — e não precisa do dobro do espaço em disco. O rdt-client grava em
`/data/downloads` (mesmo caminho), por isso não há remote path mapping. O Jellyfin monta só
`tv`/`movies`. Caminhos configuráveis no `.env`: `SONARR_ROOT`, `RADARR_ROOT`, `ARR_DOWNLOAD_ROOT`.

## Rodando

### Produção

Abrir uma issue em [jeffrk11/deploy](https://github.com/jeffrk11/deploy/issues/new?template=deploy.yml)
com **magnet-finder** marcado e ambiente PROD. Sai sempre da `main` do GitHub, por isso o push vem antes.

As chaves são secrets desse repo (`MAGNET_FINDER__TMDB_TOKEN`, `__TORBOX_TOKEN`, `__SONARR_KEY`,
`__RADARR_KEY`, `__JELLYFIN_KEY`); o resto da configuração está no `docker-compose.yml`. A stack
stremito tem de estar de pé, porque o app entra na rede `stremito_default`. Só há PROD: um DEV
acompanharia e importaria os mesmos downloads.

### Local

Copie `.env.example` para `.env` e preencha as chaves (o `.env` não é versionado):

```bash
pip install fastapi uvicorn httpx
uvicorn app:app --port 8888
```

## Endpoints principais

- `GET /` — UI de busca (`index.html`)
- `GET /status` — dashboard de downloads/import em andamento (`status.html`)
- `GET /biblioteca` — o que há no servidor: capas, tamanho, qualidade e o que já foi visto (`library.html`; com `?embed=1` perde o menu e o fundo, para o iframe do Homarr)
- `GET /api/library` — Radarr + Sonarr + Jellyfin cruzados por id TMDB/TVDB (`library.py`)
- `DELETE /api/library/{movie|tv}/{id}` e `DELETE /api/library/tv/{id}/season/{n}` — apagam pelo Radarr/Sonarr, **sem login e sem reciclagem** (decisão de 2027-01-01); recusados (409) se houver um download do título em curso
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
python -m unittest test_release_parser test_pipeline test_season_view test_library
```
