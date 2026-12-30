import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import ParcelFields from "../components/ParcelFields";
import ShippingOptions from "../components/ShippingOptions";
import TariffTable from "../components/TariffTable";
import { EMPTY_PARCEL, formToParcel } from "../lib/parcelForm";
import { formatDay, formatParcel } from "../lib/shipping";

const CARD = "bg-bg-card border border-border rounded-xl p-4";

function Calculator() {
  const [form, setForm] = useState(EMPTY_PARCEL);
  const [value, setValue] = useState("");
  const compare = useMutation({ mutationFn: api.compareShipping });

  return (
    <div className={`${CARD} space-y-4`}>
      <form
        className="space-y-3"
        onSubmit={(e) => {
          e.preventDefault();
          compare.mutate({ ...formToParcel(form), ...(value === "" ? {} : { value_eur: Number(value) }) });
        }}
      >
        <ParcelFields values={form} onChange={setForm} />
        <div className="flex flex-wrap items-end gap-3">
          <label className="text-xs text-text-secondary">
            Artikelwert (€), optional
            <input type="number" step="0.01" min="0" value={value} onChange={(e) => setValue(e.target.value)}
              className="block w-36 bg-bg-primary border border-border rounded px-2 py-1 text-sm text-text-primary" />
          </label>
          <button type="submit" disabled={compare.isPending}
            className="text-xs px-3 py-1.5 rounded-lg font-bold bg-lego-yellow text-black hover:bg-lego-yellow/90 disabled:opacity-50">
            {compare.isPending ? "Vergleiche …" : "Vergleichen"}
          </button>
        </div>
      </form>
      {compare.isError && <p role="alert" className="text-sm text-no-go">{compare.error.message}</p>}
      {compare.data && (
        <section aria-label="Ergebnis" className="space-y-2">
          <p className="text-sm text-text-secondary">
            {formatParcel(compare.data.parcel)} · Tarife vom {formatDay(compare.data.day)}
          </p>
          <ShippingOptions comparison={compare.data} />
        </section>
      )}
    </div>
  );
}

function Examples({ examples }) {
  return (
    <ul className="grid gap-4 lg:grid-cols-3">
      {examples.map((example) => (
        <li key={example.set_number} className={`${CARD} space-y-3 min-w-0`}>
          <div>
            <h3 className="font-medium text-text-primary">{example.set_number} {example.set_name}</h3>
            <p className="text-xs text-text-secondary">
              Schachtel {formatParcel(example.box)}{" "}
              <a href={example.source_url} target="_blank" rel="noreferrer" className="text-lego-yellow hover:underline">
                BrickLink, {formatDay(example.checked_on)} {"↗"}
              </a>
            </p>
            <p className="text-xs text-text-secondary">Paket mit Umkarton {formatParcel(example.comparison.parcel)}</p>
          </div>
          <ShippingOptions comparison={example.comparison} />
        </li>
      ))}
    </ul>
  );
}

export default function Versand() {
  const { data: examples, isLoading, error } = useQuery({
    queryKey: ["shipping", "examples"],
    queryFn: api.shippingExamples,
    refetchInterval: false,
  });
  // Der Server bestimmt den Tag (Europe/Berlin), nach dem die Tarife gelten.
  const today = examples?.[0]?.comparison.day ?? new Date().toISOString().slice(0, 10);

  return (
    <div className="space-y-8">
      <header>
        <h1 className="text-2xl font-bold text-text-primary">Versand</h1>
        <p className="text-sm text-text-secondary">
          Privatkundenpreise im Inland, online bezahlt, Abgabe im Shop. Empfohlen werden DHL und die zwei
          günstigsten anderen Anbieter, mit Zustellung an die Haustür, Sendungsverfolgung und Haftung.
          Kleinanzeigen-Versand steht getrennt darunter: Bei „Sicher bezahlen“ zahlt ihn der Käufer.
        </p>
      </header>

      <section className="space-y-3">
        <h2 className="text-lg font-bold text-text-primary">Paket vergleichen</h2>
        <Calculator />
      </section>

      <section className="space-y-3">
        <h2 className="text-lg font-bold text-text-primary">Drei Beispielsets</h2>
        {isLoading && <p className="text-text-secondary">Lade Beispiele …</p>}
        {error && <p className="text-no-go">Beispiele nicht geladen: {error.message}</p>}
        {examples && <Examples examples={examples} />}
      </section>

      <section className="space-y-3">
        <h2 className="text-lg font-bold text-text-primary">Preistabelle</h2>
        <div className={CARD}><TariffTable today={today} /></div>
      </section>
    </div>
  );
}
