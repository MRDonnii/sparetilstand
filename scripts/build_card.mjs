// Builds custom_components/sparetilstand/frontend/sparetilstand-card.js from the Smart Home Cards sources
// (MRDonnii/ha-smart-home-cards): the power save card and the price card, under their own tags so they never clash
// with the card pack when both are loaded:
//   ha-power-save-card        -> sparetilstand-card
//   th-electricity-price-card -> sparetilstand-price-card
// usage: CARDS_DIR=<checkout of ha-smart-home-cards> node scripts/build_card.mjs
import zlib from "node:zlib";
import fs from "node:fs";
import path from "node:path";
import { execSync } from "node:child_process";
import { createRequire } from "node:module";

const cards = path.resolve(process.env.CARDS_DIR || "../ha-smart-home-cards");
const require = createRequire(path.join(cards, "package.json"));
const esbuild = require("esbuild");
const out = path.resolve("custom_components/sparetilstand/frontend/sparetilstand-card.js");
const pkg = JSON.parse(fs.readFileSync(path.join(cards, "package.json"), "utf8"));
let rev = "";
try { rev = execSync("git rev-parse --short HEAD", { cwd: cards }).toString().trim(); } catch { /* not a checkout */ }

const TAGS = [["ha-power-save-card", "sparetilstand-card"], ["th-electricity-price-card", "sparetilstand-price-card"],
  ["ha-power-save-off-card", "sparetilstand-slukket-card"]]; // b25: the small "Slukket lige nu" card
const NAMES = [["HA Power Save Card", "Sparetilstand"], ["TH Electricity Price Card", "Sparetilstand – elpris"]];
const rename = {
  name: "rename-tags",
  setup(b) {
    b.onLoad({ filter: /(ha-power-save-card|th-electricity-price-card|ha-power-save-card[\\/]overview)\.js$/ }, (args) => {
      let src = fs.readFileSync(args.path, "utf8");
      for (const [a, z] of [...TAGS, ...NAMES]) src = src.split(a).join(z);
      return { contents: src, loader: "js" };
    });
  },
};
const entry = `
import "./src/cards/ha-power-save-card/ha-power-save-card.js";
import "./src/cards/th-electricity-price-card/th-electricity-price-card.js";
`;
const res = await esbuild.build({
  stdin: { contents: entry, resolveDir: cards, sourcefile: "sparetilstand-card-entry.js" },
  bundle: true, format: "esm", minify: true, legalComments: "none", target: "es2020", write: false,
  plugins: [rename], logLevel: "warning",
});
const code = res.outputFiles[0].text;
for (const [a] of TAGS) if (code.includes(`"${a}"`) || code.includes(`'${a}'`)) throw new Error(`tag ${a} left in the bundle`);
const head = `/* Sparetilstand cards, built from MRDonnii/ha-smart-home-cards ${pkg.version}${rev ? ` (${rev})` : ""} by scripts/build_card.mjs. MIT. */\n`;
fs.mkdirSync(path.dirname(out), { recursive: true });
fs.writeFileSync(out, head + code);
// 0.1.0b21: a gzip copy next to it – Home Assistant's static files send it to browsers that accept gzip (~4x smaller).
const gz = zlib.gzipSync(Buffer.from(head + code), { level: 9 });
fs.writeFileSync(`${out}.gz`, gz);
console.log(out, (code.length / 1024).toFixed(0), "KiB", `(gz ${(gz.length / 1024).toFixed(0)} KiB)`);
