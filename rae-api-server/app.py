"""Local REST API server that turns any website URL into a live JSON API."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import re
import sys
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

from extractor import extract_from_har, extract_website_json, normalize_url
from tunnel import TunnelManager

IS_VERCEL = bool(os.environ.get("VERCEL"))
IS_FROZEN = getattr(sys, "frozen", False)
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
BASE_DIR = Path(sys.executable).resolve().parent if IS_FROZEN else Path(__file__).resolve().parent

if IS_VERCEL:
    DATA_ROOT = Path("/tmp/snapapi/data")
elif IS_FROZEN:
    _local_app = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    DATA_ROOT = _local_app / "SnapAPI" / "data"
else:
    DATA_ROOT = BASE_DIR / "data"

DATA_DIR = DATA_ROOT / "sites"
CONFIG_FILE = DATA_ROOT / "config.json"

TEMPLATES_DIR = BUNDLE_DIR / "templates"
EXTENSION_DIR = BUNDLE_DIR / "rae-extension" if (BUNDLE_DIR / "rae-extension").exists() else BASE_DIR.parent / "rae-extension"
BIN_DIR = BUNDLE_DIR / "bin" if (BUNDLE_DIR / "bin").exists() else BASE_DIR / "bin"
EXE_PATH = BASE_DIR / "dist" / "SnapAPI.exe" if not IS_FROZEN else Path(sys.executable).resolve()
RETENTION_DAYS = 7

tunnel_manager = TunnelManager(BIN_DIR)


def _load_config() -> dict[str, str]:
    if CONFIG_FILE.exists():
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    return {"public_domain": os.environ.get("SNAPAPI_PUBLIC_URL", ""), "tunnel_token": os.environ.get("SNAPAPI_TUNNEL_TOKEN", "")}


def _save_config(cfg: dict[str, str]) -> None:
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def _get_effective_base(request_base: str) -> tuple[str, str | None]:
    cfg = _load_config()
    custom_domain = (cfg.get("public_domain") or "").strip().rstrip("/")
    if custom_domain:
        if not custom_domain.startswith(("http://", "https://")):
            custom_domain = f"https://{custom_domain}"
        return custom_domain, custom_domain
    public_base = tunnel_manager.get_public_url()
    return (public_base or request_base), public_base

DATA_DIR.mkdir(parents=True, exist_ok=True)
TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def cleanup_expired_sites() -> int:
    """Delete any saved site API older than RETENTION_DAYS (7 days)."""
    now = _utcnow()
    removed = 0
    for path in list(DATA_DIR.glob("*.json")):
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue

        expires_at = _parse_iso(rec.get("expires_at"))
        if expires_at is None:
            created_at = _parse_iso(rec.get("created_at"))
            if created_at is not None:
                expires_at = created_at + timedelta(days=RETENTION_DAYS)

        if expires_at is not None and now >= expires_at:
            path.unlink(missing_ok=True)
            removed += 1
    return removed


async def _periodic_cleanup_loop() -> None:
    while True:
        cleanup_expired_sites()
        await asyncio.sleep(3600)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    cleanup_expired_sites()
    if not IS_VERCEL and os.environ.get("RAE_AUTO_TUNNEL", "1") == "1":
        cfg = _load_config()
        tunnel_manager.start(8787, tunnel_token=cfg.get("tunnel_token"))
    task = asyncio.create_task(_periodic_cleanup_loop())
    try:
        yield
    finally:
        task.cancel()
        tunnel_manager.stop()


app = FastAPI(
    title="SnapAPI — Website to Live JSON API",
    description="SnapAPI: Turn any website URL into a live Postman-ready JSON API endpoint with 7-day retention.",
    version="1.2.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class GenerateRequest(BaseModel):
    url: str = Field(..., description="Target website URL")
    goal: str = Field(default="", description="Optional extraction goal or label")
    include_links: bool = Field(default=True)
    include_images: bool = Field(default=True)
    render_js: bool | None = Field(default=None, description="Force Playwright JS rendering (None = auto)")
    max_pages: int = Field(default=3, ge=1, le=10, description="Max pagination pages to scrape (1-10)")
    owner_id: str | None = Field(default=None, description="Per-extension/browser user ID")
    client_capture: dict[str, Any] | None = Field(
        default=None,
        description="Optional live DOM/network data captured directly by the browser extension",
    )


class HarImportRequest(BaseModel):
    url: str = Field(default="", description="Target website URL")
    goal: str = Field(default="", description="Optional label")
    har: dict[str, Any] = Field(..., description="HAR JSON object")


def _resolve_owner_id(request: Request, explicit_owner: str | None = None) -> str:
    raw = (explicit_owner or request.headers.get("X-Owner-Id") or request.query_params.get("owner_id") or "").strip()
    cleaned = re.sub(r"[^a-zA-Z0-9_-]", "", raw)
    return cleaned[:64] if cleaned else "default"


def _make_site_id(url: str, owner_id: str = "default") -> str:
    parsed = urlparse(url)
    host = re.sub(r"[^a-zA-Z0-9]+", "-", parsed.netloc.lower()).strip("-") or "site"
    digest = hashlib.sha256(f"{owner_id}:{url}".encode("utf-8")).hexdigest()[:8]
    return f"{host[:32]}-{digest}"


def _site_file(site_id: str) -> Path:
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", site_id)
    if not safe_id:
        raise HTTPException(status_code=400, detail="Invalid site_id")
    return DATA_DIR / f"{safe_id}.json"


def _load_site(site_id: str) -> dict[str, Any]:
    cleanup_expired_sites()
    path = _site_file(site_id)
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"Site API '{site_id}' not found or expired")
    return json.loads(path.read_text(encoding="utf-8"))


def _save_site(site_id: str, record: dict[str, Any]) -> None:
    path = _site_file(site_id)
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")


def _build_client_snippets(base_url: str, site_id: str, target_url: str) -> dict[str, str]:
    endpoint = f"{base_url}/v1/{site_id}"
    python_code = f'''"""Auto-generated API client for {target_url}."""

import requests

API_ENDPOINT = "{endpoint}"


def fetch_site_data(refresh: bool = False, section: str | None = None) -> dict:
    """Fetch structured JSON data for {target_url}."""
    params = {{}}
    if refresh:
        params["refresh"] = "true"
    if section:
        params["section"] = section
    response = requests.get(API_ENDPOINT, params=params, timeout=30)
    response.raise_for_status()
    return response.json()


if __name__ == "__main__":
    data = fetch_site_data()
    print(data.get("metadata", {{}}).get("title"))
    print("Keys:", list(data.keys()))
'''
    js_code = f'''// Auto-generated API client for {target_url}
const API_ENDPOINT = "{endpoint}";

export async function fetchSiteData({{ refresh = false, section = null }} = {{}}) {{
  const url = new URL(API_ENDPOINT);
  if (refresh) url.searchParams.set("refresh", "true");
  if (section) url.searchParams.set("section", section);
  const res = await fetch(url.toString());
  if (!res.ok) throw new Error(`API error: ${{res.status}}`);
  return res.json();
}}
'''
    curl_code = f'curl -s "{endpoint}"'
    return {"python": python_code, "javascript": js_code, "curl": curl_code}


def _summarize_data(data: dict[str, Any]) -> dict[str, Any]:
    content = data.get("content") or {}
    structured = data.get("structured_data") or {}
    listings = data.get("listings") or {}
    return {
        "title": (data.get("metadata") or {}).get("title", ""),
        "products_count": len(listings.get("products") or []),
        "places_count": len(listings.get("places") or []),
        "cards_count": len(listings.get("cards") or []),
        "headings_count": sum(len(v) for v in (content.get("headings") or {}).values()),
        "paragraphs_count": len(content.get("paragraphs") or []),
        "links_count": len(content.get("links") or []),
        "images_count": len(content.get("images") or []),
        "tables_count": len(content.get("tables") or []),
        "json_ld_count": len(structured.get("json_ld") or []),
        "discovered_apis_count": len(data.get("discovered_apis") or []),
    }


def _remaining_time_str(expires_at_iso: str | None) -> str:
    exp = _parse_iso(expires_at_iso)
    if not exp:
        return "7d 0h"
    delta = exp - _utcnow()
    if delta.total_seconds() <= 0:
        return "Expired"
    days = delta.days
    hours = delta.seconds // 3600
    mins = (delta.seconds % 3600) // 60
    if days > 0:
        return f"{days}d {hours}h"
    return f"{hours}h {mins}m"


@app.get("/", response_class=HTMLResponse)
async def landing_page() -> HTMLResponse:
    index_path = TEMPLATES_DIR / "index.html"
    if index_path.exists():
        return HTMLResponse(index_path.read_text(encoding="utf-8"))
    return HTMLResponse("<h1>Reverse API Engineer</h1><p>Landing page template missing.</p>")


@app.get("/admin", response_class=HTMLResponse)
async def admin_dashboard() -> HTMLResponse:
    admin_path = TEMPLATES_DIR / "admin.html"
    if admin_path.exists():
        return HTMLResponse(admin_path.read_text(encoding="utf-8"))
    return HTMLResponse("<h1>Admin Dashboard</h1><p>Admin template missing.</p>")


@app.get("/download/extension")
async def download_extension() -> StreamingResponse:
    if not EXTENSION_DIR.exists():
        raise HTTPException(status_code=404, detail="Extension folder not found")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for file_path in EXTENSION_DIR.rglob("*"):
            if file_path.is_file():
                zf.write(file_path, arcname=file_path.relative_to(EXTENSION_DIR))
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="snapapi-browser-extension.zip"'},
    )


@app.get("/download/exe")
async def download_exe() -> FileResponse:
    if not EXE_PATH.exists():
        raise HTTPException(status_code=404, detail="SnapAPI.exe not built yet")
    return FileResponse(
        path=EXE_PATH,
        media_type="application/vnd.microsoft.portable-executable",
        filename="SnapAPI.exe",
    )


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "snapapi-server",
        "retention_days": RETENTION_DAYS,
        "tunnel": tunnel_manager.status(),
    }


@app.get("/api/tunnel/status")
async def tunnel_status() -> dict[str, str | None]:
    return tunnel_manager.status()


class DomainConfigRequest(BaseModel):
    public_domain: str = Field(default="", description="Custom HTTPS domain e.g. https://api.snapapi.in")
    tunnel_token: str = Field(default="", description="Optional Cloudflare Named Tunnel token")


@app.get("/api/config")
async def get_config() -> dict[str, str]:
    cfg = _load_config()
    return {
        "public_domain": cfg.get("public_domain", ""),
        "has_tunnel_token": "true" if cfg.get("tunnel_token") else "false",
    }


@app.post("/api/config")
async def update_config(payload: DomainConfigRequest) -> dict[str, Any]:
    cfg = {
        "public_domain": payload.public_domain.strip().rstrip("/"),
        "tunnel_token": payload.tunnel_token.strip(),
    }
    _save_config(cfg)
    if cfg["tunnel_token"]:
        tunnel_manager.stop()
        tunnel_manager.start(8787, tunnel_token=cfg["tunnel_token"])
    return {"status": "saved", "public_domain": cfg["public_domain"], "tunnel": tunnel_manager.status()}


@app.post("/api/tunnel/start")
async def tunnel_start() -> dict[str, str | None]:
    cfg = _load_config()
    return tunnel_manager.start(8787, tunnel_token=cfg.get("tunnel_token"))


@app.post("/api/tunnel/stop")
async def tunnel_stop() -> dict[str, str | None]:
    return tunnel_manager.stop()


@app.post("/api/generate")
async def generate_api(payload: GenerateRequest, request: Request) -> dict[str, Any]:
    cleanup_expired_sites()
    try:
        normalized_url = normalize_url(payload.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        extracted = await extract_website_json(
            normalized_url,
            include_links=payload.include_links,
            include_images=payload.include_images,
            render_js=payload.render_js,
            max_pages=payload.max_pages,
        )
    except httpx.HTTPStatusError as exc:
        if payload.client_capture:
            extracted = {
                "url": normalized_url,
                "domain": urlparse(normalized_url).netloc,
                "fetched_at": _utcnow().isoformat(),
                "status_code": exc.response.status_code,
                "content_type": "text/html (extension-fallback)",
                "is_direct_json": False,
                "metadata": payload.client_capture.get("metadata", {}),
                "structured_data": payload.client_capture.get("structured_data", {}),
                "content": payload.client_capture.get("content", {}),
                "discovered_apis": payload.client_capture.get("discovered_apis", []),
            }
        else:
            raise HTTPException(
                status_code=502,
                detail=f"Target site returned HTTP {exc.response.status_code}",
            ) from exc
    except httpx.RequestError as exc:
        if payload.client_capture:
            extracted = {
                "url": normalized_url,
                "domain": urlparse(normalized_url).netloc,
                "fetched_at": _utcnow().isoformat(),
                "status_code": 200,
                "content_type": "text/html (extension-capture)",
                "is_direct_json": False,
                "metadata": payload.client_capture.get("metadata", {}),
                "structured_data": payload.client_capture.get("structured_data", {}),
                "content": payload.client_capture.get("content", {}),
                "discovered_apis": payload.client_capture.get("discovered_apis", []),
            }
        else:
            raise HTTPException(status_code=502, detail=f"Failed to fetch URL: {exc}") from exc
    except Exception as exc:
        if payload.client_capture:
            extracted = {
                "url": normalized_url,
                "domain": urlparse(normalized_url).netloc,
                "fetched_at": _utcnow().isoformat(),
                "status_code": 200,
                "content_type": "text/html (extension-capture)",
                "is_direct_json": False,
                "metadata": payload.client_capture.get("metadata", {}),
                "structured_data": payload.client_capture.get("structured_data", {}),
                "content": payload.client_capture.get("content", {}),
                "discovered_apis": payload.client_capture.get("discovered_apis", []),
            }
        else:
            raise HTTPException(status_code=500, detail=f"Extraction failed: {exc}") from exc

    if payload.client_capture:
        ext_apis = payload.client_capture.get("discovered_apis") or []
        existing_urls = {a.get("url") for a in extracted.get("discovered_apis", [])}
        for api_item in ext_apis:
            if api_item.get("url") and api_item["url"] not in existing_urls:
                extracted.setdefault("discovered_apis", []).append(api_item)
        if payload.client_capture.get("listings"):
            ext_listings = payload.client_capture["listings"]
            cur_listings = extracted.setdefault("listings", {})
            for key in ("products", "places", "cards", "aria_labels"):
                if ext_listings.get(key) and len(ext_listings[key]) > len(cur_listings.get(key) or []):
                    cur_listings[key] = ext_listings[key]
        if payload.client_capture.get("live_dom_extra"):
            extracted["live_dom_extra"] = payload.client_capture["live_dom_extra"]

    owner_id = _resolve_owner_id(request, payload.owner_id)
    site_id = _make_site_id(extracted["url"], owner_id)
    base_url = str(request.base_url).rstrip("/")
    effective_base, public_base = _get_effective_base(base_url)
    now = _utcnow()
    expires_at = now + timedelta(days=RETENTION_DAYS)

    # Preserve hit count if regenerating an existing site_id
    existing_hits = 0
    existing_file = _site_file(site_id)
    if existing_file.exists():
        try:
            existing_hits = json.loads(existing_file.read_text(encoding="utf-8")).get("hits", 0)
        except (OSError, json.JSONDecodeError):
            pass

    record = {
        "site_id": site_id,
        "owner_id": owner_id,
        "url": extracted["url"],
        "goal": payload.goal,
        "include_links": payload.include_links,
        "include_images": payload.include_images,
        "created_at": now.isoformat(),
        "expires_at": expires_at.isoformat(),
        "hits": existing_hits,
        "data": extracted,
    }
    _save_site(site_id, record)

    return {
        "site_id": site_id,
        "api_endpoint": f"{effective_base}/v1/{site_id}",
        "local_endpoint": f"{base_url}/v1/{site_id}",
        "live_endpoint": f"{public_base}/v1/{site_id}" if public_base else None,
        "refresh_endpoint": f"{effective_base}/v1/{site_id}?refresh=true",
        "client_endpoint": f"{effective_base}/api/sites/{site_id}/client",
        "expires_at": record["expires_at"],
        "retention_days": RETENTION_DAYS,
        "summary": _summarize_data(extracted),
        "clients": _build_client_snippets(effective_base, site_id, extracted["url"]),
        "data": extracted,
    }


@app.post("/api/har-to-api")
async def har_to_api(payload: HarImportRequest, request: Request) -> dict[str, Any]:
    cleanup_expired_sites()
    apis = extract_from_har(payload.har)
    target_url = payload.url or (apis[0]["url"] if apis else "https://har-capture.local")
    site_id = _make_site_id(f"har:{target_url}")
    base_url = str(request.base_url).rstrip("/")
    now = _utcnow()
    expires_at = now + timedelta(days=RETENTION_DAYS)

    extracted = {
        "url": target_url,
        "domain": urlparse(target_url).netloc or "har-capture.local",
        "fetched_at": now.isoformat(),
        "status_code": 200,
        "content_type": "application/har+json",
        "is_direct_json": False,
        "metadata": {"title": f"HAR API Capture ({len(apis)} endpoints)"},
        "structured_data": {},
        "content": {},
        "discovered_apis": apis,
    }
    record = {
        "site_id": site_id,
        "url": target_url,
        "goal": payload.goal,
        "include_links": False,
        "include_images": False,
        "created_at": now.isoformat(),
        "expires_at": expires_at.isoformat(),
        "hits": 0,
        "data": extracted,
    }
    _save_site(site_id, record)

    return {
        "site_id": site_id,
        "api_endpoint": f"{base_url}/api/sites/{site_id}",
        "expires_at": record["expires_at"],
        "endpoints_found": len(apis),
        "clients": _build_client_snippets(base_url, site_id, target_url),
        "data": extracted,
    }


@app.get("/api/sites")
async def list_sites(request: Request, owner_id: str | None = Query(default=None)) -> dict[str, Any]:
    purged = cleanup_expired_sites()
    resolved_owner = _resolve_owner_id(request, owner_id)
    base_url = str(request.base_url).rstrip("/")
    effective_base, public_base = _get_effective_base(base_url)
    items = []
    total_hits = 0
    for path in sorted(DATA_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        rec_owner = rec.get("owner_id") or "default"
        if rec_owner != resolved_owner:
            continue
        site_id = rec.get("site_id", path.stem)
        created_at = rec.get("created_at")
        expires_at = rec.get("expires_at")
        if not expires_at and created_at:
            dt = _parse_iso(created_at)
            if dt:
                expires_at = (dt + timedelta(days=RETENTION_DAYS)).isoformat()
        hits = int(rec.get("hits", 0))
        total_hits += hits
        items.append({
            "site_id": site_id,
            "url": rec.get("url"),
            "goal": rec.get("goal", ""),
            "created_at": created_at,
            "expires_at": expires_at,
            "expires_in": _remaining_time_str(expires_at),
            "hits": hits,
            "api_endpoint": f"{effective_base}/v1/{site_id}",
            "local_endpoint": f"{base_url}/v1/{site_id}",
            "live_endpoint": f"{public_base}/v1/{site_id}" if public_base else None,
            "summary": _summarize_data(rec.get("data") or {}),
        })
    return {
        "count": len(items),
        "total_hits": total_hits,
        "retention_days": RETENTION_DAYS,
        "purged_expired": purged,
        "tunnel": tunnel_manager.status(),
        "sites": items,
    }


@app.get("/v1/{site_id}")
@app.get("/api/sites/{site_id}")
async def get_site_api(
    site_id: str,
    refresh: bool = Query(default=False, description="Re-fetch live website data"),
    section: str | None = Query(
        default=None,
        description="Optional section: metadata, structured_data, content, discovered_apis",
    ),
) -> Any:
    record = _load_site(site_id)
    data = record["data"]

    if refresh and record.get("url"):
        data = await extract_website_json(
            record["url"],
            include_links=record.get("include_links", True),
            include_images=record.get("include_images", True),
        )
        record["data"] = data
        record["updated_at"] = _utcnow().isoformat()

    record["hits"] = int(record.get("hits", 0)) + 1
    record["last_accessed_at"] = _utcnow().isoformat()
    _save_site(site_id, record)

    if section:
        if section not in data:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown section '{section}'. Available: {list(data.keys())}",
            )
        return {
            "site_id": site_id,
            "url": record.get("url"),
            "section": section,
            "expires_at": record.get("expires_at"),
            "data": data[section],
        }

    return data


@app.get("/api/sites/{site_id}/client")
async def get_site_client(site_id: str, request: Request) -> dict[str, Any]:
    record = _load_site(site_id)
    base_url = str(request.base_url).rstrip("/")
    return {
        "site_id": site_id,
        "url": record.get("url"),
        "clients": _build_client_snippets(base_url, site_id, record.get("url", "")),
    }


@app.delete("/api/sites/{site_id}")
async def delete_site(site_id: str, request: Request, owner_id: str | None = Query(default=None)) -> dict[str, str]:
    path = _site_file(site_id)
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"Site API '{site_id}' not found")
    rec = json.loads(path.read_text(encoding="utf-8"))
    resolved_owner = _resolve_owner_id(request, owner_id)
    if (rec.get("owner_id") or "default") != resolved_owner:
        raise HTTPException(status_code=403, detail="Not authorized to delete another user's site API")
    path.unlink()
    return {"status": "deleted", "site_id": site_id}
