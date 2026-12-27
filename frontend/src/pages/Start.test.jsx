import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { ToastProvider } from "../components/Toast";
import Start from "./Start";

vi.mock("../api/client", () => ({ api: { dashboard: vi.fn(), pipelineStatus: vi.fn(), finishTask: vi.fn() } }));
const { api } = await import("../api/client");

const empty = {
  tasks: [],
  new_items: [],
  new_item_days: 14,
  active_listings: [],
  review_items: [],
  review_after_days: 90,
};
const task = (overrides) => ({ id: 1, item_id: 7, entity_id: 12, priority: 1, due_at: "2026-12-27T08:00:00Z", is_due: true, ...overrides });
const review = (overrides) => ({
  item_id: 7,
  label: "42055 Schaufelradbagger",
  listed_since: "2026-09-01",
  days: 117,
  task_id: 5,
  last_resolution: null,
  next_review_on: "2026-11-30",
  ...overrides,
});

beforeEach(() => {
  vi.clearAllMocks();
  api.pipelineStatus.mockResolvedValue({ healthy: true, tasks: [] });
});

function renderPage() {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ToastProvider>
        <MemoryRouter>
          <Start />
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

it("führt jede Aufgabe mit einem Direktlink an die richtige Stelle", async () => {
  api.dashboard.mockResolvedValue({
    ...empty,
    tasks: [
      task({ kind: "kleinanzeigen_entfernen", payload: { label: "Radio", sold_via: "eBay", url: "https://www.kleinanzeigen.de/1" } }),
      task({ id: 2, kind: "kleinanzeigen_einstellen", payload: { label: "Bagger", price: 449, missing: ["Foto"] } }),
      task({ id: 3, kind: "preis_bestaetigen", is_due: false, payload: { label: "Festung", platform: "EBAY", price: 100, suggested_price: 95 } }),
    ],
  });
  renderPage();

  expect(await screen.findByRole("link", { name: "Kleinanzeigen-Anzeige löschen" })).toHaveAttribute("href", "/anpassungen#listing-12");
  expect(screen.getByRole("link", { name: /Anzeige öffnen/ })).toHaveAttribute("href", "https://www.kleinanzeigen.de/1");
  expect(screen.getByRole("link", { name: "Auf Kleinanzeigen einstellen" })).toHaveAttribute("href", "/inventar?posten=7");
  expect(screen.getByText("Fehlt noch: Foto")).toBeInTheDocument();
  expect(screen.getByText(/eBay: 100 € → 95 € · zurückgestellt bis 27\.12\.2026/)).toBeInTheDocument();
});

it("hält die Antwort auf die 90-Tage-Prüfung fest und lädt neu", async () => {
  api.dashboard
    .mockResolvedValueOnce({ ...empty, review_items: [review()] })
    .mockResolvedValue({ ...empty, review_items: [review({ task_id: null, last_resolution: "buendeln", next_review_on: "2027-03-27" })] });
  api.finishTask.mockResolvedValue({ status: "done" });
  renderPage();

  const choices = await screen.findByRole("group", { name: "Neu bewerten: 42055 Schaufelradbagger" });
  expect(within(choices).getAllByRole("button").map((b) => b.textContent)).toEqual(["Weiter warten", "Bündeln", "Anderes Portal"]);
  await userEvent.click(within(choices).getByRole("button", { name: "Bündeln" }));

  expect(api.finishTask).toHaveBeenCalledWith(5, "buendeln");
  expect(await screen.findByText("nächste Prüfung 27.3.2027")).toBeInTheDocument();
  expect(screen.getByText(/zuletzt: Bündeln/)).toBeInTheDocument();
});

it("zeigt Käufernachrichten nur an, ohne Antwortmöglichkeit", async () => {
  api.dashboard.mockResolvedValue({
    ...empty,
    tasks: [task({ kind: "nachricht_ansehen", payload: { type: "retoure", label: "Radio", from: "max", text: "Defekt" } })],
  });
  api.finishTask.mockResolvedValue({ status: "done" });
  renderPage();

  expect(await screen.findByText("Retoure ansehen")).toBeInTheDocument();
  expect(screen.getByText("max: Defekt")).toBeInTheDocument();
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Gesehen" }));
  expect(api.finishTask).toHaveBeenCalledWith(1, undefined);
});

it("zeigt neue Posten, aktive Anzeigen und Fehler", async () => {
  api.dashboard.mockResolvedValue({
    ...empty,
    new_items: [{ item_id: 3, label: "Kran", created_at: new Date().toISOString(), storage_location: "Kiste 1" }],
    active_listings: [
      { listing_id: 12, item_id: 7, label: "Radio", platform: "EBAY", status: "ACTIVE", price: 99, url: null, days_online: 1, sold: true },
    ],
  });
  api.pipelineStatus.mockResolvedValue({
    healthy: false,
    tasks: [{ task_name: "app.tasks.ebay_sync.x", status: "failing", detail: "Token abgelaufen" }],
  });
  renderPage();

  expect(await screen.findByRole("link", { name: "Kran" })).toHaveAttribute("href", "/inventar?posten=3");
  expect(screen.getByRole("link", { name: "Radio" })).toHaveAttribute("href", "/anpassungen#listing-12");
  expect(screen.getByText("eBay · seit 1 Tag · Artikel verkauft")).toBeInTheDocument();
  expect(await screen.findByText("Token abgelaufen")).toBeInTheDocument();
});

it("sagt bei leerem Bestand, dass nichts zu tun ist, und meldet Ladefehler", async () => {
  api.dashboard.mockResolvedValueOnce(empty);
  renderPage();
  expect(await screen.findByText("Nichts zu tun.")).toBeInTheDocument();
  expect(await screen.findByText(/Keine Fehler/)).toBeInTheDocument();
});

it("meldet, wenn die Startseite nicht lädt, und zeigt die Fehlerliste trotzdem", async () => {
  api.dashboard.mockRejectedValue(new Error("API Error 500"));
  renderPage();
  expect(await screen.findByText("Startseite nicht geladen: API Error 500")).toBeInTheDocument();
  expect(await screen.findByText(/Keine Fehler/)).toBeInTheDocument();
});
