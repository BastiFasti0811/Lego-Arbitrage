import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { draft, makeItem } from "../test/fixtures";
import { HandoverPanel } from "./ListingManager";
import { ToastProvider } from "./Toast";

vi.mock("../api/client", () => ({
  api: {
    getHandover: vi.fn(),
    handoverZipUrl: (itemId, listingId) => `/api/inventory/${itemId}/listings/${listingId}/handover.zip`,
  },
}));
const { api } = await import("../api/client");

const handover = (overrides = {}) => ({
  listing_id: 1,
  item_id: 21,
  title: "LEGO 76430 Eulerei",
  body: "Neu und versiegelt",
  price: 65,
  price_type: "VB",
  condition: "Neu",
  category: "Familie, Kind & Baby > Spielzeug > LEGO & Duplo",
  photo_count: 0,
  create_url: "https://www.kleinanzeigen.de/p-anzeige-aufgeben.html",
  missing: [],
  ...overrides,
});

function renderPanel() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <HandoverPanel item={makeItem({ id: 21 })} listing={draft(64.99)} />
      </ToastProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => vi.clearAllMocks());

describe("HandoverPanel", () => {
  it("zeigt Formularwerte, ZIP und Direktlink und nennt, was fehlt", async () => {
    api.getHandover.mockResolvedValue(handover({ missing: ["Keine Fotos am Posten hinterlegt"] }));
    renderPanel();

    expect(await screen.findByText("65 € VB")).toBeInTheDocument();
    expect(screen.getByText(/Fehlt noch: Keine Fotos/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Paket laden/ })).toHaveAttribute(
      "href",
      "/api/inventory/21/listings/1/handover.zip",
    );
    expect(screen.getByRole("link", { name: /Anzeige aufgeben/ })).toHaveAttribute("href", handover().create_url);
  });

  it("kopiert Titel und Beschreibung getrennt", async () => {
    api.getHandover.mockResolvedValue(handover());
    const user = userEvent.setup();
    renderPanel();
    await user.click(await screen.findByRole("button", { name: "Titel kopieren" }));
    expect(await navigator.clipboard.readText()).toBe("LEGO 76430 Eulerei");
    await user.click(screen.getByRole("button", { name: "Beschreibung kopieren" }));
    expect(await navigator.clipboard.readText()).toBe("Neu und versiegelt");
  });

  it("zeigt den Grund, wenn es kein Paket gibt", async () => {
    api.getHandover.mockRejectedValue(new Error("Der Entwurf hat keinen Preis"));
    renderPanel();
    expect(await screen.findByText("Der Entwurf hat keinen Preis")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Paket laden/ })).not.toBeInTheDocument();
  });
});
