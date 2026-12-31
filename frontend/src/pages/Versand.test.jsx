import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import ShippingPanel from "../components/ShippingPanel";
import { NEW_TARIFF } from "../components/tariffForm";
import { ToastContext } from "../components/toastContext";
import Versand from "./Versand";

vi.mock("../api/client", () => ({
  api: {
    shippingTariffs: vi.fn(), saveShippingTariffs: vi.fn(), resetShippingTariffs: vi.fn(), shippingExamples: vi.fn(),
    compareShipping: vi.fn(), itemShipping: vi.fn(), saveItemParcel: vi.fn(),
  },
}));

const { api } = await import("../api/client");
const toast = { error: vi.fn(), success: vi.fn(), warning: vi.fn() };

const tariff = (carrier, name, price, extra) => ({
  ...NEW_TARIFF, carrier, name, price_eur: price, max_weight_kg: 2, max_length_cm: 60, valid_from: "2026-01-01",
  source_url: "https://example.org/preise", checked_on: "2026-12-25", ...extra,
});
const packet = tariff("DHL", "Päckchen S", 4.19, { tracked: false, liability_eur: 0 });
const gls = tariff("GLS", "XS", 4.59);
const dhl = tariff("DHL", "Paket 2 kg", 6.19);
const comparison = {
  day: "2026-12-25", parcel: { length_cm: 20, width_cm: 14, height_cm: 10, weight_kg: 1 },
  options: [packet, gls, dhl], recommended: [gls, dhl],
  unavailable: [{ carrier: "DPD", reason: "Paket zu groß oder zu schwer" }], liability_short: false, cost: 4.59,
};

function show(ui) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastContext.Provider value={toast}><MemoryRouter>{ui}</MemoryRouter></ToastContext.Provider>
    </QueryClientProvider>,
  );
}

const fill = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

beforeEach(() => {
  vi.clearAllMocks();
  api.shippingExamples.mockResolvedValue([]);
  api.shippingTariffs.mockResolvedValue({ tariffs: [packet, dhl, gls], customized: false });
});

it("vergleicht ein Paket und zeigt Reihenfolge, Empfehlung, Stand und Ausfälle", async () => {
  api.compareShipping.mockResolvedValue(comparison);
  show(<Versand />);
  fill("Länge (cm)", "20");
  fill("Breite (cm)", "14");
  fill("Höhe (cm)", "10");
  fill("Gewicht (kg)", "1");
  fireEvent.click(screen.getByRole("button", { name: "Vergleichen" }));

  const result = within(await screen.findByRole("region", { name: "Ergebnis" }));
  const rows = result.getAllByRole("row").slice(1);
  expect(rows.map((r) => r.cells[0].textContent)).toEqual(["4,19 €", "4,59 €", "6,19 €"]);
  expect(rows[0]).toHaveTextContent("ohne Sendungsverfolgung");
  expect(rows[0]).not.toHaveTextContent("empfohlen");
  expect(rows[1]).toHaveTextContent("GLS XS");
  expect(rows[1]).toHaveTextContent("empfohlen");
  expect(rows[1]).toHaveTextContent("25.12.2026");
  expect(result.getByText("DPD: Paket zu groß oder zu schwer")).toBeInTheDocument();
  expect(api.compareShipping.mock.calls[0][0]).toEqual({ length_cm: 20, width_cm: 14, height_cm: 10, weight_kg: 1 });
});

it("zeigt Kleinanzeigen-Versand getrennt, ohne Empfehlung", async () => {
  const ka = tariff("HERMES", "Päckchen", 3.7, {
    channel: "KLEINANZEIGEN", delivery: "SHOP", liability_eur: 50, checked_on: "2026-12-30",
  });
  api.compareShipping.mockResolvedValue({ ...comparison, kleinanzeigen: [ka] });
  show(<Versand />);
  fill("Länge (cm)", "20");
  fill("Breite (cm)", "14");
  fill("Höhe (cm)", "10");
  fill("Gewicht (kg)", "1");
  fireEvent.click(screen.getByRole("button", { name: "Vergleichen" }));

  const result = within(await screen.findByRole("region", { name: "Ergebnis" }));
  const table = result.getByRole("table", { name: /Über Kleinanzeigen/ });
  const [row] = within(table).getAllByRole("row").slice(1);
  expect(row).toHaveTextContent("3,70 €");
  expect(row).toHaveTextContent("Hermes Päckchen");
  expect(row).toHaveTextContent("Paketshop / Packstation");
  expect(row).not.toHaveTextContent("empfohlen");
  expect(row).toHaveTextContent("Haftung 50 € (angenommen)");
  expect(table).toHaveTextContent("zahlt der Käufer");
});

it("legt Kleinanzeigen-Tarife im eigenen Reiter an", async () => {
  const ka = tariff("DHL", "Paket S", 6.19, { channel: "KLEINANZEIGEN" });
  api.shippingTariffs.mockResolvedValue({ tariffs: [packet, dhl, gls, ka], customized: false });
  api.saveShippingTariffs.mockImplementation(async (tariffs) => ({ tariffs, customized: true }));
  show(<Versand />);
  // Im DHL-Reiter steht nur der Direktversand.
  await screen.findByRole("button", { name: "DHL Paket 2 kg bearbeiten" });
  expect(screen.queryByRole("button", { name: "Kleinanzeigen DHL Paket S bearbeiten" })).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Kleinanzeigen" }));
  expect(screen.getByRole("button", { name: "Kleinanzeigen DHL Paket S bearbeiten" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "DHL Paket 2 kg bearbeiten" })).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Tarif hinzufügen" }));
  const form = within(screen.getByRole("form", { name: "Tarif hinzufügen" }));
  expect(form.getByLabelText("Kanal")).toHaveValue("KLEINANZEIGEN");
  fireEvent.change(form.getByLabelText("Anbieter"), { target: { value: "HERMES" } });
  fireEvent.change(form.getByLabelText("Klasse"), { target: { value: "Päckchen" } });
  fireEvent.change(form.getByLabelText("Preis (€)"), { target: { value: "3.70" } });
  fireEvent.change(form.getByLabelText("Gewicht max. (kg)"), { target: { value: "25" } });
  fireEvent.change(form.getByLabelText("Längste + kürzeste (cm)"), { target: { value: "37" } });
  fireEvent.change(form.getByLabelText("Gültig ab"), { target: { value: "2026-12-30" } });
  fireEvent.change(form.getByLabelText("Quelle (Adresse der Preisseite)"), { target: { value: "https://example.org/ka" } });
  fireEvent.click(form.getByRole("button", { name: "Tarif speichern" }));

  await waitFor(() => expect(api.saveShippingTariffs).toHaveBeenCalled());
  const saved = api.saveShippingTariffs.mock.calls[0][0];
  expect(saved.at(-1)).toMatchObject({ carrier: "HERMES", channel: "KLEINANZEIGEN", name: "Päckchen", price_eur: 3.7 });
});

it("zeigt Fehler von Beispielen und Preistabelle", async () => {
  api.shippingExamples.mockRejectedValue(new Error("Server weg"));
  api.shippingTariffs.mockRejectedValue(new Error("Server weg"));
  show(<Versand />);
  expect(await screen.findByText("Beispiele nicht geladen: Server weg")).toBeInTheDocument();
  expect(await screen.findByText("Preistabelle nicht geladen: Server weg")).toBeInTheDocument();
});

it("speichert einen neuen Preis als zweite Zeile und beendet die alte", async () => {
  api.saveShippingTariffs.mockImplementation(async (tariffs) => {
    const table = { tariffs, customized: true };
    api.shippingTariffs.mockResolvedValue(table);
    return table;
  });
  show(<Versand />);
  fireEvent.click(await screen.findByRole("button", { name: "Neuer Preis für DHL Paket 2 kg" }));
  const form = within(screen.getByRole("form", { name: "Neuer Preis ab …" }));
  fireEvent.change(form.getByLabelText("Preis (€)"), { target: { value: "6.49" } });
  fireEvent.change(form.getByLabelText("Gültig ab"), { target: { value: "2027-03-01" } });
  fireEvent.click(form.getByRole("button", { name: "Tarif speichern" }));

  expect(await screen.findByText("6,49 €")).toBeInTheDocument();
  const saved = api.saveShippingTariffs.mock.calls[0][0];
  expect(saved).toHaveLength(4);
  expect(saved[1]).toEqual({ ...dhl, valid_to: "2027-02-28" });
  expect(saved[2]).toMatchObject({ name: "Paket 2 kg", price_eur: 6.49, valid_from: "2027-03-01", valid_to: null });
  expect(screen.getByRole("button", { name: "Auf Vorgabe zurücksetzen" })).toBeInTheDocument();
});

it("fragt am Posten nach fehlenden Maßen und speichert sie", async () => {
  api.itemShipping.mockResolvedValue({ source: null, source_url: null, comparison: null });
  api.saveItemParcel.mockResolvedValue({ source: "MANUAL", source_url: null, comparison });
  show(<ShippingPanel item={{ id: 7 }} value={50} />);
  expect(await screen.findByText(/Paketmaße unbekannt/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Paketmaße eintragen" }));
  fill("Länge (cm)", "20");
  fill("Breite (cm)", "14");
  fill("Höhe (cm)", "10");
  fill("Gewicht (kg)", "1");
  api.itemShipping.mockResolvedValue({ source: "MANUAL", source_url: null, comparison });
  fireEvent.click(screen.getByRole("button", { name: "Maße speichern" }));

  expect(await screen.findByText("GLS XS 4,59 € · DHL Paket 2 kg 6,19 €")).toBeInTheDocument();
  expect(screen.queryByText(/Über Kleinanzeigen ab/)).not.toBeInTheDocument();
  expect(api.saveItemParcel).toHaveBeenCalledWith(7, comparison.parcel);
  await waitFor(() => expect(screen.getByRole("button", { name: "Eigene Maße löschen" })).toBeEnabled());
});

it("nennt am Posten den günstigsten Kleinanzeigen-Versand für den Anzeigentext", async () => {
  const ka = tariff("HERMES", "Päckchen", 3.7, { channel: "KLEINANZEIGEN", delivery: "SHOP", liability_eur: 50 });
  const sPaket = tariff("HERMES", "S-Paket", 4.5, { channel: "KLEINANZEIGEN", delivery: "SHOP" });
  // Der Server waehlt nach Haftung fuer den Artikelwert, der Dialog zeigt seine Wahl.
  api.itemShipping.mockResolvedValue({
    source: "MANUAL", source_url: null,
    comparison: { ...comparison, kleinanzeigen: [ka, sPaket], kleinanzeigen_pick: sPaket },
  });
  show(<ShippingPanel item={{ id: 7 }} value={50} />);
  expect(await screen.findByText(/Über Kleinanzeigen ab 4,50 €/)).toHaveTextContent(
    "Über Kleinanzeigen ab 4,50 € (Hermes S-Paket, Paketshop / Packstation), zahlt der Käufer",
  );
});
