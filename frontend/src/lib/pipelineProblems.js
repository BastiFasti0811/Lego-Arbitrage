// Pipeline-Probleme aus GET /api/system/status, fuer Kopfzeile und Startseite.

// Kurze, sprechende Namen fuer die ueberwachten Celery-Tasks. Unbekannte
// Tasks fallen auf den letzten Namensteil zurueck.
const TASK_LABELS = {
  "app.tasks.scrape_daily.scrape_all_watched_sets": "Preis-Scrape",
  "app.tasks.scrape_daily.scrape_kleinanzeigen_watched": "Kleinanzeigen-Scan",
  "app.tasks.scrape_daily.refresh_known_set_metadata": "Set-Metadaten",
  "app.tasks.analyze_new.analyze_new_offers": "Angebotsanalyse",
  "app.tasks.analyze_new.send_daily_summary_task": "Tagesbericht",
  "app.tasks.weekly_report.send_weekly_report_task": "Wochenreport",
  "app.tasks.auction_watch.refresh_auction_watchlist": "Auktionen",
  "app.tasks.catawiki_scan.scan_configured_categories": "Catawiki-Scan",
  "app.tasks.update_inventory.update_inventory_valuations": "Inventar-Bewertung",
  "app.tasks.work_tasks.sync_work_tasks_task": "Aufgabenliste",
  // Nutzarbeits-Pruefungen des Watchdogs: der Task lief, aber kam etwas an?
  "pipeline.offers_kleinanzeigen": "Kleinanzeigen-Angebote",
  "pipeline.offers_ebay": "eBay-Angebote",
  "pipeline.offers_amazon": "Amazon-Angebote",
  "pipeline.price_data_freshness": "Preisdaten",
  "pipeline.valuation_coverage": "Bewertungsabdeckung",
  "pipeline.catawiki_home_runner": "Catawiki-Heimscanner",
  "pipeline.catawiki_scan": "Catawiki-Ergebnis",
};

export function taskLabel(name) {
  return TASK_LABELS[name] || name.split(".").pop();
}

function formatAge(seconds) {
  if (seconds == null) return null;
  const hours = seconds / 3600;
  if (hours < 48) return `${Math.round(hours)} h`;
  return `${Math.round(hours / 24)} Tage`;
}

// Bei "failing" ist das Detail die Fehlermeldung. Bei "stale" ist es das
// Ergebnis des letzten ERFOLGREICHEN Laufs und damit irrefuehrend — dort
// zaehlt, wie lange der Task schon ueberfaellig ist. Die Nutzarbeits-
// Pruefungen (pipeline.*) haben keinen Lauf; ihr Detail ist der Befund.
export function describeProblem(task) {
  if (task.task_name.startsWith("pipeline.")) {
    return { state: "ohne Ergebnis", text: task.detail };
  }
  if (task.status === "stale") {
    const age = formatAge(task.age_seconds);
    return { state: "ueberfaellig", text: age ? `letzter erfolgreicher Lauf vor ${age}` : null };
  }
  return { state: "fehlgeschlagen", text: task.detail };
}

export function findProblems(pipeline) {
  return (pipeline?.tasks || []).filter((task) => task.status === "failing" || task.status === "stale");
}
