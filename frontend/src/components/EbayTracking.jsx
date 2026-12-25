import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { api } from "../api/client";
import { useToast } from "./toastContext";

const CARRIERS = { DHL: "DHL", Hermes: "Hermes", DPD: "DPD", GLS: "GLS", DeutschePost: "Deutsche Post", Other: "Anderer" };
const FIELD = "w-full bg-bg-primary border border-border rounded px-2 py-1 text-sm text-text-primary";
const DONE = {
  uploaded: (sent) => `Sendungsnummer zu Bestellung ${sent.order_id} an eBay gemeldet`,
  already_there: (sent) => `Sendungsnummer steht schon an Bestellung ${sent.order_id}`,
  dry_run: () => "Testmodus: Sendungsnummer nur geloggt, nichts an eBay geschickt",
};

// Meldet die Sendungsnummer zur eBay-Bestellung (#49). Die App speichert sie nicht.
export default function EbayTracking({ itemId, listingId }) {
  const toast = useToast();
  const [number, setNumber] = useState("");
  const [carrier, setCarrier] = useState("DHL");
  const [orderId, setOrderId] = useState("");
  const send = useMutation({
    mutationFn: () =>
      api.sendEbayTracking(
        itemId,
        listingId,
        { tracking_number: number.trim(), carrier, order_id: orderId.trim() || null },
        true,
      ),
    onSuccess: (sent) => {
      if (sent.status === "uploaded") toast.success(DONE.uploaded(sent));
      else toast.info(DONE[sent.status](sent));
    },
  });

  return (
    <details className="text-xs text-text-secondary">
      <summary className="cursor-pointer select-none">Sendungsnummer an eBay melden</summary>
      <form
        className="mt-2 space-y-2"
        onSubmit={(e) => {
          e.preventDefault();
          if (confirm(`Sendungsnummer ${number.trim()} (${CARRIERS[carrier]}) an eBay melden? Der Käufer sieht sie dann.`)) {
            send.mutate();
          }
        }}
      >
        <div className="grid grid-cols-[1fr_8rem] gap-2">
          <label>
            Sendungsnummer*
            <input type="text" required value={number} onChange={(e) => setNumber(e.target.value)} className={FIELD} />
          </label>
          <label>
            Versand mit
            <select value={carrier} onChange={(e) => setCarrier(e.target.value)} className={FIELD}>
              {Object.entries(CARRIERS).map(([code, label]) => (
                <option key={code} value={code}>{label}</option>
              ))}
            </select>
          </label>
        </div>
        <label className="block">
          eBay-Bestellnummer (nur bei mehreren Bestellungen)
          <input type="text" value={orderId} onChange={(e) => setOrderId(e.target.value)} className={FIELD} />
        </label>
        {send.isError && <p className="text-no-go">{send.error.message}</p>}
        <button type="submit" disabled={send.isPending}
          className="px-2 py-1 rounded bg-bg-hover text-text-primary border border-border hover:border-lego-yellow disabled:opacity-50">
          {send.isPending ? "eBay arbeitet …" : "An eBay melden"}
        </button>
      </form>
    </details>
  );
}
