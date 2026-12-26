import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { copyListingText, downloadPhotos, isOfficialPhoto, photosForListing, PLATFORM_LABELS, platformCreateUrl } from "../pages/listingPrep";
import { confirmEbayWrite } from "../lib/ebayConfirm";
import { formatEuro } from "../lib/euro";
import { useItemShipping } from "../lib/shipping";
import EbayTracking from "./EbayTracking";
import ShippingPanel from "./ShippingPanel";
import SuggestionActions from "./SuggestionActions";
import { useToast } from "./toastContext";

const PLATFORMS = ["KLEINANZEIGEN", "EBAY"];
const SMALL_BUTTON = "text-xs px-2 py-1 rounded bg-bg-hover text-text-primary border border-border hover:border-lego-yellow";
const INPUT = "w-full bg-bg-primary border border-border rounded px-2 py-1 text-sm text-text-primary";

function today() {
  return new Date().toISOString().split("T")[0];
}
const STATUS_LABELS = { ACTIVE: "aktiv", PAUSED: "pausiert", ENDED: "beendet", SOLD: "verkauft", DRAFT: "Entwurf" };

function formatDate(value) {
  return value ? new Date(value).toLocaleDateString("de-DE") : "—";
}

function ActivateForm({ itemId, platform, onDone }) {
  const [price, setPrice] = useState("");
  const [listedAt, setListedAt] = useState(today());
  const [url, setUrl] = useState("");
  const [minPrice, setMinPrice] = useState("");
  const [error, setError] = useState(null);

  const create = useMutation({
    mutationFn: () =>
      api.createListing(itemId, {
        platform,
        current_price: Number(price),
        listed_at: listedAt,
        url: url.trim() || null,
        min_price: minPrice === "" ? null : Number(minPrice),
      }),
    onSuccess: onDone,
    onError: (err) => setError(err.message),
  });

  const { data: shipping } = useItemShipping(itemId, price);
  const suggestedMin = shipping?.min_price?.[platform];

  return (
    <form
      className="space-y-2"
      onSubmit={(e) => {
        e.preventDefault();
        create.mutate();
      }}
    >
      <div className="grid grid-cols-2 gap-2">
        <label className="text-xs text-text-secondary">
          Preis (€)*
          <input type="number" step="0.01" min="0.01" required value={price} onChange={(e) => setPrice(e.target.value)}
            className="w-full bg-bg-primary border border-border rounded px-2 py-1 text-sm text-text-primary" />
        </label>
        <label className="text-xs text-text-secondary">
          Eingestellt am
          <input type="date" value={listedAt} onChange={(e) => setListedAt(e.target.value)}
            className="w-full bg-bg-primary border border-border rounded px-2 py-1 text-sm text-text-primary" />
        </label>
      </div>
      <label className="text-xs text-text-secondary block">
        URL zur Anzeige (aus der Zwischenablage einfuegen)
        <input type="url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://…"
          className="w-full bg-bg-primary border border-border rounded px-2 py-1 text-sm text-text-primary" />
      </label>
      <label className="text-xs text-text-secondary block">
        Schmerzgrenze (€), leer = Kosten-Untergrenze
        <input type="number" step="0.01" min="0.01" value={minPrice} onChange={(e) => setMinPrice(e.target.value)}
          placeholder={suggestedMin ? `Vorschlag: ${suggestedMin}` : ""}
          className="w-full bg-bg-primary border border-border rounded px-2 py-1 text-sm text-text-primary" />
      </label>
      {error && <p className="text-xs text-no-go">{error}</p>}
      <button type="submit" disabled={create.isPending}
        className="text-xs px-3 py-1.5 rounded-lg font-bold bg-lego-yellow text-black hover:bg-lego-yellow/90">
        Als eingestellt markieren
      </button>
    </form>
  );
}

const POSTING_STATUS_TEXT = {
  REQUESTED: "Wartet auf deine Freigabe",
  APPROVED: "Freigegeben — der Agent stellt ihn beim nächsten Lauf ein",
  IN_PROGRESS: "Agent füllt gerade das Formular",
  POSTED: "Eingestellt",
  DRAFT_SAVED: "Testlauf fertig: Formular gefüllt, nicht veröffentlicht",
  FAILED: "Fehlgeschlagen",
  CANCELLED: "Abgebrochen",
};
const OPEN_POSTING = new Set(["REQUESTED", "APPROVED", "IN_PROGRESS"]);

// Nachtrag ADR 0002: Ein Agent stellt den Entwurf in Sebastians eingeloggtem
// Chrome ein. Hier nur Auftrag, Freigabe, Abbruch — Loeschen gibt es nicht.
function AutoPostPanel({ item, listing, onDone }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const queryKey = ["posting-jobs", listing.id];
  const { data: jobs = [] } = useQuery({
    queryKey,
    queryFn: () => api.listPostingJobs(item.id, listing.id),
    refetchInterval: (query) => (query.state.data?.some((job) => OPEN_POSTING.has(job.status)) ? 30000 : false),
  });
  const latest = jobs[0];
  const refresh = () => {
    queryClient.invalidateQueries({ queryKey });
    onDone();
  };
  const onError = (err) => toast.error(err.message);
  const requestJob = useMutation({
    mutationFn: (dryRun) => api.requestPosting(item.id, listing.id, dryRun),
    onSuccess: (job) => {
      toast.success(job.status === "REQUESTED" ? "Auftrag angelegt — bitte freigeben" : "Auftrag angelegt");
      refresh();
    },
    onError,
  });
  const approve = useMutation({
    mutationFn: (jobId) => api.approvePosting(jobId),
    onSuccess: () => {
      toast.success("Freigegeben");
      refresh();
    },
    onError,
  });
  const cancel = useMutation({
    mutationFn: (jobId) => api.cancelPosting(jobId),
    onSuccess: () => {
      toast.info("Auftrag abgebrochen");
      refresh();
    },
    onError,
  });
  const busy = requestJob.isPending || approve.isPending || cancel.isPending;
  const open = latest && OPEN_POSTING.has(latest.status);

  return (
    <div className="rounded-lg border border-border p-3 space-y-2">
      <p className="text-xs text-text-secondary">
        Automatisch einstellen (Chrome auf victus, höchstens 3 am Tag). Die ersten 3 Anzeigen gehen nur mit deiner Freigabe raus.
      </p>
      {latest && (
        <p className="text-xs text-text-primary">
          {latest.dry_run ? "Testlauf: " : ""}
          {POSTING_STATUS_TEXT[latest.status] || latest.status}
          {latest.error ? ` — ${latest.error}` : ""}
          {latest.result_url && (
            <>
              {" · "}
              <a href={latest.result_url} target="_blank" rel="noreferrer" className="underline">Anzeige {"↗"}</a>
            </>
          )}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        {!open && (
          <>
            <button type="button" disabled={busy} onClick={() => requestJob.mutate(false)} className={`${SMALL_BUTTON} disabled:opacity-50`}>
              Automatisch einstellen
            </button>
            <button type="button" disabled={busy} onClick={() => requestJob.mutate(true)} className={`${SMALL_BUTTON} disabled:opacity-50`}>
              Testlauf (nicht veröffentlichen)
            </button>
          </>
        )}
        {open && latest.status === "REQUESTED" && (
          <button type="button" disabled={busy} onClick={() => approve.mutate(latest.id)}
            className="text-xs px-3 py-1.5 rounded-lg font-bold bg-lego-yellow text-black hover:bg-lego-yellow/90 disabled:opacity-50">
            Diese Anzeige freigeben
          </button>
        )}
        {open && latest.status !== "IN_PROGRESS" && (
          <button type="button" disabled={busy} onClick={() => cancel.mutate(latest.id)}
            className="text-xs px-2 py-1 rounded text-no-go hover:underline disabled:opacity-50">
            Auftrag abbrechen
          </button>
        )}
      </div>
    </div>
  );
}

function EbayApiPanel({ item, listing, onDone }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const { data: status } = useQuery({ queryKey: ["ebay-status"], queryFn: api.ebayStatus, staleTime: 5 * 60 * 1000 });
  const publish = useMutation({
    mutationFn: (confirmed) => api.publishOnEbay(item.id, listing.id, confirmed),
    onSuccess: (result) => {
      if (result.dry_run_payload) {
        toast.info("Testmodus: Daten nur geloggt, nichts an eBay geschickt");
        return;
      }
      toast.success("Auf eBay eingestellt");
      onDone();
    },
    onError: (err) => {
      toast.error(err.message);
      queryClient.invalidateQueries({ queryKey: ["ebay-status"] });
    },
  });
  if (!status?.configured) return null;
  const sandbox = status.environment !== "production";
  const target = sandbox ? "In der eBay-Sandbox einstellen" : "Auf eBay einstellen";
  const preview = publish.data?.dry_run_payload;
  const handlePublish = () => {
    // Ohne Dialog keine Bestätigung: Ist der Testmodus inzwischen aus und dieser Tab
    // veraltet, lehnt das Backend ab, statt ungefragt einzustellen.
    if (status.dry_run) publish.mutate(false);
    else if (confirm(`${target}: „${listing.title}“ für ${formatEuro(listing.current_price)}?`)) publish.mutate(true);
  };
  return (
    <div className="rounded-lg border border-border p-3 space-y-2">
      <p className="text-xs text-text-secondary">
        Über die eBay-API als Festpreisangebot einstellen: Titel, Text, Preis und Fotos aus diesem Entwurf.
        {status.dry_run
          ? " Testmodus: Die App baut die Daten und loggt sie, an eBay geht nichts."
          : sandbox && " Sandbox — nichts geht live."}
      </p>
      <button type="button" disabled={publish.isPending} onClick={handlePublish}
        className="text-xs px-3 py-1.5 rounded-lg font-bold bg-lego-yellow text-black hover:bg-lego-yellow/90 disabled:opacity-50">
        {status.dry_run ? "Testlauf: eBay-Daten erzeugen" : publish.isPending ? "eBay arbeitet …" : target}
      </button>
      {preview && (
        <details className="text-xs text-text-secondary">
          <summary className="cursor-pointer select-none">Daten, die an eBay gehen würden</summary>
          <pre className="mt-2 max-h-60 overflow-auto whitespace-pre-wrap break-words">{JSON.stringify(preview, null, 2)}</pre>
        </details>
      )}
    </div>
  );
}

function DraftPanel({ item, listing, onDone }) {
  const toast = useToast();
  const [url, setUrl] = useState("");
  const [price, setPrice] = useState(listing.current_price != null ? String(listing.current_price) : "");
  const [listedAt, setListedAt] = useState(today());
  const [minPrice, setMinPrice] = useState("");
  const photos = photosForListing(item, listing.platform);
  const official = photos.find(isOfficialPhoto);
  const platformLabel = PLATFORM_LABELS[listing.platform];

  const savePrice = useMutation({
    mutationFn: (value) => api.updateListing(item.id, listing.id, { current_price: value }),
    onSuccess: onDone,
    onError: (err) => toast.error(`Preis nicht gespeichert: ${err.message}`),
  });
  const refreshText = useMutation({
    mutationFn: () => api.refreshListingText(item.id, listing.id),
    onSuccess: () => {
      toast.success("Text neu geschrieben");
      onDone();
    },
    onError: (err) => toast.error(`Text nicht neu geschrieben: ${err.message}`),
  });
  const activate = useMutation({
    mutationFn: () =>
      api.activateListing(item.id, listing.id, {
        url: url.trim(),
        current_price: price === "" ? null : Number(price),
        listed_at: listedAt,
        min_price: minPrice === "" ? null : Number(minPrice),
      }),
    onSuccess: () => {
      toast.success(`${platformLabel}: Anzeige ist aktiv`);
      onDone();
    },
    onError: (err) => toast.error(err.message),
  });
  const discard = useMutation({
    mutationFn: () => api.deleteListing(item.id, listing.id),
    onSuccess: () => {
      toast.info("Entwurf verworfen");
      onDone();
    },
    onError: (err) => toast.error(err.message),
  });

  const handleCopy = async () => {
    if (await copyListingText(listing)) toast.success("Titel und Text kopiert");
    else toast.error("Kopieren hat der Browser verweigert — Text markieren und mit Strg+C kopieren");
  };

  const handlePhotos = () => {
    const count = downloadPhotos(item, listing.platform);
    if (count === 0) toast.warning("Keine Fotos hinterlegt — vor dem Einstellen unter „Bearbeiten“ ergänzen");
    else toast.info(`${count} Foto${count > 1 ? "s" : ""} werden geladen`);
  };

  const commitPrice = () => {
    const value = Number(price);
    if (price === "" || !(value > 0) || value === listing.current_price) return;
    savePrice.mutate(value);
  };

  const { data: shipping } = useItemShipping(item.id, price);
  const suggestedMin = shipping?.min_price?.[listing.platform];
  const busy = activate.isPending || refreshText.isPending || discard.isPending;

  return (
    <div className="space-y-3">
      <div className="rounded-lg border border-lego-yellow/30 bg-lego-yellow/5 p-3 space-y-2">
        <p className="text-xs text-text-secondary">Entwurf · noch nicht eingestellt</p>
        {listing.price_note && <p className="text-xs text-lego-yellow">Preisvorschlag: {listing.price_note}</p>}
        <p className="text-sm font-bold text-text-primary select-all">{listing.title || "— kein Titel —"}</p>
        <p className="text-xs text-text-secondary whitespace-pre-wrap select-all">{listing.body}</p>
        <div className="flex flex-wrap items-center gap-2">
          <button type="button" onClick={handleCopy} className={SMALL_BUTTON}>Text kopieren</button>
          <button type="button" onClick={handlePhotos} className={SMALL_BUTTON}>
            Fotos laden ({photos.length})
          </button>
          <a href={platformCreateUrl(item, listing.platform)} target="_blank" rel="noreferrer" className={SMALL_BUTTON}>
            {platformLabel} öffnen {"↗"}
          </a>
          <button type="button" onClick={() => refreshText.mutate()} disabled={busy} className={`${SMALL_BUTTON} disabled:opacity-50`}>
            {refreshText.isPending ? "Claude schreibt …" : "Text neu"}
          </button>
        </div>
        {official && (
          <p className="text-xs text-text-secondary">
            Letztes Bild ist das offizielle Produktbild (Quelle: {official.source}). Der Hinweis steht im Text, bitte stehen lassen.
          </p>
        )}
      </div>
      {listing.platform === "KLEINANZEIGEN" && <AutoPostPanel item={item} listing={listing} onDone={onDone} />}
      {listing.platform === "EBAY" && <EbayApiPanel item={item} listing={listing} onDone={onDone} />}
      <form
        className="space-y-2"
        onSubmit={(e) => {
          e.preventDefault();
          activate.mutate();
        }}
      >
        <div className="grid grid-cols-[1fr_7rem] gap-2">
          <label className="text-xs text-text-secondary">
            Anzeigen-URL nach dem Einstellen*
            <input type="url" required value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://www.kleinanzeigen.de/s-anzeige/…"
              className={INPUT} />
          </label>
          <label className="text-xs text-text-secondary">
            Preis (€)*
            <input type="number" step="0.01" min="0.01" required value={price} onChange={(e) => setPrice(e.target.value)} onBlur={commitPrice}
              className={INPUT} />
          </label>
        </div>
        <details className="text-xs text-text-secondary">
          <summary className="cursor-pointer select-none">Datum und Schmerzgrenze</summary>
          <div className="grid grid-cols-2 gap-2 mt-2">
            <label>
              Eingestellt am
              <input type="date" value={listedAt} onChange={(e) => setListedAt(e.target.value)} className={INPUT} />
            </label>
            <label>
              Schmerzgrenze (€)
              <input type="number" step="0.01" min="0.01" value={minPrice} onChange={(e) => setMinPrice(e.target.value)}
                placeholder={suggestedMin ? `Vorschlag: ${suggestedMin}` : ""} className={INPUT} />
            </label>
          </div>
        </details>
        <div className="flex items-center gap-2">
          <button type="submit" disabled={busy}
            className="text-xs px-3 py-1.5 rounded-lg font-bold bg-lego-yellow text-black hover:bg-lego-yellow/90 disabled:opacity-50">
            {activate.isPending ? "…" : "Aktiv schalten"}
          </button>
          <button type="button" disabled={busy}
            onClick={() => { if (confirm("Entwurf verwerfen?")) discard.mutate(); }}
            className="text-xs px-2 py-1 rounded text-no-go hover:underline disabled:opacity-50">
            Entwurf verwerfen
          </button>
        </div>
      </form>
    </div>
  );
}

function PreparePanel({ item, platform, onDone }) {
  const toast = useToast();
  const [price, setPrice] = useState("");
  const prepare = useMutation({
    mutationFn: () => api.prepareListing(item.id, platform, price === "" ? null : Number(price)),
    onSuccess: async (result) => {
      if (result.warning) toast.warning(result.warning);
      const copied = await copyListingText(result.listing);
      toast.success(copied ? "Entwurf angelegt, Text kopiert" : "Entwurf angelegt");
      onDone();
    },
    onError: (err) => toast.error(err.message),
  });

  return (
    <div className="space-y-2">
      <form
        className="flex flex-wrap items-end gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          prepare.mutate();
        }}
      >
        <label className="text-xs text-text-secondary">
          Preis (€), leer = Vorschlag
          <input type="number" step="0.01" min="0.01" value={price} onChange={(e) => setPrice(e.target.value)}
            className={`${INPUT} w-32`} />
        </label>
        <button type="submit" disabled={prepare.isPending}
          className="text-xs px-3 py-1.5 rounded-lg font-bold bg-lego-yellow text-black hover:bg-lego-yellow/90 disabled:opacity-50">
          {prepare.isPending ? "Claude schreibt …" : "Inserat vorbereiten"}
        </button>
      </form>
      <details className="text-xs text-text-secondary">
        <summary className="cursor-pointer select-none">Schon eingestellt? Direkt erfassen</summary>
        <div className="mt-2">
          <ActivateForm itemId={item.id} platform={platform} onDone={onDone} />
        </div>
      </details>
    </div>
  );
}

function OpenListing({ itemId, listing, onDone }) {
  const toast = useToast();
  const [priceDraft, setPriceDraft] = useState("");
  const [error, setError] = useState(null);
  const patch = useMutation({
    mutationFn: (data) => api.updateListing(itemId, listing.id, data, listing.via_ebay_api),
    onSuccess: () => {
      setError(null);
      onDone();
    },
    onError: (err) => setError(err.message),
  });
  const end = useMutation({
    mutationFn: () => api.endListing(itemId, listing.id, listing.via_ebay_api),
    onSuccess: (ended) => {
      setError(null);
      // Beim Beenden eines eBay-Angebots gleicht die App dessen Bestellungen ab (#71).
      if (ended.sync_message) toast.warning(ended.sync_message);
      onDone();
    },
    onError: (err) => setError(err.message),
  });
  const changePrice = () => {
    if (priceDraft && confirmEbayWrite(listing, `Preis auf eBay auf ${formatEuro(Number(priceDraft))} ändern?`)) {
      patch.mutate({ current_price: Number(priceDraft) });
    }
  };

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between text-sm text-text-primary">
        <span>
          {listing.current_price != null ? `${Math.round(listing.current_price)}€` : "—"} {listing.price_type === "VB" ? "VB" : ""} · {STATUS_LABELS[listing.status]}
          {" seit "}{formatDate(listing.listed_at)}
          {listing.at_floor && <span className="text-no-go"> · an der Schmerzgrenze</span>}
        </span>
        {listing.url && (
          <a href={listing.url} target="_blank" rel="noreferrer" className="text-xs text-lego-yellow hover:underline">
            Anzeige {"↗"}
          </a>
        )}
      </div>
      <div className="flex gap-2 items-center">
        <input type="number" step="0.01" placeholder="Neuer Preis" value={priceDraft}
          onChange={(e) => setPriceDraft(e.target.value)}
          className="w-28 bg-bg-primary border border-border rounded px-2 py-1 text-sm text-text-primary" />
        <button onClick={changePrice}
          className="text-xs px-2 py-1 rounded bg-bg-hover text-text-primary border border-border">Preis aendern</button>
        <button onClick={() => patch.mutate({ status: listing.status === "PAUSED" ? "ACTIVE" : "PAUSED" })}
          className="text-xs px-2 py-1 rounded bg-bg-hover text-text-primary border border-border">
          {listing.status === "PAUSED" ? "Fortsetzen" : "Pausieren"}
        </button>
        <button onClick={() => confirmEbayWrite(listing, "Angebot auf eBay beenden?") && end.mutate()} disabled={end.isPending}
          className="text-xs px-2 py-1 rounded bg-bg-hover text-no-go border border-border disabled:opacity-50">Beendet/geloescht</button>
      </div>
      {listing.suggested_price != null && listing.status === "ACTIVE" && (
        <div className="rounded-lg border border-lego-yellow/40 bg-bg-primary p-2 space-y-2">
          <p className="text-xs text-text-primary">
            Vorschlag Tages-Check: <b className="text-go-star">{formatEuro(listing.suggested_price)}</b>
            {listing.suggestion_reason && <span className="text-text-secondary"> · {listing.suggestion_reason}</span>}
          </p>
          <SuggestionActions itemId={itemId} listing={listing} onDone={onDone} />
        </div>
      )}
      {error && <p className="text-xs text-no-go">{error}</p>}
      {listing.via_ebay_api && <EbayTracking itemId={itemId} listingId={listing.id} />}
      {listing.price_changes.length > 0 && (
        <ul className="text-xs text-text-secondary">
          {listing.price_changes.map((c) => (
            <li key={c.id}>
              {formatDate(c.changed_at)}: {formatEuro(c.old_price)} → {formatEuro(c.new_price)}
              {c.reason && ` · ${c.reason}`}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export default function ListingManager({ item, onClose, onChanged }) {
  const queryClient = useQueryClient();
  const { data: listings = [] } = useQuery({
    queryKey: ["listings", item.id],
    queryFn: () => api.listListings(item.id),
  });

  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: ["listings", item.id] });
    onChanged();
  };

  const history = listings.filter((x) => x.status === "ENDED" || x.status === "SOLD");
  // `item` ist der Stand beim Oeffnen; findet erst das Beenden den eBay-Verkauf, steht er nur am Listing.
  const sold = item.status === "SOLD" || listings.some((x) => x.status === "SOLD");

  return (
    <div className="fixed inset-0 bg-black/60 flex items-center justify-center z-50 p-4" onClick={onClose}>
      <div className="bg-bg-card border border-border rounded-xl p-4 w-full max-w-lg max-h-[85vh] overflow-y-auto"
        onClick={(e) => e.stopPropagation()}>
        <div className="flex justify-between items-center mb-3">
          <h3 className="font-bold text-text-primary">Listings — {item.set_name}</h3>
          <button onClick={onClose} className="text-text-secondary hover:text-text-primary">✕</button>
        </div>
        {sold && (
          <p className="text-xs text-no-go mb-2">
            Artikel ist verkauft — offene Anzeigen unten mit „Beendet/geloescht" abraeumen!
          </p>
        )}
        {PLATFORMS.map((platform) => {
          const open = listings.find(
            (x) => x.platform === platform && (x.status === "ACTIVE" || x.status === "PAUSED" || x.status === "DRAFT"),
          );
          // Ein DRAFT ist noch keine echte Anzeige: OpenListing (Preis aendern/
          // Pausieren) passt nur auf ACTIVE/PAUSED. Solange der Artikel nicht
          // verkauft ist, bekommt der DRAFT das DraftPanel (Text, Fotos, URL
          // einfuegen -> aktiv). Bleibt ein DRAFT auf einem SOLD-Artikel liegen
          // (über eine andere Plattform verkauft), zeigt weiter OpenListing,
          // damit "Beendet/geloescht" ihn wie jede andere offene Anzeige abräumt.
          const isDraft = open?.status === "DRAFT";
          return (
            <div key={platform} className="border-t border-border/50 py-3">
              <p className="text-sm font-bold text-text-primary mb-2">{PLATFORM_LABELS[platform]}</p>
              {open && (!isDraft || sold) ? (
                <OpenListing itemId={item.id} listing={open} onDone={refresh} />
              ) : !sold ? (
                isDraft ? (
                  <DraftPanel item={item} listing={open} onDone={refresh} />
                ) : (
                  <PreparePanel item={item} platform={platform} onDone={refresh} />
                )
              ) : (
                <p className="text-xs text-text-secondary">Artikel ist verkauft.</p>
              )}
            </div>
          );
        })}
        {item.status !== "SOLD" && (
          <ShippingPanel item={item} value={listings.find((x) => x.current_price != null && x.status !== "ENDED")?.current_price} />
        )}
        {history.length > 0 && (
          <div className="border-t border-border/50 pt-3 mt-1">
            <p className="text-xs font-bold text-text-secondary mb-1">Historie</p>
            {history.map((x) => (
              <div key={x.id}>
                <p className="text-xs text-text-secondary">
                  {PLATFORM_LABELS[x.platform]}: {formatDate(x.listed_at)} eingestellt
                  {x.current_price != null && ` fuer ${Math.round(x.current_price)}€`} · {STATUS_LABELS[x.status]}
                </p>
                {x.via_ebay_api && <EbayTracking itemId={item.id} listingId={x.id} />}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
