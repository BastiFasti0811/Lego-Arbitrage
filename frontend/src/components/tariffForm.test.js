import { expect, it } from "vitest";
import { suggestedMinPrice } from "../lib/shipping";
import { applyEdit, dayBefore, formToTariff, limitText, NEW_TARIFF, tariffToForm } from "./tariffForm";

const row = {
  ...NEW_TARIFF, name: "Paket 2 kg", price_eur: 6.19, max_weight_kg: 2, max_length_cm: 60, max_width_cm: 30,
  max_height_cm: 15, valid_from: "2026-01-01", source_url: "https://example.org", checked_on: "2026-12-25",
};

it("wandelt eine Zeile verlustfrei ins Formular und zurück", () => {
  expect(formToTariff(tariffToForm(row))).toEqual(row);
});

it("beendet beim neuen Preis die alte Zeile am Tag davor", () => {
  const next = { ...row, price_eur: 6.49, valid_from: "2027-03-01" };
  const other = { ...row, name: "Paket 5 kg" };
  expect(applyEdit([row, other], { mode: "successor", index: 0 }, next)).toEqual([
    { ...row, valid_to: "2027-02-28" }, next, other,
  ]);
  expect(dayBefore("2027-01-01")).toBe("2026-12-31");
});

it("lässt eine früher endende Zeile beim neuen Preis unverändert", () => {
  const ended = { ...row, valid_to: "2026-06-30" };
  const next = { ...row, valid_from: "2027-01-01" };
  expect(applyEdit([ended], { mode: "successor", index: 0 }, next)[0]).toBe(ended);
});

it("nennt nur die gesetzten Grenzen", () => {
  expect(limitText(row, String)).toBe("60 × 30 × 15 cm, 2 kg");
  expect(limitText({ ...NEW_TARIFF, max_longest_plus_shortest_cm: 37, max_weight_kg: 25 }, String)).toBe(
    "längste + kürzeste 37 cm, 25 kg",
  );
});

it("rechnet die Schmerzgrenze wie das Backend", () => {
  expect(suggestedMinPrice("100", 4.59)).toBe(74.59);
  expect(suggestedMinPrice("100", null)).toBe(70);
  expect(suggestedMinPrice("15", 6.19)).toBe(15);
  expect(suggestedMinPrice("", 6.19)).toBeNull();
  // Halbe Cents: dieselben Werte wie in backend/tests/test_shipping.py.
  expect(suggestedMinPrice("20.15", null)).toBe(14.11);
  expect(suggestedMinPrice("20.15", 4.59)).toBe(18.7);
  expect(suggestedMinPrice("9.95", null)).toBe(6.97);
});
