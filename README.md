# Expert List

A Flask application for collecting expert profiles from public webpages, browsing the saved directory, and attaching YouTube video details to an expert profile.

## Requirements

- Python 3.10 or later
- A network connection to fetch public expert pages

## Run locally

```bash
cd space-market-explorer
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

Open [http://127.0.0.1:5000](http://127.0.0.1:5000) in a browser. The app binds to localhost by default; set `PORT` to change the port.

## Data and configuration

Records are stored in SQLite at `instance/experts.sqlite3`. Set `DATABASE_PATH` to choose another database file. The database is created automatically and persists between restarts.

The collector accepts public HTTP/HTTPS webpages, limits downloaded pages to 5 MB, and allows a maximum of 100 experts per collection. It recognizes Schema.org `Person` JSON-LD and common expert/person/team profile cards. Webpage layouts vary, so extraction results should be reviewed before relying on them.

Use **Keep existing and add these** to append records, or **Replace with this collection** to swap the saved list after a successful extraction. Failed requests and pages with no experts leave existing data unchanged.

Each expert profile includes a YouTube search link and fields for a selected video URL, description, and optional transcript. Video metadata is pasted in manually; the application does not download videos or transcripts.

The app is intended for a local, trusted user. Before hosting it on a shared or public network, decide on the hosting environment, access controls, and database location, and set a strong `SECRET_KEY` environment variable.

## Tests

```bash
python -m unittest discover -s tests
```
