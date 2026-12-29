import { useState } from "react";
import { formatMoney, PHOTO_ICON } from "./inventoryFormat";

// Verkaufs-Cockpit im Inventar-Kopf (Plan KW 45): was als Naechstes
// fotografiert und eingestellt wird.
// Quelle: GET /api/inventory/cockpit (app.services.sales_cockpit).

function CockpitNumber({ label, value, hint, onClick, title }) {
  const body = (
    <>
      <span className="text-text-muted text-xs block">{label}</span>
      <span className="font-[family-name:var(--font-mono)] font-bold text-text-primary text-lg">{value}</span>
      {hint && <span className="text-text-secondary text-xs block">{hint}</span>}
    </>
  );
  if (!onClick) return <div className="min-w-[8rem]">{body}</div>;
  return (
    <button
      type="button"
      onClick={onClick}
      title={title}
      className="min-w-[8rem] text-left rounded-lg px-2 py-1 -mx-2 -my-1 hover:bg-bg-hover transition-colors"
    >
      {body}
    </button>
  );
}

const TASK_LIMIT = 5;

// Aufgaben "Anzeige einstellen": Kleinanzeigen-Entwuerfe, einstellbereite zuerst.
function PostingTasks({ tasks, onOpen }) {
  const [showAll, setShowAll] = useState(false);
  if (tasks.length === 0) return null;
  const visible = showAll ? tasks : tasks.slice(0, TASK_LIMIT);
  return (
    <div className="mt-4 pt-3 border-t border-border/50">
      <h2 id="posting-tasks-heading" className="text-text-muted text-xs uppercase tracking-wider mb-2">
        Anzeige einstellen ({tasks.length})
      </h2>
      <ul className="space-y-2" aria-labelledby="posting-tasks-heading">
        {visible.map((task) => (
          <li key={task.listing_id} className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <span className="text-text-primary text-sm flex-1 min-w-[10rem] truncate">{task.title}</span>
            {task.missing.length > 0 && <span className="text-no-go text-xs">{task.missing.join(" · ")}</span>}
            <span className="font-[family-name:var(--font-mono)] text-sm text-text-primary">{formatMoney(task.price)}</span>
            <button
              type="button"
              onClick={() => onOpen(task)}
              aria-label={`Übergabepaket öffnen: ${task.title}`}
              className="text-xs px-3 py-1.5 rounded-lg border border-border text-text-primary hover:border-lego-yellow transition-colors"
            >
              Paket öffnen
            </button>
          </li>
        ))}
      </ul>
      {tasks.length > TASK_LIMIT && (
        <button type="button" onClick={() => setShowAll(!showAll)} className="mt-2 text-xs text-text-secondary hover:underline">
          {showAll ? "Weniger zeigen" : `Alle ${tasks.length} zeigen`}
        </button>
      )}
    </div>
  );
}

function NextCandidates({ candidates, withoutPhoto, withoutLocation, onPrepare, preparingId }) {
  return (
    <div className="mt-4 pt-3 border-t border-border/50">
      <h2 id="next-candidates-heading" className="text-text-muted text-xs uppercase tracking-wider mb-2">
        Nächste {candidates.length || ""} zum Inserieren
      </h2>
      {candidates.length === 0 ? (
        <p className="text-text-secondary text-sm">
          Kein Lego-Posten mit Foto und Kiste ohne Entwurf.
          {withoutLocation > 0 && ` Zuerst Kiste eintragen: ${withoutLocation} Posten ohne Lagerort.`}
          {withoutPhoto > 0 && ` Als Nächstes fotografieren: ${withoutPhoto} ohne Foto.`}
        </p>
      ) : (
        <ol className="space-y-2" aria-labelledby="next-candidates-heading">
          {candidates.map((candidate) => (
            <li key={candidate.item_id} className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <span className="text-lego-yellow font-[family-name:var(--font-mono)] text-sm font-semibold">
                {candidate.set_number ?? "—"}
              </span>
              <span className="text-text-primary text-sm flex-1 min-w-[10rem] truncate">{candidate.set_name}</span>
              <span className="text-text-muted text-xs">
                {PHOTO_ICON} {candidate.photo_count}
                {candidate.location ? ` · ${candidate.location}` : ""}
              </span>
              <span className="font-[family-name:var(--font-mono)] text-sm text-text-primary">
                {formatMoney(candidate.suggested_price)}
              </span>
              <button
                type="button"
                onClick={() => onPrepare(candidate)}
                disabled={preparingId !== null}
                aria-label={`Inserat vorbereiten: ${candidate.set_number ?? ""} ${candidate.set_name}`.replace(/\s+/g, " ")}
                className="text-xs px-3 py-1.5 rounded-lg font-bold bg-lego-yellow text-black hover:bg-lego-yellow/90 disabled:opacity-60 transition-colors"
              >
                {preparingId === candidate.item_id ? "Bereite vor …" : "Inserat vorbereiten"}
              </button>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

export default function SalesCockpit({
  cockpit, onShowWithoutPhoto, onShowWithoutLocation, onShowReady, onPrepare, onOpenTask, preparingId = null,
}) {
  if (!cockpit) return null;
  return (
    <section aria-label="Verkaufs-Cockpit" className="bg-bg-card border border-border rounded-xl px-4 py-3 mb-6">
      <div className="flex flex-wrap items-start gap-x-8 gap-y-3">
        <CockpitNumber
          label="ohne Foto"
          value={`${cockpit.lego_without_photo}/${cockpit.lego_holding}`}
          hint="Lego, als Nächstes fotografieren"
          onClick={onShowWithoutPhoto}
          title="Lego ohne Foto in der Liste zeigen"
        />
        <CockpitNumber
          label="ohne Kiste"
          value={cockpit.without_location}
          hint="nicht inserierbar"
          onClick={onShowWithoutLocation}
          title="Posten ohne Kiste in der Liste zeigen"
        />
        <CockpitNumber
          label="Entwürfe bereit"
          value={cockpit.drafts_ready}
          hint="mit Foto, Preis und Kiste"
          onClick={onShowReady}
          title="Entwürfe bereit zum Einstellen in der Liste zeigen"
        />
      </div>
      <PostingTasks tasks={cockpit.posting_tasks} onOpen={onOpenTask} />
      <NextCandidates
        candidates={cockpit.candidates}
        withoutPhoto={cockpit.lego_without_photo}
        withoutLocation={cockpit.without_location}
        onPrepare={onPrepare}
        preparingId={preparingId}
      />
    </section>
  );
}
