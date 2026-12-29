import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { code39 } from "./code39";

// Druckliste der SKU-Etiketten, bewusst ohne App-Rahmen und auf Weiss: was hier
// steht, kommt so aus dem Drucker. Kein Lagerort: der aendert sich, die SKU nie.
// Auswahl und Knoepfe druckt der Browser nicht mit.

function Barcode({ sku }) {
  const code = code39(sku);
  if (!code) return null;
  // 0,25 mm je Modul: schmaler lesen einfache Scanner nicht mehr sicher.
  return (
    <svg
      role="img"
      aria-label={`Barcode ${sku}`}
      viewBox={`0 0 ${code.width} 30`}
      preserveAspectRatio="none"
      shapeRendering="crispEdges"
      style={{ width: `${code.width * 0.25}mm`, height: "9mm" }}
    >
      {code.bars.map((bar) => (
        <rect key={bar.x} x={bar.x} y="0" width={bar.width} height="30" fill="#000" />
      ))}
    </svg>
  );
}

export default function Etiketten() {
  const [deselected, setDeselected] = useState(() => new Set());
  const { data: items, isLoading, error } = useQuery({
    queryKey: ["inventory", "labels"],
    queryFn: () => api.listInventory({ status: "HOLDING", limit: 500 }),
  });
  const labels = (items || []).filter((item) => item.sku).sort((a, b) => a.id - b.id);
  const selectedCount = labels.filter((item) => !deselected.has(item.id)).length;

  const toggle = (id) =>
    setDeselected((prev) => {
      const next = new Set(prev);
      if (!next.delete(id)) next.add(id);
      return next;
    });

  return (
    <div className="min-h-screen bg-white text-black p-4 print:p-0">
      <div className="print:hidden mb-4 flex flex-wrap items-center gap-3 text-sm">
        <h1 className="text-lg font-bold mr-2">Etiketten</h1>
        <button type="button" onClick={() => setDeselected(new Set())} className="border border-gray-400 rounded px-3 py-1">
          Alle
        </button>
        <button type="button" onClick={() => setDeselected(new Set(labels.map((item) => item.id)))} className="border border-gray-400 rounded px-3 py-1">
          Keine
        </button>
        <button type="button" disabled={selectedCount === 0} onClick={() => window.print()} className="bg-black text-white rounded px-3 py-1 font-bold disabled:opacity-40">
          {selectedCount} drucken
        </button>
        <span className="text-gray-600">Beim Drucken „Tatsächliche Größe“ (100 %) wählen.</span>
      </div>
      {isLoading && <p className="text-sm">Lade Posten …</p>}
      {error && <p role="alert" className="text-sm text-red-700">Posten nicht geladen: {error.message}</p>}
      {items && labels.length === 0 && <p className="text-sm">Keine Posten im Bestand.</p>}
      <ul className="flex flex-wrap gap-[2mm]">
        {labels.map((item) => {
          const selected = !deselected.has(item.id);
          return (
            <li
              key={item.id}
              className={`w-[60mm] h-[30mm] border border-gray-400 p-[2mm] overflow-hidden break-inside-avoid ${selected ? "" : "opacity-30 print:hidden"}`}
            >
              <label className="flex items-center gap-2 font-bold text-[14pt] leading-none">
                <input type="checkbox" checked={selected} onChange={() => toggle(item.id)} className="print:hidden" />
                {item.sku}
              </label>
              <p className="text-[8pt] truncate my-[1mm]">{[item.set_number, item.set_name].filter(Boolean).join(" ")}</p>
              <Barcode sku={item.sku} />
            </li>
          );
        })}
      </ul>
    </div>
  );
}
