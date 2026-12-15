// Coglossa's mark and the icons made from it (CGL-229), shared by tools/make-icons.mjs (which
// writes them), tools/build-docs.mjs and tools/sanitise-report.mjs (which link them) and
// check.mjs (which fails when any of them drifts from the source).
//
// The one source is brand/coglossa-mark.svg, outside public/, so it is never served itself.
import { inflateSync } from "node:zlib";
import { fileURLToPath } from "node:url";

export const SOURCE = fileURLToPath(new URL("../brand/coglossa-mark.svg", import.meta.url));
/** The source's hash and every generated file's hash, written by make-icons.mjs. */
export const LOCK = fileURLToPath(new URL("../brand/icons.lock.json", import.meta.url));

/** The PNG icons, all square and full bleed, in public/. */
export const PNGS = [
  { file: "apple-touch-icon.png", size: 180 },
  { file: "icon-192.png", size: 192 },
  { file: "icon-512.png", size: 512 },
  { file: "icon-maskable-512.png", size: 512, maskable: true },
];
export const ICO_SIZES = [16, 32, 48];
export const MANIFEST = "site.webmanifest";
/** Every file make-icons.mjs writes in public/. */
export const OUTPUTS = ["favicon.svg", "favicon.ico", ...PNGS.map((p) => p.file), MANIFEST];

/** The icon links every page carries, in this order. */
export const ICON_LINKS = [
  { rel: "icon", href: "/favicon.ico", sizes: "32x32" },
  { rel: "icon", href: "/favicon.svg", type: "image/svg+xml" },
  { rel: "apple-touch-icon", href: "/apple-touch-icon.png" },
  { rel: "manifest", href: "/site.webmanifest" },
];

/** The links as HTML, one per line, for a page's <head>. */
export function iconLinks(indent = "", close = " />") {
  return ICON_LINKS.map(
    (l) => `${indent}<link ${Object.entries(l).map(([k, v]) => `${k}="${v}"`).join(" ")}${close}`,
  ).join("\n");
}

/** public/favicon.svg: the source without its comment lines. */
export function faviconSvg(source) {
  const isComment = (line) => {
    const t = line.trim();
    return t.startsWith("<!--") && t.endsWith("-->");
  };
  const svg = source
    .split("\n")
    .filter((line) => !isComment(line))
    .join("\n");
  // The source's comment must sit on lines of its own; anything else would leak into the favicon.
  if (svg.includes("<!--")) throw new Error("coglossa-mark.svg: keep each comment on a line of its own");
  return svg;
}

const attr = (source, id, name) =>
  source.match(new RegExp(`<[a-z]+ id="${id}"[^>]*\\s${name}="([^"]*)"`))?.[1];
/** The ground's colour and the glyph's, as the source draws them. */
export const groundColour = (source) => attr(source, "background", "fill");
export const glyphColour = (source) => attr(source, "glyph", "fill");

/** The corners of the glyph's outline: it is drawn with straight lines only (M, H, V, L and z). */
export function glyphPoints(source) {
  const d = attr(source, "glyph", "d") ?? "";
  const points = [];
  let [x, y, sx, sy] = [0, 0, 0, 0];
  for (const [, cmd, args] of d.matchAll(/([MmHhVvLlZz])([^MmHhVvLlZz]*)/g)) {
    const n = (args.match(/-?(?:\d+\.?\d*|\.\d+)/g) ?? []).map(Number);
    if (/[Zz]/.test(cmd)) {
      [x, y] = [sx, sy];
      continue;
    }
    const rel = cmd === cmd.toLowerCase();
    const step = /[HhVv]/.test(cmd) ? 1 : 2;
    for (let i = 0; i < n.length; i += step) {
      if (/[Hh]/.test(cmd)) x = rel ? x + n[i] : n[i];
      else if (/[Vv]/.test(cmd)) y = rel ? y + n[i] : n[i];
      else [x, y] = rel ? [x + n[i], y + n[i + 1]] : [n[i], n[i + 1]];
      if (/[Mm]/.test(cmd) && i === 0) [sx, sy] = [x, y];
      points.push([x, y]);
    }
  }
  if (!points.length || points.flat().some((v) => !Number.isFinite(v)) || /[^MmHhVvLlZz\d\s.,-]/.test(d)) throw new Error("the glyph is not straight lines only");
  return points;
}

// The maskable icon: a launcher may crop it to any shape inside the central circle of 80% of its
// width, so the glyph is centred on its outline's box and scaled to fit well inside that circle.
export const MASKABLE_SCALE = 0.8;
export const SAFE_RADIUS = 0.4 * 512;

/** Where a point of the 512 × 512 drawing lands in the maskable icon. */
export function maskable(source) {
  const pts = glyphPoints(source);
  const xs = pts.map((p) => p[0]);
  const ys = pts.map((p) => p[1]);
  const [cx, cy] = [(Math.min(...xs) + Math.max(...xs)) / 2, (Math.min(...ys) + Math.max(...ys)) / 2];
  const map = ([x, y]) => [256 + (x - cx) * MASKABLE_SCALE, 256 + (y - cy) * MASKABLE_SCALE];
  const transform = `translate(256 256) scale(${MASKABLE_SCALE}) translate(${-cx} ${-cy})`;
  return { map, transform, points: pts.map(map) };
}

/** The maskable icon's drawing: the source with its glyph moved into the safe zone. */
export function maskableSvg(source) {
  const { transform, points } = maskable(source);
  for (const [x, y] of points)
    if (!(Math.hypot(x - 256, y - 256) <= SAFE_RADIUS)) throw new Error("the maskable glyph leaves the safe zone");
  return faviconSvg(source).replace(/<path id="glyph"[^>]*\/>/, (p) => `<g transform="${transform}">${p}</g>`);
}

// Points of the 512 × 512 drawing whose colour the pixel check knows: the ground's corners, a
// point inside the first bubble (every size), and, from 48 px, a point in the second bubble and
// one in the line of text cut out of it.
export const SAMPLES = [
  { at: [4, 4], is: "ground", corner: true },
  { at: [508, 508], is: "ground", corner: true },
  { at: [208, 168], is: "glyph" },
  { at: [304, 390], is: "glyph", from: 48 },
  { at: [304, 344], is: "ground", from: 48 },
];

/** A PNG's size and pixels (8-bit RGB or RGBA, not interlaced: what Chromium writes). */
export function decodePng(buf) {
  if (buf.readUInt32BE(0) !== 0x89504e47) throw new Error("not a PNG");
  let pos = 8;
  let ihdr;
  const idat = [];
  while (pos < buf.length) {
    const len = buf.readUInt32BE(pos);
    const type = buf.toString("latin1", pos + 4, pos + 8);
    const data = buf.subarray(pos + 8, pos + 8 + len);
    if (type === "IHDR")
      ihdr = { width: data.readUInt32BE(0), height: data.readUInt32BE(4), depth: data[8], colorType: data[9], interlace: data[12] };
    else if (type === "IDAT") idat.push(data);
    else if (type === "IEND") break;
    pos += 12 + len;
  }
  const { width, height, depth, colorType, interlace } = ihdr;
  const channels = { 2: 3, 6: 4 }[colorType];
  if (depth !== 8 || !channels || interlace) throw new Error(`unsupported PNG (depth ${depth}, colour type ${colorType})`);
  const raw = inflateSync(Buffer.concat(idat));
  const stride = width * channels;
  const px = Buffer.alloc(stride * height);
  for (let y = 0; y < height; y++) {
    const filter = raw[y * (stride + 1)];
    for (let x = 0; x < stride; x++) {
      const v = raw[y * (stride + 1) + 1 + x];
      const a = x >= channels ? px[y * stride + x - channels] : 0;
      const b = y > 0 ? px[(y - 1) * stride + x] : 0;
      const c = x >= channels && y > 0 ? px[(y - 1) * stride + x - channels] : 0;
      const p = a + b - c;
      const paeth =
        Math.abs(p - a) <= Math.abs(p - b) && Math.abs(p - a) <= Math.abs(p - c) ? a : Math.abs(p - b) <= Math.abs(p - c) ? b : c;
      px[y * stride + x] = (v + [0, a, b, (a + b) >> 1, paeth][filter]) & 0xff;
    }
  }
  const pixel = (x, y) => {
    const i = y * stride + x * channels;
    return [px[i], px[i + 1], px[i + 2], channels === 4 ? px[i + 3] : 255];
  };
  return { width, height, channels, pixel };
}

/** The images in an ICO file: each a PNG, as make-icons.mjs writes them. */
export function readIco(buf) {
  if (buf.readUInt16LE(0) !== 0 || buf.readUInt16LE(2) !== 1) throw new Error("not an ICO file");
  return Array.from({ length: buf.readUInt16LE(4) }, (_, i) => {
    const e = 6 + 16 * i;
    const [size, offset] = [buf.readUInt32LE(e + 8), buf.readUInt32LE(e + 12)];
    return { width: buf[e] || 256, height: buf[e + 1] || 256, png: buf.subarray(offset, offset + size) };
  });
}

/** An ICO file holding the PNGs given (modern browsers read a PNG inside an ICO). */
export function writeIco(images) {
  const header = Buffer.alloc(6 + 16 * images.length);
  header.writeUInt16LE(0, 0); // reserved
  header.writeUInt16LE(1, 2); // type: icon
  header.writeUInt16LE(images.length, 4);
  let offset = header.length;
  images.forEach(({ size, png }, i) => {
    const e = 6 + 16 * i;
    header.writeUInt8(size >= 256 ? 0 : size, e);
    header.writeUInt8(size >= 256 ? 0 : size, e + 1);
    header.writeUInt8(0, e + 2); // no palette
    header.writeUInt8(0, e + 3);
    header.writeUInt16LE(1, e + 4); // colour planes
    header.writeUInt16LE(32, e + 6); // bits per pixel
    header.writeUInt32LE(png.length, e + 8);
    header.writeUInt32LE(offset, e + 12);
    offset += png.length;
  });
  return Buffer.concat([header, ...images.map((i) => i.png)]);
}
