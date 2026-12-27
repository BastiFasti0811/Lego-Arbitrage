const FIELDS = [
  { key: "length_cm", label: "Länge (cm)", max: 300 },
  { key: "width_cm", label: "Breite (cm)", max: 300 },
  { key: "height_cm", label: "Höhe (cm)", max: 300 },
  { key: "weight_kg", label: "Gewicht (kg)", max: 100 },
];

// Vier Pflichtfelder fuer ein Paket; Zustand haelt der Aufrufer als Text.
export default function ParcelFields({ values, onChange }) {
  return (
    <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
      {FIELDS.map(({ key, label, max }) => (
        <label key={key} className="text-xs text-text-secondary">
          {label}
          <input
            type="number"
            required
            step="any"
            min="0.001"
            max={max}
            value={values[key]}
            onChange={(e) => onChange({ ...values, [key]: e.target.value })}
            className="w-full bg-bg-primary border border-border rounded px-2 py-1 text-sm text-text-primary"
          />
        </label>
      ))}
    </div>
  );
}
