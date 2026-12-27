import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { active, makeItem } from "../test/fixtures";
import ListingManager from "./ListingManager";
import { ToastProvider } from "./Toast";

vi.mock("../api/client", () => ({
  api: {
    listListings: vi.fn(),
    endListing: vi.fn(),
    updateListing: vi.fn(),
    acceptSuggestion: vi.fn(),
    ebayStatus: vi.fn(),
    publishOnEbay: vi.fn(),
    sendEbayTracking: vi.fn(),
    itemShipping: vi.fn(),
  },
}));
const { api } = await import("../api/client");

const offer = (overrides = {}) => ({ ...active("EBAY"), price_type: "FIXED", price_changes: [], ...overrides });

function renderManager() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter>
          <ListingManager item={makeItem({ id: 21 })} onClose={vi.fn()} onChanged={vi.fn()} />
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const endButton = () => screen.findByRole("button", { name: "Beendet/geloescht" });

beforeEach(() => {
  vi.resetAllMocks();
  api.itemShipping.mockResolvedValue({ comparison: null, source: null, source_url: null });
});
afterEach(() => vi.unstubAllGlobals());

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

describe("Schreibzugriffe auf eBay nur mit Bestätigung (#49)", () => {
  const apiOffer = (overrides = {}) => offer({ via_ebay_api: true, ...overrides });
  const answer = (value) => {
    const confirm = vi.fn().mockReturnValue(value);
    vi.stubGlobal("confirm", confirm);
    return confirm;
  };
  const ebayDraft = () => offer({ status: "DRAFT", title: "LEGO 75192", body: "Text", current_price: 649.9 });

  const changePrice = async () => {
    await userEvent.type(await screen.findByPlaceholderText("Neuer Preis"), "89.5");
    await userEvent.click(screen.getByRole("button", { name: "Preis aendern" }));
  };
  const accept = async () => userEvent.click(await screen.findByRole("button", { name: /^Übernommen/ }));
  const end = async () => userEvent.click(await endButton());

  it.each([
    ["Preis ändern", changePrice, "updateListing", [21, 2, { current_price: 89.5 }, true]],
    ["Vorschlag übernehmen", accept, "acceptSuggestion", [21, 2, true]],
    ["Beenden", end, "endListing", [21, 2, true]],
  ])("%s: ohne Zustimmung passiert nichts, mit Zustimmung geht es bestätigt raus", async (_name, act, method, args) => {
    api.listListings.mockResolvedValue([apiOffer({ suggested_price: 85 })]);
    api[method].mockResolvedValue(apiOffer());
    answer(false);
    renderManager();

    await act();
    expect(api[method]).not.toHaveBeenCalled();

    answer(true);
    await userEvent.clear(screen.getByPlaceholderText("Neuer Preis"));
    await act();
    expect(api[method]).toHaveBeenCalledWith(...args);
  });

  it("fragt bei von Hand eingestellten Anzeigen nicht nach", async () => {
    api.listListings.mockResolvedValue([offer()]);
    api.endListing.mockResolvedValue(offer({ status: "ENDED" }));
    const confirm = answer(false);
    renderManager();
    await end();
    expect(confirm).not.toHaveBeenCalled();
    expect(api.endListing).toHaveBeenCalled();
  });

  it("stellt erst nach Bestätigung ein und nennt Ziel und Preis", async () => {
    api.listListings.mockResolvedValue([ebayDraft()]);
    api.ebayStatus.mockResolvedValue({ configured: true, environment: "production", dry_run: false });
    api.publishOnEbay.mockResolvedValue(apiOffer());
    const confirm = answer(false);
    renderManager();
    const button = await screen.findByRole("button", { name: "Auf eBay einstellen" });

    await userEvent.click(button);
    expect(confirm).toHaveBeenCalledWith("Auf eBay einstellen: „LEGO 75192“ für 649,90 €?");
    expect(api.publishOnEbay).not.toHaveBeenCalled();

    confirm.mockReturnValue(true);
    await userEvent.click(button);
    expect(api.publishOnEbay).toHaveBeenCalledWith(21, 2, true);
  });

  it("zeigt im Testmodus die Daten statt eines Erfolgs", async () => {
    api.listListings.mockResolvedValue([ebayDraft()]);
    api.ebayStatus.mockResolvedValue({ configured: true, environment: "production", dry_run: true });
    api.publishOnEbay.mockResolvedValue({ ...ebayDraft(), dry_run_payload: { sku: "LA-P-21-2" } });
    renderManager();

    await userEvent.click(await screen.findByRole("button", { name: "Testlauf: eBay-Daten erzeugen" }));

    expect(await screen.findByRole("status")).toHaveTextContent("nichts an eBay geschickt");
    expect(api.publishOnEbay).toHaveBeenCalledWith(21, 2, false); // ohne Dialog nie als bestätigt
    expect(screen.getByText(/"LA-P-21-2"/)).toBeInTheDocument();
    expect(screen.queryByText("Auf eBay eingestellt")).toBeNull();
  });
});

it("holt nach einer Ablehnung den Schalter neu und fragt dann nach (#49)", async () => {
  const status = { configured: true, environment: "production", dry_run: true };
  api.listListings.mockResolvedValue([offer({ status: "DRAFT", title: "LEGO 75192", body: "Text" })]);
  api.ebayStatus.mockResolvedValueOnce(status).mockResolvedValue({ ...status, dry_run: false });
  api.publishOnEbay.mockRejectedValue(new Error("Einstellen auf eBay braucht deine Bestätigung"));
  renderManager();

  await userEvent.click(await screen.findByRole("button", { name: "Testlauf: eBay-Daten erzeugen" }));

  expect(await screen.findByRole("button", { name: "Auf eBay einstellen" })).toBeInTheDocument();
});

describe("Sendungsnummer an eBay (#49)", () => {
  const sold = offer({ status: "SOLD", via_ebay_api: true });
  const send = async () => {
    await userEvent.type(await screen.findByLabelText("Sendungsnummer*"), "H1234");
    await userEvent.selectOptions(screen.getByLabelText("Versand mit"), "Hermes");
    await userEvent.click(screen.getByRole("button", { name: "An eBay melden" }));
  };

  it.each([
    ["uploaded", "Sendungsnummer zu Bestellung 12-3 an eBay gemeldet"],
    ["already_there", "Sendungsnummer steht schon an Bestellung 12-3"],
    ["dry_run", "Testmodus: Sendungsnummer nur geloggt, nichts an eBay geschickt"],
  ])("meldet das Ergebnis %s", async (status, text) => {
    api.listListings.mockResolvedValue([sold]);
    api.sendEbayTracking.mockResolvedValue({ status, order_id: "12-3", tracking_number: "H1234" });
    vi.stubGlobal("confirm", () => true);
    renderManager();
    await send();
    expect(await screen.findByRole("status")).toHaveTextContent(text);
    const data = { tracking_number: "H1234", carrier: "Hermes", order_id: null };
    expect(api.sendEbayTracking).toHaveBeenCalledWith(21, 2, data, true);
  });

  it("schickt ohne Zustimmung nichts und zeigt Fehler am Formular", async () => {
    api.listListings.mockResolvedValue([sold]);
    api.sendEbayTracking.mockRejectedValue(new Error("Mehrere Bestellungen zu diesem Angebot"));
    vi.stubGlobal("confirm", () => false);
    renderManager();
    await send();
    expect(api.sendEbayTracking).not.toHaveBeenCalled();

    vi.stubGlobal("confirm", () => true);
    await userEvent.click(screen.getByRole("button", { name: "An eBay melden" }));
    expect(await screen.findByText("Mehrere Bestellungen zu diesem Angebot")).toBeInTheDocument();
  });

  it("fehlt bei Anzeigen, die nicht über die API liefen", async () => {
    api.listListings.mockResolvedValue([offer({ status: "SOLD" })]);
    renderManager();
    await screen.findByText(/eBay:.*verkauft/);
    expect(screen.queryByText("Sendungsnummer an eBay melden")).toBeNull();
  });
});

describe("Preisregeln (#48)", () => {
  it("zeigt den Grund jeder Preisänderung, Altbestand ohne Grund", async () => {
    api.listListings.mockResolvedValue([
      offer({
        price_changes: [
          { id: 1, changed_at: "2026-10-01T10:00:00Z", old_price: 110, new_price: 100, reason: null },
          { id: 2, changed_at: "2026-12-01T10:00:00Z", old_price: 100, new_price: 95, reason: "30 Tage online" },
        ],
      }),
    ]);
    renderManager();
    expect(await screen.findByText(/100 € → 95 € · 30 Tage online/)).toBeInTheDocument();
    expect(screen.getByText(/110 € → 100 €$/)).toBeInTheDocument();
  });

  it("zeigt am Entwurf den Vermerk zum Preis und die Untergrenze der Plattform", async () => {
    api.itemShipping.mockResolvedValue({ comparison: null, source: null, min_price: { EBAY: 73.58, KLEINANZEIGEN: 61.99 } });
    api.ebayStatus?.mockResolvedValue({ configured: false });
    api.listListings.mockResolvedValue([
      offer({ status: "DRAFT", current_price: 100, price_note: "Zu wenig Daten (2 von 5 Verkäufen)" }),
    ]);
    renderManager();
    expect(await screen.findByText(/Zu wenig Daten \(2 von 5 Verkäufen\)/)).toBeInTheDocument();
    expect(await screen.findByPlaceholderText("Vorschlag: 73.58")).toBeInTheDocument();
  });
});
