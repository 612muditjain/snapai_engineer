const CLOUD_API_BASE = "https://snapai-ten.vercel.app";
const LOCAL_API_BASE = "http://127.0.0.1:8787";
let API_BASE = CLOUD_API_BASE;
const extApi = globalThis.browser || globalThis.chrome;

const urlInput = document.getElementById("urlInput");
const goalInput = document.getElementById("goalInput");
const useTabBtn = document.getElementById("useTabBtn");
const includeLinks = document.getElementById("includeLinks");
const includeImages = document.getElementById("includeImages");
const captureLiveDom = document.getElementById("captureLiveDom");
const maxPagesSelect = document.getElementById("maxPagesSelect");
const generateBtn = document.getElementById("generateBtn");
const serverBadge = document.getElementById("serverBadge");
const statusBox = document.getElementById("statusBox");
const resultSection = document.getElementById("resultSection");
const savedStandaloneSection = document.getElementById("savedStandaloneSection");

const apiEndpointText = document.getElementById("apiEndpointText");
const copyEndpointBtn = document.getElementById("copyEndpointBtn");
const openEndpointBtn = document.getElementById("openEndpointBtn");
const summaryGrid = document.getElementById("summaryGrid");
const jsonOutput = document.getElementById("jsonOutput");
const jsonSizeLabel = document.getElementById("jsonSizeLabel");
const copyJsonBtn = document.getElementById("copyJsonBtn");
const downloadJsonBtn = document.getElementById("downloadJsonBtn");
const clientCodeOutput = document.getElementById("clientCodeOutput");
const copyClientBtn = document.getElementById("copyClientBtn");
const savedList = document.getElementById("savedList");
const savedListStandalone = document.getElementById("savedListStandalone");
const refreshSavedBtn = document.getElementById("refreshSavedBtn");

let currentResult = null;
let currentLang = "python";
let serverOnline = false;
let ownerId = null;

async function getOwnerId() {
  if (ownerId) return ownerId;
  try {
    const stored = await extApi.storage.local.get(["rae_owner_id"]);
    if (stored?.rae_owner_id) {
      ownerId = stored.rae_owner_id;
    } else {
      ownerId = "ext-" + (crypto.randomUUID ? crypto.randomUUID() : Math.random().toString(36).slice(2));
      await extApi.storage.local.set({ rae_owner_id: ownerId });
    }
  } catch {
    ownerId = localStorage.getItem("rae_owner_id") || ("ext-" + Math.random().toString(36).slice(2));
    localStorage.setItem("rae_owner_id", ownerId);
  }
  const adminLink = document.getElementById("adminDashLink");
  if (adminLink) adminLink.href = `${API_BASE}/admin?owner_id=${encodeURIComponent(ownerId)}`;
  return ownerId;
}

function showStatus(msg, type = "info") {
  statusBox.textContent = msg;
  statusBox.className = `status ${type}`;
  statusBox.classList.remove("hidden");
}

function hideStatus() {
  statusBox.classList.add("hidden");
}

function updateQuickNavLinks() {
  document.querySelectorAll(".quick-nav a").forEach((a) => {
    if (a.id === "adminDashLink" && ownerId) {
      a.href = `${API_BASE}/admin?owner_id=${encodeURIComponent(ownerId)}`;
    } else if (a.textContent.includes("Landing")) {
      a.href = `${API_BASE}/`;
    } else if (a.textContent.includes("Docs")) {
      a.href = `${API_BASE}/docs`;
    }
  });
}

async function checkServerHealth() {
  for (const base of [LOCAL_API_BASE, CLOUD_API_BASE]) {
    try {
      const res = await fetch(`${base}/health`, { method: "GET" });
      if (res.ok) {
        API_BASE = base;
        serverOnline = true;
        serverBadge.textContent = base === LOCAL_API_BASE ? "Local Server Online" : "Cloud API Online";
        serverBadge.className = "badge badge-online";
        updateQuickNavLinks();
        await loadSavedSites();
        return true;
      }
    } catch {
      // Try next backend
    }
  }
  serverOnline = false;
  serverBadge.textContent = "Offline (Tab Mode)";
  serverBadge.className = "badge badge-offline";
  return false;
}

async function getActiveTab() {
  const [tab] = await extApi.tabs.query({ active: true, currentWindow: true });
  return tab;
}

async function fillCurrentTabUrl() {
  const tab = await getActiveTab();
  if (tab?.url && tab.url.startsWith("http")) {
    urlInput.value = tab.url;
  }
}

async function captureActiveTabDom() {
  const tab = await getActiveTab();
  if (!tab?.id || !tab.url?.startsWith("http")) return null;

  try {
    const [{ result }] = await extApi.scripting.executeScript({
      target: { tabId: tab.id },
      func: () => {
        const clean = (s) => (s || "").replace(/\s+/g, " ").trim();
        const og = {};
        const twitter = {};
        let description = "";
        document.querySelectorAll("meta").forEach((m) => {
          const name = (m.getAttribute("name") || "").toLowerCase();
          const prop = (m.getAttribute("property") || "").toLowerCase();
          const content = m.getAttribute("content") || "";
          if (!content) return;
          if (name === "description") description = content;
          else if (prop.startsWith("og:")) og[prop.slice(3)] = content;
          else if (name.startsWith("twitter:")) twitter[name.slice(8)] = content;
        });

        const jsonLd = [];
        document.querySelectorAll('script[type="application/ld+json"]').forEach((s) => {
          try {
            jsonLd.push(JSON.parse(s.textContent));
          } catch {}
        });

        let nextData = null;
        const nextEl = document.getElementById("__NEXT_DATA__");
        if (nextEl) {
          try {
            nextData = JSON.parse(nextEl.textContent);
          } catch {}
        }

        const headings = {};
        for (let i = 1; i <= 6; i++) {
          const items = Array.from(document.querySelectorAll(`h${i}`))
            .map((h) => clean(h.innerText))
            .filter(Boolean);
          if (items.length) headings[`h${i}`] = items;
        }

        const paragraphs = Array.from(document.querySelectorAll("p"))
          .map((p) => clean(p.innerText))
          .filter(Boolean);

        const links = Array.from(document.querySelectorAll("a[href]"))
          .map((a) => ({
            text: clean(a.innerText),
            href: a.href,
            external: new URL(a.href, location.href).host !== location.host,
          }))
          .filter((l) => l.href.startsWith("http"));

        const images = Array.from(document.querySelectorAll("img[src]")).map((img) => ({
          src: img.src,
          alt: clean(img.alt),
          width: img.naturalWidth || img.width || null,
          height: img.naturalHeight || img.height || null,
        }));

        const tables = Array.from(document.querySelectorAll("table")).map((tbl) => {
          const headers = Array.from(tbl.querySelectorAll("thead th, thead td")).map((c) =>
            clean(c.innerText)
          );
          const rows = Array.from(tbl.querySelectorAll("tbody tr, tr")).map((tr) =>
            Array.from(tr.querySelectorAll("td, th")).map((c) => clean(c.innerText))
          ).filter((r) => r.length > 0);
          return { headers, rows };
        });

        // Deep listings: Amazon products, Google Maps places, and generic cards
        const products = [];
        document.querySelectorAll('[data-component-type="s-search-result"], [data-asin]').forEach((el) => {
          const asin = (el.getAttribute("data-asin") || "").trim();
          if (!asin && el.getAttribute("data-component-type") !== "s-search-result") return;
          const titleEl = el.querySelector("h2 a span, h2 span, .a-size-medium, .a-size-base-plus");
          const linkEl = el.querySelector("h2 a[href], a.a-link-normal[href]");
          const priceEl = el.querySelector(".a-price .a-offscreen, .a-price-whole");
          const ratingEl = el.querySelector(".a-icon-alt, [aria-label*='out of 5 stars']");
          const reviewsEl = el.querySelector("[aria-label*='ratings'], .a-size-base.s-underline-text");
          const imgEl = el.querySelector("img.s-image, img");
          const title = clean(titleEl?.innerText);
          if (!title && !asin) return;
          products.push({
            asin: asin || null,
            title,
            price: clean(priceEl?.innerText) || null,
            rating: clean(ratingEl?.innerText) || ratingEl?.getAttribute("aria-label") || null,
            reviews_count: clean(reviewsEl?.innerText) || null,
            image: imgEl?.src || null,
            url: linkEl?.href || null,
            raw_text: clean(el.innerText),
          });
        });

        const places = [];
        const seenPlaces = new Set();
        document.querySelectorAll('[role="article"], .Nv2PK, a[href*="/maps/place/"]').forEach((el) => {
          let aria = clean(el.getAttribute("aria-label"));
          let href = el.getAttribute("href") || "";
          if (!href) {
            const a = el.querySelector('a[href*="/maps/place/"]');
            if (a) {
              href = a.href || "";
              if (!aria) aria = clean(a.getAttribute("aria-label"));
            }
          }
          const nameEl = el.querySelector(".qBF1Pd, .fontHeadlineSmall, [role='heading'], h3");
          const name = clean(nameEl?.innerText) || aria;
          if (!name || seenPlaces.has(name)) return;
          seenPlaces.add(name);
          const ratingEl = el.querySelector(".MW4etd, [aria-label*='stars']");
          const reviewsEl = el.querySelector(".UY7F9");
          places.push({
            name,
            rating: clean(ratingEl?.innerText) || ratingEl?.getAttribute("aria-label") || null,
            reviews: clean(reviewsEl?.innerText).replace(/[()]/g, "") || null,
            details: clean(el.innerText),
            url: href ? new URL(href, location.href).href : null,
          });
        });

        const cards = [];
        if (!products.length && !places.length) {
          document.querySelectorAll("article, [class*='product'], [class*='card'], [class*='item'], [class*='result']").forEach((el) => {
            if (cards.length >= 100) return;
            const text = clean(el.innerText);
            if (text.length < 15 || text.length > 1500) return;
            const a = el.querySelector("a[href]");
            const img = el.querySelector("img[src]");
            const h = el.querySelector("h1, h2, h3, h4");
            cards.push({
              title: clean(h?.innerText) || null,
              text,
              url: a?.href || null,
              image: img?.src || null,
            });
          });
        }

        const ariaLabels = Array.from(
          new Set(
            Array.from(document.querySelectorAll("[aria-label]"))
              .map((e) => clean(e.getAttribute("aria-label")))
              .filter(Boolean)
          )
        ).slice(0, 200);

        const discoveredApis = [];
        try {
          performance.getEntriesByType("resource").forEach((entry) => {
            if (
              entry.initiatorType === "fetch" ||
              entry.initiatorType === "xmlhttprequest" ||
              /\/api\/|\/graphql|\.json(\?|$)/i.test(entry.name)
            ) {
              discoveredApis.push({ url: entry.name, source: `browser_${entry.initiatorType}` });
            }
          });
        } catch {}

        return {
          url: location.href,
          domain: location.host,
          fetched_at: new Date().toISOString(),
          status_code: 200,
          content_type: "text/html (live-dom)",
          is_direct_json: false,
          metadata: {
            title: document.title,
            description,
            canonical: document.querySelector('link[rel="canonical"]')?.href || "",
            language: document.documentElement.lang || "",
            open_graph: og,
            twitter,
          },
          structured_data: {
            json_ld: jsonLd,
            next_data: nextData,
          },
          listings: {
            products,
            places,
            cards,
            aria_labels: ariaLabels,
          },
          content: {
            headings,
            paragraphs,
            links,
            images,
            tables,
            full_text: clean(document.body?.innerText || ""),
          },
          discovered_apis: discoveredApis,
        };
      },
    });
    return result;
  } catch {
    return null;
  }
}

function renderResult(res) {
  currentResult = res;
  resultSection.classList.remove("hidden");
  savedStandaloneSection.classList.add("hidden");

  apiEndpointText.textContent = res.api_endpoint || "Local Browser Capture (Start server for live URL)";
  openEndpointBtn.disabled = !res.api_endpoint?.startsWith("http");

  const summary = res.summary || {};
  const stats = [
    ["Products", summary.products_count ?? (res.data?.listings?.products?.length || 0)],
    ["Places", summary.places_count ?? (res.data?.listings?.places?.length || 0)],
    ["Cards", summary.cards_count ?? (res.data?.listings?.cards?.length || 0)],
    ["Links", summary.links_count ?? 0],
    ["Images", summary.images_count ?? 0],
    ["APIs Found", summary.discovered_apis_count ?? 0],
  ];
  summaryGrid.innerHTML = stats
    .map(
      ([lbl, val]) =>
        `<div class="stat"><div class="stat-val">${val}</div><div class="stat-lbl">${lbl}</div></div>`
    )
    .join("");

  const prettyJson = JSON.stringify(res.data, null, 2);
  jsonOutput.textContent = prettyJson;
  jsonSizeLabel.textContent = `${(new Blob([prettyJson]).size / 1024).toFixed(1)} KB`;

  renderClientCode();
}

function renderClientCode() {
  if (!currentResult?.clients) {
    clientCodeOutput.textContent = "# Start rae-api-server to generate live API client code.";
    return;
  }
  clientCodeOutput.textContent = currentResult.clients[currentLang] || "";
}

async function loadSavedSites() {
  if (!serverOnline) return;
  try {
    const oid = await getOwnerId();
    const res = await fetch(`${API_BASE}/api/sites`, {
      headers: { "X-Owner-Id": oid },
    });
    if (!res.ok) return;
    const payload = await res.json();
    const sites = payload.sites || [];

    const html = sites.length
      ? sites
          .map(
            (s) => `
          <div class="saved-item">
            <div class="saved-item-info">
              <div class="saved-item-url" title="${s.url}">${s.url}</div>
              <div class="saved-item-meta">${s.api_endpoint}</div>
            </div>
            <button class="btn btn-small btn-secondary load-site-btn" data-id="${s.site_id}">Open</button>
          </div>`
          )
          .join("")
      : '<p class="muted">No saved APIs yet.</p>';

    savedList.innerHTML = html;
    savedListStandalone.innerHTML = html;

    document.querySelectorAll(".load-site-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const siteId = btn.dataset.id;
        const [dataRes, clientRes] = await Promise.all([
          fetch(`${API_BASE}/api/sites/${siteId}`),
          fetch(`${API_BASE}/api/sites/${siteId}/client`),
        ]);
        const data = await dataRes.json();
        const clientPayload = await clientRes.json();
        renderResult({
          site_id: siteId,
          api_endpoint: `${API_BASE}/api/sites/${siteId}`,
          clients: clientPayload.clients,
          summary: {
            headings_count: Object.values(data.content?.headings || {}).reduce((a, b) => a + b.length, 0),
            paragraphs_count: (data.content?.paragraphs || []).length,
            links_count: (data.content?.links || []).length,
            images_count: (data.content?.images || []).length,
            json_ld_count: (data.structured_data?.json_ld || []).length,
            discovered_apis_count: (data.discovered_apis || []).length,
          },
          data,
        });
        urlInput.value = data.url || "";
        activateTab("json");
      });
    });
  } catch {
    // Ignore
  }
}

function activateTab(tabName) {
  document.querySelectorAll(".tab").forEach((t) => {
    t.classList.toggle("active", t.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("active", p.id === `tab-${tabName}`);
  });
}

document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => activateTab(tab.dataset.tab));
});

document.querySelectorAll(".pill").forEach((pill) => {
  pill.addEventListener("click", () => {
    currentLang = pill.dataset.lang;
    document.querySelectorAll(".pill").forEach((p) => p.classList.remove("active"));
    pill.classList.add("active");
    renderClientCode();
  });
});

useTabBtn.addEventListener("click", fillCurrentTabUrl);
refreshSavedBtn.addEventListener("click", loadSavedSites);

generateBtn.addEventListener("click", async () => {
  hideStatus();
  const targetUrl = urlInput.value.trim();
  if (!targetUrl) {
    showStatus("Please enter a website URL first.", "error");
    return;
  }

  generateBtn.disabled = true;
  generateBtn.textContent = "Extracting & Building API...";

  try {
    let clientCapture = null;
    if (captureLiveDom.checked) {
      const tab = await getActiveTab();
      if (tab?.url && targetUrl.includes(new URL(tab.url).host)) {
        clientCapture = await captureActiveTabDom();
      }
    }

    const isOnline = await checkServerHealth();
    if (isOnline) {
      const oid = await getOwnerId();
      const response = await fetch(`${API_BASE}/api/generate`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Owner-Id": oid,
        },
        body: JSON.stringify({
          url: targetUrl,
          goal: goalInput.value.trim(),
          include_links: includeLinks.checked,
          include_images: includeImages.checked,
          max_pages: Number(maxPagesSelect?.value || 3),
          owner_id: oid,
          client_capture: clientCapture,
        }),
      });

      const payload = await response.json();
      if (!response.ok) {
        throw new Error(payload.detail || `Server error (${response.status})`);
      }

      renderResult(payload);
      await loadSavedSites();
      showStatus("API generated and full JSON extracted successfully!", "info");
    } else if (clientCapture) {
      renderResult({
        api_endpoint: "Offline Mode (Run rae-api-server for live REST endpoint)",
        summary: {
          headings_count: Object.values(clientCapture.content?.headings || {}).reduce((a, b) => a + b.length, 0),
          paragraphs_count: (clientCapture.content?.paragraphs || []).length,
          links_count: (clientCapture.content?.links || []).length,
          images_count: (clientCapture.content?.images || []).length,
          json_ld_count: (clientCapture.structured_data?.json_ld || []).length,
          discovered_apis_count: (clientCapture.discovered_apis || []).length,
        },
        data: clientCapture,
      });
      showStatus("Extracted JSON from active tab (local API server is offline).", "info");
    } else {
      throw new Error(
        "Local API server is offline. Run start_server.bat in rae-api-server or open the target URL in your active tab."
      );
    }
  } catch (err) {
    showStatus(err.message || "Failed to generate API", "error");
  } finally {
    generateBtn.disabled = false;
    generateBtn.textContent = "Generate API & Extract JSON";
  }
});

copyEndpointBtn.addEventListener("click", async () => {
  if (!currentResult?.api_endpoint) return;
  await navigator.clipboard.writeText(currentResult.api_endpoint);
  copyEndpointBtn.textContent = "Copied!";
  setTimeout(() => (copyEndpointBtn.textContent = "Copy"), 1200);
});

openEndpointBtn.addEventListener("click", () => {
  if (currentResult?.api_endpoint?.startsWith("http")) {
    extApi.tabs.create({ url: currentResult.api_endpoint });
  }
});

copyJsonBtn.addEventListener("click", async () => {
  if (!currentResult?.data) return;
  await navigator.clipboard.writeText(JSON.stringify(currentResult.data, null, 2));
  copyJsonBtn.textContent = "Copied!";
  setTimeout(() => (copyJsonBtn.textContent = "Copy JSON"), 1200);
});

downloadJsonBtn.addEventListener("click", () => {
  if (!currentResult?.data) return;
  const blob = new Blob([JSON.stringify(currentResult.data, null, 2)], {
    type: "application/json",
  });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `${currentResult.site_id || "website-data"}.json`;
  a.click();
  URL.revokeObjectURL(url);
});

copyClientBtn.addEventListener("click", async () => {
  if (!currentResult?.clients?.[currentLang]) return;
  await navigator.clipboard.writeText(currentResult.clients[currentLang]);
  copyClientBtn.textContent = "Copied!";
  setTimeout(() => (copyClientBtn.textContent = "Copy Code"), 1200);
});

(async () => {
  await getOwnerId();
  await fillCurrentTabUrl();
  await checkServerHealth();
})();
