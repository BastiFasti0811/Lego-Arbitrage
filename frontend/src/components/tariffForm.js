// Umrechnung zwischen einer Tarifzeile der API und dem Bearbeiten-Formular.

export const LIMIT_FIELDS = [
  { key: "max_length_cm", label: "Länge max. (cm)" },
  { key: "max_width_cm", label: "Breite max. (cm)" },
  { key: "max_height_cm", label: "Höhe max. (cm)" },
  { key: "max_longest_plus_shortest_cm", label: "Längste + kürzeste (cm)" },
  { key: "max_girth_cm", label: "Gurtmaß (cm)" },
];
const REQUIRED_NUMBERS = ["price_eur", "max_weight_kg", "liability_eur"];
const OPTIONAL_NUMBERS = LIMIT_FIELDS.map(({ key }) => key);

export const NEW_TARIFF = {
  carrier: "DHL", channel: "DIRECT", name: "", delivery: "HOME", price_eur: null, max_weight_kg: null, max_length_cm: null,
  max_width_cm: null, max_height_cm: null, max_longest_plus_shortest_cm: null, max_girth_cm: null,
  tracked: true, liability_eur: 500, valid_from: null, valid_to: null, source_url: "", checked_on: null, note: null,
};

export function tariffToForm(tariff) {
  return Object.fromEntries(
    Object.entries(tariff).map(([key, value]) => [key, typeof value === "boolean" ? value : value == null ? "" : String(value)]),
  );
}

export function formToTariff(form) {
  const tariff = { ...form, valid_to: form.valid_to || null, note: form.note.trim() || null };
  for (const key of REQUIRED_NUMBERS) tariff[key] = Number(form[key]);
  for (const key of OPTIONAL_NUMBERS) tariff[key] = form[key] === "" ? null : Number(form[key]);
  return tariff;
}

export function dayBefore(day) {
  const date = new Date(`${day}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() - 1);
  return date.toISOString().slice(0, 10);
}

// edit: { mode: "edit" | "successor" | "new", index }. Beim neuen Preis endet
// die alte Zeile am Tag davor, sonst gaelten zwei Preise gleichzeitig.
export function applyEdit(tariffs, edit, tariff) {
  if (edit.mode === "edit") return tariffs.map((row, index) => (index === edit.index ? tariff : row));
  if (edit.mode === "new") return [...tariffs, tariff];
  const closed = tariffs.map((row, index) =>
    index === edit.index && row.valid_from < tariff.valid_from && (!row.valid_to || row.valid_to >= tariff.valid_from)
      ? { ...row, valid_to: dayBefore(tariff.valid_from) }
      : row,
  );
  return [...closed.slice(0, edit.index + 1), tariff, ...closed.slice(edit.index + 1)];
}

export function limitText(tariff, format) {
  const sides = [tariff.max_length_cm, tariff.max_width_cm, tariff.max_height_cm];
  const parts = [];
  if (sides.every((side) => side != null)) parts.push(`${sides.map(format).join(" × ")} cm`);
  else if (tariff.max_length_cm != null) parts.push(`längste Seite ${format(tariff.max_length_cm)} cm`);
  if (tariff.max_longest_plus_shortest_cm != null) parts.push(`längste + kürzeste ${format(tariff.max_longest_plus_shortest_cm)} cm`);
  if (tariff.max_girth_cm != null) parts.push(`Gurtmaß ${format(tariff.max_girth_cm)} cm`);
  parts.push(`${format(tariff.max_weight_kg)} kg`);
  return parts.join(", ");
}
