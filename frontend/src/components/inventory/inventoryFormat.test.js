import { describe, expect, it } from "vitest";
import { locationKey, locationLabel, normalizeBox } from "./inventoryFormat";

describe("Lagerort", () => {
  // Gleiche Faelle wie backend/tests/test_sku_and_location.py.
  it.each([["3", "B03"], ["b3", "B03"], ["Kiste 12", "B12"], ["B-007", "B07"], ["B120", "B120"], [" regal  a ", "REGAL A"], ["", ""]])(
    "vereinheitlicht %j zu %j",
    (raw, expected) => expect(normalizeBox(raw)).toBe(expected),
  );

  it("vergleicht Kiste und Fach unabhaengig von der Schreibweise", () => {
    expect(locationKey({ location_box: "kiste 3", location_slot: " a " })).toBe(
      locationKey({ location_box: "B03", location_slot: "A" }),
    );
    expect(locationKey({ location_box: "", location_slot: "2" })).toBe("");
  });

  it("zeigt Kiste/Fach, sonst den alten Freitext", () => {
    expect(locationLabel({ location_box: "B03", location_slot: "2", storage_location: "alt" })).toBe("B03/2");
    expect(locationLabel({ location_box: "B03", location_slot: null })).toBe("B03");
    expect(locationLabel({ location_box: null, storage_location: "Dachboden" })).toBe("Dachboden");
    expect(locationLabel({ location_box: null, storage_location: null })).toBeNull();
  });
});
