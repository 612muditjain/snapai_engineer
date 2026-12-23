"""Website-to-JSON extraction, Playwright JS rendering, and API discovery engine."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import re
import sys
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

HAS_PLAYWRIGHT = importlib.util.find_spec("playwright") is not None

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/132.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Cache-Control": "max-age=0",
}

ALT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 14; Pixel 8) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/132.0.0.0 Mobile Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-IN,en-US;q=0.9,en;q=0.8",
}

API_URL_PATTERN = re.compile(
    r"""(?:https?://[^\s"'`<>]+|/api/[^\s"'`<>]+|/v\d+/[^\s"'`<>]+|/graphql[^\s"'`<>]*)""",
    re.IGNORECASE,
)

JS_HEAVY_DOMAINS = (
    "amazon.",
    "google.com/maps",
    "maps.google.",
    "flipkart.",
    "zomato.",
    "swiggy.",
    "myntra.",
    "meesho.",
    "ajio.",
    "airbnb.",
    "booking.com",
    "indeed.",
    "naukri.",
    "linkedin.",
    "youtube.com",
)


def normalize_url(url: str) -> str:
    """Ensure URL has a valid HTTP/HTTPS scheme."""
    cleaned = url.strip()
    if not cleaned:
        raise ValueError("URL cannot be empty")
    if not re.match(r"^https?://", cleaned, re.IGNORECASE):
        cleaned = f"https://{cleaned}"
    parsed = urlparse(cleaned)
    if not parsed.netloc:
        raise ValueError(f"Invalid URL: {url}")
    return cleaned


def _clean_text(value: str | None) -> str:
    if not value:
        return ""
    return re.sub(r"\s+", " ", value).strip()


def _should_use_browser(url: str) -> bool:
    lower = url.lower()
    return any(domain in lower for domain in JS_HEAVY_DOMAINS)


def _extract_meta(soup: BeautifulSoup, base_url: str) -> dict[str, Any]:
    title_tag = soup.find("title")
    title = _clean_text(title_tag.get_text()) if title_tag else ""

    description = ""
    keywords: list[str] = []
    author = ""
    canonical = ""
    og: dict[str, str] = {}
    twitter: dict[str, str] = {}
    other_meta: dict[str, str] = {}

    for meta in soup.find_all("meta"):
        name = (meta.get("name") or "").strip().lower()
        prop = (meta.get("property") or "").strip().lower()
        content = (meta.get("content") or "").strip()
        if not content:
            continue

        if name == "description":
            description = content
        elif name == "keywords":
            keywords = [k.strip() for k in content.split(",") if k.strip()]
        elif name == "author":
            author = content
        elif prop.startswith("og:"):
            og[prop[3:]] = content
        elif name.startswith("twitter:") or prop.startswith("twitter:"):
            key = (name or prop).split(":", 1)[1]
            twitter[key] = content
        elif name:
            other_meta[name] = content

    canonical_tag = soup.find("link", rel=lambda r: r and "canonical" in r)
    if canonical_tag and canonical_tag.get("href"):
        canonical = urljoin(base_url, canonical_tag["href"])

    favicon = ""
    icon_tag = soup.find(
        "link",
        rel=lambda r: r and any("icon" in x.lower() for x in (r if isinstance(r, list) else [r])),
    )
    if icon_tag and icon_tag.get("href"):
        favicon = urljoin(base_url, icon_tag["href"])

    html_tag = soup.find("html")
    lang = html_tag.get("lang", "") if html_tag else ""

    return {
        "title": title,
        "description": description,
        "canonical": canonical,
        "language": lang,
        "favicon": favicon,
        "author": author,
        "keywords": keywords,
        "open_graph": og,
        "twitter": twitter,
        "other": other_meta,
    }


def _extract_structured_data(soup: BeautifulSoup) -> dict[str, Any]:
    json_ld: list[Any] = []
    next_data: Any = None
    embedded_json: list[dict[str, Any]] = []

    for script in soup.find_all("script"):
        script_type = (script.get("type") or "").strip().lower()
        script_id = (script.get("id") or "").strip()
        raw = (script.string or script.get_text() or "").strip()
        if not raw:
            continue

        if script_type == "application/ld+json":
            try:
                json_ld.append(json.loads(raw))
            except json.JSONDecodeError:
                pass
        elif script_id == "__NEXT_DATA__":
            try:
                next_data = json.loads(raw)
            except json.JSONDecodeError:
                pass
        elif script_type == "application/json":
            try:
                embedded_json.append({"id": script_id or None, "data": json.loads(raw)})
            except json.JSONDecodeError:
                pass

    return {
        "json_ld": json_ld,
        "next_data": next_data,
        "embedded_json": embedded_json,
    }


def _extract_listings_and_items(soup: BeautifulSoup, base_url: str) -> dict[str, Any]:
    """Extract structured product cards, Google Maps places, and repeated item listings."""
    products: list[dict[str, Any]] = []
    places: list[dict[str, Any]] = []
    cards: list[dict[str, Any]] = []

    # 1. Amazon search / product results
    for item in soup.select('[data-component-type="s-search-result"], [data-asin]'):
        asin = (item.get("data-asin") or "").strip()
        if not asin and item.get("data-component-type") != "s-search-result":
            continue
        title_el = item.select_one("h2 a span, h2 span, .a-size-medium, .a-size-base-plus")
        link_el = item.select_one("h2 a[href], a.a-link-normal[href]")
        price_el = item.select_one(".a-price .a-offscreen, .a-price-whole")
        rating_el = item.select_one(".a-icon-alt, [aria-label*='out of 5 stars']")
        reviews_el = item.select_one("[aria-label*='ratings'], .a-size-base.s-underline-text")
        img_el = item.select_one("img.s-image, img")

        title = _clean_text(title_el.get_text()) if title_el else ""
        if not title and not asin:
            continue
        products.append({
            "asin": asin or None,
            "title": title,
            "price": _clean_text(price_el.get_text()) if price_el else None,
            "rating": _clean_text(rating_el.get_text() if rating_el else "") or (rating_el.get("aria-label") if rating_el else None),
            "reviews_count": _clean_text(reviews_el.get_text()) if reviews_el else None,
            "image": img_el.get("src") if img_el else None,
            "url": urljoin(base_url, link_el["href"]) if link_el and link_el.get("href") else None,
            "raw_text": _clean_text(item.get_text(" ")),
        })

    # 2. Google Maps places / nearby results
    seen_place_names: set[str] = set()
    for el in soup.select('[role="article"], .Nv2PK, a[href*="/maps/place/"]'):
        aria = _clean_text(el.get("aria-label"))
        href = el.get("href") or ""
        if not href:
            a_tag = el.select_one('a[href*="/maps/place/"]')
            if a_tag:
                href = a_tag.get("href") or ""
                if not aria:
                    aria = _clean_text(a_tag.get("aria-label"))

        name_el = el.select_one(".qBF1Pd, .fontHeadlineSmall, [role='heading'], h3")
        name = _clean_text(name_el.get_text()) if name_el else aria
        if not name or name in seen_place_names:
            continue
        seen_place_names.add(name)

        rating_el = el.select_one(".MW4etd, [aria-label*='stars']")
        reviews_el = el.select_one(".UY7F9")
        text_lines = [_clean_text(t) for t in el.stripped_strings if _clean_text(t)]

        places.append({
            "name": name,
            "rating": _clean_text(rating_el.get_text()) if rating_el else (rating_el.get("aria-label") if rating_el else None),
            "reviews": _clean_text(reviews_el.get_text()).strip("()") if reviews_el else None,
            "details": text_lines,
            "url": urljoin(base_url, href) if href else None,
        })

    # 3. Generic repeated cards / articles / list items with links & prices
    if not products and not places:
        for card in soup.select("article, [class*='product'], [class*='card'], [class*='item'], [class*='result']")[:100]:
            text = _clean_text(card.get_text(" "))
            if len(text) < 15 or len(text) > 1500:
                continue
            a_tag = card.find("a", href=True)
            img_tag = card.find("img")
            heading_tag = card.find(["h1", "h2", "h3", "h4"])
            cards.append({
                "title": _clean_text(heading_tag.get_text()) if heading_tag else None,
                "text": text,
                "url": urljoin(base_url, a_tag["href"]) if a_tag else None,
                "image": urljoin(base_url, img_tag.get("src") or "") if img_tag and img_tag.get("src") else None,
            })

    aria_items = [
        _clean_text(el.get("aria-label"))
        for el in soup.select("[aria-label]")
        if _clean_text(el.get("aria-label"))
    ]
    # Deduplicate preserving order
    aria_items = list(dict.fromkeys(aria_items))[:200]

    return {
        "products": products,
        "places": places,
        "cards": cards,
        "aria_labels": aria_items,
    }


def _extract_content(
    soup: BeautifulSoup,
    base_url: str,
    include_links: bool = True,
    include_images: bool = True,
) -> dict[str, Any]:
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()

    base_domain = urlparse(base_url).netloc

    headings: dict[str, list[str]] = {}
    for level in range(1, 7):
        tag_name = f"h{level}"
        items = [_clean_text(h.get_text()) for h in soup.find_all(tag_name)]
        items = [item for item in items if item]
        if items:
            headings[tag_name] = items

    paragraphs = [_clean_text(p.get_text()) for p in soup.find_all("p")]
    paragraphs = [p for p in paragraphs if p]

    links: list[dict[str, Any]] = []
    if include_links:
        seen_hrefs: set[str] = set()
        for a in soup.find_all("a", href=True):
            href = urljoin(base_url, a["href"].strip())
            if href.startswith(("javascript:", "mailto:", "tel:", "#")) or href in seen_hrefs:
                continue
            seen_hrefs.add(href)
            links.append({
                "text": _clean_text(a.get_text()),
                "href": href,
                "external": urlparse(href).netloc != base_domain,
            })

    images: list[dict[str, Any]] = []
    if include_images:
        seen_srcs: set[str] = set()
        for img in soup.find_all("img"):
            src = img.get("src") or img.get("data-src") or ""
            if not src:
                continue
            full_src = urljoin(base_url, src.strip())
            if full_src in seen_srcs:
                continue
            seen_srcs.add(full_src)
            images.append({
                "src": full_src,
                "alt": _clean_text(img.get("alt")),
                "width": img.get("width"),
                "height": img.get("height"),
            })

    tables: list[dict[str, Any]] = []
    for table in soup.find_all("table"):
        headers: list[str] = []
        rows: list[list[str]] = []
        thead = table.find("thead")
        if thead:
            headers = [_clean_text(th.get_text()) for th in thead.find_all(["th", "td"])]
        for tr in table.find_all("tr"):
            cells = [_clean_text(td.get_text()) for td in tr.find_all(["td", "th"])]
            if not cells:
                continue
            if not headers and tr.find_all("th") and not rows:
                headers = cells
            else:
                rows.append(cells)
        if headers or rows:
            tables.append({"headers": headers, "rows": rows})

    lists: list[list[str]] = []
    for lst in soup.find_all(["ul", "ol"]):
        if lst.find_parent(["ul", "ol"]):
            continue
        items = [_clean_text(li.get_text()) for li in lst.find_all("li", recursive=False)]
        items = [i for i in items if i]
        if items:
            lists.append(items)

    forms: list[dict[str, Any]] = []
    for form in soup.find_all("form"):
        inputs = []
        for inp in form.find_all(["input", "select", "textarea"]):
            inputs.append({
                "tag": inp.name,
                "type": inp.get("type", "text"),
                "name": inp.get("name"),
                "id": inp.get("id"),
                "placeholder": inp.get("placeholder"),
            })
        forms.append({
            "action": urljoin(base_url, form.get("action") or ""),
            "method": (form.get("method") or "GET").upper(),
            "inputs": inputs,
        })

    body = soup.find("body") or soup
    full_text = _clean_text(body.get_text(separator=" "))

    return {
        "headings": headings,
        "paragraphs": paragraphs,
        "links": links,
        "images": images,
        "tables": tables,
        "lists": lists,
        "forms": forms,
        "full_text": full_text,
    }


def _discover_api_candidates(raw_html: str, base_url: str) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    for match in API_URL_PATTERN.findall(raw_html):
        cleaned = match.rstrip(".,;:)\\")
        if any(ext in cleaned.lower() for ext in (".png", ".jpg", ".jpeg", ".gif", ".svg", ".css", ".woff", ".ico")):
            continue
        if any(token in cleaned.lower() for token in ("/api/", "/graphql", "/v1/", "/v2/", "/v3/", ".json")):
            full_url = urljoin(base_url, cleaned)
            if full_url not in seen:
                seen.add(full_url)
                candidates.append({"url": full_url, "source": "html_script_scan"})
    return candidates[:50]


def _render_with_playwright_sync(url: str, max_pages: int = 3) -> tuple[list[str], str, int, list[dict[str, Any]]]:
    """Render JS-heavy pages using installed Chrome/Edge via sync Playwright with deep scroll & pagination."""
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    from playwright.sync_api import sync_playwright

    captured_apis: list[dict[str, Any]] = []
    seen_api_urls: set[str] = set()
    pages_html: list[str] = []

    with sync_playwright() as p:
        browser = None
        for channel in ("chrome", "msedge"):
            try:
                browser = p.chromium.launch(
                    channel=channel,
                    headless=True,
                    args=["--disable-blink-features=AutomationControlled"],
                )
                break
            except Exception:
                continue
        if browser is None:
            browser = p.chromium.launch(headless=True)

        context = browser.new_context(
            user_agent=DEFAULT_HEADERS["User-Agent"],
            viewport={"width": 1366, "height": 900},
            locale="en-US",
        )
        page = context.new_page()

        def handle_response(resp):
            try:
                ctype = (resp.headers.get("content-type") or "").lower()
                if "json" in ctype and resp.status == 200 and resp.url not in seen_api_urls:
                    seen_api_urls.add(resp.url)
                    body = resp.json()
                    captured_apis.append({
                        "url": resp.url,
                        "method": resp.request.method,
                        "status": resp.status,
                        "source": "playwright_xhr_intercept",
                        "response_json": body,
                    })
            except Exception:
                pass

        page.on("response", handle_response)

        resp = page.goto(url, wait_until="domcontentloaded", timeout=35000)
        status_code = resp.status if resp else 200
        final_url = page.url

        def deep_scroll_current_page() -> None:
            try:
                page.wait_for_load_state("networkidle", timeout=6000)
            except Exception:
                pass

            # Scroll Google Maps feed container if present, otherwise window
            prev_count = 0
            stagnant = 0
            for _ in range(12):
                scrolled_feed = page.evaluate("""() => {
                    const feed = document.querySelector('div[role="feed"]');
                    if (feed) {
                        feed.scrollTop = feed.scrollHeight;
                        return feed.querySelectorAll('[role="article"], a[href*="/maps/place/"]').length;
                    }
                    window.scrollBy(0, Math.max(window.innerHeight, 900));
                    return document.querySelectorAll('[data-component-type="s-search-result"], article').length;
                }""")
                time.sleep(1.1)
                if scrolled_feed == prev_count and scrolled_feed > 0:
                    stagnant += 1
                    if stagnant >= 2:
                        break
                else:
                    stagnant = 0
                prev_count = scrolled_feed

        for page_idx in range(max(1, min(max_pages, 10))):
            deep_scroll_current_page()
            pages_html.append(page.content())
            final_url = page.url

            if page_idx + 1 >= max_pages:
                break

            # Look for Next Page button (Amazon, generic pagination, etc.)
            next_btn = page.locator(
                "a.s-pagination-next:not(.s-pagination-disabled), "
                "a[rel='next'], "
                "a[aria-label*='Next']:not([aria-disabled='true']), "
                ".pagination a.next"
            ).first
            try:
                if next_btn.count() > 0 and next_btn.is_visible():
                    next_btn.click(timeout=5000)
                    page.wait_for_load_state("domcontentloaded", timeout=15000)
                    time.sleep(1.2)
                else:
                    break
            except Exception:
                break

        browser.close()

    return pages_html, final_url, status_code, captured_apis


async def _render_with_playwright(url: str, max_pages: int = 3) -> tuple[list[str], str, int, list[dict[str, Any]]]:
    """Run sync Playwright in a worker thread so it works on any Windows event loop."""
    return await asyncio.to_thread(_render_with_playwright_sync, url, max_pages)


def _parse_html_to_payload(
    html: str,
    final_url: str,
    status_code: int,
    content_type: str,
    include_links: bool,
    include_images: bool,
    extra_apis: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    soup = BeautifulSoup(html, "lxml")
    metadata = _extract_meta(soup, final_url)
    structured_data = _extract_structured_data(soup)
    listings = _extract_listings_and_items(soup, final_url)
    discovered_apis = _discover_api_candidates(html, final_url)
    if extra_apis:
        seen = {a.get("url") for a in discovered_apis}
        for api in extra_apis:
            if api.get("url") not in seen:
                discovered_apis.insert(0, api)

    content = _extract_content(
        soup,
        final_url,
        include_links=include_links,
        include_images=include_images,
    )

    return {
        "url": final_url,
        "domain": urlparse(final_url).netloc,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "status_code": status_code,
        "content_type": content_type,
        "is_direct_json": False,
        "metadata": metadata,
        "structured_data": structured_data,
        "listings": listings,
        "content": content,
        "discovered_apis": discovered_apis,
    }


async def extract_website_json(
    url: str,
    include_links: bool = True,
    include_images: bool = True,
    render_js: bool | None = None,
    max_pages: int = 3,
    timeout: float = 25.0,
) -> dict[str, Any]:
    """Fetch a website (with Playwright JS rendering, deep scroll, & pagination) and return full JSON."""
    normalized = normalize_url(url)
    parsed = urlparse(normalized)
    use_browser = (render_js if render_js is not None else _should_use_browser(normalized)) and HAS_PLAYWRIGHT

    if not use_browser:
        try:
            async with httpx.AsyncClient(
                headers=DEFAULT_HEADERS,
                follow_redirects=True,
                timeout=timeout,
            ) as client:
                response = await client.get(normalized)
                if response.status_code in (403, 429, 503):
                    response = await client.get(normalized, headers=ALT_HEADERS)
                response.raise_for_status()

            content_type = (response.headers.get("content-type") or "").lower()
            final_url = str(response.url)

            if "application/json" in content_type or "application/ld+json" in content_type:
                try:
                    payload = response.json()
                except ValueError:
                    payload = response.text
                return {
                    "url": final_url,
                    "domain": parsed.netloc,
                    "fetched_at": datetime.now(timezone.utc).isoformat(),
                    "status_code": response.status_code,
                    "content_type": content_type,
                    "is_direct_json": True,
                    "raw_json": payload,
                    "metadata": {"title": final_url},
                    "structured_data": {},
                    "listings": {},
                    "content": {},
                    "discovered_apis": [{"url": final_url, "source": "direct_json_endpoint"}],
                }

            parsed_payload = _parse_html_to_payload(
                response.text,
                final_url,
                response.status_code,
                content_type,
                include_links=include_links,
                include_images=include_images,
            )
            if len(parsed_payload["content"].get("full_text", "")) >= 300 or not HAS_PLAYWRIGHT:
                parsed_payload["pages_scraped"] = 1
                return parsed_payload
        except Exception:
            if render_js is False or not HAS_PLAYWRIGHT:
                raise

    pages_html, final_url, status_code, intercepted_apis = await _render_with_playwright(
        normalized, max_pages=max_pages
    )
    merged = _parse_html_to_payload(
        pages_html[0],
        final_url,
        status_code,
        "text/html (playwright-rendered)",
        include_links=include_links,
        include_images=include_images,
        extra_apis=intercepted_apis,
    )

    # Merge additional paginated pages (Amazon page 2, 3, etc.) without duplicates
    seen_asins = {p.get("asin") or p.get("title") for p in merged["listings"].get("products", [])}
    seen_places = {p.get("name") for p in merged["listings"].get("places", [])}
    seen_links = {l.get("href") for l in merged["content"].get("links", [])}
    seen_imgs = {i.get("src") for i in merged["content"].get("images", [])}

    for extra_html in pages_html[1:]:
        extra = _parse_html_to_payload(
            extra_html,
            final_url,
            status_code,
            "text/html (playwright-rendered)",
            include_links=include_links,
            include_images=include_images,
        )
        for prod in extra["listings"].get("products", []):
            key = prod.get("asin") or prod.get("title")
            if key and key not in seen_asins:
                seen_asins.add(key)
                merged["listings"]["products"].append(prod)
        for place in extra["listings"].get("places", []):
            if place.get("name") and place["name"] not in seen_places:
                seen_places.add(place["name"])
                merged["listings"]["places"].append(place)
        for card in extra["listings"].get("cards", []):
            merged["listings"]["cards"].append(card)
        for lnk in extra["content"].get("links", []):
            if lnk.get("href") not in seen_links:
                seen_links.add(lnk["href"])
                merged["content"]["links"].append(lnk)
        for img in extra["content"].get("images", []):
            if img.get("src") not in seen_imgs:
                seen_imgs.add(img["src"])
                merged["content"]["images"].append(img)

    merged["pages_scraped"] = len(pages_html)
    return merged


def extract_from_har(har_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract JSON API calls from a HAR capture (compatible with reverse-api-engineer)."""
    entries = har_data.get("log", {}).get("entries", [])
    apis: list[dict[str, Any]] = []
    for entry in entries:
        req = entry.get("request", {})
        res = entry.get("response", {})
        content = res.get("content", {})
        mime = (content.get("mimeType") or "").lower()
        text = content.get("text")
        if "json" not in mime and not (text and text.strip().startswith(("{", "["))):
            continue
        parsed_body: Any = text
        if text:
            try:
                parsed_body = json.loads(text)
            except (ValueError, TypeError):
                pass
        apis.append({
            "method": req.get("method", "GET"),
            "url": req.get("url", ""),
            "status": res.get("status", 0),
            "mime_type": mime,
            "response_json": parsed_body,
        })
    return apis
