// Ändern und Beenden eines per API eingestellten eBay-Angebots geht sofort an
// eBay; das Backend lehnt es ohne Bestätigung ab (#49). Von Hand eingestellte
// Anzeigen betrifft es nicht, dort fragt niemand nach.
export function confirmEbayWrite(listing, question) {
  return !listing.via_ebay_api || confirm(question);
}
