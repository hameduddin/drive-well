# Benchwork Astro integration

Drop-in files for embedding Drive Well on `benchwork.ca` under `/tools/drivewell`.

## Install into `~/Developer/benchwork`

```sh
cp deploy/benchwork/drivewell.astro ~/Developer/benchwork/src/pages/tools/drivewell.astro
cp deploy/benchwork/drivewell.md ~/Developer/benchwork/src/content/projects/drivewell.md
```

Adjust `REPO_URL` in `drivewell.astro` and `repoUrl` in `drivewell.md` if the GitHub repository URL differs.

## Preview locally

Start Drive Well locally (allowing the local Astro origin if needed):

```sh
cd ~/Developer/drive-well && python3 -m drivewell serve
```

In a second terminal, start Benchwork's Astro dev server:

```sh
cd ~/Developer/benchwork && npm run dev
```

Open `http://localhost:4321/tools/drivewell`. In local dev (`localhost` or `127.0.0.1`), the page automatically connects to `http://127.0.0.1:8000`. Use `?src=http://127.0.0.1:8001` to override the local port (or `?src=https://drivewell.benchwork.ca` to preview production). The `?src=` override only works when the host page is on `localhost` or `127.0.0.1` and only accepts `http://127.0.0.1:*`, `http://localhost:*`, or `https://drivewell.benchwork.ca`. In production on `benchwork.ca`, the page always embeds `https://drivewell.benchwork.ca`.
