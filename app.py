import io
import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

import instaloader
import requests
from flask import Flask, jsonify, request, send_file
from PIL import Image, ImageOps

app = Flask(__name__)
lock = threading.Lock()
cache = {}
Image.MAX_IMAGE_PIXELS = 16_000_000


class LookupFailure(Exception):
    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


def scan(handle, year):
    loader = instaloader.Instaloader(quiet=True, max_connection_attempts=1, request_timeout=10)
    posts = {}
    try:
        profile = instaloader.Profile.from_username(loader.context, handle)
        if profile.is_private:
            raise LookupFailure("This profile is private. Try a public handle.", 403)
        deadline = time.monotonic() + 40
        for kind, feed in (("p", profile.get_posts), ("reel", profile.get_reels)):
            older = 0
            for index, post in enumerate(feed()):
                if index >= 1000 or time.monotonic() > deadline:
                    raise LookupFailure("The scan could not verify the full year within its limits.", 504)
                date = post.date_utc.replace(tzinfo=timezone.utc)
                older = older + 1 if date.year < year else 0
                # Skip past the pinned area before trusting chronological order.
                if index >= 7 and older >= 5:
                    break
                if date.year == year and re.fullmatch(r"[A-Za-z0-9_-]+", post.shortcode):
                    count = post.likes
                    posts[post.shortcode] = (count if isinstance(count, int) else -1,
                                             date, kind, post.url)
    except instaloader.exceptions.ProfileNotExistsException as exc:
        raise LookupFailure("Instagram could not resolve this public handle.", 404) from exc
    except instaloader.exceptions.InstaloaderException as exc:
        app.logger.warning("Instagram lookup unavailable (%s)", type(exc).__name__)
        raise LookupFailure(
            "Instagram blocked the public lookup. A hosted data provider can be configured by the operator.",
            503,
        ) from exc
    finally:
        loader.close()
    return posts


def scan_hosted(handle, year, token):
    endpoint = "https://api.apify.com/v2/acts/nologin~instagram-scraper/run-sync-get-dataset-items"
    limit = 100
    posts = {}
    for feed in ("posts", "reels"):
        try:
            response = requests.post(
                endpoint,
                headers={"Authorization": f"Bearer {token}"},
                params={"timeout": 40, "maxTotalChargeUsd": "0.26"},
                json={"directUrls": [f"https://www.instagram.com/{handle}/"],
                      "resultsType": feed, "resultsLimit": limit,
                      "onlyPostsNewerThan": f"{year - 1}-12-31",
                      "onlyPostsOlderThan": f"{year + 1}-01-01"},
                timeout=(5, 53), allow_redirects=False,
            )
            if response.status_code != 201 and response.status_code != 200:
                app.logger.warning("Hosted Instagram provider returned HTTP %d", response.status_code)
                raise LookupFailure("The hosted Instagram provider could not complete the lookup.", 503)
            rows = response.json()
            if not isinstance(rows, list):
                raise ValueError("Unexpected dataset")
            if len(rows) >= limit:
                raise LookupFailure("The data provider reached its result limit for this year.", 422)
            for row in rows:
                if not isinstance(row, dict):
                    raise ValueError("Unexpected dataset row")
                url = row.get("url") or row.get("postUrl")
                path = urlsplit(url).path if isinstance(url, str) else ""
                match = re.search(r"/(p|reel)/([A-Za-z0-9_-]+)/?$", path)
                stamp = row.get("timestamp") or row.get("postedAt") or row.get("postedAtIso")
                if not match or not isinstance(stamp, str):
                    raise ValueError("Provider did not return post dates and links")
                date = datetime.fromisoformat(stamp)
                if date.tzinfo is None:
                    raise ValueError("Post timestamp has no timezone")
                date = date.astimezone(timezone.utc)
                if date.year != year:
                    continue
                count = row.get("likesCount", row.get("likes"))
                cover_url = row.get("displayUrl") or row.get("coverUrl") or row.get("imageUrl")
                kind = "reel" if feed == "reels" else match[1]
                posts[match[2]] = (count if type(count) is int else -1, date, kind, cover_url or "")
        except (requests.RequestException, ValueError) as exc:
            raise LookupFailure("The hosted Instagram provider returned incomplete or unavailable data.", 503) from exc
    return posts


def rank(posts):
    return sorted(((code, *post) for code, post in posts.items() if post[0] >= 0),
                  key=lambda p: (-p[1], -p[2].timestamp(), p[0]))[:9]


def cover(url):
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if (parsed.scheme != "https" or parsed.port not in (None, 443) or parsed.username
            or not host.endswith((".cdninstagram.com", ".fbcdn.net"))):
        raise ValueError("Unexpected image host")
    data = io.BytesIO()
    deadline = time.monotonic() + 10
    with requests.get(url, stream=True, timeout=(4, 6), allow_redirects=False) as response:
        if response.status_code != 200:
            raise ValueError("Image unavailable")
        for chunk in response.iter_content(65536):
            if data.tell() + len(chunk) > 12 * 1024 * 1024 or time.monotonic() > deadline:
                raise ValueError("Image exceeded download limits")
            data.write(chunk)
    data.seek(0)
    with Image.open(data, formats=("JPEG", "PNG", "WEBP")) as image:
        if image.width * image.height > Image.MAX_IMAGE_PIXELS:
            raise ValueError("Image exceeded pixel limit")
        return ImageOps.fit(ImageOps.exif_transpose(image).convert("RGB"), (788, 788),
                            method=Image.Resampling.LANCZOS)


def render(ranked):
    canvas = Image.new("RGB", (2400, 2400), "#f6f2e9")
    for i, (_, _, _, _, url) in enumerate(ranked):
        try:
            tile = cover(url)
        except (ValueError, OSError, requests.RequestException, Image.DecompressionBombError) as exc:
            raise LookupFailure("A ranked image could not be loaded. Try again later.", 502) from exc
        canvas.paste(tile, (12 + i % 3 * 794, 12 + i // 3 * 794))
    output = io.BytesIO()
    canvas.save(output, "PNG")
    return output.getvalue()


@app.get("/")
def index():
    return app.send_static_file("index.html")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/favicon.ico")
def favicon():
    return app.send_static_file("favicon.svg")


@app.get("/api/collage")
def collage():
    handle = request.args.get("handle", "").strip().removeprefix("@").lower()
    year = request.args.get("year", type=int)
    if not re.fullmatch(r"[a-z0-9_.]{1,30}", handle) or not year or not 2010 <= year <= datetime.now(timezone.utc).year:
        return jsonify(error="Enter a valid Instagram handle and year."), 400
    key = handle, year
    if not lock.acquire(blocking=False):
        return jsonify(error="Another collage is being created. Try again in a moment."), 429
    try:
        if key in cache and cache[key][0] > time.monotonic():
            _, metadata, png = cache[key]
        else:
            token = os.getenv("APIFY_TOKEN")
            posts = scan_hosted(handle, year, token) if token else scan(handle, year)
            ranked = rank(posts)
            if not ranked:
                return jsonify(error="No posts with visible like counts were found for that year."), 404
            png = render(ranked)
            metadata = {
                "posts": [{"likes": count, "date": date.date().isoformat(),
                           "url": f"https://www.instagram.com/{kind}/{code}/"}
                          for code, count, date, kind, _ in ranked],
                "unranked": sum(post[0] < 0 for post in posts.values()),
            }
            cache.pop(key, None)
            cache[key] = time.monotonic() + 600, metadata, png
            if len(cache) > 5:
                del cache[next(iter(cache))]
    except LookupFailure as exc:
        return jsonify(error=str(exc)), exc.status
    finally:
        lock.release()
    if request.args.get("format") == "png":
        response = send_file(io.BytesIO(png), mimetype="image/png",
                             download_name=f"{handle}-top-nine-{year}.png", max_age=0)
        response.headers["X-Collage-Ranking"] = json.dumps(metadata, separators=(",", ":"))
        return response
    return jsonify(metadata)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "8080")))
