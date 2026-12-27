import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { describeProblem, findProblems, taskLabel } from "../lib/pipelineProblems";

export default function SystemStatus() {
  const [open, setOpen] = useState(false);
  const containerRef = useRef(null);

  // Liveness: antwortet die API ueberhaupt?
  const { data: health, isError: healthError } = useQuery({
    queryKey: ["health"],
    queryFn: () => api.health(),
    refetchInterval: 60_000,
  });

  // Pipeline: laufen die geplanten Tasks, und kommen die Benachrichtigungen an?
  // Das ist der einzige Kanal, der einen toten Telegram-Versand zeigen kann —
  // der Wachhund alarmiert selbst ueber Telegram.
  const { data: pipeline, isError: pipelineError } = useQuery({
    queryKey: ["pipeline-status"],
    queryFn: () => api.pipelineStatus(),
    refetchInterval: 5 * 60_000,
  });

  const problems = findProblems(pipeline);
  const hasProblems = problems.length > 0;

  // Verschwinden die Probleme, darf das Popover nicht offen stehen bleiben —
  // sonst springt es beim naechsten Problem ungefragt wieder auf. Zustand beim
  // Rendern nachfuehren statt per Effect (vermeidet einen Extra-Renderdurchlauf).
  const [hadProblems, setHadProblems] = useState(hasProblems);
  if (hasProblems !== hadProblems) {
    setHadProblems(hasProblems);
    if (!hasProblems) setOpen(false);
  }

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (event) => {
      if (event.key === "Escape") setOpen(false);
    };
    const onPointer = (event) => {
      if (containerRef.current && !containerRef.current.contains(event.target)) setOpen(false);
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("pointerdown", onPointer);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("pointerdown", onPointer);
    };
  }, [open]);

  const apiDown = healthError || (health && health.status !== "healthy");
  // /health antwortet mit 503 und checks {database, redis}, wenn die API laeuft,
  // aber eine Abhaengigkeit fehlt; das ist etwas anderes als "nicht erreichbar".
  const failedDeps = Object.entries(health?.checks || {})
    .filter(([, result]) => result !== "ok")
    .map(([name]) => (name === "database" ? "DB" : name === "redis" ? "Redis" : name));

  let dotClass = "bg-check";
  // version ist nach einem Deploy der Git-SHA (40 Zeichen); kurz anzeigen.
  const version = health?.version;
  let label = version ? (/^[0-9a-f]{40}$/.test(version) ? version.slice(0, 7) : version) : "...";
  if (apiDown) {
    dotClass = "bg-no-go";
    label = !healthError && failedDeps.length > 0 ? `${failedDeps.join(" + ")} gestört` : "API nicht erreichbar";
  } else if (pipelineError) {
    // Vor den gecachten Daten pruefen: TanStack behaelt beim fehlgeschlagenen
    // Refetch die letzten Daten, ein toter Status-Endpoint pulsierte sonst gruen.
    dotClass = "bg-check";
    label = "Status unbekannt";
  } else if (hasProblems) {
    dotClass = "bg-no-go animate-pulse";
    label = `${problems.length} ${problems.length === 1 ? "Problem" : "Probleme"}`;
  } else if (pipeline?.healthy) {
    dotClass = "bg-go-star animate-pulse";
  }

  const indicator = (
    <>
      <span className={`w-2 h-2 rounded-full shrink-0 ${dotClass}`} aria-hidden="true" />
      <span className={`font-[family-name:var(--font-mono)] ${hasProblems ? "text-no-go" : "text-text-muted"}`}>
        {label}
      </span>
    </>
  );

  return (
    <div ref={containerRef} className="relative">
      <span className="sr-only" role="status" aria-live="polite">
        Systemstatus: {label}
      </span>

      {hasProblems ? (
        <button
          type="button"
          onClick={() => setOpen((value) => !value)}
          aria-expanded={open}
          aria-label={`Systemstatus: ${label}, Details anzeigen`}
          className="flex items-center gap-2 text-xs"
        >
          {indicator}
        </button>
      ) : (
        <div className="flex items-center gap-2 text-xs" aria-hidden="true">
          {indicator}
        </div>
      )}

      {open && hasProblems && (
        // Mobil am Viewport verankert: rechts neben dem Punkt sitzt noch das
        // Zahnrad, ein rechtsbuendiges Popover ragte auf 320 px links hinaus.
        <div className="fixed inset-x-4 top-14 z-50 max-h-[60vh] overflow-y-auto rounded-lg border border-border bg-bg-card p-3 shadow-lg md:absolute md:inset-x-auto md:right-0 md:top-auto md:mt-2 md:w-80">
          <p className="mb-2 text-xs font-semibold text-text-primary">Pipeline-Probleme</p>
          <ul className="space-y-2">
            {problems.map((task) => {
              const { state, text } = describeProblem(task);
              return (
                <li key={task.task_name} className="text-xs">
                  <span className="font-medium text-text-primary">{taskLabel(task.task_name)}</span>
                  <span className="text-no-go"> — {state}</span>
                  {text && <p className="mt-0.5 break-words text-text-muted line-clamp-4">{text}</p>}
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </div>
  );
}
