// Snapshot the NemoClaw managed-image catalog (what onboarding fetches from
// GHCR) to a JSON file, so offline onboarding can use
// `nemoclaw onboard --temp-managed-runtime-catalog <file>` instead of GHCR.
// Usage: node snapshot-catalog.js <nemoclaw-source-root> <out.json>
const path = require("path");
const fs = require("fs");
const [root, out] = process.argv.slice(2);
const cat = require(path.join(root, "dist/lib/onboard/managed-image/catalog.js"));
const { getVersion } = require(path.join(root, "dist/lib/core/version.js"));
(async () => {
  const version = getVersion({ rootDir: root });
  const release = cat.normalizeManagedImageRelease(version);
  const catalog = await cat.resolveManagedImageCatalogFromGhcr({ release, platform: "linux/arm64", environment: process.env });
  fs.writeFileSync(out, JSON.stringify(catalog, null, 2) + "\n");
  for (const [agent, c] of Object.entries(catalog)) {
    console.log(agent, c.image?.reference || c.reference || JSON.stringify(c).slice(0, 160));
  }
})().catch((e) => { console.error("FAILED:", e && e.message ? e.message : e); process.exit(1); });
