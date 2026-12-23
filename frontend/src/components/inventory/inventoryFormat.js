// Gemeinsame Konstanten und Hilfen der Inventar-Komponenten.

export const EURO = "€";
export const PHOTO_ICON = "\u{1F4F8}";
export const BOX_ICON = "\u{1F4E6}";
export const LINK_ICON = "↗";
export const MAX_PREVIEW_PHOTOS = 4;
export const SELL_PLATFORM_QUICK_PICKS = [
  { value: "KLEINANZEIGEN", label: "Kleinanzeigen" },
  { value: "EBAY", label: "eBay" },
];

export const emptyAddForm = () => ({
  item_type: "LEGO",
  set_number: "",
  set_name: "",
  theme: "",
  product_group: "",
  buy_price: "",
  buy_shipping: "0",
  buy_date: new Date().toISOString().split("T")[0],
  buy_platform: "",
  buy_url: "",
  image_url: "",
  condition: "NEW_SEALED",
  quantity: "1",
  notes: "",
  location_box: "",
  location_slot: "",
});

// Spaltenlaengen im Backend (app/domain/stock_location.py).
export const BOX_MAX = 20;
export const SLOT_MAX = 50;

const collapse = (value) => (value || "").trim().replace(/\s+/g, " ");

// Wie normalize_box im Backend: "3", "b3" und "Kiste 3" sind dieselbe Kiste B03.
export function normalizeBox(value) {
  const text = collapse(value);
  const match = /^(?:kiste|box|b)?[\s.-]*0*(\d{1,3})$/i.exec(text);
  return match ? `B${match[1].padStart(2, "0")}` : text.toUpperCase();
}

// "B03/2" zum Vergleichen, "" ohne Kiste.
export function locationKey(item) {
  const box = normalizeBox(item.location_box);
  return box && `${box}/${collapse(item.location_slot).toUpperCase()}`;
}

// "B03/2" oder "B03"; ohne Kiste der fruehere Freitext, sonst null.
export function locationLabel(item) {
  if (!item.location_box) return item.storage_location || null;
  return item.location_slot ? `${item.location_box}/${item.location_slot}` : item.location_box;
}

// "10.01.2026, 19.99 €, Lagerort Kiste 3" -- eine Dublette im Hinweis.
export function describeDuplicate(d) {
  const price = d.buy_price != null ? `${d.buy_price} €` : "ohne Kaufpreis";
  const location = locationLabel(d) ? `, Lagerort ${locationLabel(d)}` : "";
  return `${new Date(d.buy_date).toLocaleDateString("de-DE")}, ${price}${location}`;
}

export function formatMoney(value, digits = 0) {
  return `${Number(value || 0).toLocaleString("de-DE", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  })}${EURO}`;
}

export const profitColor = (value) => (value > 0 ? "text-go-star" : value < 0 ? "text-no-go" : "text-text-primary");

export function createLocalPhotoEntries(fileList) {
  return Array.from(fileList).map((file, index) => ({
    id: `${file.name}-${file.lastModified}-${index}-${Math.random().toString(36).slice(2, 7)}`,
    file,
    previewUrl: URL.createObjectURL(file),
  }));
}

export function revokeLocalPhotoEntries(entries) {
  entries.forEach((entry) => URL.revokeObjectURL(entry.previewUrl));
}
