import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { api } from "../api/client";

// Anzeige und Rechenhilfen zum Versandvergleich (#52, docs/versand.md).

export const CARRIER_LABELS = { DHL: "DHL", HERMES: "Hermes", DPD: "DPD", GLS: "GLS" };
export const DELIVERY_LABELS = { HOME: "Haustür", SHOP: "Paketshop / Packstation" };

export function formatPrice(value) {
  return `${Number(value).toFixed(2).replace(".", ",")} €`;
}

export function formatNumber(value) {
  return Number(value).toLocaleString("de-DE", { maximumFractionDigits: 3 });
}

// "2026-12-25" ohne Umweg ueber Date, sonst verschiebt die Zeitzone den Tag.
export function formatDay(value) {
  return value ? value.split("-").reverse().join(".") : "—";
}

export function formatParcel(parcel) {
  const sides = [parcel.length_cm, parcel.width_cm, parcel.height_cm].map(formatNumber).join(" × ");
  return `${sides} cm, ${formatNumber(parcel.weight_kg)} kg`;
}

export const tariffKey = (tariff) =>
  [tariff.carrier, tariff.name, tariff.delivery, tariff.valid_from].join("|");

// Spiegelt default_min_price im Backend: 70 % vom Preis plus Versand, hoechstens der Preis.
// Das Backend rundet dezimal kaufmaennisch; der Zuschlag hebt Float-Werte wie 1410,4999… auf die
// halbe Cent-Grenze, sonst fehlt dort 1 Cent.
export function suggestedMinPrice(price, shippingCost) {
  const value = Number(price);
  if (!(value > 0)) return null;
  return Math.round(Math.min(value * 0.7 + (shippingCost ?? 0), value) * 100 + 1e-7) / 100;
}

export function useItemShipping(itemId, value) {
  const amount = Number(value) > 0 ? Number(value) : null;
  return useQuery({
    queryKey: ["shipping", "item", itemId, amount],
    queryFn: () => api.itemShipping(itemId, amount),
    placeholderData: keepPreviousData,
    refetchInterval: false,
  });
}
