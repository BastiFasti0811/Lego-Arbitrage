import { api } from "../api/client";
import { locationLabel } from "../components/inventory/inventoryFormat";

// Hilfen fuer den Inserat-Weg: vorbereiten, kopieren, Fotos holen, filtern.
// ADR 0002: hier wird nie etwas eingestellt, nur zugearbeitet.

export const PLATFORM_LABELS = { KLEINANZEIGEN: "Kleinanzeigen", EBAY: "eBay" };
export const RUNNING_STATUSES = ["ACTIVE", "PAUSED"];

const DAY_MS = 86_400_000;

export function platformCreateUrl(item, platform) {
  if (platform === "EBAY") {
    const keyword = item.set_number ? `LEGO ${item.set_number}` : item.set_name;
    return `https://www.ebay.de/sell/create?${new URLSearchParams({ keyword, LH_BIN: "1" })}`;
  }
  return "https://www.kleinanzeigen.de/p-anzeige-aufgeben.html";
}

export function listingClipboardText(listing) {
  return [listing.title, listing.body].filter(Boolean).join("\n\n");
}

// Nach einem langen KI-Aufruf kann der Browser das Schreiben verweigern
// (Fenster nicht mehr im Fokus); der Aufrufer bietet dann den Knopf an.
export async function copyListingText(listing) {
  try {
    await navigator.clipboard.writeText(listingClipboardText(listing));
    return true;
  } catch {
    return false;
  }
}

// "Inserat vorbereiten" (POST /inventory/{id}/listings/prepare): Entwurf mit
// Text und Preisvorschlag anlegen oder den vorhandenen nehmen, Text in die
// Zwischenablage. Eingestellt wird von Hand oder per Einstell-Auftrag
// (ADR 0002). Gemeinsamer Weg fuer "Verkaufen" am Posten und "Naechste 3".
// Liefert true bei Erfolg; Fehler meldet der Toast.
export async function prepareListingWithToast(itemId, platform, toast) {
  try {
    const result = await api.prepareListing(itemId, platform, null);
    if (result.warning) toast.warning(result.warning);
    const copied = await copyListingText(result.listing);
    const label = PLATFORM_LABELS[platform];
    const price = `${Math.round(result.listing.current_price)}\u20ac`;
    toast.success(
      copied
        ? `${label}: Entwurf bereit, Text kopiert (${price})`
        : `${label}: Entwurf bereit (${price}) — Text im Fenster kopieren`,
    );
    return true;
  } catch (err) {
    toast.error(`Inserat nicht vorbereitet: ${err.message}`);
    return false;
  }
}

function photoExtension(photo) {
  const fromName = /\.([a-z0-9]{2,5})$/i.exec(photo.original_filename || "");
  if (fromName) return fromName[1].toLowerCase();
  const fromType = /^image\/([a-z0-9]+)/i.exec(photo.content_type || "");
  return fromType ? fromType[1].replace("jpeg", "jpg") : "jpg";
}

// Das offizielle Set-Bild ist ein Zusatzbild und zaehlt nirgends als eigenes
// Foto. Dieselben Regeln wie im Backend (app/domain/photos.py).
export function isOfficialPhoto(photo) {
  return photo.kind === "official";
}

export function ownPhotos(item) {
  return (item.photos || []).filter((photo) => !isOfficialPhoto(photo));
}

// Bilder fuer die Anzeige: eigene zuerst, das offizielle zuletzt, nie allein.
// eBay verbietet Standardbilder bei gebrauchten Artikeln.
export function photosForListing(item, platform) {
  const own = ownPhotos(item);
  if (own.length === 0) return [];
  if (platform === "EBAY" && !["NEW_SEALED", "NEW_OPEN_BOX"].includes(item.condition)) return own;
  return [...own, ...item.photos.filter(isOfficialPhoto)];
}

// Laedt die Bilder der Anzeige einzeln herunter, Titelbild zuerst. Chrome fragt
// beim ersten Mal, ob die Seite mehrere Dateien laden darf.
export function downloadPhotos(item, platform) {
  const photos = photosForListing(item, platform);
  const base = (item.set_number || item.set_name || `posten-${item.id}`).replace(/[^\w-]+/g, "_").slice(0, 40);
  photos.forEach((photo, index) => {
    setTimeout(() => {
      const link = document.createElement("a");
      link.href = api.inventoryPhotoUrl(item.id, photo.id);
      const suffix = isOfficialPhoto(photo) ? "-offiziell" : "";
      link.download = `${base}-${index + 1}${suffix}.${photoExtension(photo)}`;
      document.body.appendChild(link);
      link.click();
      link.remove();
    }, index * 300);
  });
  return photos.length;
}

export function openListing(item, platform) {
  return (item.listings || []).find(
    (x) => x.platform === platform && (RUNNING_STATUSES.includes(x.status) || x.status === "DRAFT"),
  );
}

// Tage seit der aeltesten laufenden Anzeige, null ohne laufende Anzeige.
export function daysListed(item, now = Date.now()) {
  const dates = (item.listings || [])
    .filter((x) => RUNNING_STATUSES.includes(x.status) && x.listed_at)
    .map((x) => new Date(x.listed_at).getTime());
  if (dates.length === 0) return null;
  return Math.max(0, Math.floor((now - Math.min(...dates)) / DAY_MS));
}

export function isListed(item) {
  return (item.listings || []).some((x) => RUNNING_STATUSES.includes(x.status));
}

export function hasDraft(item) {
  return (item.listings || []).some((x) => x.status === "DRAFT");
}

// Eigene Fotos; externer Foto-Link und offizielles Bild zaehlen nicht, eingestellt wird
// nur mit Foto (Backend: app.services.sales_cockpit, ka_posting).
export function hasPhoto(item) {
  return ownPhotos(item).length > 0;
}

// Ohne Kiste kein Listing (Backend: check_item_can_be_listed).
export function hasLocation(item) {
  return Boolean(item.location_box);
}

// Bereit zum Einstellen: Entwurf mit Preis, Foto und Kiste, noch keine laufende
// Anzeige. Dieselbe Regel zaehlt der Inventar-Kopf ("Entwuerfe bereit").
export function isReadyToPost(item) {
  return (
    hasPhoto(item) &&
    hasLocation(item) &&
    !isListed(item) &&
    (item.listings || []).some((x) => x.status === "DRAFT" && Number(x.current_price) > 0)
  );
}

export const LISTING_FILTERS = [
  { value: "", label: "Alle" },
  { value: "unlisted", label: "Nicht inseriert" },
  { value: "draft", label: "Entwurf vorbereitet" },
  { value: "ready", label: "Bereit zum Einstellen" },
  { value: "listed", label: "Inseriert" },
  { value: "listed14", label: "Inseriert seit über 14 Tagen" },
  { value: "listed30", label: "Inseriert seit über 30 Tagen" },
];

export function matchesListingFilter(item, filter, now = Date.now()) {
  switch (filter) {
    case "unlisted":
      return !isListed(item);
    case "draft":
      return !isListed(item) && hasDraft(item);
    case "ready":
      return isReadyToPost(item);
    case "listed":
      return isListed(item);
    case "listed14":
      return (daysListed(item, now) ?? -1) > 14;
    case "listed30":
      return (daysListed(item, now) ?? -1) > 30;
    default:
      return true;
  }
}

export const PHOTO_FILTERS = [
  { value: "", label: "Alle" },
  { value: "without", label: "Ohne Foto" },
  { value: "with", label: "Mit Foto" },
];

export function matchesPhotoFilter(item, filter) {
  if (filter === "without") return !hasPhoto(item);
  if (filter === "with") return hasPhoto(item);
  return true;
}

export const LOCATION_FILTERS = [
  { value: "", label: "Alle" },
  { value: "without", label: "Ohne Kiste" },
  { value: "with", label: "Mit Kiste" },
];

export function matchesLocationFilter(item, filter) {
  if (filter === "without") return !hasLocation(item);
  if (filter === "with") return hasLocation(item);
  return true;
}

// Alle Listen-Filter zusammen; Typ und Warengruppe filtert schon das Backend.
export function filterInventory(
  items,
  { listingFilter = "", photoFilter = "", locationFilter = "", search = "" } = {},
  now = Date.now(),
) {
  return (items || []).filter(
    (item) =>
      matchesListingFilter(item, listingFilter, now) &&
      matchesPhotoFilter(item, photoFilter) &&
      matchesLocationFilter(item, locationFilter) &&
      matchesSearch(item, search),
  );
}

function normalize(value) {
  return (value || "").toString().toLocaleLowerCase("de-DE");
}

// Jedes Wort muss irgendwo vorkommen: "falcon b03" findet den Falken in Kiste B03.
export function matchesSearch(item, query) {
  const words = normalize(query).split(/\s+/).filter(Boolean);
  if (words.length === 0) return true;
  const haystack = normalize(
    [
      item.sku, item.set_number, item.set_name, item.theme, item.product_group,
      locationLabel(item), item.storage_location, item.notes,
    ].join(" "),
  );
  return words.every((word) => haystack.includes(word));
}
