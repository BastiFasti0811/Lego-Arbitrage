import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { PLATFORM_LABELS } from "../pages/listingPrep";

const MODE_LABELS = { private: "Privat", commercial: "Gewerblich" };

/** Gebühren und Textbaustein beider Modi nebeneinander, damit man vor dem Umschalten sieht, was sich ändert. */
export default function SalesModeComparison() {
  const { data, error } = useQuery({ queryKey: ["settings", "sales-modes"], queryFn: api.salesModes });

  if (error) {
    return <p role="alert" className="mt-3 text-sm text-lego-red">Vergleich der Modi nicht geladen: {error.message}</p>;
  }
  if (!data) return null;

  return (
    <div className="mt-3 space-y-3">
      {data.running_mismatches > 0 && (
        <p role="status" className="text-sm text-lego-yellow">
          Laufende Anzeigen mit unpassendem Text: {data.running_mismatches}. Die App ändert sie nicht, bitte auf der Plattform anpassen.
        </p>
      )}
      <div className="grid gap-3 md:grid-cols-2">
        {data.modes.map(({ mode, note, fees }) => (
          <section key={mode} aria-label={MODE_LABELS[mode]} className="bg-bg-card rounded-xl border border-border p-4 text-sm">
            <h3 className="font-semibold text-text-primary">
              {MODE_LABELS[mode]}
              {mode === data.current && <span className="ml-2 text-xs font-medium text-green-400">aktiv</span>}
            </h3>
            <p className="mt-3 text-xs text-text-muted">Text in der Anzeige</p>
            <p className="mt-1 whitespace-pre-line text-text-secondary">{note}</p>
            <p className="mt-3 text-xs text-text-muted">Gebühren in der Untergrenze</p>
            <ul className="mt-1 space-y-2">
              {fees.map((fee) => (
                <li key={fee.platform} className="text-text-secondary">
                  <span className="text-text-primary">{PLATFORM_LABELS[fee.platform]}:</span> {fee.summary}
                  {fee.not_included && <span className="block text-xs text-text-muted">Nicht enthalten: {fee.not_included}</span>}
                  <a href={fee.source} target="_blank" rel="noreferrer" className="text-xs text-text-muted underline hover:text-lego-yellow">
                    Quelle, gelesen am {new Date(fee.read_on).toLocaleDateString("de-DE")}
                  </a>
                </li>
              ))}
            </ul>
          </section>
        ))}
      </div>
      <p className="text-xs text-text-muted">
        Umsatzsteuer rechnet die App in keinem Modus. Solange Platzhalter im Text stehen, stellt sie nichts ein.
      </p>
    </div>
  );
}
