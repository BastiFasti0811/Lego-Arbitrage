import {
  CARRIER_LABELS, DELIVERY_LABELS, formatDay, formatNumber, formatPrice, KLEINANZEIGEN_HINT, tariffKey,
} from "../lib/shipping";

function Service({ tariff }) {
  if (!tariff.tracked) return "ohne Sendungsverfolgung";
  // Ueber Kleinanzeigen nennt die Quelle keine Haftung, eingetragen ist die des Direktversands.
  const assumed = tariff.channel === "KLEINANZEIGEN" ? " (angenommen)" : "";
  return tariff.liability_eur > 0
    ? `verfolgt, Haftung ${formatNumber(tariff.liability_eur)} €${assumed}`
    : "verfolgt, ohne Haftung";
}

function OptionTable({ tariffs, recommended, caption, delivery = false }) {
  const picks = new Set(recommended.map(tariffKey));
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <caption className="text-left text-xs text-text-secondary pb-1">{caption}</caption>
        <thead className="text-left text-xs text-text-secondary">
          <tr>
            <th className="py-1 pr-3 font-medium">Preis</th>
            <th className="py-1 pr-3 font-medium">Klasse</th>
            <th className="py-1 pr-3 font-medium">Leistung</th>
            <th className="py-1 font-medium">Stand</th>
          </tr>
        </thead>
        <tbody>
          {tariffs.map((tariff) => (
            <tr key={tariffKey(tariff)} className="border-t border-border/50 align-top">
              <td className="py-1.5 pr-3 whitespace-nowrap font-[family-name:var(--font-mono)] text-text-primary">
                {formatPrice(tariff.price_eur)}
              </td>
              <td className="py-1.5 pr-3 text-text-primary">
                {CARRIER_LABELS[tariff.carrier]} {tariff.name}
                {delivery && <span className="block text-xs text-text-secondary">{DELIVERY_LABELS[tariff.delivery]}</span>}
                {picks.has(tariffKey(tariff)) && (
                  <span className="ml-2 rounded-full border border-go-star/40 px-2 py-0.5 text-[11px] text-go-star">
                    empfohlen
                  </span>
                )}
              </td>
              <td className="py-1.5 pr-3 text-text-secondary"><Service tariff={tariff} /></td>
              <td className="py-1.5 whitespace-nowrap">
                <a href={tariff.source_url} target="_blank" rel="noreferrer" title={tariff.note || undefined}
                  className="text-lego-yellow hover:underline">
                  {formatDay(tariff.checked_on)} {"↗"}
                </a>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// Ergebnis von /shipping/compare: passende Klassen, guenstigste zuerst.
export default function ShippingOptions({ comparison }) {
  const { options, recommended, unavailable, liability_short: liabilityShort } = comparison;
  const kleinanzeigen = comparison.kleinanzeigen ?? [];
  const groups = ["HOME", "SHOP"]
    .map((delivery) => ({ delivery, tariffs: options.filter((t) => t.delivery === delivery) }))
    .filter((group) => group.tariffs.length > 0);

  return (
    <div className="space-y-3">
      {options.length === 0 && <p className="text-sm text-no-go">Kein Anbieter hat eine passende Klasse.</p>}
      {options.length > 0 && recommended.length === 0 && (
        <p className="text-sm text-check">Keine Empfehlung: Kein Tarif bietet Haustür, Verfolgung und genug Haftung.</p>
      )}
      {groups.map(({ delivery, tariffs }) => (
        <OptionTable key={delivery} tariffs={tariffs} recommended={recommended} caption={`Zustellung: ${DELIVERY_LABELS[delivery]}`} />
      ))}
      {liabilityShort && (
        <p className="text-xs text-check">Der Artikel ist mehr wert als die Haftung der empfohlenen Tarife.</p>
      )}
      {unavailable.length > 0 && (
        <p className="text-xs text-text-secondary">
          {unavailable.map(({ carrier, reason }) => `${CARRIER_LABELS[carrier]}: ${reason}`).join(" · ")}
        </p>
      )}
      {kleinanzeigen.length > 0 && (
        <OptionTable tariffs={kleinanzeigen} recommended={[]}
          caption={`Über Kleinanzeigen (${KLEINANZEIGEN_HINT})`} delivery />
      )}
    </div>
  );
}
