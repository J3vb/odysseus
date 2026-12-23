// The board of the dashboard: a motherboard in 3D on which every part is something real.
//
// It knows nothing about servers or projects. It gets a list of zones from dashboard.js, each with parts:
//   { id, title, link, items: [{ id, name, shape, state, level, plates }] }
//   shape  chip, wide, main, memory, bay, port    state  ok, busy, waits, wrong, off    level  0 to 1
//   plates: a bay that shows a stack of plates in place of a filled one
// Zones get their place, their copper lanes and their labels by themselves, so a new zone needs no work here.

import * as THREE from '../lib/three/three.module.min.js';

const FRAME_MS = 1000 / 30;
const GAP = 1;
const ZONE_GAP = 1;
const REACH = 2;
// The front edge has the name of the board and its row of contacts.
const EDGE = { d: 1.5, name: 6.6 };
const CORE = 5.2;
const LANE = 0.16;
const TRAIL = 14;
const REST = { yaw: -0.24, pitch: 0.98 };
// Width and depth on the board, height of the body.
const SHAPES = {
  chip: { w: 2.75, d: 1.3, h: 0.3 },
  wide: { w: 3.1, d: 1.9, h: 0.34 },
  main: { w: 3, d: 3, h: 0.34 },
  memory: { w: 1.9, d: 3, h: 1.05 },
  bay: { w: 1.15, d: 1.9, h: 2.2 },
  port: { w: 1.9, d: 1.9, h: 0.85 },
};
const SPACE = 0.5;

// Light adds up, and leaves the transparency of the canvas alone, or the page behind it would get dark.
const LIGHT = {
  transparent: true, depthWrite: false, blending: THREE.CustomBlending, blendSrc: THREE.SrcAlphaFactor, blendDst: THREE.OneFactor,
  blendSrcAlpha: THREE.ZeroFactor, blendDstAlpha: THREE.OneFactor,
};

const clamp = (value, low, high) => Math.min(high, Math.max(low, value));

function randomFrom(seed) {
  let state = seed;
  return () => {
    state = (state * 1664525 + 1013904223) % 4294967296;
    return state / 4294967296;
  };
}

// ── Colours, from the theme ──

function readColours() {
  const style = getComputedStyle(document.documentElement);
  const read = (name, fallback) => {
    const text = style.getPropertyValue(name).trim();
    return new THREE.Color(/^#|^rgb/.test(text) ? text : fallback);
  };
  const accent = read('--red', '#ff8c00');
  const dark = new THREE.Color('#1b2128').lerp(accent, 0.008);
  const light = read('--bg', '#1f1e1b').getHSL({}).l > 0.5;
  return {
    accent, dark, light,
    body: new THREE.Color('#101113').lerp(accent, 0.02),
    ink: new THREE.Color('#e9e4da').lerp(accent, 0.12),
    states: {
      ok: new THREE.Color('#3ddc84'), busy: accent.clone().lerp(new THREE.Color('#ffd28a'), 0.35), waits: new THREE.Color('#5cb8ff'),
      wrong: new THREE.Color('#ff3b46'), off: new THREE.Color('#3a3d42'),
    },
  };
}

// ── Geometry ──

function merge(parts) {
  const names = ['position', 'normal', 'uv'].filter(name => parts.every(part => part.getAttribute(name)));
  const result = new THREE.BufferGeometry();
  const index = [];
  let start = 0;
  for (const part of parts) {
    const count = part.getAttribute('position').count;
    if (part.index) for (const at of part.index.array) index.push(at + start);
    else for (let at = 0; at < count; at += 1) index.push(at + start);
    start += count;
  }
  for (const name of names) {
    const { itemSize } = parts[0].getAttribute(name);
    const values = new Float32Array(start * itemSize);
    let at = 0;
    for (const part of parts) {
      values.set(part.getAttribute(name).array, at);
      at += part.getAttribute(name).array.length;
    }
    result.setAttribute(name, new THREE.BufferAttribute(values, itemSize));
  }
  result.setIndex(index);
  for (const part of parts) part.dispose();
  return result;
}

const boxAt = (w, h, d, x, y, z) => new THREE.BoxGeometry(w, h, d).translate(x, y, z);

// A box with soft edges, standing on the board.
function softBox(w, h, d, radius = 0.1, bevel = 0.035) {
  const [x, y] = [w / 2 - bevel, d / 2 - bevel];
  const r = Math.min(radius, x, y);
  const shape = new THREE.Shape();
  shape.moveTo(-x + r, -y).lineTo(x - r, -y).quadraticCurveTo(x, -y, x, -y + r).lineTo(x, y - r).quadraticCurveTo(x, y, x - r, y)
    .lineTo(-x + r, y).quadraticCurveTo(-x, y, -x, y - r).lineTo(-x, -y + r).quadraticCurveTo(-x, -y, -x + r, -y);
  return new THREE.ExtrudeGeometry(shape, { depth: Math.max(0.01, h - bevel * 2), bevelEnabled: true, bevelSize: bevel, bevelThickness: bevel, bevelSegments: 2, curveSegments: 4 })
    .rotateX(-Math.PI / 2).translate(0, bevel, 0);
}

// Lines with a real thickness: the browser draws a normal line one pixel wide.
function tubes(paths, radius) {
  return merge(paths.map(path => new THREE.TubeGeometry(new THREE.CatmullRomCurve3(path, false, 'centripetal'), Math.max(2, path.length * 2), radius, 4)));
}

function ribbon(path, width, y) {
  const parts = [];
  for (let at = 1; at < path.length; at += 1) {
    const [[ax, az], [bx, bz]] = [path[at - 1], path[at]];
    const length = Math.hypot(bx - ax, bz - az);
    if (length < 0.001) continue;
    parts.push(new THREE.PlaneGeometry(length + width * 0.4, width).rotateX(-Math.PI / 2).rotateY(-Math.atan2(bz - az, bx - ax)).translate((ax + bx) / 2, y, (az + bz) / 2));
  }
  return parts;
}

function pinned(w, d) {
  const parts = [];
  const count = Math.max(3, Math.round(w / 0.24));
  for (let pin = 0; pin < count; pin += 1) {
    const x = -w / 2 + ((pin + 0.5) * w) / count;
    for (const side of [-1, 1]) {
      parts.push(boxAt(0.09, 0.05, 0.16, x, 0.03, side * (d / 2 + 0.07)), boxAt(0.09, 0.13, 0.05, x, 0.09, side * (d / 2 + 0.01)));
    }
  }
  return merge(parts);
}

// ── Where everything goes ──

function layZone(zone) {
  const sizeOf = item => SHAPES[item.shape] || SHAPES.chip;
  // Tall parts stand at the back, so that they hide nothing.
  const items = [...zone.items].sort((a, b) => (sizeOf(b).h > 2) - (sizeOf(a).h > 2));
  const sizes = items.map(sizeOf);
  const area = sizes.reduce((sum, size) => sum + (size.w + SPACE) * (size.d + SPACE), 0);
  const widest = Math.max(...sizes.map(size => size.w));
  const room = Math.max(widest, Math.min(16, Math.sqrt(area * 2.7)), zone.title.length * 0.5);
  const rows = [];
  for (const [at, item] of items.entries()) {
    const size = sizes[at];
    let row = rows[rows.length - 1];
    if (!row || row.w + SPACE + size.w > room + 0.01 || (row.items[0].size.h > 2) !== (size.h > 2)) {
      row = { w: -SPACE, d: 0, items: [] };
      rows.push(row);
    }
    row.items.push({ item, size, x: row.w + SPACE });
    row.w += SPACE + size.w;
    row.d = Math.max(row.d, size.d);
  }
  const w = Math.max(zone.title.length * 0.5, ...rows.map(row => row.w)) + 1.5;
  // Room for the title, which tall parts would hide.
  let z = rows[0].items[0].size.h > 2 ? 3 : 1.45;
  const parts = [];
  const rails = [];
  for (const row of rows) {
    for (const { item, size, x } of row.items) parts.push({ item, size, x: x + size.w / 2 + 0.95, z: z + row.d / 2 });
    z += row.d + SPACE;
    rails.push(z - SPACE / 2);
  }
  return { zone, w, d: z + 0.15, parts, rails };
}

// The core in the middle, zones left and right of it. A zone with a link stands under the zone that it belongs to.
function layBoard(zones) {
  const laid = zones.filter(zone => zone.items.length).map(layZone);
  const columns = [{ side: -1, zones: [], d: 0 }, { side: 1, zones: [], d: 0 }];
  const owner = new Map();
  for (const zone of laid) {
    const parent = owner.get(zone.zone.link);
    const column = parent || (columns[1].d <= columns[0].d ? columns[1] : columns[0]);
    zone.above = parent ? column.zones[column.zones.length - 1] : null;
    column.zones.push(zone);
    column.d += zone.d + ZONE_GAP;
    owner.set(zone.zone.id, column);
  }
  const reach = { left: CORE / 2, right: CORE / 2, depth: CORE + 3 };
  for (const column of columns) {
    const total = column.d - ZONE_GAP;
    let z = (-total - EDGE.d) / 2;
    for (const zone of column.zones) {
      zone.left = column.side > 0 ? CORE / 2 + REACH : -CORE / 2 - REACH - zone.w;
      zone.top = z;
      zone.side = column.side;
      z += zone.d + ZONE_GAP;
      reach[column.side > 0 ? 'right' : 'left'] = Math.max(reach[column.side > 0 ? 'right' : 'left'], CORE / 2 + REACH + zone.w);
    }
    reach.depth = Math.max(reach.depth, total);
  }
  const [w, d] = [reach.left + reach.right + GAP * 2, reach.depth + GAP * 2 + EDGE.d];
  // The middle of the board is the middle of the scene, so the core may stand a little to one side.
  const shift = (reach.left - reach.right) / 2;
  for (const zone of laid) zone.left += shift;
  return { zones: laid, w, d, core: shift };
}

const simple = path => path.filter((point, at) => !at || Math.hypot(point[0] - path[at - 1][0], point[1] - path[at - 1][1]) > 0.001);

// Straight, then 45 degrees, then straight: the way copper runs on a real board.
function lane(from, to, bend) {
  const [[x0, z0], [x1, z1]] = [from, to];
  const [dx, dz] = [Math.sign(x1 - x0), Math.sign(z1 - z0)];
  const drop = Math.abs(z1 - z0);
  const cut = Math.min(0.5, drop / 2);
  return simple([[x0, z0], [bend - dx * cut, z0], [bend, z0 + dz * cut], [bend, z1 - dz * cut], [bend + dx * cut, z1], [x1, z1]]);
}

// ── Drawing on canvases ──

function boardTexture(plan, colours, renderer, font) {
  const scale = Math.min(110, 3600 / plan.w);
  const canvas = document.createElement('canvas');
  canvas.width = Math.round(plan.w * scale);
  canvas.height = Math.round(plan.d * scale);
  const paper = canvas.getContext('2d');
  const random = randomFrom(7);
  const { accent, dark } = colours;
  const ink = alpha => accent.getStyle().replace(')', `, ${alpha})`).replace('rgb(', 'rgba(');
  paper.fillStyle = `#${dark.getHexString()}`;
  paper.fillRect(0, 0, canvas.width, canvas.height);
  paper.scale(scale, scale);
  paper.lineCap = 'round';
  // Bundles of thin copper that only make it a board.
  for (let bundle = 0; bundle < 46; bundle += 1) {
    const lanes = 2 + Math.floor(random() * 7);
    let [x, z] = [random() * plan.w, random() * plan.d];
    let turn = Math.floor(random() * 8);
    const path = [[x, z]];
    for (let step = 0; step < 5; step += 1) {
      const length = 0.8 + random() * 4;
      x += Math.cos((turn * Math.PI) / 4) * length;
      z += Math.sin((turn * Math.PI) / 4) * length;
      path.push([x, z]);
      turn += random() < 0.5 ? 1 : -1;
    }
    paper.lineWidth = 0.035;
    paper.strokeStyle = ink(0.13 + random() * 0.1);
    for (let at = 0; at < lanes; at += 1) {
      const aside = (at - lanes / 2) * 0.11;
      paper.beginPath();
      for (const [px, pz] of path) paper.lineTo(px + aside, pz + aside);
      paper.stroke();
      paper.fillStyle = ink(0.5);
      for (const [px, pz] of [path[0], path[path.length - 1]]) {
        paper.beginPath();
        paper.arc(px + aside, pz + aside, 0.05, 0, 7);
        paper.fill();
      }
    }
  }
  for (const zone of plan.zones) {
    const [x, z] = [zone.left + plan.w / 2, zone.top + plan.d / 2];
    paper.beginPath();
    paper.roundRect(x, z, zone.w, zone.d, 0.35);
    paper.fillStyle = `#${dark.clone().multiplyScalar(0.7).getHexString()}`;
    paper.globalAlpha = 0.93;
    paper.fill();
    paper.globalAlpha = 1;
    paper.strokeStyle = ink(0.55);
    paper.lineWidth = 0.05;
    paper.stroke();
  }
  paper.strokeStyle = ink(0.35);
  paper.lineWidth = 0.06;
  paper.beginPath();
  paper.roundRect(0.3, 0.3, plan.w - 0.6, plan.d - 0.6, 0.45);
  paper.stroke();
  // The name of the board, printed where a maker prints it.
  paper.fillStyle = ink(0.85);
  paper.textBaseline = 'alphabetic';
  paper.font = `600 0.95px ${font}`;
  paper.fillText('ODYSSEUS', 1.7, plan.d - 1.25);
  paper.font = `500 0.42px ${font}`;
  paper.fillText('HOME BOARD', 1.74, plan.d - 0.68);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.anisotropy = renderer.capabilities.getMaxAnisotropy();
  return texture;
}

// All names on one canvas, so they cost one draw together.
class Labels {
  constructor(renderer, font) {
    this.canvas = document.createElement('canvas');
    this.canvas.width = 4096;
    this.canvas.height = 2048;
    this.paper = this.canvas.getContext('2d');
    this.font = font;
    this.parts = [];
    this.at = { x: 0, y: 0 };
    this.anisotropy = renderer.capabilities.getMaxAnisotropy();
  }

  // The text gets as big as it can in a strip of this width and height on the board.
  add(text, width, height, x, y, z, { align = 'center', bold = false, colour = '#fff' } = {}) {
    const ch = 96;
    const cw = Math.min(this.canvas.width, Math.round((ch * width) / height));
    if (this.at.x + cw > this.canvas.width) this.at = { x: 0, y: this.at.y + ch };
    if (this.at.y + ch > this.canvas.height) return;
    const { x: cx, y: cy } = this.at;
    this.at.x += cw;
    const { paper } = this;
    const weight = bold ? 600 : 500;
    const room = cw - 8;
    let shown = text;
    paper.font = `${weight} 72px ${this.font}`;
    const size = Math.max(40, Math.min(72, (72 * room) / paper.measureText(shown).width));
    paper.font = `${weight} ${size}px ${this.font}`;
    while (shown.length > 3 && paper.measureText(shown).width > room) shown = `${shown.replace(/…$/, '').slice(0, -1)}…`;
    paper.fillStyle = colour;
    paper.textAlign = align;
    paper.textBaseline = 'middle';
    paper.fillText(shown, align === 'left' ? cx + 4 : cx + cw / 2, cy + ch / 2 + 3);
    const plane = new THREE.PlaneGeometry(width, height).rotateX(-Math.PI / 2).translate(align === 'left' ? x + width / 2 : x, y, z);
    const uv = plane.getAttribute('uv');
    for (let corner = 0; corner < uv.count; corner += 1) {
      uv.setXY(corner, (cx + uv.getX(corner) * cw) / this.canvas.width, 1 - (cy + (1 - uv.getY(corner)) * ch) / this.canvas.height);
    }
    this.parts.push(plane);
  }

  mesh() {
    const texture = new THREE.CanvasTexture(this.canvas);
    texture.colorSpace = THREE.SRGBColorSpace;
    texture.anisotropy = this.anisotropy;
    return new THREE.Mesh(merge(this.parts), new THREE.MeshBasicMaterial({ map: texture, transparent: true, depthWrite: false, toneMapped: false }));
  }
}

// ── Light that glows: soft points that add up ──

function glowPoints(count) {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.BufferAttribute(new Float32Array(count * 3), 3));
  geometry.setAttribute('glow', new THREE.BufferAttribute(new Float32Array(count * 4), 4));
  geometry.setAttribute('size', new THREE.BufferAttribute(new Float32Array(count), 1));
  const material = new THREE.ShaderMaterial({
    ...LIGHT, uniforms: { zoom: { value: 1 } },
    vertexShader: `attribute vec4 glow; attribute float size; uniform float zoom; varying vec4 tint;
      void main() { tint = glow; vec4 at = modelViewMatrix * vec4(position, 1.0); gl_Position = projectionMatrix * at; gl_PointSize = size * zoom / -at.z;
        // A little closer in depth only, so that the surface below does not cut the glow in half.
        vec4 near = projectionMatrix * vec4(at.xy, at.z + size * 0.7, 1.0); gl_Position.z = near.z / near.w * gl_Position.w; }`,
    fragmentShader: `varying vec4 tint;
      void main() { float far = length(gl_PointCoord - 0.5) * 2.0; float soft = pow(max(0.0, 1.0 - far), 2.4); float heart = smoothstep(0.24, 0.05, far);
        gl_FragColor = vec4(tint.rgb * (soft * 0.85 + heart * 0.9) + vec3(heart * 0.35), 1.0) * tint.a; }`,
  });
  const points = new THREE.Points(geometry, material);
  points.frustumCulled = false;
  return points;
}

function setGlow(points, at, x, y, z, colour, alpha, size) {
  points.geometry.attributes.position.setXYZ(at, x, y, z);
  points.geometry.attributes.glow.setXYZW(at, colour.r, colour.g, colour.b, alpha);
  points.geometry.attributes.size.setX(at, size);
}

// ── The ship of Odysseus, as a hologram above the core ──

function shipPaths() {
  const half = t => 0.42 * Math.max(0, 1 - Math.abs(t) ** 2.6) ** 0.7;
  const keel = t => 0.62 * Math.abs(t) ** 3.4;
  const rail = t => 0.44 + 0.36 * Math.abs(t) ** 2.4 + (t < -0.86 ? (-0.86 - t) * 3.6 : 0);
  const at = (t, up, side) => new THREE.Vector3(t * 1.75, keel(t) + (rail(t) - keel(t)) * up, side * half(t) * Math.sin((0.25 + up * 0.75) * (Math.PI / 2)));
  const range = (from, to, steps) => Array.from({ length: steps + 1 }, (_, step) => from + ((to - from) * step) / steps);
  const lines = [];
  for (const side of [-1, 1]) for (const up of [0.35, 0.7, 1]) lines.push(range(-1, 1, 24).map(t => at(t, up, side)));
  lines.push(range(-1, 1, 24).map(t => at(t, 0, 0)));
  for (const t of range(-0.86, 0.86, 11)) lines.push([...range(1, 0, 5).map(up => at(t, up, -1)), ...range(0, 1, 5).map(up => at(t, up, 1))]);
  // The stern curls over the deck, the bow has a ram.
  lines.push([at(-1, 1, 0), new THREE.Vector3(-1.86, 1.5, 0), new THREE.Vector3(-1.66, 1.74, 0), new THREE.Vector3(-1.42, 1.62, 0), new THREE.Vector3(-1.5, 1.45, 0)]);
  lines.push([at(0.93, 0.1, 0), new THREE.Vector3(2.1, 0.36, 0), at(1, 0.6, 0)]);
  lines.push([new THREE.Vector3(0.05, 0.1, 0), new THREE.Vector3(0.05, 2.5, 0)]);
  const sail = (side, down) => new THREE.Vector3(0.14 + 0.42 * Math.sin(down * Math.PI * 0.86) * (1 - 0.35 * side * side), 2.28 - down * 1.25, side * (0.92 - 0.1 * down));
  for (const down of range(0, 1, 5)) lines.push(range(-1, 1, 10).map(side => sail(side, down)));
  for (const side of range(-1, 1, 6)) lines.push(range(0, 1, 8).map(down => sail(side, down)));
  for (const end of [[-1.8, 1.2], [1.72, 0.84]]) lines.push([new THREE.Vector3(0.05, 2.5, 0), new THREE.Vector3(end[0], end[1], 0)]);
  return lines;
}

function buildShip(colour) {
  const group = new THREE.Group();
  const light = opacity => new THREE.MeshBasicMaterial({ ...LIGHT, color: colour, opacity, toneMapped: false });
  const hull = new THREE.Mesh(tubes(shipPaths(), 0.015), light(0.95));
  const oars = [];
  for (const side of [-1, 1]) {
    const paths = [];
    for (let oar = 0; oar < 9; oar += 1) {
      const x = -1.05 + oar * 0.25;
      paths.push([new THREE.Vector3(x, 0.42, side * 0.36), new THREE.Vector3(x - 0.12, -0.02, side * 1.05)]);
    }
    const mesh = new THREE.Mesh(tubes(paths, 0.011), light(0.7));
    oars.push(mesh);
    group.add(mesh);
  }
  const sea = [];
  for (let line = 0; line < 7; line += 1) {
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(new Float32Array(41 * 3), 3));
    const wave = new THREE.Line(geometry, light(0.5 - Math.abs(line - 3) * 0.1));
    wave.frustumCulled = false;
    sea.push(wave);
  }
  const beam = new THREE.Mesh(new THREE.CylinderGeometry(1.75, 0.62, 2.2, 40, 1, true).translate(0, 1.1, 0), new THREE.ShaderMaterial({
    ...LIGHT, side: THREE.DoubleSide, uniforms: { tint: { value: colour }, power: { value: 1 } },
    vertexShader: 'varying float up; void main() { up = uv.y; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
    fragmentShader: 'varying float up; uniform vec3 tint; uniform float power; void main() { gl_FragColor = vec4(tint, 1.0) * pow(1.0 - up, 2.2) * 0.2 * power; }',
  }));
  const boat = new THREE.Group();
  boat.add(hull, ...oars);
  group.add(boat, beam, ...sea);
  return {
    group,
    move(time) {
      boat.position.y = 1.15 + Math.sin(time * 1.1) * 0.07;
      boat.rotation.set(Math.sin(time * 0.8) * 0.05, 0, Math.sin(time * 1.1 + 1) * 0.05);
      group.rotation.y = -0.2 + Math.sin(time * 0.22) * 0.38;
      for (const [at, mesh] of oars.entries()) mesh.rotation.x = Math.sin(time * 1.7) * 0.07 * (at ? 1 : -1);
      for (const [line, wave] of sea.entries()) {
        const spots = wave.geometry.attributes.position;
        const z = (line - 3) * 0.42;
        const reach = 2.15 * Math.sqrt(Math.max(0.1, 1 - (z / 1.75) ** 2));
        for (let step = 0; step <= 40; step += 1) {
          const x = -reach + (step / 40) * reach * 2;
          spots.setXYZ(step, x, 1.13 + Math.sin(x * 3.1 + time * 1.9 + line * 1.3) * 0.055 + Math.sin(x * 1.3 - time + line) * 0.04, z);
        }
        spots.needsUpdate = true;
      }
      beam.material.uniforms.power.value = 0.9 + Math.sin(time * 9) * 0.05 + Math.sin(time * 2.3) * 0.05;
    },
  };
}

// ── The board itself ──

function reflections(renderer, accent) {
  const room = new THREE.Scene();
  const panel = (colour, power, w, h, x, y, z) => {
    const mesh = new THREE.Mesh(new THREE.PlaneGeometry(w, h), new THREE.MeshBasicMaterial({ color: new THREE.Color(colour).multiplyScalar(power), side: THREE.DoubleSide }));
    mesh.position.set(x, y, z);
    mesh.lookAt(0, 0, 0);
    room.add(mesh);
  };
  room.background = new THREE.Color('#08090b');
  panel('#ffffff', 7, 8, 2.5, -3, 8, -7);
  panel('#cfe0ff', 1.3, 3, 7, -10, 4, 1);
  panel(accent, 3, 7, 2, 9, 3, -5);
  panel('#ffffff', 1.4, 6, 3, 3, 9, 6);
  const maker = new THREE.PMREMGenerator(renderer);
  const { texture } = maker.fromScene(room, 0.03);
  maker.dispose();
  room.traverse(node => { node.geometry?.dispose(); node.material?.dispose(); });
  return texture;
}

function buildBoard(renderer, zones, colours, font) {
  const plan = layBoard(zones);
  const group = new THREE.Group();
  const random = randomFrom(11);
  const add = (geometry, material, shadow = true) => {
    const mesh = new THREE.Mesh(geometry, material);
    mesh.castShadow = shadow;
    mesh.receiveShadow = true;
    group.add(mesh);
    return mesh;
  };
  const black = new THREE.MeshStandardMaterial({ color: colours.body, roughness: 0.42, metalness: 0.25 });
  const steel = new THREE.MeshStandardMaterial({ color: '#b9bcc2', roughness: 0.28, metalness: 1 });
  const copper = new THREE.MeshStandardMaterial({ color: colours.accent.clone().lerp(new THREE.Color('#c9824a'), 0.35), roughness: 0.34, metalness: 1 });

  // The plate, with a texture on top only.
  const top = boardTexture(plan, colours, renderer, font);
  const plate = softBox(plan.w, 0.36, plan.d, 0.5, 0.05).translate(0, -0.37, 0);
  add(plate, new THREE.MeshStandardMaterial({ color: colours.dark.clone().multiplyScalar(1.6), roughness: 0.5, metalness: 0.35, envMapIntensity: 0.4 }));
  const face = add(new THREE.PlaneGeometry(plan.w - 0.16, plan.d - 0.16).rotateX(-Math.PI / 2), new THREE.MeshLambertMaterial({ map: top }), false);
  face.position.y = 0.0;

  const labels = new Labels(renderer, font);
  const ink = `#${colours.ink.getHexString()}`;
  const blacks = [];
  const steels = [];
  const coppers = [];
  const glass = [];
  const parts = [];
  const paths = [];

  // Screws, the row of contacts at the front, and small parts along the edges.
  for (const [x, z] of [[-1, -1], [1, -1], [-1, 1], [1, 1]]) {
    steels.push(new THREE.CylinderGeometry(0.24, 0.24, 0.12, 20).translate(x * (plan.w / 2 - 0.75), 0.06, z * (plan.d / 2 - 0.75)));
  }
  const contacts = Math.max(EDGE.name - plan.w / 2 + 0.6, plan.core - 4.6);
  for (let pin = 0; pin < 34; pin += 1) {
    const x = contacts + pin * 0.28 + (pin > 11 ? 0.5 : 0);
    if (x < plan.w / 2 - 1.4) coppers.push(boxAt(0.17, 0.02, 0.62, x, 0.012, plan.d / 2 - 0.42));
  }
  const isFree = (x, z, room) => (z < plan.d / 2 - EDGE.d - 0.8 || x > EDGE.name - plan.w / 2) && Math.abs(x - plan.core) + Math.abs(z) > CORE * 0.95 + room
    && plan.zones.every(zone => x < zone.left - room || x > zone.left + zone.w + room || z < zone.top - room || z > zone.top + zone.d + room);
  for (let tries = 0, made = 0; tries < 900 && made < 90; tries += 1) {
    const [x, z] = [(random() - 0.5) * (plan.w - 1.8), (random() - 0.5) * (plan.d - 2.4)];
    if (!isFree(x, z, 0.4) || Math.abs(x - plan.core) < CORE / 2 + 0.3 && Math.abs(z) < CORE / 2 + 0.3) continue;
    made += 1;
    if (made % 9 === 0) {
      const tall = 0.35 + random() * 0.4;
      blacks.push(new THREE.CylinderGeometry(0.21, 0.21, tall, 18).translate(x, tall / 2, z));
      steels.push(new THREE.CylinderGeometry(0.17, 0.19, 0.03, 18).translate(x, tall + 0.012, z));
    } else {
      const flat = random() < 0.5;
      blacks.push(boxAt(flat ? 0.2 : 0.12, 0.08, flat ? 0.12 : 0.2, x, 0.04, z));
      for (const end of [-1, 1]) steels.push(boxAt(flat ? 0.06 : 0.12, 0.085, flat ? 0.12 : 0.06, x + (flat ? end * 0.13 : 0), 0.0425, z + (flat ? 0 : end * 0.13)));
    }
  }

  // The core, with a metal frame, a dark window and arcs for its own load.
  blacks.push(softBox(CORE, 0.22, CORE, 0.3).translate(plan.core, 0, 0));
  steels.push(...[-1, 1].flatMap(side => [
    softBox(CORE - 0.5, 0.2, 0.42, 0.12).translate(plan.core, 0.2, side * (CORE / 2 - 0.46)),
    softBox(0.42, 0.2, CORE - 1.34, 0.12).translate(plan.core + side * (CORE / 2 - 0.46), 0.2, 0),
  ]));
  for (let at = 0; at < 22; at += 1) {
    for (const side of [-1, 1]) {
      const place = -CORE / 2 + 0.25 + (at * (CORE - 0.5)) / 21;
      coppers.push(boxAt(0.11, 0.05, 0.32, plan.core + place, 0.03, side * (CORE / 2 + 0.13)), boxAt(0.32, 0.05, 0.11, plan.core + side * (CORE / 2 + 0.13), 0.03, place));
    }
  }
  const arcs = [0, 1, 2].map(ring => {
    const shape = (part, opacity) => {
      const mesh = new THREE.Mesh(new THREE.BufferGeometry(), new THREE.MeshBasicMaterial({ ...LIGHT, color: colours.accent, opacity, toneMapped: false }));
      mesh.position.set(plan.core, 0.25 + ring * 0.004, 0);
      group.add(mesh);
      return { mesh, set: level => { mesh.geometry.dispose(); mesh.geometry = new THREE.RingGeometry(1.02 + ring * 0.23, 1.17 + ring * 0.23, 72, 1, Math.PI / 2, -Math.PI * 2 * Math.max(0.0001, level * part)).rotateX(-Math.PI / 2); mesh.geometry.computeBoundingSphere(); } };
    };
    const back = shape(1, 0.14);
    back.set(1);
    back.mesh.material.side = THREE.DoubleSide;
    const front = shape(1, 0.95);
    front.mesh.material.side = THREE.DoubleSide;
    front.set(0);
    return front;
  });

  for (const zone of plan.zones) {
    labels.add(zone.zone.title, zone.w - 1, 0.86, zone.left + 0.5, 0.02, zone.top + 0.72, { align: 'left', bold: true, colour: ink });
    // Copper from the core, or from the zone above, to a rail along the parts.
    const middle = zone.top + 0.72 > CORE / 2 - 0.6 ? 1 : zone.top + zone.d < -CORE / 2 + 0.6 ? -1 : 0;
    const railX = zone.side > 0 ? zone.left + 0.42 : zone.left + zone.w - 0.42;
    const others = plan.zones.filter(other => other.side === zone.side && !other.above);
    const turn = others.indexOf(zone);
    let entry;
    if (zone.above) {
      entry = lanes => { const x = railX + zone.side * lanes * LANE; return [[x, zone.above.top + zone.above.d - 0.1], [x, zone.top + 0.3]]; };
    } else {
      const goal = clamp(middle ? zone.top + zone.d * 0.35 : 0, zone.top + 1.5, zone.top + zone.d - 0.6);
      const start = others.length > 1 ? (turn - (others.length - 1) / 2) * 1.5 : 0;
      entry = lanes => {
        const bend = plan.core + zone.side * (CORE / 2 + 1.05 + (goal > start ? -1 : 1) * lanes * LANE);
        return lane([plan.core + zone.side * (CORE / 2 + 0.2), start + lanes * LANE], [railX, goal + lanes * LANE], bend);
      };
    }
    for (const lanes of [-2, -1, 0, 1, 2]) coppers.push(...ribbon(entry(lanes), 0.075, 0.014));
    const inlet = entry(0);
    const [, inletZ] = inlet[inlet.length - 1];
    const rows = zone.rails.map(rail => zone.top + rail);
    coppers.push(...ribbon([[railX, Math.min(inletZ, rows[0])], [railX, rows[rows.length - 1]]], 0.075, 0.014));
    const ends = new Map();
    for (const part of zone.parts) {
      const [x, z] = [zone.left + part.x, zone.top + part.z];
      const rail = rows.find(row => row > z);
      ends.set(rail, zone.side > 0 ? Math.max(ends.get(rail) ?? -Infinity, x) : Math.min(ends.get(rail) ?? Infinity, x));
      coppers.push(...ribbon([[x, rail], [x, z + part.size.d / 2 - 0.05]], 0.06, 0.013));
      const upstream = zone.above ? paths.find(path => path.zone === zone.above)?.trunk || [] : [];
      const trunk = [...upstream, ...inlet];
      paths.push({ zone, trunk, item: part.item, points: simple([...trunk, [railX, rail], [x, rail], [x, z + part.size.d / 2]]) });
      parts.push({ ...part, x, z, zone: zone.zone.id });
    }
    for (const [rail, x] of ends) coppers.push(...ribbon([[railX, rail], [x, rail]], 0.06, 0.013));
  }

  const fills = [];
  const windows = new THREE.MeshStandardMaterial({ color: '#0a0b0d', roughness: 0.12, metalness: 0.6 });
  const screens = [];
  for (const part of parts) {
    const { x, z, size, item } = part;
    const { w, d, h } = size;
    part.box = new THREE.Box3(new THREE.Vector3(x - w / 2, 0, z - d / 2), new THREE.Vector3(x + w / 2, h, z + d / 2));
    if (item.shape === 'bay') {
      const back = z - 0.32;
      blacks.push(softBox(w, 0.24, w, 0.14).translate(x, 0, back), softBox(w, 0.13, w, 0.14).translate(x, h - 0.13, back));
      steels.push(...[-1, 1].flatMap(a => [-1, 1].map(b => boxAt(0.05, h - 0.3, 0.05, x + a * (w / 2 - 0.09), h / 2, back + b * (w / 2 - 0.09)))));
      glass.push(boxAt(w - 0.22, h - 0.37, w - 0.22, x, h / 2 + 0.055, back));
      labels.add(item.name, 1.4, 0.5, x, 0.02, z + 0.6, { colour: ink });
      part.led = [x + w / 2 - 0.2, h + 0.02, back + w / 2 - 0.2];
      part.fill = { x, z: back, y: 0.26, w: w - 0.34, h: h - 0.45 };
    } else if (item.shape === 'memory') {
      for (let stick = 0; stick < 4; stick += 1) {
        const at = x - w / 2 + 0.25 + stick * ((w - 0.5) / 3);
        blacks.push(boxAt(0.3, 0.16, d - 0.5, at, 0.08, z - 0.15), boxAt(0.1, h - 0.2, d - 0.7, at, h / 2, z - 0.15));
        fills.push({ part, stick, x: at, y: h - 0.08, z: z - 0.15, w: 0.12, h: 0.1, d: d - 0.7 });
      }
      labels.add(item.name, 2, 0.5, x, 0.02, z + d / 2 - 0.12, { colour: ink });
      part.led = [x + w / 2 + 0.05, 0.12, z - d / 2 + 0.2];
    } else if (item.shape === 'port') {
      steels.push(softBox(w - 0.4, h, d - 0.75, 0.08).translate(x, 0, z - 0.3));
      screens.push(boxAt(w - 0.85, h - 0.36, 0.05, x, h / 2, z - 0.3 + (d - 0.75) / 2 + 0.01));
      labels.add(item.name, w + 0.35, 0.5, x, 0.02, z + d / 2 - 0.2, { colour: ink });
      part.led = [x + w / 2 - 0.42, h - 0.14, z - 0.3 + (d - 0.75) / 2 + 0.03];
    } else if (item.shape === 'main') {
      blacks.push(softBox(w, 0.18, d - 0.1, 0.16).translate(x, 0, z));
      steels.push(softBox(w - 0.45, 0.2, d - 0.55, 0.2).translate(x, 0.16, z));
      screens.push(softBox(w - 0.8, 0.04, d - 0.9, 0.14, 0.01).translate(x, 0.35, z));
      for (let pin = 0; pin < 13; pin += 1) for (const side of [-1, 1]) coppers.push(boxAt(0.09, 0.05, 0.2, x - w / 2 + 0.25 + (pin * (w - 0.5)) / 12, 0.03, z + side * (d / 2 + 0.03)));
      labels.add(item.name, 2.05, 0.5, x, 0.41, z + 0.74, { bold: true, colour: ink });
      part.led = [x + w / 2 - 0.18, 0.2, z - d / 2 + 0.2];
      const ring = new THREE.Mesh(new THREE.BufferGeometry(), new THREE.MeshBasicMaterial({ color: colours.accent, toneMapped: false, side: THREE.DoubleSide }));
      ring.position.set(x, 0.405, z - 0.18);
      const back = new THREE.Mesh(new THREE.RingGeometry(0.46, 0.62, 56).rotateX(-Math.PI / 2), new THREE.MeshBasicMaterial({ color: colours.accent.clone().multiplyScalar(0.2), toneMapped: false }));
      back.position.copy(ring.position).y -= 0.002;
      part.ring = ring;
      group.add(ring, back);
    } else {
      blacks.push(softBox(w, h, d - 0.2, 0.08).translate(x, 0, z));
      steels.push(pinned(w - 0.2, d - 0.2).translate(x, 0, z));
      labels.add(item.name, w - 0.24, item.shape === 'wide' ? 0.66 : 0.52, x, h + 0.006, z + 0.1, { colour: ink });
      part.led = [x + w / 2 - 0.2, h + 0.02, z - d / 2 + 0.28];
    }
  }

  for (const [list, material] of [[blacks, black], [steels, steel], [coppers, copper], [screens, windows]]) if (list.length) add(merge(list), material, material !== copper);
  if (glass.length) {
    const mesh = add(merge(glass), new THREE.MeshStandardMaterial({ color: '#dfe9f5', transparent: true, opacity: 0.1, roughness: 0.04, metalness: 0.2, depthWrite: false }), false);
    mesh.renderOrder = 3;
  }

  // What fills up: one box per disk or stick, stretched to its level.
  const PLATES = 7;
  const bays = parts.filter(part => part.fill).flatMap(part => (part.item.plates
    ? Array.from({ length: PLATES }, (_, plate) => ({ part, plate, y: part.fill.y + (plate * part.fill.h) / PLATES, h: (part.fill.h / PLATES) * 0.45 })) : [{ part, y: part.fill.y, h: part.fill.h }]));
  const liquid = new THREE.BoxGeometry(1, 1, 1).translate(0, 0.5, 0);
  const shades = new Float32Array(liquid.getAttribute('position').count * 3);
  for (let at = 0; at < shades.length / 3; at += 1) {
    const up = liquid.getAttribute('normal').getY(at) > 0.5 ? 1.7 : liquid.getAttribute('position').getY(at) > 0.5 ? 1.05 : 0.22;
    shades.fill(up, at * 3, at * 3 + 3);
  }
  liquid.setAttribute('color', new THREE.BufferAttribute(shades, 3));
  const tank = new THREE.InstancedMesh(liquid, new THREE.MeshBasicMaterial({ vertexColors: true, toneMapped: false }), Math.max(1, bays.length));
  tank.count = bays.length;
  tank.frustumCulled = false;
  const sticks = new THREE.InstancedMesh(new THREE.BoxGeometry(1, 1, 1).translate(0, 0, 0.5), new THREE.MeshBasicMaterial({ toneMapped: false }), Math.max(1, fills.length));
  sticks.count = fills.length;
  sticks.frustumCulled = false;
  group.add(tank, sticks);
  const names = labels.mesh();
  names.renderOrder = 2;
  group.add(names);

  const ship = buildShip(colours.accent.clone());
  ship.group.position.set(plan.core, 0.3, 0);
  ship.group.scale.setScalar(1.55);
  group.add(ship.group);

  // Under the board, so that it floats in its own light.
  const under = new THREE.Mesh(new THREE.PlaneGeometry(plan.w * 1.5, plan.d * 1.7).rotateX(-Math.PI / 2), new THREE.ShaderMaterial({
    transparent: true, depthWrite: false, uniforms: { tint: { value: colours.light ? new THREE.Color('#000000') : colours.accent }, power: { value: colours.light ? 0.35 : 0.2 } },
    vertexShader: 'varying vec2 at; void main() { at = uv - 0.5; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
    fragmentShader: 'varying vec2 at; uniform vec3 tint; uniform float power; void main() { gl_FragColor = vec4(tint, pow(max(0.0, 1.0 - length(at) * 2.0), 1.6) * power); }',
  }));
  under.position.y = -1.6;
  group.add(under);

  const leds = glowPoints(parts.length + 1);
  const pulses = glowPoints(Math.min(26, paths.length) * TRAIL);
  leds.renderOrder = 4;
  pulses.renderOrder = 4;
  group.add(leds, pulses);
  const lanes = paths.map(path => {
    const lengths = [0];
    for (let at = 1; at < path.points.length; at += 1) lengths.push(lengths[at - 1] + Math.hypot(path.points[at][0] - path.points[at - 1][0], path.points[at][1] - path.points[at - 1][1]));
    return { ...path, lengths, length: lengths[lengths.length - 1] };
  });
  return { group, plan, parts, lanes, bays, fills, tank, sticks, arcs, ship, leds, pulses };
}

function pointOn(path, distance) {
  let at = 1;
  while (at < path.lengths.length - 1 && path.lengths[at] < distance) at += 1;
  const part = (distance - path.lengths[at - 1]) / (path.lengths[at] - path.lengths[at - 1] || 1);
  const [[ax, az], [bx, bz]] = [path.points[at - 1], path.points[at]];
  return [ax + (bx - ax) * part, az + (bz - az) * part];
}

// ── What the dashboard uses ──

const signature = zones => JSON.stringify(zones.map(zone => [zone.id, zone.title, zone.link, zone.items.map(item => [item.id, item.name, item.shape])]));

export async function createBoard(canvas, { onHover, onPick }) {
  const renderer = new THREE.WebGLRenderer({ canvas, alpha: true, antialias: true, powerPreference: 'low-power' });
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.autoUpdate = false;
  const font = "'Fira Code', monospace";
  await Promise.all([500, 600].map(weight => document.fonts.load(`${weight} 40px ${font}`).catch(() => {})));

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(30, 1, 1, 200);
  const sun = new THREE.DirectionalLight('#ffffff', 2.1);
  sun.position.set(-9, 20, -8);
  sun.castShadow = true;
  sun.shadow.mapSize.set(2048, 2048);
  sun.shadow.radius = 5;
  sun.shadow.bias = -0.0006;
  scene.add(sun, new THREE.AmbientLight('#ffffff', 0.25));

  const still = window.matchMedia('(prefers-reduced-motion: reduce)');
  const ray = new THREE.Raycaster();
  const pointer = { x: 0, y: 0, inside: false, down: null, moved: false };
  const turn = { yaw: 0, pitch: 0 };
  const eye = { yaw: REST.yaw - 0.5, pitch: REST.pitch - 0.25, target: new THREE.Vector3(), distance: 0, ready: false };
  let free = { left: 0, top: 0, right: 0, bottom: 0 };
  let colours = readColours();
  let zones = [];
  let core = { state: 'ok', levels: [] };
  let board = null;
  let print = '';
  let focused = null;
  let hovered = null;
  let runners = [];
  let last = 0;
  let clock = 0;
  let handle = 0;
  let gone = false;
  const shown = new Map();

  function clear() {
    if (!board) return;
    scene.remove(board.group);
    board.group.traverse(node => {
      node.geometry?.dispose();
      node.material?.map?.dispose();
      node.material?.dispose();
      node.dispose?.();
    });
    board = null;
  }

  function build() {
    clear();
    scene.environment?.dispose();
    scene.environment = reflections(renderer, colours.accent);
    scene.environmentIntensity = 0.75;
    board = buildBoard(renderer, zones, colours, font);
    scene.add(board.group);
    const reach = Math.max(board.plan.w, board.plan.d) * 0.62;
    Object.assign(sun.shadow.camera, { left: -reach, right: reach, top: reach, bottom: -reach, near: 1, far: 60 });
    sun.shadow.camera.updateProjectionMatrix();
    renderer.shadowMap.needsUpdate = true;
    runners = Array.from({ length: board.pulses.geometry.attributes.size.count / TRAIL }, (_, at) => ({ wait: at * 0.16, lane: null, at: 0, back: false }));
    hovered = null;
  }

  function update(nextZones, nextCore) {
    zones = nextZones;
    core = nextCore;
    const wanted = signature(zones);
    if (!board || wanted !== print) {
      print = wanted;
      build();
    } else {
      const fresh = new Map(zones.flatMap(zone => zone.items.map(item => [`${zone.id}/${item.id}`, item])));
      for (const part of board.parts) part.item = fresh.get(`${part.zone}/${part.item.id}`);
      for (const path of board.lanes) path.item = fresh.get(`${path.zone.zone.id}/${path.item.id}`);
    }
    draw(0);
  }

  // The rectangle of the screen that no text covers, and the camera that fits the board in it.
  function wantedView() {
    const [w, h] = [canvas.clientWidth || 1, canvas.clientHeight || 1];
    const zone = focused && board.plan.zones.find(item => item.zone.id === focused);
    const span = zone ? { x: zone.left + zone.w / 2, z: zone.top + zone.d / 2, w: zone.w + 1, d: zone.d + 1, h: 1.6 }
      : focused === 'core' ? { x: board.plan.core, z: 0, w: 9, d: 8, h: 3 } : { x: 0, z: 0, w: board.plan.w, d: board.plan.d, h: 1.2 };
    const room = { w: Math.max(80, w - free.left - free.right), h: Math.max(80, h - free.top - free.bottom) };
    return { span, w, h, room, target: new THREE.Vector3(span.x, 0.4, span.z) };
  }

  function place(step) {
    const { span, w, h, room, target } = wantedView();
    const sway = still.matches || pointer.down ? 0 : 1;
    const yaw = REST.yaw * (focused ? 0.55 : 1) + turn.yaw + pointer.x * 0.07 * sway;
    const pitch = clamp(REST.pitch + turn.pitch - pointer.y * 0.035 * sway, 0.35, 1.45);
    const ease = eye.ready ? 1 - Math.exp(-step * 3.4) : 0;
    eye.yaw += (yaw - eye.yaw) * ease;
    eye.pitch += (pitch - eye.pitch) * ease;
    const toward = new THREE.Vector3(Math.sin(eye.yaw) * Math.cos(eye.pitch), Math.sin(eye.pitch), Math.cos(eye.yaw) * Math.cos(eye.pitch));
    // Close enough that every corner just stays inside the free room.
    const probe = camera;
    probe.position.copy(toward);
    probe.lookAt(0, 0, 0);
    probe.updateMatrixWorld();
    const [right, up] = [new THREE.Vector3().setFromMatrixColumn(probe.matrixWorld, 0), new THREE.Vector3().setFromMatrixColumn(probe.matrixWorld, 1)];
    const tall = Math.tan(THREE.MathUtils.degToRad(camera.fov / 2));
    const corners = [];
    for (const x of [-1, 1]) for (const z of [-1, 1]) for (const y of [0, span.h]) {
      const corner = new THREE.Vector3((x * span.w) / 2, y - 0.4, (z * span.d) / 2);
      corners.push([corner.dot(right), corner.dot(up), corner.dot(toward)]);
    }
    const edges = away => {
      const [across, along] = [0, 1].map(axis => corners.map(corner => corner[axis] / (away - corner[2])));
      return [Math.min(...across), Math.max(...across), Math.min(...along), Math.max(...along)];
    };
    let [near, distance] = [Math.max(...corners.map(corner => corner[2])) + 1, 160];
    for (let half = 0; half < 18; half += 1) {
      const middle = (near + distance) / 2;
      const [left, wide, low, high] = edges(middle);
      if (wide - left <= (2 * tall * room.w) / h && high - low <= (2 * tall * room.h) / h) distance = middle;
      else near = middle;
    }
    const [left, wide, low, high] = edges(distance);
    const shift = [((left + wide) * h) / tall / 4, (-(low + high) * h) / tall / 4];
    if (!eye.ready) {
      eye.target.copy(target);
      eye.distance = distance * (still.matches ? 1 : 1.35);
      eye.shift = shift;
      if (still.matches) Object.assign(eye, { yaw, pitch });
      eye.ready = true;
    }
    eye.target.lerp(target, ease);
    eye.distance += (distance - eye.distance) * ease;
    eye.shift = eye.shift.map((now, axis) => now + (shift[axis] - now) * ease);
    camera.position.copy(toward).multiplyScalar(eye.distance).add(eye.target);
    camera.lookAt(eye.target);
    camera.aspect = w / h;
    camera.setViewOffset(w, h, (free.right - free.left) / 2 + eye.shift[0], (free.bottom - free.top) / 2 + eye.shift[1], w, h);
    camera.updateMatrixWorld();
  }

  // Values move to their new place in steps, so a disk that fills up is seen to fill.
  function glide(key, wanted, step) {
    const now = shown.has(key) ? shown.get(key) : 0;
    const next = still.matches ? wanted : now + (wanted - now) * (1 - Math.exp(-step * 2.6));
    shown.set(key, next);
    return next;
  }

  function lights(step) {
    const { parts, leds, bays, tank, fills, sticks, arcs } = board;
    const matrix = new THREE.Matrix4();
    for (const [at, part] of parts.entries()) {
      const { state = 'ok' } = part.item;
      const colour = colours.states[state] || colours.states.ok;
      const beat = { waits: 0.55 + 0.45 * Math.sin(clock * 4.2), wrong: Math.sin(clock * 7) > -0.2 ? 1 : 0.25, busy: 0.65 + 0.35 * Math.sin(clock * 6 + at), ok: 0.8 + 0.2 * Math.sin(clock * 1.3 + at * 1.7), off: 0.28 }[state] ?? 0.8;
      const wide = { waits: 3.1, wrong: 3.4, busy: 2, ok: 1.35, off: 0.8 }[state] || 1.4;
      setGlow(leds, at, ...part.led, colour, (still.matches ? 0.85 : beat) * (part === hovered ? 1.3 : 1), wide * (part === hovered ? 1.8 : 1));
      if (part.ring) {
        const level = glide(`${part.zone}/${part.item.id}`, part.item.level || 0, step);
        if (Math.abs((part.drawn ?? -1) - level) > 0.002) {
          part.drawn = level;
          part.ring.geometry.dispose();
          part.ring.geometry = new THREE.RingGeometry(0.46, 0.62, 56, 1, Math.PI / 2, -Math.PI * 2 * Math.max(0.001, level)).rotateX(-Math.PI / 2);
        }
      }
    }
    for (const [at, { part, plate, y, h }] of bays.entries()) {
      const { x, z, w } = part.fill;
      const level = plate === undefined ? glide(`${part.zone}/${part.item.id}`, part.item.level || 0, step) : 1;
      tank.setMatrixAt(at, matrix.makeScale(w, Math.max(0.03, level * h), w).setPosition(x, y, z));
      const colour = part.item.state === 'wrong' ? colours.states.wrong : part.item.state === 'off' ? colours.states.off : colours.accent;
      tank.setColorAt(at, colour.clone().multiplyScalar((part === hovered ? 1.25 : 0.92) * (plate === undefined ? 1 : part.item.state === 'busy' ? 0.45 + 0.4 * Math.max(0, Math.sin(clock * 4 - plate * 0.8)) : 0.42)));
    }
    for (const [at, fill] of fills.entries()) {
      const level = glide(`${fill.part.zone}/${fill.part.item.id}`, fill.part.item.level || 0, step / 4);
      sticks.setMatrixAt(at, matrix.makeScale(fill.w, fill.h, Math.max(0.02, level * fill.d)).setPosition(fill.x, fill.y, fill.z - fill.d / 2));
      sticks.setColorAt(at, colours.accent);
    }
    for (const mesh of [tank, sticks]) {
      mesh.instanceMatrix.needsUpdate = true;
      if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true;
    }
    for (const [ring, arc] of arcs.entries()) {
      const level = glide(`core/${ring}`, (core.levels[ring] || 0), step);
      if (Math.abs((arc.drawn ?? -1) - level) > 0.002) {
        arc.drawn = level;
        arc.set(level);
      }
    }
    setGlow(leds, parts.length, board.plan.core, 0.5, 0, core.state === 'wrong' ? colours.states.wrong : colours.accent, 0.16, 11);
    for (const name of ['position', 'glow', 'size']) leds.geometry.attributes[name].needsUpdate = true;
  }

  function traffic(step) {
    const live = board.lanes.filter(path => path.item.state !== 'off');
    const { pulses } = board;
    for (const [at, runner] of runners.entries()) {
      runner.wait -= step;
      if (!runner.lane && runner.wait <= 0 && live.length) {
        // What works or needs attention gets more traffic.
        const busy = live.filter(path => path.item.state !== 'ok');
        const from = busy.length && Math.random() < 0.45 ? busy : live;
        runner.lane = from[Math.floor(Math.random() * from.length)];
        runner.at = 0;
        runner.back = Math.random() < 0.5;
        runner.speed = 5 + Math.random() * 4;
      }
      if (runner.lane) runner.at += step * runner.speed;
      for (let dot = 0; dot < TRAIL; dot += 1) {
        const spot = at * TRAIL + dot;
        const distance = runner.at - dot * 0.12;
        if (!runner.lane || distance < 0 || distance > runner.lane.length) {
          setGlow(pulses, spot, 0, -50, 0, colours.accent, 0, 0);
          continue;
        }
        const [x, z] = pointOn(runner.lane, runner.back ? runner.lane.length - distance : distance);
        const { state } = runner.lane.item;
        const fade = 1 - dot / TRAIL;
        setGlow(pulses, spot, x, 0.05, z, ['wrong', 'waits'].includes(state) ? colours.states[state] : colours.accent, fade * fade * 0.7, 0.24 + fade * 0.42);
      }
      if (runner.lane && runner.at > runner.lane.length + TRAIL * 0.12) {
        runner.lane = null;
        runner.wait = Math.random() * 2.4;
      }
    }
    for (const name of ['position', 'glow', 'size']) pulses.geometry.attributes[name].needsUpdate = true;
  }

  function resize() {
    const [w, h] = [canvas.clientWidth, canvas.clientHeight];
    const ratio = Math.min(window.devicePixelRatio || 1, 1.5);
    if (!w || !h) return false;
    if (canvas.width !== Math.floor(w * ratio) || canvas.height !== Math.floor(h * ratio)) {
      renderer.setPixelRatio(ratio);
      renderer.setSize(w, h, false);
    }
    return true;
  }

  function draw(step) {
    if (!board || gone || !resize()) return;
    clock += step;
    place(step);
    const zoom = canvas.height / (2 * Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)));
    board.leds.material.uniforms.zoom.value = zoom;
    board.pulses.material.uniforms.zoom.value = zoom;
    lights(step || 0.001);
    traffic(step);
    board.ship.move(still.matches ? 0 : clock);
    renderer.render(scene, camera);
  }

  function loop(now) {
    if (gone) return;
    handle = requestAnimationFrame(loop);
    if (now - last < FRAME_MS - 2) return;
    const step = Math.min(0.1, (now - last) / 1000);
    last = now;
    draw(step);
  }

  function find(event) {
    const box = canvas.getBoundingClientRect();
    const spot = new THREE.Vector2(((event.clientX - box.left) / box.width) * 2 - 1, 1 - ((event.clientY - box.top) / box.height) * 2);
    ray.setFromCamera(spot, camera);
    let best = null;
    let near = Infinity;
    const hit = new THREE.Vector3();
    for (const part of board.parts) {
      if (!ray.ray.intersectBox(part.box, hit)) continue;
      const away = hit.distanceTo(ray.ray.origin);
      if (away < near) [best, near] = [part, away];
    }
    if (best) return { part: best };
    const floor = ray.ray.intersectPlane(new THREE.Plane(new THREE.Vector3(0, 1, 0), 0), hit);
    if (!floor) return {};
    if (Math.abs(hit.x - board.plan.core) < CORE / 2 && Math.abs(hit.z) < CORE / 2) return { zone: 'core' };
    const zone = board.plan.zones.find(item => hit.x > item.left && hit.x < item.left + item.w && hit.z > item.top && hit.z < item.top + item.d);
    return { zone: zone?.zone.id };
  }

  function onMove(event) {
    if (!board) return;
    const box = canvas.getBoundingClientRect();
    pointer.x = ((event.clientX - box.left) / box.width) * 2 - 1;
    pointer.y = ((event.clientY - box.top) / box.height) * 2 - 1;
    if (pointer.down) {
      const [dx, dy] = [event.clientX - pointer.down.x, event.clientY - pointer.down.y];
      if (Math.hypot(dx, dy) > 5) pointer.moved = true;
      if (pointer.moved) {
        turn.yaw = clamp(pointer.down.yaw - dx * 0.006, -1.3, 1.9);
        turn.pitch = clamp(pointer.down.pitch + dy * 0.005, -0.55, 0.5);
        onHover(null);
        return;
      }
    }
    if (event.pointerType === 'touch') return;
    const { part, zone } = find(event);
    hovered = part || null;
    canvas.style.cursor = part || zone ? 'pointer' : 'grab';
    onHover(part ? { zone: part.zone, item: part.item, x: event.clientX - box.left, y: event.clientY - box.top } : null);
  }

  const listeners = {
    pointermove: onMove,
    pointerdown: event => {
      if (event.button) return;
      pointer.down = { x: event.clientX, y: event.clientY, yaw: turn.yaw, pitch: turn.pitch };
      pointer.moved = false;
      canvas.setPointerCapture(event.pointerId);
    },
    pointerup: event => {
      const wasClick = pointer.down && !pointer.moved;
      pointer.down = null;
      if (!wasClick || !board) return;
      const { part, zone } = find(event);
      onPick(part ? { zone: part.zone, item: part.item } : { zone: zone || null });
    },
    pointercancel: () => { pointer.down = null; },
    pointerleave: () => {
      Object.assign(pointer, { x: 0, y: 0 });
      hovered = null;
      onHover(null);
    },
    dblclick: () => Object.assign(turn, { yaw: 0, pitch: 0 }),
  };
  for (const [name, listener] of Object.entries(listeners)) canvas.addEventListener(name, listener);
  const themes = new MutationObserver(() => {
    const next = readColours();
    if (next.accent.equals(colours.accent) && next.light === colours.light) return;
    colours = next;
    if (board) build();
  });
  themes.observe(document.documentElement, { attributes: true, attributeFilter: ['style'] });
  handle = requestAnimationFrame(loop);

  return {
    update,
    cost: () => ({ ...renderer.info.render, frame: undefined }),
    focus(id) { focused = id; },
    setFree(next) { free = next; },
    // Where a zone is on the screen now, for a line or a test.
    spot(id) {
      const zone = board?.plan.zones.find(item => item.zone.id === id);
      if (!zone) return null;
      const at = new THREE.Vector3(zone.left + zone.w / 2, 0, zone.top + 0.7).project(camera);
      return { x: ((at.x + 1) / 2) * canvas.clientWidth, y: ((1 - at.y) / 2) * canvas.clientHeight };
    },
    dispose() {
      gone = true;
      cancelAnimationFrame(handle);
      themes.disconnect();
      for (const [name, listener] of Object.entries(listeners)) canvas.removeEventListener(name, listener);
      clear();
      scene.environment?.dispose();
      renderer.dispose();
      // Browsers keep only a few of these alive, and the dashboard opens many times.
      renderer.forceContextLoss();
    },
  };
}
