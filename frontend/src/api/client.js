const APP_BASENAME = (import.meta.env.VITE_APP_BASENAME || "").replace(/\/$/, "");
const BASE = import.meta.env.VITE_API_BASE || (APP_BASENAME ? `${APP_BASENAME}/api` : "/api");
const HEALTH_URL = import.meta.env.VITE_HEALTH_URL || (APP_BASENAME ? `${APP_BASENAME}/health` : "/health");
const LOGIN_PATH = APP_BASENAME ? `${APP_BASENAME}/login` : "/login";
const MAX_UPLOAD_DIMENSION = 1600;
const JPEG_UPLOAD_QUALITY = 0.82;

// Feldnamen aus FastAPI-Validierungsfehlern, wie sie im Formular heissen.
const FIELD_LABELS = {
  set_number: "Setnummer",
  set_name: "Bezeichnung",
  product_group: "Warengruppe",
  search_query: "Such-Query",
  theme: "Thema",
  buy_platform: "Kaufplattform",
  sell_platform: "Verkaufsplattform",
  condition: "Zustand",
  storage_location: "Lagerort",
  length_cm: "Länge",
  width_cm: "Breite",
  height_cm: "Höhe",
  weight_kg: "Gewicht",
  name: "Klasse",
  price_eur: "Preis",
  max_weight_kg: "Höchstgewicht",
  liability_eur: "Haftung",
  valid_from: "Gültig ab",
  valid_to: "Gültig bis",
  source_url: "Quelle",
  checked_on: "Stand",
};

// detail ist meistens ein String, beim 409 auf /valuation/run ein Objekt
// ({message, run_id}) und bei einem 422 von FastAPI eine Liste von
// Validierungsfehlern ({loc, msg}) — sonst landet "[object Object]" oder nur
// "API Error 422" im UI.
function formatErrorDetail(detail) {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((entry) => {
        const field = Array.isArray(entry?.loc) ? entry.loc[entry.loc.length - 1] : null;
        const message = String(entry?.msg || "").replace(/^Value error, /, "");
        // "body" als letzter loc-Teil kommt von model_validator-Fehlern ohne Feldbezug.
        const label = field && field !== "body" ? FIELD_LABELS[field] || field : null;
        return label ? `${label}: ${message}` : message;
      })
      .filter(Boolean)
      .join("; ");
  }
  return detail?.message;
}

async function request(path, options = {}) {
  const res = await fetch(`${BASE}${path}`, {
    headers: { "Content-Type": "application/json", ...options.headers },
    ...options,
  });
  if (!res.ok) {
    if (res.status === 401 && !path.startsWith("/auth/login")) {
      window.location.href = LOGIN_PATH;
      return;
    }
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    const detailMessage = formatErrorDetail(err.detail);
    const error = new Error(detailMessage || `API Error ${res.status}`);
    error.status = res.status;
    throw error;
  }
  return res.json();
}

function fileToDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error(`Datei konnte nicht gelesen werden: ${file.name}`));
    reader.readAsDataURL(file);
  });
}

async function optimizeImageFile(file) {
  if (file.type === "image/gif") {
    return file;
  }

  const needsResize = typeof createImageBitmap === "function" && file.type.startsWith("image/");
  if (!needsResize) {
    return file;
  }

  try {
    const bitmap = await createImageBitmap(file);
    const longestSide = Math.max(bitmap.width, bitmap.height);
    const scale = longestSide > MAX_UPLOAD_DIMENSION ? MAX_UPLOAD_DIMENSION / longestSide : 1;
    const targetWidth = Math.max(1, Math.round(bitmap.width * scale));
    const targetHeight = Math.max(1, Math.round(bitmap.height * scale));

    if (scale === 1 && file.size <= 2 * 1024 * 1024) {
      return file;
    }

    const canvas = document.createElement("canvas");
    canvas.width = targetWidth;
    canvas.height = targetHeight;
    const ctx = canvas.getContext("2d");
    if (!ctx) {
      return file;
    }
    ctx.drawImage(bitmap, 0, 0, targetWidth, targetHeight);

    const convertedBlob = await new Promise((resolve) => {
      canvas.toBlob(resolve, "image/jpeg", JPEG_UPLOAD_QUALITY);
    });
    if (typeof bitmap.close === "function") {
      bitmap.close();
    }

    if (!convertedBlob) {
      return file;
    }

    const optimizedName = file.name.replace(/\.[^.]+$/, "") || "foto";
    return new File([convertedBlob], `${optimizedName}.jpg`, {
      type: "image/jpeg",
      lastModified: file.lastModified,
    });
  } catch {
    return file;
  }
}

export const api = {
  // Auth
  login: (password) => request("/auth/login", { method: "POST", body: JSON.stringify({ password }) }),
  logout: () => request("/auth/logout", { method: "POST" }),
  checkAuth: () => request("/auth/check"),

  // Health
  health: () => fetch(HEALTH_URL).then((r) => r.json()),
  pipelineStatus: () => request("/system/status"),

  // Analysis
  analyze: (data) => request("/analysis/analyze", { method: "POST", body: JSON.stringify(data) }),
  lookupSet: (setNumber) => request(`/analysis/lookup/${setNumber}`),
  lookupCode: (code) => request("/analysis/lookup-code", { method: "POST", body: JSON.stringify({ code }) }),
  parseUrl: (url) => request("/analysis/parse-url", { method: "POST", body: JSON.stringify({ url }) }),
  auctionMaxBid: (data) => request("/analysis/auction-max-bid", { method: "POST", body: JSON.stringify(data) }),
  sellerCheck: (sellerUrl) => request("/analysis/seller-check", { method: "POST", body: JSON.stringify({ seller_url: sellerUrl }) }),
  analyzeMulti: (data) => request("/analysis/analyze-multi", { method: "POST", body: JSON.stringify(data) }),
  analysisHistory: () => request("/analysis/history"),

  // Auctions
  listAuctionWatch: () => request("/auctions/"),
  latestAuctionDiscovery: () => request("/auctions/discovery-results"),
  // Catawiki-Scan ueber den Heimrechner (Server ist bei Catawiki gesperrt).
  remoteScanStatus: () => request("/remote-scan/status"),
  requestRemoteScan: () => request("/remote-scan/request", { method: "POST" }),
  addAuctionWatch: (data) => request("/auctions/", { method: "POST", body: JSON.stringify(data) }),
  updateAuctionWatch: (id, data) => request(`/auctions/${id}`, { method: "PATCH", body: JSON.stringify(data) }),
  refreshAuctionWatch: (id) => request(`/auctions/${id}/refresh`, { method: "POST" }),
  removeAuctionWatch: (id) => request(`/auctions/${id}`, { method: "DELETE" }),
  discoverAuctions: (data) => request("/auctions/discover", { method: "POST", body: JSON.stringify(data) }),

  // Feedback
  feedbackPerformance: () => request("/feedback/performance"),

  // Scout
  scoutQuick: (setNumber) => request(`/scout/quick/${setNumber}`),
  scoutScan: (data) => request("/scout/scan", { method: "POST", body: JSON.stringify(data) }),
  feedList: (setNumbers) =>
    request("/scout/scan", {
      method: "POST",
      body: JSON.stringify({ set_numbers: setNumbers, min_roi: 0, cached_only: true }),
    }),
  // Abwahl: das Inserat bleibt aus dem Feed draussen, auch wenn der naechste
  // Scan es wiederfindet. Titel und Preis wandern mit, damit die Liste der
  // Ausgeblendeten lesbar bleibt, wenn das Angebot vom Markt ist.
  dismissOffer: (deal) =>
    request("/scout/dismiss", {
      method: "POST",
      body: JSON.stringify({
        platform: deal.platform,
        offer_url: deal.offer_url,
        offer_title: deal.offer_title,
        set_number: deal.set_number,
        price_eur: deal.price,
      }),
    }),
  // Deep-Link aus dem Telegram-Alert: /checker?offer=<id>
  offerForChecker: (id) => request(`/scout/offers/${id}`),
  // decision: "BOUGHT" | "REJECTED" | null (zuruecknehmen)
  decideOffer: (id, decision) =>
    request(`/scout/offers/${id}/decision`, { method: "POST", body: JSON.stringify({ decision }) }),
  listDismissed: () => request("/scout/dismissed"),
  restoreOffer: (id) => request(`/scout/dismissed/${id}`, { method: "DELETE" }),

  // Sets
  listSets: (params) => request(`/sets/?${new URLSearchParams(params)}`),
  getSet: (setNumber) => request(`/sets/${setNumber}`),

  // Inventory
  // Google-Fotos-Picker (#42)
  googlePhotosStatus: () => request("/google-photos/status"),
  googlePhotosAuthStart: () => request("/google-photos/auth/start", { method: "POST" }),
  googlePhotosAuthComplete: (callbackUrl) =>
    request("/google-photos/auth/complete", { method: "POST", body: JSON.stringify({ callback_url: callbackUrl }) }),
  googlePhotosCreateSession: () => request("/google-photos/session", { method: "POST" }),
  googlePhotosPoll: () => request("/google-photos/session"),
  googlePhotosImport: () => request("/google-photos/session/import", { method: "POST" }),
  googlePhotosCancel: () => request("/google-photos/session", { method: "DELETE" }),

  listInventory: (params = {}) => request(`/inventory/?${new URLSearchParams(params)}`),
  listPlatforms: () => request("/inventory/platforms"),
  addInventory: (data) => request("/inventory/", { method: "POST", body: JSON.stringify(data) }),
  updateInventory: (id, data) => request(`/inventory/${id}`, { method: "PATCH", body: JSON.stringify(data) }),
  sellInventory: (id, data) => request(`/inventory/${id}/sell`, { method: "POST", body: JSON.stringify(data) }),
  deleteInventory: (id) => request(`/inventory/${id}`, { method: "DELETE" }),
  // Foto-first-Anlage (Spec: KI-Anbindung): leerer Entwurf -> Foto-Analyse -> Bestaetigung.
  createDraft: () => request("/inventory/draft", { method: "POST" }),
  analyzeItem: (id, hints) =>
    request(`/inventory/${id}/analyze`, { method: "POST", body: JSON.stringify({ hints: hints || null }) }),
  confirmItem: (id) => request(`/inventory/${id}/confirm`, { method: "POST" }),
  revalueItem: (id) => request(`/inventory/${id}/revalue`, { method: "POST" }),
  uploadInventoryPhotos: async (id, files) => {
    const optimizedFiles = await Promise.all(files.map((file) => optimizeImageFile(file)));
    const photos = await Promise.all(
      optimizedFiles.map(async (file) => ({
        filename: file.name,
        content_type: file.type,
        data_url: await fileToDataUrl(file),
      })),
    );
    return request(`/inventory/${id}/photos`, { method: "POST", body: JSON.stringify({ photos }) });
  },
  deleteInventoryPhoto: (itemId, photoId) => request(`/inventory/${itemId}/photos/${photoId}`, { method: "DELETE" }),
  makePrimaryInventoryPhoto: (itemId, photoId) => request(`/inventory/${itemId}/photos/${photoId}/make-primary`, { method: "POST" }),
  // Offizielles Set-Bild aus dem Katalog (docs/rebrickable.md); ohne Key kein Knopf.
  catalogStatus: () => request("/catalog/status"),
  addOfficialImage: (itemId) => request(`/inventory/${itemId}/photos/official`, { method: "POST" }),
  inventoryPhotoUrl: (itemId, photoId) => `${BASE}/inventory/${itemId}/photos/${photoId}`,
  portfolioSummary: () => request("/inventory/summary"),
  goalProgress: () => request("/goals/progress"),
  // Verkaufs-Cockpit im Inventar-Kopf: ohne Foto, Entwuerfe bereit, Einstell-Auftraege heute, Naechste 3.
  salesCockpit: () => request("/inventory/cockpit"),
  inventoryHistory: () => request("/inventory/history"),
  listListings: (itemId) => request(`/inventory/${itemId}/listings`),
  createListing: (itemId, data) => request(`/inventory/${itemId}/listings`, { method: "POST", body: JSON.stringify(data) }),
  // KI-Anzeigentexte (Spec: KI-Anbindung): Entwurf schreiben/neu schreiben lassen.
  prepareListing: (itemId, platform, price) =>
    request(`/inventory/${itemId}/listings/prepare`, { method: "POST", body: JSON.stringify({ platform, price: price ?? null }) }),
  activateListing: (itemId, listingId, data) =>
    request(`/inventory/${itemId}/listings/${listingId}/activate`, { method: "POST", body: JSON.stringify(data) }),
  refreshListingText: (itemId, listingId) =>
    request(`/inventory/${itemId}/listings/${listingId}/refresh-text`, { method: "POST" }),
  // confirmEbay: Sebastian hat den Schreibzugriff auf eBay im Dialog bestätigt (#49).
  updateListing: (itemId, listingId, data, confirmEbay = false) =>
    request(`/inventory/${itemId}/listings/${listingId}?confirm_ebay=${confirmEbay}`, {
      method: "PATCH",
      body: JSON.stringify(data),
    }),
  endListing: (itemId, listingId, confirmEbay = false) =>
    request(`/inventory/${itemId}/listings/${listingId}/end?confirm_ebay=${confirmEbay}`, { method: "POST" }),
  deleteListing: (itemId, listingId) => request(`/inventory/${itemId}/listings/${listingId}`, { method: "DELETE" }),
  // Kleinanzeigen per Browser (Nachtrag ADR 0002): Auftrag, Freigabe, Abbruch. Kein Loeschen.
  requestPosting: (itemId, listingId, dryRun) =>
    request(`/inventory/${itemId}/listings/${listingId}/posting-jobs`, { method: "POST", body: JSON.stringify({ dry_run: !!dryRun }) }),
  listPostingJobs: (itemId, listingId) => request(`/inventory/${itemId}/listings/${listingId}/posting-jobs`),
  postingOverview: () => request("/listings/posting-jobs"),
  approvePosting: (jobId) => request(`/listings/posting-jobs/${jobId}/approve`, { method: "POST" }),
  cancelPosting: (jobId) => request(`/listings/posting-jobs/${jobId}/cancel`, { method: "POST" }),
  // eBay Sell API (Nachtrag ADR 0002): Status ohne Secrets, Einstellen auf Klick
  ebayStatus: () => request("/listings/ebay/status"),
  publishOnEbay: (itemId, listingId, confirmEbay = false) =>
    request(`/inventory/${itemId}/listings/${listingId}/ebay/publish?confirm_ebay=${confirmEbay}`, { method: "POST" }),
  sendEbayTracking: (itemId, listingId, data, confirmEbay = false) =>
    request(`/inventory/${itemId}/listings/${listingId}/ebay/tracking?confirm_ebay=${confirmEbay}`, {
      method: "POST",
      body: JSON.stringify(data),
    }),
  // Tages-Check (PR 3): faellige Anpassungen und die drei Antworten auf einen Vorschlag.
  dueAdjustments: () => request("/listings/due"),
  acceptSuggestion: (itemId, listingId, confirmEbay = false) =>
    request(`/inventory/${itemId}/listings/${listingId}/suggestion/accept?confirm_ebay=${confirmEbay}`, { method: "POST" }),
  snoozeSuggestion: (itemId, listingId) =>
    request(`/inventory/${itemId}/listings/${listingId}/suggestion/snooze`, { method: "POST" }),
  dismissSuggestion: (itemId, listingId) =>
    request(`/inventory/${itemId}/listings/${listingId}/suggestion/dismiss`, { method: "POST" }),
  splitInventory: (itemId, splitQuantity) =>
    request(`/inventory/${itemId}/split`, { method: "POST", body: JSON.stringify({ split_quantity: splitQuantity }) }),
  listProductGroups: () => request("/inventory/product-groups"),
  startValuationRun: () => request("/inventory/valuation/run", { method: "POST" }),
  listValuationRuns: (limit = 20) => request(`/inventory/valuation/runs?limit=${limit}`),
  getValuationRun: (id) => request(`/inventory/valuation/runs/${id}`),
  lookupInventory: (setNumber) =>
    request(`/inventory/lookup?set_number=${encodeURIComponent(setNumber)}`),

  // Versandvergleich (#52, docs/versand.md)
  shippingTariffs: () => request("/shipping/tariffs"),
  saveShippingTariffs: (tariffs) => request("/shipping/tariffs", { method: "PUT", body: JSON.stringify({ tariffs }) }),
  resetShippingTariffs: () => request("/shipping/tariffs", { method: "DELETE" }),
  shippingExamples: () => request("/shipping/examples"),
  compareShipping: (parcel) => request(`/shipping/compare?${new URLSearchParams(parcel)}`),
  itemShipping: (itemId, value) => request(`/shipping/items/${itemId}${value > 0 ? `?value_eur=${value}` : ""}`),
  saveItemParcel: (itemId, parcel) =>
    request(`/shipping/items/${itemId}/parcel`, { method: "PUT", body: JSON.stringify(parcel) }),

  // Startseite (#50). finishTask: nur 90-Tage-Pruefung (mit Antwort) und Kaeufernachricht.
  dashboard: () => request("/dashboard"),
  finishTask: (taskId, resolution = null) =>
    request(`/tasks/${taskId}/done`, { method: "POST", body: JSON.stringify({ resolution }) }),

  // Settings
  listSettings: (category) => request(`/settings/${category ? `?category=${category}` : ""}`),
  updateSettings: (updates) => request("/settings/", { method: "PUT", body: JSON.stringify(updates) }),
  salesModes: () => request("/settings/sales-modes"),
  testTelegram: () => request("/settings/test-telegram", { method: "POST" }),

  // Watchlist
  listWatchlist: () => request("/watchlist/"),
  addWatchlist: (data) => request("/watchlist/", { method: "POST", body: JSON.stringify(data) }),
  removeWatchlist: (id) => request(`/watchlist/${id}`, { method: "DELETE" }),
};
