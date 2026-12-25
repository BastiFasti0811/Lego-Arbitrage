import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { active, makeItem } from "../test/fixtures";
import ListingManager from "./ListingManager";
import { ToastProvider } from "./Toast";

vi.mock("../api/client", () => ({ api: { listListings: vi.fn(), endListing: vi.fn() } }));
const { api } = await import("../api/client");

const offer = (overrides = {}) => ({ ...active("EBAY"), price_type: "FIXED", price_changes: [], ...overrides });

function renderManager() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <ListingManager item={makeItem({ id: 21 })} onClose={vi.fn()} onChanged={vi.fn()} />
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const endButton = () => screen.findByRole("button", { name: "Beendet/geloescht" });

beforeEach(() => vi.resetAllMocks());

describe("eBay-Angebot beenden (#71)", () => {
  it("meldet einen dabei gefundenen Verkauf und bietet kein neues Inserat an", async () => {
    api.listListings.mockResolvedValueOnce([offer()]).mockResolvedValue([offer({ status: "SOLD" })]);
    api.endListing.mockResolvedValue(
      offer({ status: "SOLD", sync_message: "✅ Auf eBay verkauft: Set 21 für 620,00 €" }),
    );
    renderManager();

    await userEvent.click(await endButton());

    expect(await screen.findByRole("status")).toHaveTextContent("Auf eBay verkauft: Set 21 für 620,00 €");
    // Kleinanzeigen und eBay: beide Abschnitte wissen, dass der Posten weg ist.
    await waitFor(() => expect(screen.getAllByText("Artikel ist verkauft.")).toHaveLength(2));
    expect(screen.queryByRole("button", { name: "Inserat vorbereiten" })).toBeNull();
  });

  it("bleibt ohne Fund still und bietet danach ein neues Inserat an", async () => {
    api.listListings.mockResolvedValueOnce([offer()]).mockResolvedValue([offer({ status: "ENDED" })]);
    api.endListing.mockResolvedValue(offer({ status: "ENDED", sync_message: null }));
    renderManager();

    await userEvent.click(await endButton());

    await waitFor(() => expect(screen.getAllByRole("button", { name: "Inserat vorbereiten" })).toHaveLength(2));
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("zeigt den Fehler und laesst einen zweiten Versuch zu", async () => {
    api.listListings.mockResolvedValue([offer()]);
    api.endListing.mockRejectedValue(new Error("Bestellungen ließen sich nicht abfragen — bitte noch einmal beenden"));
    renderManager();

    await userEvent.click(await endButton());

    expect(await screen.findByText(/bitte noch einmal beenden/)).toBeInTheDocument();
    expect(await endButton()).toBeEnabled();
  });
});
