
import asyncio
import json
import csv
import os
import re
from urllib.parse import urlparse, urlunparse, urljoin, parse_qsl
from playwright.async_api import async_playwright

# =========================
# CONFIGURATION
# =========================

START_URL = os.environ.get("TARGET_URL", "").strip()
MAX_PAGES = 30
PAGE_TIMEOUT = 45000
WAIT_AFTER_LOAD = 4000

OUTPUT_DIR = "report"

MEDIA_EXTENSIONS = (
    ".mp3", ".m4a", ".aac", ".ogg",
    ".wav", ".flac", ".mp4", ".webm",
    ".m3u8", ".mpd"
)

SENSITIVE_KEYS = {
    "token", "access_token", "auth",
    "authorization", "key", "api_key",
    "apikey", "password", "secret",
    "signature", "sig", "cookie"
}

requests_data = []
pages_data = []
domains = set()
visited = set()
errors = []


# =========================
# URL HELPERS
# =========================

def normalize_url(url):
    try:
        p = urlparse(url)

        if p.scheme not in ("http", "https"):
            return None

        return urlunparse((
            p.scheme,
            p.netloc,
            p.path,
            "",
            "",
            ""
        ))
    except Exception:
        return None


def same_origin(url1, url2):
    try:
        return (
            urlparse(url1).netloc.lower()
            == urlparse(url2).netloc.lower()
        )
    except Exception:
        return False


def validate_target(url):
    p = urlparse(url)

    if p.scheme not in ("http", "https"):
        raise ValueError("Only HTTP/HTTPS URLs are allowed.")

    if not p.hostname:
        raise ValueError("Invalid website URL.")

    if p.username or p.password:
        raise ValueError("URLs containing credentials are not allowed.")

    # Avoid local and private network targets.
    import ipaddress
    import socket

    try:
        addresses = socket.getaddrinfo(
            p.hostname, None
        )

        for address in addresses:
            ip = ipaddress.ip_address(
                address[4][0]
            )

            if not ip.is_global:
                raise ValueError(
                    "Private/local network targets are not allowed."
                )
    except socket.gaierror:
        raise ValueError("Could not resolve website hostname.")


# =========================
# MEDIA CLASSIFICATION
# =========================

def classify_resource(item):
    url = item.get("url", "").lower()
    content_type = (
        item.get("content_type") or ""
    ).lower()

    resource_type = item.get(
        "resource_type", ""
    )

    if (
        resource_type == "media"
        or any(urlparse(url).path.endswith(x)
               for x in MEDIA_EXTENSIONS)
        or content_type.startswith("audio/")
        or content_type.startswith("video/")
        or "mpegurl" in content_type
        or "dash+xml" in content_type
    ):
        return "media"

    if (
        resource_type in ("xhr", "fetch")
        or "json" in content_type
    ):
        return "api"

    return "other"


# =========================
# BROWSER ANALYZER
# =========================

async def main():

    if not START_URL:
        raise ValueError("TARGET_URL is missing.")

    validate_target(START_URL)

    start_origin = urlparse(START_URL).netloc.lower()

    async with async_playwright() as p:

        browser = await p.chromium.launch(
            headless=True
        )

        context = await browser.new_context(
            ignore_https_errors=False
        )

        page = await context.new_page()

        current_page = {"url": START_URL}

        async def on_request(request):

            try:
                raw_url = request.url
                safe_url = normalize_url(raw_url)

                if not safe_url:
                    return

                parsed = urlparse(raw_url)

                item = {
                    "url": safe_url,
                    "method": request.method,
                    "resource_type": request.resource_type,
                    "page": current_page["url"],
                    "status": None,
                    "content_type": None,
                    "size": None,
                    "classification": None
                }

                requests_data.append(item)
                domains.add(parsed.netloc)

                request_items[id(request)] = item

            except Exception as e:
                errors.append(str(e))

        async def on_response(response):

            try:
                item = request_items.get(
                    id(response.request)
                )

                if not item:
                    return

                item["status"] = response.status

                headers = await response.all_headers()

                item["content_type"] = headers.get(
                    "content-type", ""
                )

                item["size"] = headers.get(
                    "content-length"
                )

            except Exception:
                pass

        request_items = {}

        page.on("request", on_request)
        page.on("response", on_response)

        queue = [START_URL]

        while queue and len(visited) < MAX_PAGES:

            url = queue.pop(0)

            normalized = normalize_url(url)

            if not normalized or normalized in visited:
                continue

            if urlparse(normalized).netloc.lower() != start_origin:
                continue

            visited.add(normalized)

            current_page["url"] = normalized

            print("Analyzing:", normalized)

            try:

                response = await page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=PAGE_TIMEOUT
                )

                await page.wait_for_timeout(
                    WAIT_AFTER_LOAD
                )

                title = await page.title()

                status = (
                    response.status
                    if response else None
                )

                pages_data.append({
                    "url": normalized,
                    "title": title,
                    "status": status
                })

                links = await page.locator(
                    "a[href]"
                ).evaluate_all(
                    """elements =>
                        elements.map(el => el.href)
                    """
                )

                for link in links:

                    target = normalize_url(link)

                    if (
                        target
                        and urlparse(target).netloc.lower() == start_origin
                        and target not in visited
                        and target not in queue
                    ):
                        queue.append(target)

            except Exception as e:

                errors.append({
                    "page": normalized,
                    "error": str(e)[:300]
                })

                print("Page error:", str(e)[:200])

        await browser.close()


# =========================
# REPORT GENERATOR
# =========================

def generate_reports():

    os.makedirs(OUTPUT_DIR, exist_ok=True)

    for item in requests_data:
        item["classification"] = classify_resource(item)

    api_requests = [
        x for x in requests_data
        if x["classification"] == "api"
    ]

    media_resources = [
        x for x in requests_data
        if x["classification"] == "media"
    ]

    external_domains = sorted(
        domains - {
            urlparse(START_URL).netloc
        }
    )

    report = {
        "website": normalize_url(START_URL),
        "summary": {
            "pages_visited": len(pages_data),
            "total_requests": len(requests_data),
            "api_requests": len(api_requests),
            "media_resources": len(media_resources),
            "domains": len(domains)
        },
        "pages": pages_data,
        "domains": sorted(domains),
        "external_domains": external_domains,
        "api_requests": api_requests,
        "media_resources": media_resources,
        "all_requests": requests_data,
        "errors": errors
    }

    # JSON report
    with open(
        f"{OUTPUT_DIR}/analysis.json",
        "w",
        encoding="utf-8"
    ) as f:

        json.dump(
            report,
            f,
            indent=2,
            ensure_ascii=False
        )

    # API CSV
    api_fields = [
        "url",
        "method",
        "status",
        "resource_type",
        "content_type",
        "size",
        "page",
        "classification"
    ]

    with open(
        f"{OUTPUT_DIR}/api-list.csv",
        "w",
        newline="",
        encoding="utf-8"
    ) as f:

        writer = csv.DictWriter(
            f,
            fieldnames=api_fields,
            extrasaction="ignore"
        )

        writer.writeheader()
        writer.writerows(api_requests)

    # Media CSV
    media_fields = [
        "url",
        "resource_type",
        "content_type",
        "size",
        "status",
        "page",
        "classification"
    ]

    with open(
        f"{OUTPUT_DIR}/media-list.csv",
        "w",
        newline="",
        encoding="utf-8"
    ) as f:

        writer = csv.DictWriter(
            f,
            fieldnames=media_fields,
            extrasaction="ignore"
        )

        writer.writeheader()
        writer.writerows(media_resources)

    # All requests CSV
    all_fields = [
        "url",
        "method",
        "status",
        "resource_type",
        "content_type",
        "size",
        "page",
        "classification"
    ]

    with open(
        f"{OUTPUT_DIR}/all-requests.csv",
        "w",
        newline="",
        encoding="utf-8"
    ) as f:

        writer = csv.DictWriter(
            f,
            fieldnames=all_fields,
            extrasaction="ignore"
        )

        writer.writeheader()
        writer.writerows(requests_data)

    print("\n==========================")
    print("ANALYSIS COMPLETED")
    print("==========================")
    print("Pages:", len(pages_data))
    print("Requests:", len(requests_data))
    print("API calls:", len(api_requests))
    print("Media:", len(media_resources))
    print("Domains:", len(domains))
    print("==========================")


# =========================
# RUN
# =========================

if __name__ == "__main__":

    try:
        asyncio.run(main())
        generate_reports()

    except Exception as e:
        print("ANALYZER FAILED:", str(e))
        raise
