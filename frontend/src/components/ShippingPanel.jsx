import { useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { EMPTY_PARCEL, formToParcel, parcelToForm } from "../lib/parcelForm";
import { CARRIER_LABELS, DELIVERY_LABELS, formatParcel, formatPrice, useItemShipping } from "../lib/shipping";
import ParcelFields from "./ParcelFields";
import ShippingOptions from "./ShippingOptions";
import { useToast } from "./toastContext";

const NO_PARCEL = { length_cm: null, width_cm: null, height_cm: null, weight_kg: null };

// Versand zu einem Posten im Listing-Dialog: Empfehlung, Paketmasse, alle Klassen.
export default function ShippingPanel({ item, value }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [form, setForm] = useState(null); // null: Formular zu
  const { data, isLoading, error } = useItemShipping(item.id, value);

  const save = useMutation({
    mutationFn: (parcel) => api.saveItemParcel(item.id, parcel),
    onSuccess: () => {
      setForm(null);
      queryClient.invalidateQueries({ queryKey: ["shipping", "item", item.id] });
    },
    onError: (err) => toast.error(`Paketmaße nicht gespeichert: ${err.message}`),
  });

  const comparison = data?.comparison;
  const manual = data?.source === "MANUAL";

  return (
    <section aria-label="Versand" className="border-t border-border/50 py-3 space-y-2">
      <div className="flex items-center justify-between">
        <p className="text-sm font-bold text-text-primary">Versand</p>
        <Link to="/versand" className="text-xs text-lego-yellow hover:underline">Preistabelle</Link>
      </div>
      {isLoading && <p className="text-xs text-text-secondary">Lade Versandpreise …</p>}
      {error && <p className="text-xs text-no-go">Versandpreise nicht geladen: {error.message}</p>}

      {comparison && (
        <>
          <p className="text-xs text-text-secondary">
            Paket {formatParcel(comparison.parcel)} ·{" "}
            {manual ? "von Hand" : "aus dem Katalog, mit Umkarton"}
            {data.source_url && (
              <>
                {" "}
                <a href={data.source_url} target="_blank" rel="noreferrer" className="text-lego-yellow hover:underline">
                  Quelle {"↗"}
                </a>
              </>
            )}
          </p>
          {comparison.recommended.length > 0 && (
            <p className="text-sm text-text-primary">
              {comparison.recommended
                .map((t) => `${CARRIER_LABELS[t.carrier]} ${t.name} ${formatPrice(t.price_eur)}`)
                .join(" · ")}
            </p>
          )}
          {comparison.kleinanzeigen_pick && (
            <p className="text-xs text-text-secondary">
              Über Kleinanzeigen ab {formatPrice(comparison.kleinanzeigen_pick.price_eur)} (
              {CARRIER_LABELS[comparison.kleinanzeigen_pick.carrier]} {comparison.kleinanzeigen_pick.name},{" "}
              {DELIVERY_LABELS[comparison.kleinanzeigen_pick.delivery]}), zahlt der Käufer
            </p>
          )}
          <details className="text-xs text-text-secondary">
            <summary className="cursor-pointer select-none">Alle passenden Klassen</summary>
            <div className="mt-2"><ShippingOptions comparison={comparison} /></div>
          </details>
        </>
      )}
      {data && !comparison && (
        <p className="text-xs text-text-secondary">
          Paketmaße unbekannt. Ohne sie gibt es keinen Vergleich, und die Untergrenze rechnet mit einer Versandpauschale.
        </p>
      )}

      {data && !form && (
        <div className="flex gap-3">
          <button type="button" onClick={() => setForm(comparison ? parcelToForm(comparison.parcel) : EMPTY_PARCEL)}
            className="text-xs text-lego-yellow hover:underline">
            {comparison ? "Paketmaße ändern" : "Paketmaße eintragen"}
          </button>
          {manual && (
            <button type="button" disabled={save.isPending} onClick={() => save.mutate(NO_PARCEL)}
              className="text-xs text-text-secondary hover:underline disabled:opacity-50">
              Eigene Maße löschen
            </button>
          )}
        </div>
      )}
      {form && (
        <form
          className="space-y-2"
          onSubmit={(e) => {
            e.preventDefault();
            save.mutate(formToParcel(form));
          }}
        >
          <ParcelFields values={form} onChange={setForm} />
          <p className="text-xs text-text-secondary">Außenmaße und Gewicht des fertigen Pakets, je Stück.</p>
          <div className="flex gap-2">
            <button type="submit" disabled={save.isPending}
              className="text-xs px-3 py-1.5 rounded-lg font-bold bg-lego-yellow text-black hover:bg-lego-yellow/90 disabled:opacity-50">
              Maße speichern
            </button>
            <button type="button" onClick={() => setForm(null)} className="text-xs px-2 py-1 text-text-secondary hover:underline">
              Abbrechen
            </button>
          </div>
        </form>
      )}
    </section>
  );
}
