# Benchwork Astro integration

Drop-in files for embedding Drive Well on `benchwork.ca` under `/tools/drivewell`.

## Install into an Astro site

Copy these files into your Astro site (for example, `benchwork.ca`):

```sh
cp deploy/benchwork/drivewell.astro /path/to/your-astro-site/src/pages/tools/drivewell.astro
cp deploy/benchwork/drivewell.md /path/to/your-astro-site/src/content/projects/drivewell.md
```

Adjust `STANDALONE_URL`, `DEFAULT_BASE_URL`, `REPO_URL` in `drivewell.astro` and `repoUrl` in `drivewell.md` if your host domain or repository URL differs.

## Preview locally

Start Drive Well locally from the repository root:

```sh
python3 -m drivewell serve
```

In a second terminal, start your Astro dev server:

```sh
cd /path/to/your-astro-site && npm run dev
```

Open `http://localhost:4321/tools/drivewell`. In local dev (`localhost` or `127.0.0.1`), the page automatically connects to `http://127.0.0.1:8000`. Use `?src=http://127.0.0.1:8001` to override the local port (or `?src=https://drivewell.benchwork.ca` to preview production). The `?src=` override only works when the host page is on `localhost` or `127.0.0.1` and only accepts `http://127.0.0.1:*`, `http://localhost:*`, or `https://drivewell.benchwork.ca`. In production on `benchwork.ca`, the page always embeds `https://drivewell.benchwork.ca`.
