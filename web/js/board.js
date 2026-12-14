/* web/js/board.js – SVG-Dartboard, Treffer-Marker und Heatmap (offline, ohne CDN) */

const SEGMENTS = [20,1,18,4,13,6,10,15,2,17,3,19,7,16,8,11,14,9,12,5];
const BOARD_RADIUS_MM = 170;
const RINGS = {
  innerBull: 6.35,
  outerBull: 15.9,
  tripleInner: 99,
  tripleOuter: 107,
  doubleInner: 162,
  doubleOuter: 170
};

function polar(cx, cy, radius, angleDeg) {
  const a = angleDeg * Math.PI / 180;
  return [cx + radius * Math.sin(a), cy - radius * Math.cos(a)];
}

function wedge(cx, cy, rOuter, a0, a1) {
  const [x0, y0] = polar(cx, cy, rOuter, a0);
  const [x1, y1] = polar(cx, cy, rOuter, a1);
  return `M ${cx} ${cy} L ${x0.toFixed(2)} ${y0.toFixed(2)} A ${rOuter} ${rOuter} 0 0 1 ${x1.toFixed(2)} ${y1.toFixed(2)} Z`;
}

function annulus(cx, cy, rInner, rOuter, a0, a1) {
  const [xo0, yo0] = polar(cx, cy, rOuter, a0);
  const [xo1, yo1] = polar(cx, cy, rOuter, a1);
  const [xi1, yi1] = polar(cx, cy, rInner, a1);
  const [xi0, yi0] = polar(cx, cy, rInner, a0);
  return `M ${xo0.toFixed(2)} ${yo0.toFixed(2)} A ${rOuter} ${rOuter} 0 0 1 ${xo1.toFixed(2)} ${yo1.toFixed(2)} L ${xi1.toFixed(2)} ${yi1.toFixed(2)} A ${rInner} ${rInner} 0 0 0 ${xi0.toFixed(2)} ${yi0.toFixed(2)} Z`;
}

function boardSVG(size = 520) {
  const cx = size / 2, cy = size / 2;
  const R = size * 0.42;
  const mm2px = R / BOARD_RADIUS_MM;
  const ring = (name) => RINGS[name] * mm2px;
  let parts = [];

  parts.push(`<svg id="dartboard" viewBox="0 0 ${size} ${size}" width="100%" height="100%" role="img" aria-label="Dartboard">`);
  parts.push(`<defs><radialGradient id="heat"><stop offset="0%" stop-color="#ff3b30" stop-opacity="0.95"/><stop offset="55%" stop-color="#ffcc00" stop-opacity="0.45"/><stop offset="100%" stop-color="#ffcc00" stop-opacity="0"/></radialGradient></defs>`);
  parts.push(`<circle cx="${cx}" cy="${cy}" r="${R * 1.19}" fill="#0e1116" stroke="#2b3440" stroke-width="2"/>`);

  // Hauptsegmente
  for (let i = 0; i < 20; i++) {
    const a0 = i * 18 - 9, a1 = a0 + 18;
    const fill = i % 2 === 0 ? '#d8c8a0' : '#171a1f';
    parts.push(`<path d="${wedge(cx, cy, R, a0, a1)}" fill="${fill}" stroke="#090b0e" stroke-width="0.6"/>`);
  }
  // Triple- und Double-Ringe (alternierend rot/grün)
  for (let i = 0; i < 20; i++) {
    const a0 = i * 18 - 9, a1 = a0 + 18;
    const colors = i % 2 === 0 ? ['#1e8449', '#c0392b'] : ['#c0392b', '#1e8449'];
    parts.push(`<path d="${annulus(cx, cy, ring('tripleInner'), ring('tripleOuter'), a0, a1)}" fill="${colors[0]}"/>`);
    parts.push(`<path d="${annulus(cx, cy, ring('doubleInner'), ring('doubleOuter'), a0, a1)}" fill="${colors[1]}"/>`);
  }
  // Bull
  parts.push(`<circle cx="${cx}" cy="${cy}" r="${ring('outerBull')}" fill="#1e8449"/>`);
  parts.push(`<circle cx="${cx}" cy="${cy}" r="${ring('innerBull')}" fill="#c0392b"/>`);
  // Zahlen
  for (let i = 0; i < 20; i++) {
    const [tx, ty] = polar(cx, cy, R * 1.1, i * 18);
    parts.push(`<text x="${tx.toFixed(1)}" y="${ty.toFixed(1)}" fill="#e8edf2" font-size="${(size * 0.032).toFixed(1)}" text-anchor="middle" dominant-baseline="central" font-family="Segoe UI, sans-serif">${SEGMENTS[i]}</text>`);
  }
  parts.push(`<g id="heat-layer"></g><g id="dart-layer"></g>`);
  parts.push(`</svg>`);
  return parts.join('');
}

function classifyBoardPoint(x, y) {
  const r = Math.hypot(x, y);
  if (r > 173) return { segment: 0, multiplier: 0, score: 0, label: 'MISS' };
  if (r <= 6.35) return { segment: 25, multiplier: 2, score: 50, label: 'BULL' };
  if (r <= 15.9) return { segment: 25, multiplier: 1, score: 25, label: '25' };
  let angle = Math.atan2(x, y) * 180 / Math.PI;
  if (angle < 0) angle += 360;
  const index = Math.floor(((angle + 9) % 360) / 18) % 20;
  const segment = SEGMENTS[index];
  let multiplier = 1;
  if (r >= 99 && r <= 107) multiplier = 3;
  else if (r >= 162 && r <= 170) multiplier = 2;
  return { segment, multiplier, score: segment * multiplier,
           label: `${{1:'S',2:'D',3:'T'}[multiplier]}${segment}` };
}

function boardPointFromEvent(evt, svg, size = 520) {
  const rect = svg.getBoundingClientRect();
  const px = (evt.clientX - rect.left) * size / rect.width;
  const py = (evt.clientY - rect.top) * size / rect.height;
  const cx = size / 2, cy = size / 2;
  const R = size * 0.42;
  const x = (px - cx) / R * BOARD_RADIUS_MM;
  const y = (cy - py) / R * BOARD_RADIUS_MM;
  return { x, y, ...classifyBoardPoint(x, y) };
}

function clearBoardMarkers(svg) {
  svg.querySelector('#dart-layer').innerHTML = '';
  svg.querySelector('#heat-layer').innerHTML = '';
}

function drawDarts(svg, throws, size = 520) {
  const layer = svg.querySelector('#dart-layer');
  if (!layer) return;
  layer.innerHTML = '';
  const cx = size / 2, cy = size / 2, R = size * 0.42;
  const mm2px = R / BOARD_RADIUS_MM;
  (throws || []).forEach((t, idx) => {
    const px = cx + (t.x || 0) * mm2px;
    const py = cy - (t.y || 0) * mm2px;
    const color = t.source === 'manual' ? '#00e5ff' : '#ffffff';
    layer.insertAdjacentHTML('beforeend',
      `<g><circle cx="${px.toFixed(1)}" cy="${py.toFixed(1)}" r="7" fill="rgba(0,0,0,.35)" stroke="${color}" stroke-width="2"/>
       <text x="${(px + 9).toFixed(1)}" y="${(py - 7).toFixed(1)}" fill="${color}" font-size="11" font-family="Segoe UI, sans-serif">${idx + 1}</text></g>`);
  });
}

function drawHeatmap(svg, points, size = 520) {
  const layer = svg.querySelector('#heat-layer');
  if (!layer) return;
  layer.innerHTML = '';
  const cx = size / 2, cy = size / 2, R = size * 0.42;
  const mm2px = R / BOARD_RADIUS_MM;
  (points || []).forEach((p) => {
    const px = cx + p.x * mm2px;
    const py = cy - p.y * mm2px;
    const radius = Math.max(6, Math.min(26, 6 + (p.score || 0) / 6));
    layer.insertAdjacentHTML('beforeend',
      `<circle cx="${px.toFixed(1)}" cy="${py.toFixed(1)}" r="${radius.toFixed(1)}" fill="url(#heat)"/>`);
  });
}

window.DartBoard = { boardSVG, classifyBoardPoint, boardPointFromEvent, clearBoardMarkers, drawDarts, drawHeatmap };
