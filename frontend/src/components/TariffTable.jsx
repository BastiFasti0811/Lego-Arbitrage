import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import {
  CARRIER_LABELS, CHANNEL_LABELS, DELIVERY_LABELS, formatDay, formatNumber, formatPrice, KLEINANZEIGEN_HINT, tariffKey,
} from "../lib/shipping";
import { applyEdit, formToTariff, LIMIT_FIELDS, limitText, NEW_TARIFF, tariffToForm } from "./tariffForm";
import { useToast } from "./toastContext";

const INPUT = "w-full bg-bg-primary border border-border rounded px-2 py-1 text-sm text-text-primary";
const LINK_BUTTON = "text-xs text-lego-yellow hover:underline disabled:opacity-50";
const TITLES = { edit: "Tarif bearbeiten", successor: "Neuer Preis ab …", new: "Tarif hinzufügen" };
// Reiter: je Anbieter der Direktversand, dazu ein Reiter fuer alle Kleinanzeigen-Tarife.
const KA = "KLEINANZEIGEN";
const TABS = { ...CARRIER_LABELS, [KA]: "Kleinanzeigen" };
const channelOf = (tariff) => tariff.channel ?? "DIRECT";
const inTab = (tariff, tab) => (tab === KA ? channelOf(tariff) === KA : channelOf(tariff) !== KA && tariff.carrier === tab);
const tariffName = (tariff) =>
  `${channelOf(tariff) === KA ? "Kleinanzeigen " : ""}${CARRIER_LABELS[tariff.carrier]} ${tariff.name}`;

function Field({ label, children }) {
  return (
    <label className="text-xs text-text-secondary">
      {label}
      {children}
    </label>
  );
}

function TariffForm({ mode, initial, saving, onSubmit, onCancel }) {
  const [form, setForm] = useState(() => tariffToForm(initial));
  const input = (key, props) => (
    <input value={form[key]} onChange={(e) => setForm({ ...form, [key]: e.target.value })} className={INPUT} {...props} />
  );
  const select = (key, labels) => (
    <select value={form[key]} onChange={(e) => setForm({ ...form, [key]: e.target.value })} className={INPUT}>
      {Object.entries(labels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
    </select>
  );
  const number = (key, props) => input(key, { type: "number", step: "any", min: "0.01", max: "1000", ...props });

  return (
    <form
      aria-label={TITLES[mode]}
      className="rounded-lg border border-lego-yellow/40 bg-bg-primary/40 p-3 space-y-3"
      onSubmit={(e) => {
        e.preventDefault();
        onSubmit(formToTariff(form));
      }}
    >
      <p className="text-sm font-bold text-text-primary">{TITLES[mode]}</p>
      <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
        <Field label="Anbieter">{select("carrier", CARRIER_LABELS)}</Field>
        <Field label="Kanal">{select("channel", CHANNEL_LABELS)}</Field>
        <Field label="Klasse">{input("name", { type: "text", required: true, maxLength: 60 })}</Field>
        <Field label="Zustellung">{select("delivery", DELIVERY_LABELS)}</Field>
        <Field label="Preis (€)">{number("price_eur", { required: true })}</Field>
        <Field label="Gewicht max. (kg)">{number("max_weight_kg", { required: true })}</Field>
        {LIMIT_FIELDS.map(({ key, label }) => <Field key={key} label={label}>{number(key)}</Field>)}
        <Field label="Haftung (€)">{number("liability_eur", { required: true, min: "0", max: "100000" })}</Field>
        <Field label="Gültig ab">{input("valid_from", { type: "date", required: true })}</Field>
        <Field label="Gültig bis (leer = offen)">{input("valid_to", { type: "date" })}</Field>
        <Field label="Stand (abgelesen am)">{input("checked_on", { type: "date", required: true })}</Field>
        <label className="flex items-end gap-2 pb-1 text-xs text-text-secondary">
          <input type="checkbox" checked={form.tracked} onChange={(e) => setForm({ ...form, tracked: e.target.checked })}
            className="h-4 w-4 accent-lego-yellow" />
          Sendungsverfolgung
        </label>
      </div>
      <Field label="Quelle (Adresse der Preisseite)">{input("source_url", { type: "url", required: true, placeholder: "https://…" })}</Field>
      <Field label="Notiz">{input("note", { type: "text", maxLength: 300 })}</Field>
      <div className="flex gap-2">
        <button type="submit" disabled={saving}
          className="text-xs px-3 py-1.5 rounded-lg font-bold bg-lego-yellow text-black hover:bg-lego-yellow/90 disabled:opacity-50">
          {saving ? "Speichern …" : "Tarif speichern"}
        </button>
        <button type="button" onClick={onCancel} className="text-xs px-2 py-1 text-text-secondary hover:underline">Abbrechen</button>
      </div>
    </form>
  );
}

function validity(tariff, today) {
  if (tariff.valid_to && tariff.valid_to < today) return { label: "abgelaufen", className: "text-text-muted" };
  if (tariff.valid_from > today) return { label: "künftig", className: "text-sell-signal" };
  return { label: "gilt", className: "text-go-star" };
}

function TariffRow({ tariff, today, busy, onEdit, onSuccessor, onDelete }) {
  const state = validity(tariff, today);
  const name = tariffName(tariff);
  return (
    <tr className="border-t border-border/50 align-top">
      <td className="py-2 pr-3 text-text-primary">
        {name}
        <span className="block text-xs text-text-secondary">{DELIVERY_LABELS[tariff.delivery]}</span>
      </td>
      <td className="py-2 pr-3 whitespace-nowrap font-[family-name:var(--font-mono)] text-text-primary">{formatPrice(tariff.price_eur)}</td>
      <td className="py-2 pr-3 text-xs text-text-secondary min-w-44">
        {limitText(tariff, formatNumber)}
        <span className="block">
          {tariff.tracked ? "verfolgt" : "ohne Verfolgung"}, Haftung {formatNumber(tariff.liability_eur)} €
        </span>
      </td>
      <td className="py-2 pr-3 text-xs text-text-secondary whitespace-nowrap">
        <span className={state.className}>{state.label}</span>
        <span className="block">
          ab {formatDay(tariff.valid_from)}{tariff.valid_to && ` bis ${formatDay(tariff.valid_to)}`}
        </span>
      </td>
      <td className="py-2 pr-3 text-xs text-text-secondary min-w-40">
        <a href={tariff.source_url} target="_blank" rel="noreferrer" className="text-lego-yellow hover:underline">
          Stand {formatDay(tariff.checked_on)} {"↗"}
        </a>
        {tariff.note && <span className="block">{tariff.note}</span>}
      </td>
      <td className="py-2 whitespace-nowrap">
        <div className="flex flex-col items-start gap-1">
          <button type="button" disabled={busy} onClick={onSuccessor} aria-label={`Neuer Preis für ${name}`} className={LINK_BUTTON}>Neuer Preis</button>
          <button type="button" disabled={busy} onClick={onEdit} aria-label={`${name} bearbeiten`} className={LINK_BUTTON}>Bearbeiten</button>
          <button type="button" disabled={busy} onClick={onDelete} aria-label={`${name} löschen`}
            className="text-xs text-no-go hover:underline disabled:opacity-50">Löschen</button>
        </div>
      </td>
    </tr>
  );
}

export default function TariffTable({ today }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [edit, setEdit] = useState(null);
  const [tab, setTab] = useState("DHL");
  const { data, isLoading, error } = useQuery({
    queryKey: ["shipping", "tariffs"],
    queryFn: api.shippingTariffs,
    refetchInterval: false,
  });

  const onSuccess = (table) => {
    setEdit(null);
    queryClient.setQueryData(["shipping", "tariffs"], table);
    queryClient.invalidateQueries({ queryKey: ["shipping"] });
  };
  const onError = (err) => toast.error(`Preistabelle nicht gespeichert: ${err.message}`);
  const save = useMutation({ mutationFn: api.saveShippingTariffs, onSuccess, onError });
  const reset = useMutation({ mutationFn: api.resetShippingTariffs, onSuccess, onError });
  const busy = save.isPending || reset.isPending;

  if (isLoading) return <p className="text-text-secondary">Lade Preistabelle …</p>;
  if (error) return <p className="text-no-go">Preistabelle nicht geladen: {error.message}</p>;

  const { tariffs, customized } = data;
  const rows = tariffs.map((tariff, index) => ({ tariff, index })).filter((row) => inTab(row.tariff, tab));
  const initial = () => {
    if (edit.mode === "new") {
      const start = tab === KA ? { carrier: "DHL", channel: KA } : { carrier: tab, channel: "DIRECT" };
      return { ...NEW_TARIFF, ...start, checked_on: today };
    }
    const row = tariffs[edit.index];
    return edit.mode === "successor" ? { ...row, valid_from: null, valid_to: null, checked_on: today, note: null } : row;
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        {Object.entries(TABS).map(([value, label]) => (
          <button key={value} type="button" aria-pressed={tab === value}
            onClick={() => { setTab(value); setEdit(null); }}
            className={`px-3 py-1.5 rounded-lg text-sm border ${
              tab === value ? "border-lego-yellow text-lego-yellow" : "border-border text-text-secondary hover:text-text-primary"
            }`}>
            {label}
          </button>
        ))}
        <button type="button" disabled={busy} onClick={() => setEdit({ mode: "new" })} className={`${LINK_BUTTON} ml-auto`}>
          Tarif hinzufügen
        </button>
        {customized && (
          <button type="button" disabled={busy} className="text-xs text-text-secondary hover:underline disabled:opacity-50"
            onClick={() => { if (confirm("Alle eigenen Änderungen verwerfen und die Vorgabe wiederherstellen?")) reset.mutate(); }}>
            Auf Vorgabe zurücksetzen
          </button>
        )}
      </div>

      {edit && (
        <TariffForm
          key={`${edit.mode}-${edit.index ?? tab}`}
          mode={edit.mode}
          initial={initial()}
          saving={save.isPending}
          onCancel={() => setEdit(null)}
          onSubmit={(tariff) => save.mutate(applyEdit(tariffs, edit, tariff))}
        />
      )}

      {tab === KA && (
        <p className="text-xs text-text-secondary">
          {KLEINANZEIGEN_HINT}. Diese Preise zählen nicht für Empfehlung und Untergrenze.
        </p>
      )}

      {rows.length === 0 ? (
        <p className="text-sm text-text-secondary">Keine Tarife für {TABS[tab]}.</p>
      ) : (
        <div className="relative overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-left text-xs text-text-secondary">
              <tr>
                {["Klasse", "Preis", "Grenzen und Leistung", "Gültigkeit", "Quelle", ""].map((title) => (
                  <th key={title} className="py-1 pr-3 font-medium">{title || <span className="sr-only">Aktionen</span>}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map(({ tariff, index }) => (
                <TariffRow
                  key={tariffKey(tariff)}
                  tariff={tariff}
                  today={today}
                  busy={busy}
                  onEdit={() => setEdit({ mode: "edit", index })}
                  onSuccessor={() => setEdit({ mode: "successor", index })}
                  onDelete={() => {
                    if (confirm(`${tariffName(tariff)} ab ${formatDay(tariff.valid_from)} löschen?`)) {
                      save.mutate(tariffs.filter((_, i) => i !== index));
                    }
                  }}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
