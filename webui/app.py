import os, json
from urllib.parse import urlparse, unquote
from flask import Flask, render_template, request, redirect, url_for, flash, jsonify

from screendraft2jellyfin.fandom import (
    resolve_episode_arg,
    fetch_wikitext_for_title,
    extract_episode_title,
    extract_ranked_films,
)
from screendraft2jellyfin.jellyfin import JellyfinClient
from screendraft2jellyfin.title_utils import generate_query_variants

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET", "dev-secret")

def env(name: str, default: str = "") -> str:
    v = os.environ.get(name)
    return v if v is not None else default

DEFAULT_LIBRARY = env("DEFAULT_LIBRARY", "movies")
DEFAULT_USER    = env("DEFAULT_USER", "")
try:
    DEFAULT_THRESHOLD = float(env("DEFAULT_THRESHOLD", "0.66"))
except ValueError:
    DEFAULT_THRESHOLD = 0.66

# ---------- helpers ----------

def extract_title_from_wiki_url(maybe_url: str) -> str | None:
    """
    Accept a normal Fandom URL like:
      https://screendrafts.fandom.com/wiki/Dinosaurs
    Return a MediaWiki page title string ("Dinosaurs") for the parse API.
    """
    try:
        u = urlparse(maybe_url)
    except Exception:
        return None
    if not (u.scheme in ("http", "https") and u.netloc.endswith(".fandom.com")):
        return None
    if not u.path.startswith("/wiki/"):
        return None
    title = unquote(u.path.split("/wiki/", 1)[1])
    if "#" in title:
        title = title.split("#", 1)[0]
    return title

def normalize_page_arg(page_or_url: str) -> str:
    t = extract_title_from_wiki_url(page_or_url.strip())
    if t:
        return t
    return resolve_episode_arg(page_or_url)

def get_jf(user: str, library: str | None):
    base_url = os.environ.get("JELLYFIN_URL")
    api_key  = os.environ.get("JF_KEY")
    if not base_url or not api_key:
        raise SystemExit("Missing env vars JELLYFIN_URL and/or JF_KEY.")
    jf = JellyfinClient(base_url, api_key, user)
    jf.user_id = jf.resolve_user_id(user)
    parent_id = jf.find_library_id(library) if library else None
    return jf, parent_id, base_url, api_key

def do_resolution(user: str, page_or_url: str, library: str, threshold: float, reverse: bool):
    page_title = normalize_page_arg(page_or_url)
    wikitext, api_title = fetch_wikitext_for_title(page_title)
    episode_title = extract_episode_title(wikitext, api_title)
    films = extract_ranked_films(wikitext)
    if not films:
        return episode_title, [], [], []

    films_sorted = sorted(films, key=lambda x: int(x["rank"]), reverse=bool(reverse))

    jf, parent_id, base_url, api_key = get_jf(user, library)

    resolved, unresolved = [], []
    for f in films_sorted:
        title = f["title"]
        best = jf.search_movie_best(title, parent_id, threshold=threshold)
        if not best:
            for q in generate_query_variants(title):
                best = jf.search_movie_best(q, parent_id, threshold=threshold) or \
                       jf.search_movie_best(q, None, threshold=threshold)
                if best:
                    break
        if best:
            item_id, item_name, score, year = best
            resolved.append({
                "rank": f["rank"],
                "title": title,
                "matched": item_name,
                "score": round(score, 3),
                "year": year,
                "id": item_id,
                "poster_url": f"{base_url.rstrip('/')}/Items/{item_id}/Images/Primary?fillHeight=300&quality=90&api_key={api_key}"
            })
        else:
            unresolved.append({"rank": f["rank"], "title": title})

    return episode_title, films_sorted, resolved, unresolved

# ---------- routes ----------

@app.route("/", methods=["GET"])
def index():
    return render_template(
        "index.html",
        default_library=DEFAULT_LIBRARY,
        default_threshold=DEFAULT_THRESHOLD,
        default_user=DEFAULT_USER,
    )

@app.route("/preview", methods=["POST"])
def preview():
    """
    Live preview of ranked titles (no Jellyfin calls).
    """
    page = (request.form.get("page") or "").strip()
    if not page:
        return jsonify({"ok": False, "error": "No page provided."}), 400
    try:
        title = normalize_page_arg(page)
        wikitext, api_title = fetch_wikitext_for_title(title)
        episode_title = extract_episode_title(wikitext, api_title)
        films = extract_ranked_films(wikitext)
        films_sorted = sorted(films, key=lambda x: int(x["rank"]))
        return jsonify({"ok": True, "episode_title": episode_title, "films": films_sorted})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400

@app.route("/dry-run", methods=["POST"])
def dry_run():
    user = request.form.get("user","").strip()
    page = request.form.get("page","").strip()
    library = request.form.get("library","").strip() or DEFAULT_LIBRARY
    threshold = request.form.get("threshold","").strip()
    reverse = bool(request.form.get("reverse"))
    try:
        threshold_val = float(threshold) if threshold else DEFAULT_THRESHOLD
    except ValueError:
        threshold_val = DEFAULT_THRESHOLD

    if not user or not page:
        flash("Please provide both Jellyfin Username and a ScreenDrafts title or URL.", "error")
        return redirect(url_for('index'))

    try:
        episode_title, films_sorted, resolved, unresolved = do_resolution(
            user=user, page_or_url=page, library=library, threshold=threshold_val, reverse=reverse
        )
    except SystemExit as e:
        flash(str(e), "error")
        return redirect(url_for('index'))
    except Exception as e:
        flash(f"Error: {e}", "error")
        return redirect(url_for('index'))

    suggested_name = f"ScreenDrafts - {episode_title}"
    return render_template(
        "results.html",
        episode_title=episode_title,
        user=user, page=page, library=library,
        threshold=threshold_val, reverse=reverse,
        resolved=resolved, unresolved=unresolved,
        suggested_name=suggested_name
    )

@app.route("/api/search", methods=["POST"])
def api_search():
    """
    Search Jellyfin for a movie query; returns candidates with posters.
    Input (x-www-form-urlencoded or JSON): user, library, q
    """
    user = (request.form.get("user") or request.json.get("user") if request.is_json else "").strip()
    library = (request.form.get("library") or (request.json.get("library") if request.is_json else "")).strip() or DEFAULT_LIBRARY
    q = (request.form.get("q") or request.json.get("q") if request.is_json else "").strip()

    if not user or not q:
        return jsonify({"ok": False, "error": "Missing user or query."}), 400
    try:
        jf, parent_id, base_url, api_key = get_jf(user, library)
        params = {
            "UserId": jf.user_id,
            "IncludeItemTypes": "Movie",
            "Recursive": "true",
            "SearchTerm": q,
            "Limit": 25,
            "Fields": "ProductionYear,PrimaryImageAspectRatio,SortName",
            "SortBy": "SortName"
        }
        if parent_id:
            params["ParentId"] = parent_id
        data = jf._get(f"/Users/{jf.user_id}/Items", **params)
        items = []
        for it in data.get("Items", []):
            iid = it.get("Id")
            items.append({
                "id": iid,
                "name": it.get("Name"),
                "year": it.get("ProductionYear"),
                "poster_url": f"{base_url.rstrip('/')}/Items/{iid}/Images/Primary?fillHeight=200&quality=90&api_key={api_key}"
            })
        return jsonify({"ok": True, "results": items})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400

@app.route("/create", methods=["POST"])
def create():
    user = request.form.get("user","").strip()
    page = request.form.get("page","").strip()
    library = request.form.get("library","").strip() or DEFAULT_LIBRARY
    threshold = request.form.get("threshold","").strip()
    reverse = request.form.get("reverse") == "true"
    overwrite = bool(request.form.get("overwrite"))
    playlist_name = request.form.get("playlist_name","").strip()
    manual_json = request.form.get("manual_ids","").strip()  # JSON mapping rank -> item_id

    if not playlist_name:
        flash("Playlist name is required.", "error")
        return redirect(url_for('index'))

    try:
        threshold_val = float(threshold) if threshold else DEFAULT_THRESHOLD
    except ValueError:
        threshold_val = DEFAULT_THRESHOLD

    try:
        episode_title, films_sorted, resolved, unresolved = do_resolution(
            user=user, page_or_url=page, library=library, threshold=threshold_val, reverse=reverse
        )
        jf, parent_id, base_url, api_key = get_jf(user, library)

        # build a map rank -> chosen item id from resolved results
        rank_to_id = {int(r["rank"]): r["id"] for r in resolved}

        # apply manual overrides
        if manual_json:
            try:
                manual = json.loads(manual_json)
                for k, v in manual.items():
                    rk = int(k)
                    if v:
                        rank_to_id[rk] = v
            except Exception:
                pass  # ignore malformed manual input silently

        # final ordered IDs by rank (preserve reverse)
        ranks = sorted([int(f["rank"]) for f in films_sorted], reverse=reverse)
        final_ids = [rank_to_id[r] for r in ranks if r in rank_to_id]

        if not final_ids:
            flash("No items to add (nothing matched and no manual selections).", "error")
            return redirect(url_for('index'))

        # create/overwrite playlist
        # find existing playlist by exact name
        data = jf._get(
            f"/Users/{jf.user_id}/Items",
            IncludeItemTypes="Playlist",
            Recursive="true",
            SearchTerm=playlist_name,
            Limit=50
        )
        existing = None
        for it in data.get("Items", []):
            if it.get("Name","").strip().lower() == playlist_name.strip().lower():
                existing = it.get("Id")
                break

        if existing and overwrite:
            # clear existing items
            pdata = jf._get(f"/Playlists/{existing}/Items", UserId=jf.user_id, Fields="BasicSyncInfo,CanDelete")
            entry_ids = ",".join([(it.get("PlaylistItemId") or it.get("Id")) for it in pdata.get("Items", []) if (it.get("PlaylistItemId") or it.get("Id"))])
            import requests
            url = f"{jf.base}/Playlists/{existing}/Items"
            r = requests.delete(url, headers=jf.headers, params={"EntryIds": entry_ids}, timeout=30)
            if not r.ok and r.status_code != 204:
                raise SystemExit(f"DELETE /Playlists/{existing}/Items -> HTTP {r.status_code}: {r.text}")
            jf.add_items(existing, final_ids)
            flash(f"Updated playlist '{playlist_name}' with {len(final_ids)} items.", "success")
        elif existing and not overwrite:
            flash(f"A playlist named '{playlist_name}' already exists. Enable 'Overwrite' to replace it.", "error")
            return redirect(url_for('index'))
        else:
            pid = jf.create_playlist(playlist_name)
            jf.add_items(pid, final_ids)
            flash(f"Created playlist '{playlist_name}' with {len(final_ids)} items.", "success")

        # warn about remaining unresolved
        remaining_unresolved = [u for u in unresolved if int(u["rank"]) not in rank_to_id]
        if remaining_unresolved:
            flash(f"{len(remaining_unresolved)} titles were still unresolved and not added.", "warning")

        return redirect(url_for('index'))

    except SystemExit as e:
        flash(str(e), "error")
        return redirect(url_for('index'))
    except Exception as e:
        flash(f"Error: {e}", "error")
        return redirect(url_for('index'))

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    app.run(host="0.0.0.0", port=port, debug=True)
