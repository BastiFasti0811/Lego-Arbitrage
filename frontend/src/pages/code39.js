// Code 39 fuer die internen SKUs (L-0042): nur Ziffern, "L" und "-", dazu
// Start/Stopp "*". Je Zeichen neun Elemente, Strich und Luecke im Wechsel,
// n = schmal, w = breit (drei Module).
const PATTERNS = {
  0: "nnnwwnwnn",
  1: "wnnwnnnnw",
  2: "nnwwnnnnw",
  3: "wnwwnnnnn",
  4: "nnnwwnnnw",
  5: "wnnwwnnnn",
  6: "nnwwwnnnn",
  7: "nnnwnnwnw",
  8: "wnnwnnwnn",
  9: "nnwwnnwnn",
  L: "nnwnnnnww",
  "-": "nwnnnnwnw",
  "*": "nwnnwnwnn",
};
const WIDE = 3;

// { width, bars: [{ x, width }] } in Modulen, null bei nicht darstellbaren Zeichen.
export function code39(text) {
  const bars = [];
  let x = 0;
  for (const char of `*${text}*`) {
    const pattern = PATTERNS[char];
    if (!pattern) return null;
    [...pattern].forEach((element, index) => {
      const width = element === "w" ? WIDE : 1;
      if (index % 2 === 0) bars.push({ x, width });
      x += width;
    });
    x += 1; // Luecke zwischen zwei Zeichen
  }
  return { width: x - 1, bars };
}
