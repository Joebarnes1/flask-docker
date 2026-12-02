import ipaddress
import json
import os
import re
import secrets
import socket
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote_plus, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup
from flask import Flask, abort, flash, redirect, render_template, request, url_for


MAX_EXPERTS = 100
MAX_PAGE_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 5


class FetchError(Exception):
    """A public page could not be fetched or processed."""


def validate_url(value):
    parsed = urlsplit(value.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Enter a complete public URL beginning with http:// or https://.")
    if parsed.username or parsed.password:
        raise ValueError("URLs containing a username or password are not allowed.")
    try:
        parsed.port
    except ValueError as exc:
        raise ValueError("The URL contains an invalid port.") from exc
    return parsed.geturl()


def _require_public_host(url):
    host = urlsplit(url).hostname
    if not host:
        raise FetchError("The submitted URL does not include a valid host.")

    try:
        addresses = {
            ipaddress.ip_address(result[4][0].split("%", 1)[0])
            for result in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        }
    except (OSError, ValueError) as exc:
        raise FetchError("The website address could not be found. Check the URL and try again.") from exc

    if not addresses or any(
        not address.is_global
        or address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_multicast
        for address in addresses
    ):
        raise FetchError("Only publicly accessible websites can be fetched.")


def _fetch_html(url):
    current_url = url
    for redirect_count in range(MAX_REDIRECTS + 1):
        _require_public_host(current_url)
        try:
            response = requests.get(
                current_url,
                headers={"User-Agent": "ExpertList/1.0 (public research directory)"},
                timeout=(5, 15),
                allow_redirects=False,
                stream=True,
            )
        except requests.RequestException as exc:
            raise FetchError("The page could not be reached. Check the URL and try again.") from exc

        with response:
            if response.is_redirect or response.is_permanent_redirect:
                location = response.headers.get("Location")
                if not location or redirect_count == MAX_REDIRECTS:
                    raise FetchError("The website redirected too many times.")
                current_url = validate_url(urljoin(current_url, location))
                continue

            try:
                response.raise_for_status()
            except requests.RequestException as exc:
                raise FetchError("The website returned an error. Check that the page is available.") from exc

            content_length = response.headers.get("Content-Length")
            if content_length:
                try:
                    if int(content_length) > MAX_PAGE_BYTES:
                        raise FetchError("The page is too large to process (maximum 5 MB).")
                except ValueError:
                    pass
            chunks = []
            total_bytes = 0
            try:
                for chunk in response.iter_content(chunk_size=65536):
                    total_bytes += len(chunk)
                    if total_bytes > MAX_PAGE_BYTES:
                        raise FetchError("The page is too large to process (maximum 5 MB).")
                    chunks.append(chunk)
            except requests.RequestException as exc:
                raise FetchError("The page could not be downloaded completely. Please try again.") from exc
            return b"".join(chunks), response.url

    raise FetchError("The website redirected too many times.")


def _text_lines(element):
    for unwanted in element.select("script, style, noscript, svg"):
        unwanted.decompose()
    return [line.strip() for line in element.get_text("\n").splitlines() if line.strip()]


def _property_text(element, itemprop, class_pattern):
    marked = element.select_one(f'[itemprop="{itemprop}"]')
    if marked:
        return marked.get("content") or marked.get_text(" ", strip=True)
    marked = element.select_one(class_pattern)
    if marked:
        return marked.get("content") or marked.get_text(" ", strip=True)
    return ""


def _is_person_name(value):
    words = value.strip().split()
    if not 2 <= len(words) <= 6:
        return False
    return all(
        word[0].isupper() and any(character.isalpha() for character in word)
        and all(character.isalpha() or character in "'’.-" for character in word)
        for word in words
    )


def _is_profile_detail(value):
    value = value.strip()
    if not 2 <= len(value) <= 120 or value.endswith((".", "!", "?", "…")):
        return False
    if value.casefold() in {"read bio", "read more", "learn more", "view profile"}:
        return False
    return True


def _people_from_headings(soup):
    people = []
    for heading in soup.find_all(re.compile(r"^h[1-6]$")):
        name = heading.get_text(" ", strip=True)
        if not _is_person_name(name):
            continue

        details = []
        for element in heading.next_elements:
            if getattr(element, "name", None) in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                break
            if getattr(element, "name", None) in {"script", "style", "noscript"}:
                continue
            if getattr(element, "name", None) is None:
                text = str(element).strip()
                if text and text != name:
                    details.append(text)

        details = [
            line for line in details
            if line.casefold() not in {"read bio", "read more", "learn more", "view profile"}
        ]
        role = next((line for line in details if _is_profile_detail(line)), "")
        if not role:
            continue
        organisation = next(
            (line for line in details if line != role and _is_profile_detail(line)),
            "",
        )
        people.append({"name": name, "role": role, "organisation": organisation})
    return people


def _json_ld_people(soup):
    people = []

    def visit(value):
        if isinstance(value, list):
            for item in value:
                visit(item)
            return
        if not isinstance(value, dict):
            return
        kind = value.get("@type", [])
        if isinstance(kind, str):
            kind = [kind]
        if any(str(entry).split("/")[-1].lower() == "person" for entry in kind):
            name = value.get("name")
            if isinstance(name, str) and name.strip():
                organisation = value.get("worksFor", "")
                if isinstance(organisation, dict):
                    organisation = organisation.get("name", "")
                people.append(
                    {
                        "name": name.strip(),
                        "role": str(value.get("jobTitle", "")).strip(),
                        "organisation": str(organisation).strip(),
                    }
                )
        visit(value.get("@graph", []))
        main_entity = value.get("mainEntity")
        if isinstance(main_entity, (dict, list)):
            visit(main_entity)

    for script in soup.select('script[type="application/ld+json"]'):
        try:
            visit(json.loads(script.string or script.get_text()))
        except (json.JSONDecodeError, TypeError):
            continue
    return people


def _person_from_card(card):
    lines = _text_lines(card)
    if not lines:
        return None

    heading = card.select_one("h1, h2, h3, h4, h5, [itemprop='name']")
    name = heading.get_text(" ", strip=True) if heading else ""
    if not _is_person_name(name):
        return None

    role = _property_text(card, "jobTitle", '[class*="role"], [class*="position"], [class*="job-title"]')
    organisation = _property_text(
        card,
        "worksFor",
        '[class*="organisation"], [class*="organization"], [class*="company"], [class*="institution"]',
    )

    if not role:
        for line in lines:
            if line == name or line.casefold().startswith(("organisation:", "organization:", "company:")):
                continue
            if line.casefold().startswith(("role:", "title:", "position:")):
                role = line.split(":", 1)[1].strip()
                break
            if line.casefold().startswith(("organisation:", "organization:", "company:")):
                continue
            role = line
            break
    if not _is_profile_detail(role):
        role = ""
    if not organisation:
        for line in lines:
            if line == name or line == role:
                continue
            if line.casefold().startswith(("organisation:", "organization:", "company:")):
                organisation = line.split(":", 1)[1].strip()
                break
    if not _is_profile_detail(organisation):
        organisation = ""
    if not role and not organisation and not card.select_one(
        '[itemtype*="Person"], [itemprop="name"]'
    ):
        return None

    return {"name": name, "role": role, "organisation": organisation}


def extract_experts(html, source_url, limit):
    soup = BeautifulSoup(html, "html.parser")
    experts = []
    seen = set()

    for person in _json_ld_people(soup):
        key = person["name"].casefold()
        if key not in seen:
            experts.append(person)
            seen.add(key)
        if len(experts) >= limit:
            break

    if len(experts) < limit:
        for person in _people_from_headings(soup):
            key = person["name"].casefold()
            if key not in seen:
                experts.append(person)
                seen.add(key)
            if len(experts) >= limit:
                break

    if len(experts) < limit:
        candidate_selector = (
            "article, [itemtype*='Person'], "
            "[class*='expert'], [class*='person'], [class*='member'], "
            "[class*='profile'], [class*='team'], li"
        )
        for card in soup.select(candidate_selector):
            heading_count = len(card.select("h1, h2, h3, h4, h5"))
            if heading_count > 1 or len(card.get_text(" ", strip=True)) > 2500:
                continue
            person = _person_from_card(card)
            if not person:
                continue
            key = person["name"].casefold()
            if key not in seen:
                experts.append(person)
                seen.add(key)
            if len(experts) >= limit:
                break

    return [
        {
            "name": person["name"],
            "role": person["role"],
            "organisation": person["organisation"],
            "source_link": source_url,
        }
        for person in experts[:limit]
    ]


def fetch_experts(url, limit):
    html, final_url = _fetch_html(url)
    try:
        return extract_experts(html, final_url, limit)
    except (UnicodeError, ValueError) as exc:
        raise FetchError("The page could not be read. Try another public expert page.") from exc


def _connect_db(app):
    database = app.config["DATABASE"]
    Path(database).parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


@contextmanager
def _database(app):
    connection = _connect_db(app)
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def _initialise_db(app):
    with _database(app) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS experts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                expert_name TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT '',
                organisation TEXT NOT NULL DEFAULT '',
                source_link TEXT NOT NULL,
                youtube_url TEXT NOT NULL DEFAULT '',
                youtube_description TEXT NOT NULL DEFAULT '',
                youtube_transcript TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(experts)")
        }
        if "expert_name" not in columns and "name" in columns:
            connection.execute("ALTER TABLE experts RENAME COLUMN name TO expert_name")


def _get_experts(app):
    with _database(app) as connection:
        rows = connection.execute(
            """
            SELECT id, expert_name AS name, role, organisation, source_link
            FROM experts ORDER BY id DESC
            """
        ).fetchall()
    return rows


def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
        DATABASE=os.environ.get(
            "DATABASE_PATH", str(Path(app.instance_path) / "experts.sqlite3")
        ),
        MAX_CONTENT_LENGTH=64 * 1024,
    )
    if test_config:
        app.config.update(test_config)
    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    _initialise_db(app)

    @app.get("/")
    def index():
        return render_template("index.html", experts=_get_experts(app), max_experts=MAX_EXPERTS)

    @app.post("/search")
    def search():
        try:
            source_url = validate_url(request.form.get("url", ""))
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(url_for("index"))

        limit_value = request.form.get("limit", "")
        try:
            limit = int(limit_value)
        except (TypeError, ValueError):
            flash("Enter a whole-number limit between 1 and 100.", "error")
            return redirect(url_for("index"))
        if not 1 <= limit <= MAX_EXPERTS:
            flash("Choose a limit between 1 and 100.", "error")
            return redirect(url_for("index"))

        mode = request.form.get("mode", "retain")
        if mode not in {"retain", "replace"}:
            flash("Choose whether to retain or replace the saved records.", "error")
            return redirect(url_for("index"))

        try:
            experts = fetch_experts(source_url, limit)
        except FetchError as exc:
            flash(str(exc), "error")
            return redirect(url_for("index"))

        if not experts:
            flash("No experts were found on that page. Your saved records are unchanged.", "info")
            return redirect(url_for("index"))

        try:
            with _database(app) as connection:
                if mode == "replace":
                    connection.execute("DELETE FROM experts")
                connection.executemany(
                    """
                    INSERT INTO experts (expert_name, role, organisation, source_link)
                    VALUES (:name, :role, :organisation, :source_link)
                    """,
                    experts,
                )
        except sqlite3.Error:
            app.logger.exception("Could not save the fetched expert records")
            flash("The experts were found, but could not be saved. Existing records were kept.", "error")
            return redirect(url_for("index"))

        action = "replaced" if mode == "replace" else "added to the saved list"
        flash(f"{len(experts)} expert{'s' if len(experts) != 1 else ''} {action}.", "success")
        return redirect(url_for("index"))

    @app.get("/experts/<int:expert_id>")
    def profile(expert_id):
        with _database(app) as connection:
            expert = connection.execute(
                "SELECT *, expert_name AS name FROM experts WHERE id = ?",
                (expert_id,),
            ).fetchone()
        if expert is None:
            abort(404)
        youtube_search_url = (
            "https://www.youtube.com/results?search_query="
            + quote_plus(expert["name"])
        )
        return render_template(
            "profile.html", expert=expert, youtube_search_url=youtube_search_url
        )

    @app.post("/experts/<int:expert_id>/youtube")
    def save_youtube(expert_id):
        fields = {
            "youtube_url": request.form.get("youtube_url", "").strip(),
            "youtube_description": request.form.get("youtube_description", "").strip(),
            "youtube_transcript": request.form.get("youtube_transcript", "").strip(),
        }
        if fields["youtube_url"]:
            try:
                parsed = urlsplit(fields["youtube_url"])
                if (
                    parsed.scheme not in {"http", "https"}
                    or (parsed.hostname or "").lower().rstrip(".")
                    not in {"youtube.com", "www.youtube.com", "youtu.be", "m.youtube.com"}
                    or parsed.username
                    or parsed.password
                ):
                    raise ValueError
            except ValueError:
                flash("Enter a valid YouTube video URL.", "error")
                return redirect(url_for("profile", expert_id=expert_id))

        try:
            with _database(app) as connection:
                cursor = connection.execute(
                    """
                    UPDATE experts
                    SET youtube_url = :youtube_url,
                        youtube_description = :youtube_description,
                        youtube_transcript = :youtube_transcript
                    WHERE id = :id
                    """,
                    {**fields, "id": expert_id},
                )
                if cursor.rowcount == 0:
                    abort(404)
        except sqlite3.Error:
            app.logger.exception("Could not save YouTube details for expert %s", expert_id)
            flash("The YouTube details could not be saved. Please try again.", "error")
            return redirect(url_for("profile", expert_id=expert_id))

        flash("YouTube details saved to this expert's profile.", "success")
        return redirect(url_for("profile", expert_id=expert_id))

    return app


app = create_app()


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5000")), debug=False)
