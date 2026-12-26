import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import SalesModeComparison from "../components/SalesModeComparison";

const FIELD_CONFIG = [
  {
    category: "telegram",
    title: "Telegram Notifications",
    description: "Diese Werte werden direkt fuer Testnachrichten und Alerts verwendet. Den Bot Token liest die App aus der Server-Konfiguration.",
    enabled: true,
    fields: [
      { key: "telegram_bot_token", label: "Bot Token", type: "secret" },
      { key: "telegram_chat_id", label: "Chat ID", type: "text" },
      { key: "telegram_alert_on_go_only", label: "Nur GO Alerts", type: "checkbox" },
      // Basis fuer den Knopf "Im Checker" im Deal-Alert, z. B. http://victus.<tailnet>.ts.net/lego
      { key: "app_public_url", label: "App-Adresse für Links (z. B. http://victus.<tailnet>.ts.net/lego)", type: "text" },
    ],
  },
  {
    category: "catawiki",
    title: "Catawiki Scan",
    description:
      "Der Scan laeuft ueber den Heimrechner (Catawiki sperrt den Server). Das Token muss dort in " +
      "seiner Konfiguration identisch stehen. Cookie und User Agent helfen, wenn Catawiki anonyme Requests einschraenkt.",
    enabled: true,
    fields: [
      { key: "remote_scan_token", label: "Heimrechner-Token", type: "secret" },
      { key: "catawiki_cookie_header", label: "Cookie Header", type: "secret" },
      { key: "catawiki_user_agent", label: "User Agent", type: "text" },
      { key: "catawiki_scan_urls", label: "Kategorie-URLs", type: "textarea", rows: 5 },
      { key: "catawiki_max_results_per_url", label: "Max Ergebnisse pro URL", type: "number" },
    ],
  },
  {
    category: "bricklink",
    title: "BrickLink Scan",
    description:
      "Optional fuer Discovery-Scans auf BrickLink-Suchseiten oder Shop-Ansichten.",
    enabled: true,
    fields: [
      { key: "bricklink_cookie_header", label: "Cookie Header", type: "secret" },
      { key: "bricklink_user_agent", label: "User Agent", type: "text" },
      { key: "bricklink_scan_urls", label: "Kategorie-URLs", type: "textarea", rows: 5 },
      { key: "bricklink_max_results_per_url", label: "Max Ergebnisse pro URL", type: "number" },
    ],
  },
  {
    category: "kleinanzeigen",
    title: "Kleinanzeigen per Browser",
    description:
      "Ein Agent stellt Entwürfe in deinem eingeloggten Chrome ein (Nachtrag ADR 0002). Höchstens 3 neue " +
      "Anzeigen am Tag, 20 Minuten Abstand. Die ersten 3 brauchen immer deine Freigabe; der Schalter greift erst danach.",
    enabled: true,
    fields: [
      { key: "ka_autopost_without_approval", label: "Ohne Freigabe je Anzeige einstellen", type: "checkbox" },
    ],
  },
  {
    category: "sales",
    title: "Verkaufsmodus",
    description:
      "Ob du privat oder gewerblich verkaufst, klärst du mit dem Steuerberater. Der Schalter ändert die Gebühren in der " +
      "Kosten-Untergrenze und den Textbaustein aller Entwürfe. Laufende Anzeigen und deine Konten bei eBay und Kleinanzeigen ändert er nicht.",
    enabled: true,
    fields: [
      {
        key: "sales_mode",
        label: "Ich verkaufe",
        type: "select",
        options: [
          { value: "private", label: "privat" },
          { value: "commercial", label: "gewerblich" },
        ],
      },
    ],
  },
  {
    category: "pricing",
    title: "Preisregeln",
    description:
      "Tage und Prozent gelten für neue Anzeigen, alles andere sofort. Automatisch gesenkt wird nur auf eBay, erst nach " +
      "20 einzeln bestätigten Vorschlägen und nie unter Einkauf, Marge, Versand und Gebühren.",
    enabled: true,
    fields: [
      { key: "auto_pricing", label: "Preise auf eBay automatisch senken", type: "checkbox" },
      { key: "pricing_first_drop_days", label: "Erste Senkung nach Tagen", type: "number" },
      { key: "pricing_drop_percent", label: "Senkung (%)", type: "number" },
      { key: "pricing_days_between_drops", label: "Tage zwischen zwei Senkungen (mindestens 7)", type: "number" },
      { key: "pricing_max_drops", label: "Höchstzahl Senkungen je Anzeige", type: "number" },
      { key: "pricing_min_margin_percent", label: "Mindestmarge auf den Einkaufswert (%)", type: "number" },
      { key: "pricing_min_sample", label: "Mindestzahl Verkäufe für den Startpreis (mindestens 5)", type: "number" },
      { key: "pricing_start_discount_percent", label: "Sicherheitsabschlag Startpreis (%)", type: "number" },
      { key: "pricing_round_step", label: "Rundung auf volle … €", type: "number" },
    ],
  },
];

function isTruthy(value) {
  if (typeof value === "boolean") return value;
  if (value == null) return false;
  return String(value).toLowerCase() === "true";
}

// Eine Chat-ID mit unsichtbarem Zeichen sieht richtig aus und scheitert trotzdem.
const INVISIBLE_RE = /[\s\u200b-\u200d\u00ad\ufeff]/;

function describeValue({ isDirty, currentValue, meta }) {
  if (isDirty) {
    if (!currentValue) return null;
    const bad = INVISIBLE_RE.test(currentValue);
    return {
      text: `${currentValue.length} Zeichen${bad ? " — enthaelt Leer-/Sonderzeichen!" : ""}`,
      warn: bad,
    };
  }
  if (!meta || !meta.value_length) return null;
  return {
    text: `gespeichert: ${meta.value_length} Zeichen${
      meta.has_whitespace ? " — enthaelt Leer-/Sonderzeichen!" : ""
    }`,
    warn: Boolean(meta.has_whitespace),
  };
}

// Zugangsdaten stehen nur in backend/.env (#46): Anzeige ohne Eingabe und ohne Wert.
function SecretStatus({ field, meta }) {
  const isSet = Boolean(meta?.is_set);
  return (
    <div>
      <div className="flex items-center gap-3">
        <span className="text-sm font-medium text-text-secondary">{field.label}</span>
        <span
          className={`px-2 py-0.5 text-xs font-medium rounded-full border ${
            isSet ? "border-green-400/40 text-green-400" : "border-border text-text-muted"
          }`}
        >
          {isSet ? "gesetzt" : "nicht gesetzt"}
        </span>
      </div>
      <p className="mt-1 text-xs text-text-muted">
        <code>{field.key.toUpperCase()}</code> in <code>backend/.env</code> auf dem Server
      </p>
    </div>
  );
}

function SettingsField({ field, sectionEnabled, values, dirtyValues, onChange, meta }) {
  if (field.type === "secret") return <SecretStatus field={field} meta={meta} />;

  const currentValue =
    dirtyValues[field.key] !== undefined ? dirtyValues[field.key] : values[field.key] ?? "";

  if (field.type === "checkbox") {
    return (
      <label className="flex items-center gap-3">
        <input
          type="checkbox"
          disabled={!sectionEnabled}
          checked={isTruthy(currentValue)}
          onChange={(event) => onChange(field.key, String(event.target.checked))}
          className="h-4 w-4 accent-lego-yellow"
        />
        <span className={`text-sm ${sectionEnabled ? "text-text-secondary" : "text-text-muted"}`}>
          {field.label}
        </span>
      </label>
    );
  }

  if (field.type === "select") {
    return (
      <label className="block text-sm font-medium text-text-secondary">
        {field.label}
        <select
          disabled={!sectionEnabled}
          value={currentValue}
          onChange={(event) => onChange(field.key, event.target.value)}
          className="mt-1.5 block w-full px-3 py-2 rounded-lg border text-sm bg-bg-primary border-border text-text-primary
            focus:outline-none focus:ring-2 focus:ring-lego-yellow/50 focus:border-lego-yellow"
        >
          {field.options.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
      </label>
    );
  }

  if (field.type === "textarea") {
    return (
      <div>
        <label className="block text-sm font-medium text-text-secondary mb-1.5">{field.label}</label>
        <textarea
          disabled={!sectionEnabled}
          rows={field.rows || 4}
          value={currentValue}
          onChange={(event) => onChange(field.key, event.target.value)}
          placeholder={!sectionEnabled ? "Deaktiviert" : ""}
          className={`w-full px-3 py-2 rounded-lg border text-sm transition-colors resize-y min-h-28
            bg-bg-primary border-border text-text-primary placeholder-text-muted
            focus:outline-none focus:ring-2 focus:ring-lego-yellow/50 focus:border-lego-yellow
            ${!sectionEnabled ? "opacity-50 cursor-not-allowed" : ""}`}
        />
      </div>
    );
  }

  const isDirty = dirtyValues[field.key] !== undefined;
  const hint = describeValue({ isDirty, currentValue, meta });

  return (
    <div>
      <label className="block text-sm font-medium text-text-secondary mb-1.5">{field.label}</label>
      <div className="relative">
        <input
          type="text"
          disabled={!sectionEnabled}
          value={currentValue}
          onChange={(event) => onChange(field.key, event.target.value)}
          placeholder={!sectionEnabled ? "Deaktiviert" : ""}
          autoComplete="off"
          spellCheck={false}
          autoCorrect="off"
          autoCapitalize="off"
          aria-describedby={hint ? `${field.key}-hint` : undefined}
          className={`w-full px-3 py-2 rounded-lg border text-sm transition-colors
            bg-bg-primary border-border text-text-primary placeholder-text-muted
            focus:outline-none focus:ring-2 focus:ring-lego-yellow/50 focus:border-lego-yellow
            ${!sectionEnabled ? "opacity-50 cursor-not-allowed" : ""}`}
        />
      </div>
      {hint ? (
        <p
          id={`${field.key}-hint`}
          className={`mt-1 text-xs ${hint.warn ? "text-lego-red" : "text-text-muted"}`}
        >
          {hint.text}
        </p>
      ) : null}
    </div>
  );
}

function SettingsCard({ section, values, dirtyValues, onChange, metaByKey }) {
  return (
    <div className="bg-bg-card rounded-xl border border-border p-6">
      <div className="flex items-center gap-3 mb-4">
        <h2 className="text-lg font-semibold text-text-primary">{section.title}</h2>
        {!section.enabled && (
          <span className="px-2 py-0.5 text-xs font-medium rounded-full bg-lego-yellow/20 text-lego-yellow border border-lego-yellow/30">
            Bald verfuegbar
          </span>
        )}
      </div>
      {section.description && <p className="text-text-muted text-sm mb-4">{section.description}</p>}
      <div className="space-y-4">
        {section.fields.map((field) => (
          <SettingsField
            key={field.key}
            field={field}
            sectionEnabled={section.enabled}
            values={values}
            dirtyValues={dirtyValues}
            onChange={onChange}
            meta={metaByKey[field.key]}
          />
        ))}
      </div>
    </div>
  );
}

export default function Settings() {
  const queryClient = useQueryClient();
  const [dirtyValues, setDirtyValues] = useState({});
  const [telegramStatus, setTelegramStatus] = useState(null);

  const { data: settings, isLoading } = useQuery({
    queryKey: ["settings"],
    queryFn: () => api.listSettings(),
    staleTime: 60_000,
  });

  const values = {};
  const metaByKey = {};
  if (settings) {
    for (const setting of settings) {
      values[setting.key] = setting.value;
      metaByKey[setting.key] = setting;
    }
  }

  const saveMutation = useMutation({
    mutationFn: (updates) => api.updateSettings(updates),
    onSuccess: () => {
      // Der Verkaufsmodus ändert Entwurfstexte und Untergrenzen, die andere Seiten zeigen.
      for (const key of ["settings", "listings", "inventory", "dueAdjustments", "shipping"]) {
        queryClient.invalidateQueries({ queryKey: [key] });
      }
      setDirtyValues({});
    },
  });

  const telegramMutation = useMutation({
    mutationFn: () => api.testTelegram(),
    onSuccess: (result) => {
      // Die Serverantwort nennt, ob fehlgeschlagene Berichte neu angestossen
      // wurden. Der Statuspunkt im Header soll das zeitnah zeigen, nicht erst
      // beim naechsten Fuenf-Minuten-Abruf.
      setTelegramStatus({ type: "success", message: result?.message || "Testnachricht gesendet." });
      setTimeout(() => setTelegramStatus(null), 8000);
      if (result?.requeued?.length) {
        setTimeout(() => queryClient.invalidateQueries({ queryKey: ["pipeline-status"] }), 20_000);
      }
    },
    onError: (error) => {
      setTelegramStatus({ type: "error", message: error.message || "Fehler beim Senden" });
      setTimeout(() => setTelegramStatus(null), 4000);
    },
  });

  const hasDirty = Object.keys(dirtyValues).length > 0;

  const handleChange = (key, value) => {
    setDirtyValues((prev) => ({ ...prev, [key]: value }));
  };

  const handleSave = () => {
    const updates = Object.entries(dirtyValues)
      .filter(([key, value]) => value !== values[key])
      .map(([key, value]) => ({ key, value }));

    if (updates.length > 0) {
      saveMutation.mutate(updates);
    }
  };

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-20">
        <div className="h-8 w-8 border-2 border-lego-yellow border-t-transparent rounded-full animate-spin" />
      </div>
    );
  }

  return (
    <div>
      <div className="mb-6">
        <h1 className="text-2xl font-bold text-text-primary">Einstellungen</h1>
        <p className="text-text-muted text-sm mt-1">
          Zugangsdaten, Scheduler und Infrastruktur werden auf dem Server konfiguriert, nicht hier.
        </p>
      </div>

      <div className="bg-bg-card border border-border rounded-xl p-4 mb-6 text-sm text-text-muted">
        Fuer Produktions-Takte, Domains und Reverse Proxy gilt die Server-Konfiguration. Diese Seite steuert bewusst nur
        Laufzeitwerte, die die App direkt verwenden kann.
      </div>

      <div className="space-y-6">
        {FIELD_CONFIG.map((section) => (
          <div key={section.category}>
            <SettingsCard
              section={section}
              values={values}
              dirtyValues={dirtyValues}
              onChange={handleChange}
              metaByKey={metaByKey}
            />

            {section.category === "sales" && <SalesModeComparison />}

            {section.category === "telegram" && (
              <div className="mt-3 flex items-center gap-3">
                <button
                  onClick={() => telegramMutation.mutate()}
                  disabled={telegramMutation.isPending}
                  className="px-4 py-2 text-sm font-medium rounded-lg bg-bg-card border border-border
                    text-text-secondary hover:text-lego-yellow hover:border-lego-yellow/50
                    transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  {telegramMutation.isPending ? "Sende..." : "Test senden"}
                </button>
                {telegramStatus && (
                  <span className={`text-sm font-medium ${telegramStatus.type === "success" ? "text-green-400" : "text-red-400"}`}>
                    {telegramStatus.message}
                  </span>
                )}
              </div>
            )}
          </div>
        ))}
      </div>

      <div className="mt-8 flex items-center gap-4">
        <button
          onClick={handleSave}
          disabled={!hasDirty || saveMutation.isPending}
          className={`px-6 py-2.5 rounded-lg text-sm font-semibold transition-all
            ${hasDirty
              ? "bg-lego-yellow text-gray-900 hover:bg-lego-yellow/90 shadow-lg shadow-lego-yellow/20"
              : "bg-bg-hover text-text-muted cursor-not-allowed"}
            disabled:opacity-50 disabled:cursor-not-allowed`}
        >
          {saveMutation.isPending ? "Speichere..." : "Speichern"}
        </button>
        {saveMutation.isSuccess && <span className="text-sm text-green-400 font-medium">Gespeichert.</span>}
        {saveMutation.isError && <span className="text-sm text-red-400 font-medium">Fehler: {saveMutation.error?.message}</span>}
      </div>
    </div>
  );
}
