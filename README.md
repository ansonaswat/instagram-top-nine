# Instagram Top Nine

Enter a public Instagram handle and a year to download a 2400 × 2400 PNG. Posts are ordered by visible likes, newest first when tied, then by shortcode. Results run left to right, top to bottom. Dates use UTC. Carousel and Reel tiles use the cover returned by Instagram. Empty slots remain blank when fewer than nine eligible posts are found.

## Data source

The server runs [Instaloader](https://github.com/instaloader/instaloader), a free, open-source scraper, without Meta API keys or user credentials. It reads the profile and Reels feeds and deduplicates by shortcode. Instagram may limit or reject anonymous requests, especially from cloud IPs. The app reports upstream lookup failures and excludes unavailable like counts. Each feed scan is bounded and stops after reaching older posts in the chronological part of the feed. Results are cached in memory for ten minutes.

Set an `APIFY_TOKEN` server variable to use the [hosted Instagram scraper](https://apify.com/nologin/instagram-scraper) instead. Keep the token server-side and use a free account with no paid billing enabled if you only want to use free credits. Each lookup requests posts and Reels separately, with a maximum charge of $0.26 per run. This cap limits potential use of the account's credits and does not make a billed account free. A run reaching its result cap is rejected because it may omit posts from the selected year.

## Run with Docker

    docker build -t instagram-top-nine .
    docker run --rm -p 8080:8080 instagram-top-nine

Open http://localhost:8080.

## Railway

Connect this repository as a Railway service and generate a domain in the service networking settings. Railway builds the root Dockerfile, injects PORT, and checks /health. Keep one replica for the in-memory cache and concurrent lookup limit. Railway hosting is billed separately from Instagram data retrieval.

## License

MIT covers this app’s source code. Instagram post media retains its existing ownership.
