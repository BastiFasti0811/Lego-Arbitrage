import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { beforeEach, expect, it, vi } from "vitest";
import Settings from "./Settings";

vi.mock("../api/client", () => ({
  api: { listSettings: vi.fn(), updateSettings: vi.fn(), salesModes: vi.fn(), testTelegram: vi.fn() },
}));
const { api } = await import("../api/client");

const fee = (platform, summary) => ({ platform, summary, not_included: "Mehrwertsteuer", source: "https://example.org/gebuehren", read_on: "2026-12-26" });
const MODES = {
  current: "private",
  running_mismatches: 0,
  modes: [
    { mode: "private", note: "Privatverkauf, keine Garantie/Rücknahme.", fees: [fee("EBAY", "kostenlos")] },
    { mode: "commercial", note: "Gewerblicher Anbieter\n[PLATZHALTER Impressum]", fees: [fee("EBAY", "12 % plus 0,45 €")] },
  ],
};

beforeEach(() => {
  api.listSettings.mockResolvedValue([{ key: "sales_mode", value: "private" }]);
  api.updateSettings.mockReset().mockResolvedValue([]);
  api.salesModes.mockResolvedValue(MODES);
});

function renderPage() {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <Settings />
    </QueryClientProvider>,
  );
}

it("zeigt Zugangsdaten nur als gesetzt/nicht gesetzt, ohne Eingabefeld", async () => {
  api.listSettings.mockResolvedValue([
    { key: "telegram_bot_token", value: null, is_secret: true, is_set: true, category: "telegram" },
    { key: "catawiki_cookie_header", value: null, is_secret: true, is_set: false, category: "catawiki" },
    { key: "telegram_chat_id", value: "4711", is_secret: false, is_set: null, category: "telegram", value_length: 4 },
  ]);
  const { container } = render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <Settings />
    </QueryClientProvider>,
  );

  expect(await screen.findByText("TELEGRAM_BOT_TOKEN")).toBeInTheDocument();
  expect(screen.getAllByText("gesetzt")).toHaveLength(1);
  expect(screen.getAllByText("nicht gesetzt")).toHaveLength(3);
  expect(screen.getByDisplayValue("4711")).toBeInTheDocument();
  expect(container.querySelector('input[type="password"]')).toBeNull();
});

it("zeigt Gebühren und Text beider Modi und speichert den gewählten (#51)", async () => {
  renderPage();
  const commercial = await screen.findByRole("region", { name: "Gewerblich" });
  expect(commercial).toHaveTextContent("12 % plus 0,45 €");
  expect(commercial).toHaveTextContent("[PLATZHALTER Impressum]");
  const active = screen.getByRole("region", { name: "Privat" });
  expect(within(active).getByText("aktiv")).toBeInTheDocument();
  expect(within(active).getByRole("link", { name: "Quelle, gelesen am 26.12.2026" })).toHaveAttribute("href", "https://example.org/gebuehren");

  const select = screen.getByLabelText("Ich verkaufe");
  expect(select).toHaveValue("private");
  await userEvent.selectOptions(select, "commercial");
  await userEvent.click(screen.getByRole("button", { name: "Speichern" }));
  expect(api.updateSettings).toHaveBeenCalledWith([{ key: "sales_mode", value: "commercial" }]);
});

it("meldet laufende Anzeigen mit unpassendem Text", async () => {
  api.salesModes.mockResolvedValue({ ...MODES, current: "commercial", running_mismatches: 15 });
  renderPage();
  expect(await screen.findByRole("status")).toHaveTextContent("Laufende Anzeigen mit unpassendem Text: 15");
});

it("zeigt, warum der Wechsel abgelehnt wurde, und lässt die Seite bedienbar", async () => {
  api.updateSettings.mockRejectedValue(new Error("Offene Einstell-Aufträge: 1"));
  api.salesModes.mockRejectedValue(new Error("Serverfehler"));
  renderPage();
  expect(await screen.findByRole("alert")).toHaveTextContent("Serverfehler");
  await userEvent.selectOptions(screen.getByLabelText("Ich verkaufe"), "commercial");
  await userEvent.click(screen.getByRole("button", { name: "Speichern" }));
  expect(await screen.findByText(/Offene Einstell-Aufträge: 1/)).toBeInTheDocument();
});
