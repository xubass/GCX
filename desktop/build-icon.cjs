// Development only. Run with Node and sharp to rebuild the Windows icon from ui/gcx.svg.
const fs = require("node:fs");
const path = require("node:path");
const sharp = require("sharp");
const ui = path.resolve(__dirname, "../ui");
const sizes = [16, 20, 24, 32, 40, 48, 64, 96, 128, 256];

async function build() {
  const svg = fs.readFileSync(path.join(ui, "gcx.svg"));
  const header = Buffer.alloc(6 + sizes.length * 16);
  header.writeUInt16LE(1, 2);
  header.writeUInt16LE(sizes.length, 4);
  let offset = header.length;
  const frames = [];
  for (const [i, size] of sizes.entries()) {
    const frame = await sharp(svg, {density: 576}).resize(size, size).png().toBuffer();
    const p = 6 + i * 16;
    header[p] = header[p+1] = size % 256;
    header.writeUInt16LE(1, p+4);
    header.writeUInt16LE(32, p+6);
    header.writeUInt32LE(frame.length, p+8);
    header.writeUInt32LE(offset, p+12);
    frames.push(frame);
    offset += frame.length;
  }
  fs.writeFileSync(path.join(ui, "gcx.ico"), Buffer.concat([header, ...frames]));
}
build().catch(error => { console.error(error); process.exitCode = 1; });
