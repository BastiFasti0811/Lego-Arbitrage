import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import SalesCockpit from "./SalesCockpit";

const cockpit = (overrides = {}) => ({
  lego_holding: 49,
  lego_without_photo: 42,
  without_location: 12,
  drafts_ready: 4,
  posting_tasks: [
    { listing_id: 46, item_id: 9, title: "LEGO 31109 Piratenschiff", price: 93, missing: [] },
    { listing_id: 44, item_id: 21, title: "LEGO 76430 Eulerei", price: 64.99, missing: ["Keine Fotos am Posten hinterlegt"] },
  ],
  candidates: [
    { item_id: 7, set_number: "42055", set_name: "Schaufelradbagger", suggested_price: 449, photo_count: 3, location: "B03/2" },
    { item_id: 8, set_number: "75251", set_name: "Darth Vaders Festung", suggested_price: 239, photo_count: 1, location: "B01" },
  ],
  ...overrides,
});

describe("SalesCockpit", () => {
  it("zeigt die Kopfzahlen: ohne Foto und Entwuerfe bereit", () => {
    render(<SalesCockpit cockpit={cockpit()} onPrepare={() => {}} />);
    const section = screen.getByRole("region", { name: "Verkaufs-Cockpit" });

    expect(within(section).getByText("42/49")).toBeInTheDocument();
    expect(within(section).getByText("4")).toBeInTheDocument();
  });

  it("springt per Klick in die passenden Filter", async () => {
    const onShowWithoutPhoto = vi.fn();
    const onShowReady = vi.fn();
    render(
      <SalesCockpit cockpit={cockpit()} onShowWithoutPhoto={onShowWithoutPhoto} onShowReady={onShowReady} onPrepare={() => {}} />,
    );

    await userEvent.click(screen.getByRole("button", { name: /^ohne Foto/ }));
    await userEvent.click(screen.getByRole("button", { name: /^Entwürfe bereit/ }));

    expect(onShowWithoutPhoto).toHaveBeenCalledTimes(1);
    expect(onShowReady).toHaveBeenCalledTimes(1);
  });

  it("listet die Kandidaten und bereitet per Klick das Inserat vor", async () => {
    const onPrepare = vi.fn();
    render(<SalesCockpit cockpit={cockpit()} onPrepare={onPrepare} />);

    const list = screen.getByRole("list", { name: /zum Inserieren/ });
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
    expect(within(list).getByText("Schaufelradbagger")).toBeInTheDocument();
    expect(within(list).getByText(/B03\/2/)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Inserat vorbereiten: 42055 Schaufelradbagger" }));
    expect(onPrepare).toHaveBeenCalledWith(expect.objectContaining({ item_id: 7 }));
  });

  it("listet die Aufgaben 'Anzeige einstellen', nennt Luecken und oeffnet das Paket", async () => {
    const onOpenTask = vi.fn();
    render(<SalesCockpit cockpit={cockpit()} onPrepare={() => {}} onOpenTask={onOpenTask} />);

    const list = screen.getByRole("list", { name: /Anzeige einstellen \(2\)/ });
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
    expect(within(list).getByText("Keine Fotos am Posten hinterlegt")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Übergabepaket öffnen: LEGO 76430 Eulerei" }));
    expect(onOpenTask).toHaveBeenCalledWith(expect.objectContaining({ listing_id: 44, item_id: 21 }));
  });

  it("zeigt zuerst fuenf Aufgaben und auf Klick alle", async () => {
    const tasks = Array.from({ length: 7 }, (_, i) => ({ listing_id: i, item_id: i, title: `Entwurf ${i}`, price: 10, missing: [] }));
    render(<SalesCockpit cockpit={cockpit({ posting_tasks: tasks })} onPrepare={() => {}} />);
    const list = screen.getByRole("list", { name: /Anzeige einstellen \(7\)/ });
    expect(within(list).getAllByRole("listitem")).toHaveLength(5);
    await userEvent.click(screen.getByRole("button", { name: "Alle 7 zeigen" }));
    expect(within(list).getAllByRole("listitem")).toHaveLength(7);
  });

  it("blendet den Aufgabenblock ohne Aufgaben aus", () => {
    render(<SalesCockpit cockpit={cockpit({ posting_tasks: [] })} onPrepare={() => {}} />);
    expect(screen.queryByText(/Anzeige einstellen/)).not.toBeInTheDocument();
  });

  it("verweist ohne Kandidaten aufs Fotografieren", () => {
    render(<SalesCockpit cockpit={cockpit({ candidates: [] })} onPrepare={() => {}} />);
    expect(screen.getByText(/Als Nächstes fotografieren: 42 ohne Foto/)).toBeInTheDocument();
  });
});
