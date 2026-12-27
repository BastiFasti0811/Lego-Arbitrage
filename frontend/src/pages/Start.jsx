import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import StatCard from "../components/StatCard";
import { useToast } from "../components/toastContext";
import { relativeAge } from "../lib/datetime";
import { formatEuro } from "../lib/euro";
import { describeProblem, findProblems, taskLabel } from "../lib/pipelineProblems";
import { PLATFORM_LABELS } from "./listingPrep";

// Startseite (#50): was heute zu tun ist. Aufgaben und Listen kommen aus
// GET /api/dashboard (app.services.work_tasks), Fehler aus GET /api/system/status.

const itemLink = (itemId) => `/inventar?posten=${itemId}`;
const adjustmentLink = (task) => `/anpassungen#listing-${task.entity_id}`;
const platformName = (platform) => PLATFORM_LABELS[platform] || platform;
const formatDate = (value) => new Date(value).toLocaleDateString("de-DE");

const MESSAGE_TYPES = { nachricht: "Nachricht", preisvorschlag: "Preisvorschlag", retoure: "Retoure" };

// Je Aufgabenart: Überschrift, Ziel des Links und der Satz darunter.
const TASK_KINDS = {
  kleinanzeigen_einstellen: {
    title: () => "Auf Kleinanzeigen einstellen",
    to: (task) => itemLink(task.item_id),
    detail: ({ price, missing }) =>
      missing?.length ? `Fehlt noch: ${missing.join(", ")}` : `Entwurf fertig, ${formatEuro(price)}`,
  },
  kleinanzeigen_entfernen: {
    title: () => "Kleinanzeigen-Anzeige löschen",
    to: adjustmentLink,
    detail: ({ sold_via }) => `Verkauft${sold_via ? ` über ${sold_via}` : ""}, Anzeige läuft noch`,
    urgent: true,
  },
  ebay_beenden: {
    title: () => "eBay-Angebot beenden",
    to: adjustmentLink,
    detail: ({ sold_via }) => `Verkauft${sold_via ? ` über ${sold_via}` : ""}, Angebot läuft noch`,
    urgent: true,
  },
  preis_bestaetigen: {
    title: () => "Preis bestätigen",
    to: adjustmentLink,
    detail: ({ price, suggested_price, platform }) =>
      `${platformName(platform)}: ${formatEuro(price)} → ${formatEuro(suggested_price)}`,
  },
  nachricht_ansehen: {
    title: ({ type }) => `${MESSAGE_TYPES[type] || "Nachricht"} ansehen`,
    detail: ({ from, text }) => [from, text].filter(Boolean).join(": "),
  },
};

const RESOLUTIONS = [
  { value: "weiter_warten", label: "Weiter warten" },
  { value: "buendeln", label: "Bündeln" },
  { value: "anderes_portal", label: "Anderes Portal" },
];

const SMALL_BUTTON =
  "text-xs px-3 py-1.5 rounded-lg border bg-bg-hover text-text-primary border-border hover:border-lego-yellow disabled:opacity-50";

function Section({ id, title, count, hint, empty, children }) {
  return (
    <section id={id} aria-labelledby={`${id}-title`} className="space-y-3 scroll-mt-20">
      <div>
        <h2 id={`${id}-title`} className="text-lg font-bold text-text-primary">
          {title} <span className="text-text-muted font-normal">({count})</span>
        </h2>
        {hint && <p className="text-sm text-text-secondary">{hint}</p>}
      </div>
      {count === 0 ? (
        <p className="bg-bg-card border border-border rounded-xl p-4 text-sm text-text-secondary">{empty}</p>
      ) : (
        <ul className="bg-bg-card border border-border rounded-xl divide-y divide-border">{children}</ul>
      )}
    </section>
  );
}

function AdLink({ url }) {
  if (!url) return null;
  return (
    <a href={url} target="_blank" rel="noreferrer" className="text-xs text-lego-yellow hover:underline whitespace-nowrap">
      Anzeige öffnen {"↗"}
    </a>
  );
}

function useFinishTask() {
  const queryClient = useQueryClient();
  const toast = useToast();
  return useMutation({
    mutationFn: ({ taskId, resolution }) => api.finishTask(taskId, resolution),
    onSuccess: () => toast.success("Festgehalten"),
    onError: (err) => toast.error(err.message),
    // Auch nach einem Fehler: Die Aufgabe kann in einem anderen Tab schon erledigt sein.
    onSettled: () => queryClient.invalidateQueries({ queryKey: ["dashboard"] }),
  });
}

function TaskRow({ task }) {
  const finish = useFinishTask();
  const kind = TASK_KINDS[task.kind];
  const { payload } = task;
  const title = kind ? kind.title(payload) : task.kind;
  return (
    <li className={`p-4 flex flex-wrap items-center gap-x-4 gap-y-2 ${task.is_due ? "" : "opacity-70"}`}>
      <div className="min-w-0 flex-1 basis-60">
        <p className={`text-sm font-medium ${kind?.urgent ? "text-no-go" : "text-text-primary"}`}>
          {kind?.to ? (
            <Link to={kind.to(task)} className="hover:underline">
              {title} <span aria-hidden="true">{"→"}</span>
            </Link>
          ) : (
            title
          )}
        </p>
        <p className="text-sm text-text-primary truncate">{payload.label}</p>
        <p className="text-xs text-text-secondary">
          {kind?.detail(payload)}
          {!task.is_due && ` · zurückgestellt bis ${formatDate(task.due_at)}`}
        </p>
      </div>
      <AdLink url={payload.url} />
      {task.kind === "nachricht_ansehen" && (
        <button
          type="button"
          className={SMALL_BUTTON}
          disabled={finish.isPending}
          onClick={() => finish.mutate({ taskId: task.id })}
        >
          Gesehen
        </button>
      )}
    </li>
  );
}

function ReviewRow({ entry }) {
  const finish = useFinishTask();
  const answer = RESOLUTIONS.find((r) => r.value === entry.last_resolution)?.label;
  return (
    <li className="p-4 flex flex-wrap items-center gap-x-4 gap-y-2">
      <div className="min-w-0 flex-1 basis-60">
        <Link to={itemLink(entry.item_id)} className="block text-sm font-medium text-text-primary truncate hover:underline">
          {entry.label}
        </Link>
        <p className="text-xs text-text-secondary">
          seit {entry.days} Tagen im Verkauf (ab {formatDate(entry.listed_since)})
          {answer && ` · zuletzt: ${answer}`}
        </p>
      </div>
      {entry.task_id == null ? (
        <span className="text-xs text-text-muted">nächste Prüfung {formatDate(entry.next_review_on)}</span>
      ) : (
        <div role="group" aria-label={`Neu bewerten: ${entry.label}`} className="flex flex-wrap gap-2">
          {RESOLUTIONS.map((r) => (
            <button
              key={r.value}
              type="button"
              className={SMALL_BUTTON}
              disabled={finish.isPending}
              onClick={() => finish.mutate({ taskId: entry.task_id, resolution: r.value })}
            >
              {r.label}
            </button>
          ))}
        </div>
      )}
    </li>
  );
}

function ListingRow({ listing }) {
  const status = listing.sold ? "Artikel verkauft" : listing.status === "PAUSED" ? "pausiert" : null;
  return (
    <li className="p-4 flex flex-wrap items-center gap-x-4 gap-y-2">
      <div className="min-w-0 flex-1 basis-60">
        <Link
          to={listing.sold ? `/anpassungen#listing-${listing.listing_id}` : itemLink(listing.item_id)}
          className="block text-sm font-medium text-text-primary truncate hover:underline"
        >
          {listing.label}
        </Link>
        <p className="text-xs text-text-secondary">
          {[
            platformName(listing.platform),
            listing.days_online != null && `seit ${listing.days_online} ${listing.days_online === 1 ? "Tag" : "Tagen"}`,
            status,
          ]
            .filter(Boolean)
            .join(" · ")}
        </p>
      </div>
      <span className="font-[family-name:var(--font-mono)] text-sm text-text-primary">{formatEuro(listing.price)}</span>
      <AdLink url={listing.url} />
    </li>
  );
}

function ErrorSection() {
  // Derselbe Schlüssel wie die Statusanzeige im Kopf: eine Abfrage für beide.
  const { data, isLoading, error } = useQuery({
    queryKey: ["pipeline-status"],
    queryFn: () => api.pipelineStatus(),
    refetchInterval: 5 * 60_000,
  });
  if (isLoading) return null;
  if (error) return <p className="text-no-go">Fehlerliste nicht geladen: {error.message}</p>;
  const problems = findProblems(data);
  return (
    <Section id="fehler" title="Fehler" count={problems.length} empty="Keine Fehler. Alle Hintergrundläufe sind im Plan.">
      {problems.map((task) => {
        const { state, text } = describeProblem(task);
        return (
          <li key={task.task_name} className="p-4 text-sm">
            <span className="font-medium text-text-primary">{taskLabel(task.task_name)}</span>
            <span className="text-no-go"> – {state}</span>
            {text && <p className="mt-0.5 text-xs text-text-secondary break-words line-clamp-3">{text}</p>}
          </li>
        );
      })}
    </Section>
  );
}

function DashboardSections({ data }) {
  const { tasks, review_items: reviews, new_items: newItems, active_listings: listings } = data;
  const dueTasks = tasks.filter((task) => task.is_due).length;
  const openReviews = reviews.filter((entry) => entry.task_id != null).length;
  return (
    <>
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        <StatCard label="Aufgaben fällig" value={dueTasks} color={dueTasks ? "text-lego-yellow" : "text-text-primary"} />
        <StatCard
          label="Neu bewerten"
          value={openReviews}
          sub={`ab ${data.review_after_days} Tagen`}
          color={openReviews ? "text-lego-yellow" : "text-text-primary"}
        />
        <StatCard label="Aktive Anzeigen" value={listings.length} />
        <StatCard label="Neue Posten" value={newItems.length} sub={`letzte ${data.new_item_days} Tage`} />
      </div>

      <Section id="aufgaben" title="Offene Aufgaben" count={tasks.length} empty="Nichts zu tun.">
        {tasks.map((task) => (
          <TaskRow key={task.id} task={task} />
        ))}
      </Section>

      <Section
        id="pruefung"
        title={`Über ${data.review_after_days} Tage ohne Verkauf`}
        count={reviews.length}
        hint={`Die Antwort wird nur festgehalten, die App verkauft und bündelt nichts. Nach ${data.review_after_days} Tagen fragt sie wieder.`}
        empty={`Kein Posten ist länger als ${data.review_after_days} Tage im Verkauf.`}
      >
        {reviews.map((entry) => (
          <ReviewRow key={entry.item_id} entry={entry} />
        ))}
      </Section>

      <Section
        id="neu"
        title="Neue Posten"
        count={newItems.length}
        empty={`In den letzten ${data.new_item_days} Tagen kam nichts dazu.`}
      >
        {newItems.map((item) => (
          <li key={item.item_id} className="p-4">
            <Link to={itemLink(item.item_id)} className="block text-sm font-medium text-text-primary truncate hover:underline">
              {item.label}
            </Link>
            <p className="text-xs text-text-secondary">
              {[relativeAge(item.created_at), item.storage_location].filter(Boolean).join(" · ")}
            </p>
          </li>
        ))}
      </Section>

      <Section id="anzeigen" title="Aktive Anzeigen" count={listings.length} empty="Keine Anzeige online.">
        {listings.map((listing) => (
          <ListingRow key={listing.listing_id} listing={listing} />
        ))}
      </Section>
    </>
  );
}

export default function Start() {
  const { data, isLoading, error } = useQuery({
    queryKey: ["dashboard"],
    queryFn: api.dashboard,
    refetchInterval: 60_000,
    staleTime: 0, // Zurück von einer erledigten Aufgabe: sie soll sofort weg sein.
  });

  return (
    <div className="space-y-8">
      <h1 className="text-2xl font-bold text-text-primary">Start</h1>
      {isLoading && <p className="text-text-secondary">Lade Startseite …</p>}
      {error && <p className="text-no-go">Startseite nicht geladen: {error.message}</p>}
      {data && <DashboardSections data={data} />}
      <ErrorSection />
    </div>
  );
}
