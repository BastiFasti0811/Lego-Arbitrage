import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ToastProvider } from "../components/Toast";
import { draft, makeItem, officialPhoto, photo } from "../test/fixtures";
import Inventar from "./Inventar";

vi.mock("../api/client", () => ({
  api: {
    listPlatforms: vi.fn(),
    splitInventory: vi.fn(),
    listProductGroups: vi.fn(),
    portfolioSummary: vi.fn(),
    goalProgress: vi.fn(),
    salesCockpit: vi.fn(),
    listInventory: vi.fn(),
    prepareListing: vi.fn(),
    listPicks: vi.fn(),
    shipInventory: vi.fn(),
    sellInventory: vi.fn(),
    updateInventory: vi.fn(),
    catalogStatus: vi.fn(),
    addOfficialImage: vi.fn(),
    inventoryPhotoUrl: (itemId, photoId) => `/api/inventory/${itemId}/photos/${photoId}`,
  },
}));
// Eigene Abfragen, hier nicht Gegenstand des Tests.
vi.mock("../components/ValuationStatus", () => ({ default: () => null }));
vi.mock("../components/ListingManager", () => ({
  default: ({ item }) => <div role="dialog" aria-label="Listings">{item.set_name}</div>,
}));

const { api } = await import("../api/client");

const bagger = makeItem({ id: 1, set_number: "42055", set_name: "Schaufelradbagger", photos: [photo(1)] });
const festung = makeItem({ id: 2, set_number: "75251", set_name: "Festung", photos: [photo(2)] });
const kranOhneFoto = makeItem({ id: 3, set_number: "42009", set_name: "Kran" });
const fertig = makeItem({ id: 4, set_number: "31109", set_name: "Piratenschiff", photos: [photo(4)], listings: [draft(93)] });
const radio = makeItem({ id: 5, item_type: "GENERIC", set_number: null, product_group: "Elektronik", set_name: "Radio", location_box: null, storage_location: "Dachboden" });

const candidate = (item, price) => ({
  item_id: item.id,
  set_number: item.set_number,
  set_name: item.set_name,
  suggested_price: price,
  photo_count: item.photos.length,
  location: "B01",
});

const cockpit = (candidates) => ({
  lego_holding: 4,
  lego_without_photo: 1,
  without_location: 1,
  drafts_ready: 1,
  posting_tasks: [{ listing_id: 1, item_id: 4, title: "LEGO 31109 Piratenschiff", price: 93, missing: [] }],
  candidates,
});

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter><Inventar /></MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const visibleNames = () =>
  screen.queryAllByRole("heading", { level: 3 }).map((heading) => heading.textContent);

beforeEach(() => {
  vi.clearAllMocks();
  api.listPlatforms.mockResolvedValue([]);
  api.listProductGroups.mockResolvedValue(["Elektronik", "Lego"]);
  api.portfolioSummary.mockResolvedValue(null);
  api.goalProgress.mockResolvedValue(null);
  api.listPicks.mockResolvedValue([]);
  api.salesCockpit.mockResolvedValue(cockpit([candidate(bagger, 449), candidate(festung, 239)]));
  api.listInventory.mockImplementation(async ({ item_type } = {}) =>
    [bagger, festung, kranOhneFoto, fertig, radio].filter((item) => !item_type || item.item_type === item_type),
  );
});

describe("Inventar-Seite", () => {
  it("kombiniert Foto-, Inserat- und Typ-Filter", async () => {
    renderPage();
    await screen.findByText("Schaufelradbagger", { selector: "h3" });
    expect(visibleNames()).toHaveLength(5);

    await userEvent.selectOptions(screen.getByLabelText("Foto"), "without");
    expect(visibleNames()).toEqual(["Kran", "Radio"]);

    await userEvent.selectOptions(screen.getByLabelText("Typ"), "LEGO");
    await waitFor(() => expect(visibleNames()).toEqual(["Kran"]));

    await userEvent.selectOptions(screen.getByLabelText("Foto"), "");
    await userEvent.selectOptions(screen.getByLabelText("Inserat"), "ready");
    expect(visibleNames()).toEqual(["Piratenschiff"]);
    expect(screen.getByText("1 von 4")).toBeInTheDocument();
  });

  it("laedt das offizielle Bild als gekennzeichnetes Zusatzbild ohne Titelbild-Knopf", async () => {
    api.catalogStatus.mockResolvedValue({ configured: true });
    api.addOfficialImage.mockResolvedValue([photo(1), officialPhoto(9)]);
    api.listInventory.mockResolvedValue([bagger]);
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Bearbeiten" }));
    await userEvent.click(await screen.findByRole("button", { name: "+ Offizielles Bild laden" }));

    expect(await screen.findByText("Offizielles Bild")).toHaveAttribute("title", "Quelle: Rebrickable");
    expect(api.addOfficialImage).toHaveBeenCalledWith(1);
    expect(screen.queryByRole("button", { name: "Titelbild" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Offizielles Bild neu laden" })).toBeInTheDocument();
  });

  it("zeigt den Grund, wenn das offizielle Bild nicht kommt, und ohne Katalog keinen Knopf", async () => {
    api.catalogStatus.mockResolvedValue({ configured: true });
    api.addOfficialImage.mockRejectedValue(new Error("Rebrickable kennt dieses Set nicht"));
    api.listInventory.mockResolvedValue([bagger]);
    const { unmount } = renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Bearbeiten" }));
    await userEvent.click(await screen.findByRole("button", { name: "+ Offizielles Bild laden" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("kennt dieses Set nicht");
    unmount();

    api.catalogStatus.mockResolvedValue({ configured: false });
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Bearbeiten" }));
    await waitFor(() => expect(api.catalogStatus).toHaveBeenCalledTimes(2));
    expect(screen.queryByRole("button", { name: /Offizielles Bild/ })).not.toBeInTheDocument();
  });

  it("setzt per Klick auf 'ohne Foto' im Kopf die Filter Lego + ohne Foto", async () => {
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: /^ohne Foto/ }));

    await waitFor(() => expect(visibleNames()).toEqual(["Kran"]));
    expect(screen.getByLabelText("Typ")).toHaveValue("LEGO");
    expect(screen.getByLabelText("Foto")).toHaveValue("without");
  });

  it("setzt beim Sprung aus dem Cockpit alle anderen Filter zurueck", async () => {
    renderPage();
    await screen.findByText("Schaufelradbagger", { selector: "h3" });
    await userEvent.selectOptions(screen.getByLabelText("Typ"), "LEGO");
    await userEvent.selectOptions(screen.getByLabelText("Inserat"), "listed");
    await userEvent.type(screen.getByLabelText("Suche"), "bagger");

    await userEvent.click(screen.getByRole("button", { name: /^Entwürfe bereit/ }));

    await waitFor(() => expect(visibleNames()).toEqual(["Piratenschiff"]));
    expect(screen.getByLabelText("Typ")).toHaveValue("");
    expect(screen.getByLabelText("Inserat")).toHaveValue("ready");
    expect(screen.getByLabelText("Suche")).toHaveValue("");

    await userEvent.click(screen.getByRole("button", { name: /^ohne Foto/ }));
    await waitFor(() => expect(visibleNames()).toEqual(["Kran"]));
    expect(screen.getByLabelText("Inserat")).toHaveValue("");
  });

  it.each([
    [3, true],
    [1, false],
  ])("fragt beim Verkauf von %i Stueck nach dem Gesamterloes", async (quantity, hasHint) => {
    api.listInventory.mockResolvedValue([makeItem({ id: 9, set_name: "Drache", quantity })]);
    api.sellInventory.mockResolvedValue({});
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: /^Verkaufen/ }));
    await userEvent.click(screen.getByText("Als verkauft markieren"));

    const input = screen.getByLabelText(/^Gesamterlös/);
    if (hasHint) expect(input).toHaveAccessibleDescription("Für alle 3 Stück zusammen, nicht pro Stück.");
    else expect(input).not.toHaveAccessibleDescription();

    await userEvent.type(input, "100");
    await userEvent.click(screen.getByRole("button", { name: "Verkauft" }));
    await waitFor(() =>
      expect(api.sellInventory).toHaveBeenCalledWith(9, expect.objectContaining({ sell_price: 100 })),
    );
  });

  it("zeigt am Posten, warum er sich nicht teilen laesst", async () => {
    const reason = "Läuft auf eBay — erst das eBay-Angebot beenden, dann teilen";
    api.listInventory.mockResolvedValue([makeItem({ id: 9, set_name: "Drache", quantity: 2 })]);
    api.splitInventory.mockRejectedValue(new Error(reason));
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Teilen" }));

    expect(await screen.findByText(reason)).toBeInTheDocument();
    expect(api.splitInventory).toHaveBeenCalledWith(9, 1);
  });

  it("'Naechste 3' aendert sich nach 'Inserat vorbereiten'", async () => {
    api.prepareListing.mockResolvedValue({
      listing: { title: "LEGO 42055", body: "Text", current_price: 449 },
      warning: null,
    });
    renderPage();
    const list = await screen.findByRole("list", { name: /zum Inserieren/ });
    expect(within(list).getByText("Schaufelradbagger")).toBeInTheDocument();

    // Nach dem Vorbereiten hat der Bagger einen Entwurf: das Backend nimmt ihn heraus.
    api.salesCockpit.mockResolvedValue(cockpit([candidate(festung, 239)]));
    await userEvent.click(within(list).getByRole("button", { name: "Inserat vorbereiten: 42055 Schaufelradbagger" }));

    expect(api.prepareListing).toHaveBeenCalledWith(1, "KLEINANZEIGEN", null);
    await waitFor(() => expect(within(list).queryByText("Schaufelradbagger")).not.toBeInTheDocument());
    expect(within(list).getByText("Festung")).toBeInTheDocument();
    expect(screen.getByRole("dialog", { name: "Listings" })).toHaveTextContent("Schaufelradbagger");
  });

  it("zeigt nach dem Verkauf die Pickzeile und gibt den Platz beim Versand frei", async () => {
    const pick = {
      id: 1, sku: "L-0001", set_number: "42055", set_name: "Schaufelradbagger", quantity: 1,
      location_box: "B03", location_slot: "2", storage_location: null, sell_platform: "Kleinanzeigen", sell_date: "2026-12-23",
    };
    api.sellInventory.mockResolvedValue({ ...bagger, listings: [] });
    api.shipInventory.mockResolvedValue({ status: "shipped", id: 1 });
    renderPage();
    await screen.findByText("Schaufelradbagger", { selector: "h3" });
    expect(screen.queryByRole("region", { name: /noch zu verschicken/ })).not.toBeInTheDocument();

    api.listPicks.mockResolvedValue([pick]);
    await userEvent.click(screen.getAllByRole("button", { name: /^Verkaufen/ })[0]);
    await userEvent.click(screen.getByRole("menuitem", { name: "Als verkauft markieren" }));
    await userEvent.type(await screen.findByRole("spinbutton"), "400");
    await userEvent.click(screen.getByRole("button", { name: "Verkauft" }));

    const region = await screen.findByRole("region", { name: /noch zu verschicken/ });
    expect(region).toHaveTextContent("L-000142055 Schaufelradbagger · KleinanzeigenB03/2");

    api.listPicks.mockResolvedValue([]);
    await userEvent.click(within(region).getByRole("button", { name: "Verschickt: L-0001 Schaufelradbagger" }));
    expect(api.shipInventory).toHaveBeenCalledWith(1);
    await waitFor(() => expect(region).not.toBeInTheDocument());
    expect(await screen.findByText("L-0001 verschickt, B03/2 ist frei")).toBeInTheDocument();
  });

  it("filtert Posten ohne Kiste aus dem Kopf und traegt sie im Dialog nach", async () => {
    api.updateInventory.mockResolvedValue({});
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: /^ohne Kiste/ }));
    await waitFor(() => expect(visibleNames()).toEqual(["Radio"]));
    expect(screen.getByText("Kiste fehlt")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: /Bearbeiten/ }));
    expect(screen.getByText(/Bisher notiert: Dachboden/)).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Kiste"), "b3");
    await userEvent.click(screen.getByRole("button", { name: "Speichern" }));
    expect(api.updateInventory).toHaveBeenCalledWith(
      5,
      expect.objectContaining({ location_box: "b3", location_slot: null }),
    );
    expect(api.updateInventory.mock.calls[0][1]).not.toHaveProperty("storage_location");
  });
});

describe("Direktlink von der Startseite (#50)", () => {
  it.each([
    ["1", () => screen.findByRole("dialog", { name: "Listings" }), "Schaufelradbagger"],
    ["999", () => screen.findByText(/nicht mehr im Bestand/), "nicht mehr im Bestand"],
  ])("?posten=%s", async (id, find, text) => {
    window.history.replaceState(null, "", `/inventar?posten=${id}`);
    api.listInventory.mockResolvedValue([bagger]);
    renderPage();
    expect(await find()).toHaveTextContent(text);
    expect(window.location.search).toBe("");
  });
});
