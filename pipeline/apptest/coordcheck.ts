// Run from the maps repo's apps/server: bun run <path>/coordcheck.ts <dataset dir>
// Checks that @cmumaps/common's pdfCoordsToGeoCoords reproduces every exported node coordinate.
import { readFileSync } from "node:fs";
import { pdfCoordsToGeoCoords } from "@cmumaps/common";
const D = `${process.argv[2] ?? "datasets/new"}/floorplans/`;
const placements = JSON.parse(readFileSync(`${D}placements.json`, "utf8"));
const graph = JSON.parse(readFileSync(`${D}all-graph.json`, "utf8"));
let n = 0;
let worst = 0;
let sum = 0;
for (const node of Object.values<any>(graph)) {
  if (!node.pos || node.floor.buildingCode === "outside") continue;
  const p = placements[node.floor.buildingCode]?.[node.floor.level];
  if (!p) continue;
  const g = pdfCoordsToGeoCoords({ geoCenter: p.center, pdfCenter: p.pdfCenter, scale: p.scale, angle: p.angle })(node.pos);
  const d = Math.hypot((g.longitude - node.coordinate.longitude) * 84719.39, (g.latitude - node.coordinate.latitude) * 111318.85);
  n++;
  sum += d;
  worst = Math.max(worst, d);
}
console.log(`nodes ${n}, mean error ${((sum / n) * 1000).toFixed(2)} mm, worst ${(worst * 1000).toFixed(2)} mm`);
process.exit(worst < 0.05 ? 0 : 1);
