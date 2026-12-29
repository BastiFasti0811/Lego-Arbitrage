import { BOX_MAX, SLOT_MAX } from "./inventoryFormat";

const INPUT = "w-full bg-bg-primary border border-border rounded-lg px-3 py-2 text-text-primary text-sm";

// Lagerort als Kiste und Beutel/Fach. Ohne Kiste kein Listing, das Fach ist optional.
// `legacy`: frueherer Freitext, nur Hinweis, bis eine Kiste eingetragen ist.
export default function LocationFields({ box, slot, onChange, legacy, describedBy }) {
  return (
    <div>
      <div className="grid grid-cols-2 gap-3">
        <input
          type="text"
          maxLength={BOX_MAX}
          aria-label="Kiste"
          aria-describedby={describedBy}
          placeholder="Kiste, z. B. B03"
          value={box}
          onChange={(e) => onChange({ location_box: e.target.value })}
          className={INPUT}
        />
        <input
          type="text"
          maxLength={SLOT_MAX}
          aria-label="Beutel/Fach"
          placeholder="Beutel/Fach (optional)"
          value={slot}
          onChange={(e) => onChange({ location_slot: e.target.value })}
          className={INPUT}
        />
      </div>
      {!box.trim() && (
        <p className="text-text-muted text-xs mt-1">
          {legacy ? `Bisher notiert: ${legacy}. ` : ""}Ohne Kiste lässt sich der Posten nicht inserieren.
        </p>
      )}
    </div>
  );
}
