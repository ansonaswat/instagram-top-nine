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
            for code, post in hosted_posts(rows, feed, year, limit).items():
                previous = posts.get(code)
                if previous:
                    count, date, kind, cover_url = post
                    post = (count if count >= 0 else previous[0], date, kind,
                            cover_url or previous[3])
                posts[code] = post
        except requests.Timeout as exc:
            raise LookupFailure(f"The hosted provider timed out while checking {feed}.", 504) from exc
        except (requests.RequestException, ValueError) as exc:
            app.logger.warning("Hosted Instagram %s lookup failed: %s", feed, type(exc).__name__)
            raise LookupFailure(f"The hosted provider did not return a readable {feed} dataset.", 503) from exc
    return posts


def hosted_posts(rows, feed, year, limit):
    posts = {}
    media_rows = 0
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Unexpected dataset row")
        if row.get("stoppedAtChargeLimit") or row.get("stoppedAtTimeLimit"):
            raise LookupFailure("The provider stopped before finishing the selected year.", 422)
        summary_fields = ("type", "_type", "kind", "recordType", "rowType", "status")
        if "stoppedAtChargeLimit" in row or "SUMMARY" in row or {"chargedByEvent", "freeRowsByKind", "inputsByKind"} <= row.keys() or any(
            str(row.get(key, "")).lower() == "summary" for key in summary_fields
        ):
            continue
        if row.get("error"):
            reason = str(row["error"]).lower()
            if reason in {"private", "private_profile", "private_account"}:
                raise LookupFailure("This Instagram profile is private.", 403)
            if reason in {"not_found", "user_not_found", "profile_not_found", "username_not_found"}:
                raise LookupFailure("Instagram handle not found. Check the spelling and try again.", 404)
            if reason in {"empty_date_range", "no_posts_in_date_range", "no_items_in_date_range"}:
                continue
            safe_reason = reason if re.fullmatch(r"[a-z0-9_-]{1,60}", reason) else "unknown"
            app.logger.warning("Hosted Instagram %s feed returned %s", feed, safe_reason)
            raise LookupFailure(f"The provider could not verify the Instagram {feed} feed. "
                                "Check that the handle is public and spelled correctly.", 503)
        url = row.get("url") or row.get("postUrl")
        path = urlsplit(url).path if isinstance(url, str) else ""
        match = re.search(r"/(p|reel)/([A-Za-z0-9_-]+)/?$", path)
        code = match[2] if match else row.get("shortCode") or row.get("shortcode") or row.get("code")
        stamp = row.get("timestamp") or row.get("takenAt") or row.get("postedAt") or row.get("postedAtIso")
        if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", code) or stamp is None:
            fields = ", ".join(sorted(k for k in row if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,29}", k))[:16])
            app.logger.warning("Unexpected hosted Instagram %s row fields: %s", feed, fields)
            raise LookupFailure(f"The provider returned an unrecognized {feed} record.", 503)
        media_rows += 1
        try:
            if isinstance(stamp, str) and not stamp.isdecimal():
                date = datetime.fromisoformat(stamp)
                if date.tzinfo is None:
                    raise ValueError("Post timestamp has no timezone")
                date = date.astimezone(timezone.utc)
            else:
                seconds = float(stamp)
                date = datetime.fromtimestamp(seconds / 1000 if seconds >= 10**12 else seconds, timezone.utc)
        except (TypeError, ValueError, OverflowError, OSError) as exc:
            raise LookupFailure(f"The provider returned an unreadable date in the {feed} feed.", 503) from exc
        if date.year != year:
            continue
        count = row.get("likesCount")
        if count is None:
            count = row.get("likes")
        cover_url = row.get("displayUrl") or row.get("coverUrl") or row.get("imageUrl")
        kind = "reel" if feed == "reels" or row.get("productType") == "clips" or (match and match[1] == "reel") else "p"
        posts[code] = (count if type(count) is int else -1, date, kind,
                       cover_url if isinstance(cover_url, str) else "")
    if media_rows >= limit:
        raise LookupFailure("The data provider reached its result limit for this year.", 422)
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


@app.get("/robots.txt")
def robots():
    return app.send_static_file("robots.txt")


@app.get("/sitemap.xml")
def sitemap():
    return app.send_static_file("sitemap.xml")


@app.get("/api/turnstile")
def turnstile_settings():
    key = os.getenv("TURNSTILE_SITE_KEY")
    if not key or not os.getenv("TURNSTILE_SECRET_KEY"):
        return jsonify(error="Human verification is temporarily unavailable."), 503
    return jsonify(site_key=key)


def verify_turnstile(token):
    secret = os.getenv("TURNSTILE_SECRET_KEY")
    if not secret or not os.getenv("TURNSTILE_SITE_KEY"):
        raise LookupFailure("Human verification is temporarily unavailable.", 503)
    if not token or len(token) > 2048:
        raise LookupFailure("Complete the human verification and try again.", 403)
    try:
        response = requests.post(
            "https://challenges.cloudflare.com/turnstile/v0/siteverify",
            data={"secret": secret, "response": token}, timeout=(3, 5),
            allow_redirects=False,
        )
        if response.status_code != 200:
            raise ValueError("Unexpected verification response")
        result = response.json()
        if not isinstance(result, dict):
            raise ValueError("Unexpected verification response")
    except (requests.RequestException, ValueError) as exc:
        raise LookupFailure("Human verification is temporarily unavailable.", 503) from exc
    allowed_hosts = {"instagram-top-nine-production.up.railway.app", "top-nine.xyz"}
    if (result.get("success") is not True or result.get("action") != "create_collage"
            or result.get("hostname") not in allowed_hosts):
        raise LookupFailure("Verification expired or failed. Please try again.", 403)


@app.post("/api/collage")
def collage():
    if request.content_length is None or request.content_length > 4096:
        return jsonify(error="Invalid collage request size."), 400
    handle = request.form.get("handle", "").strip().removeprefix("@").lower()
    year = request.form.get("year", type=int)
    if not re.fullmatch(r"[a-z0-9_.]{1,30}", handle) or not year or not 2010 <= year <= datetime.now(timezone.utc).year:
        return jsonify(error="Enter a valid Instagram handle and year."), 400
    key = handle, year
    try:
        verify_turnstile(request.form.get("cf-turnstile-response", ""))
    except LookupFailure as exc:
        return jsonify(error=str(exc)), exc.status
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
    if request.form.get("format") == "png":
        response = send_file(io.BytesIO(png), mimetype="image/png",
                             download_name=f"{handle}-top-nine-{year}.png", max_age=0)
        response.headers["X-Collage-Ranking"] = json.dumps(metadata, separators=(",", ":"))
        return response
    return jsonify(metadata)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "8080")))
