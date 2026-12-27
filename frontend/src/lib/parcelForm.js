export const EMPTY_PARCEL = { length_cm: "", width_cm: "", height_cm: "", weight_kg: "" };

export function parcelToForm(parcel) {
  if (!parcel) return EMPTY_PARCEL;
  return Object.fromEntries(Object.keys(EMPTY_PARCEL).map((key) => [key, String(parcel[key])]));
}

export function formToParcel(form) {
  return Object.fromEntries(Object.keys(EMPTY_PARCEL).map((key) => [key, Number(form[key])]));
}
