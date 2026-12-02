# Expert List

A Flask application for collecting expert profiles from public webpages, browsing the saved directory, and attaching YouTube video details to an expert profile.

## Architecture

- `app.py` provides the Flask routes and SQLite persistence.
- `templates/` and `static/` contain the server-rendered interface.
- `requests` and BeautifulSoup fetch and parse public profile pages.
- SQLite stores records in `instance/experts.sqlite3`.
- Gunicorn serves the application in the container; the container runs as a non-root user.

The collector accepts public HTTP/HTTPS webpages, limits downloaded pages to 5 MB, and allows a maximum of 100 experts per collection. It recognizes Schema.org `Person` JSON-LD and common expert/person/team profile cards. Extraction results should be reviewed before relying on them.

## Configuration and data

- `PORT` controls the local Flask development server port.
- `DATABASE_PATH` can override the default SQLite database path.
- `SECRET_KEY` should be provided through the deployment platform's secret manager when hosted. Do not commit credentials or `.env` files.
- The local `instance/` database is excluded from Git and Docker build contexts.

For persistent container data, mount a volume at `/app/instance`.

## Run locally without Docker

Requirements: Python 3.10 or later.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

Open [http://127.0.0.1:5000](http://127.0.0.1:5000).

## Build and run the container

```bash
docker build -t flask-docker .
docker run --name expert-list \
  -p 5000:5000 \
  -v expert-list-data:/app/instance \
  flask-docker
```

Open [http://127.0.0.1:5000](http://127.0.0.1:5000). Stop the container with `docker stop expert-list`.

## GitHub Actions and container image

The `Container CI` workflow runs on GitHub-hosted Ubuntu runners for pull requests and pushes to `main`. It builds the image, starts the container, and checks that `/` returns a successful HTTP response. A successful push to `main` publishes the tested image to GitHub Container Registry:

```text
ghcr.io/joebarnes1/flask-docker:latest
```

The image includes an OCI source label linking it to this repository. Because the repository is public, the package is intended to inherit public repository access.

## Tests

```bash
python3 -m unittest discover -s tests
```
