// Candlestick renderer: 1-minute bars, zoomable, with the outcome points marked.
//
// Data arrives compactly encoded — integer ticks against a per-entry base and
// scale, no timestamps — because 1,800 one-minute bars per entry in plain JSON
// is 106 KB and the two-month page carries 237 of them. Decoding is done once
// per chart, on first open, and cached on the object.
//
// Only the visible slice is drawn. At full zoom that is 1,800 bars in a few
// hundred pixels, so bodies collapse to hairlines; zooming in is the point of
// having minute data at all.
function decode(t) {
  if (t._d) return t._d;
  // Deltas: open against the previous close, high/low/close against this bar's
  // own open, volume in hundreds. o0 carries the absolute starting tick — without
  // it the chain is self-referential at bar zero and every price decodes with an
  // unknown offset.
  const b = t.b, s = t.s;
  const o = [], h = [], l = [], c = [], v = [];
  let prev = t.o0;
  for (const r of t.c) {
    const oo = prev + r[0];
    o.push(b + oo * s); h.push(b + (oo + r[1]) * s);
    l.push(b + (oo + r[2]) * s); c.push(b + (oo + r[3]) * s);
    v.push(r[4] * 100);
    prev = oo + r[3];
  }
  t._d = { o, h, l, c, v, n: o.length };
  return t._d;
}

function draw(host, tok, view) {
  const fig = host.querySelector('figure') || host;
  const cv = host.querySelector('canvas');
  const tip = host.querySelector('.tip');
  const d = decode(tok);
  const n = d.n;
  if (!view) { view = host._view || { i0: 0, i1: n - 1 }; }
  view.i0 = Math.max(0, Math.min(view.i0, n - 20));
  view.i1 = Math.min(n - 1, Math.max(view.i1, view.i0 + 19));
  host._view = view;

  const W = fig.clientWidth || 900;
  const H = 330, PH = 224, VH = 58, PADL = 66, PADR = 62, PADT = 14;
  const dpr = window.devicePixelRatio || 1;
  cv.width = W * dpr; cv.height = H * dpr; cv.style.height = H + 'px';
  const g = cv.getContext('2d');
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, W, H);

  const a = view.i0, z = view.i1, m = z - a + 1;
  const iw = (W - PADL - PADR) / m;
  const bw = Math.max(1, Math.min(7, iw * 0.7));
  let lo = Infinity, hi = -Infinity, vmax = 0;
  for (let i = a; i <= z; i++) {
    if (d.l[i] < lo) lo = d.l[i];
    if (d.h[i] > hi) hi = d.h[i];
    if (d.v[i] > vmax) vmax = d.v[i];
  }
  const pad = (hi - lo) * 0.07 || hi * 0.01;
  lo -= pad; hi += pad;
  const Y = p => PADT + (hi - p) / (hi - lo) * PH;
  const X = i => PADL + (i - a) * iw + iw / 2;
  const VB = PADT + PH + 24 + VH;
  const VY = q => VB - (q / (vmax || 1)) * VH;

  const up = v('--up'), dn = v('--dn'), sp = v('--spike'),
        ink = v('--ink'), ink3 = v('--ink3'), hair = v('--hair'),
        surf = v('--surface'), okc = v('--ok'), badc = v('--bad');

  g.strokeStyle = hair; g.fillStyle = ink3; g.lineWidth = 1;
  g.font = '10px JetBrains Mono, monospace'; g.textAlign = 'right';
  for (let k = 0; k <= 4; k++) {
    const p = lo + (hi - lo) * k / 4, y = Math.round(Y(p)) + .5;
    g.beginPath(); g.moveTo(PADL, y); g.lineTo(W - PADR, y); g.stroke();
    g.fillText(p < 1 ? p.toPrecision(4) : p.toFixed(4), PADL - 7, y + 3);
  }

  // shaded region after the spike
  if (tok.si >= a && tok.si <= z) {
    g.fillStyle = v('--spike-sf');
    g.fillRect(X(tok.si) + bw / 2, PADT, W - PADR - X(tok.si) - bw / 2, PH);
  }

  // the reference price: mid of the bar after the spike, dashed
  const e = tok.si + 1;
  if (e < n) {
    const ref = (d.h[e] + d.l[e]) / 2, ry = Y(ref);
    if (ry > PADT && ry < PADT + PH) {
      g.save(); g.setLineDash([4, 4]); g.strokeStyle = ink3; g.lineWidth = 1;
      g.beginPath(); g.moveTo(PADL, ry); g.lineTo(W - PADR, ry); g.stroke();
      g.restore();
      g.fillStyle = ink3; g.font = '9px JetBrains Mono, monospace';
      g.textAlign = 'left'; g.fillText('entry', W - PADR + 4, ry + 3);
    }
  }

  for (const dir of [0, 1]) {
    const col = dir ? up : dn;
    g.strokeStyle = col; g.fillStyle = dir ? surf : col; g.lineWidth = 1;
    g.beginPath();
    for (let i = a; i <= z; i++) {
      if (((d.c[i] >= d.o[i]) ? 1 : 0) !== dir) continue;
      const x = X(i); g.moveTo(x, Y(d.h[i])); g.lineTo(x, Y(d.l[i]));
    }
    g.stroke();
    for (let i = a; i <= z; i++) {
      if (((d.c[i] >= d.o[i]) ? 1 : 0) !== dir) continue;
      const x = X(i) - bw / 2, yo = Y(d.o[i]), yc = Y(d.c[i]);
      const y = Math.min(yo, yc), hh = Math.max(1, Math.abs(yc - yo));
      if (dir) { g.fillRect(x, y, bw, hh); g.strokeRect(x + .5, y + .5, bw - 1, hh - 1); }
      else g.fillRect(x, y, bw, hh);
    }
  }

  // Every qualifying spike of that day that falls in this window, numbered in
  // time order. The last one — the bar entry is taken from — is drawn solid
  // with a filled caret; earlier ones are outlined, so the eye can tell which
  // spike the numbers actually belong to.
  const marks = tok.mk || [[tok.si, 1]];
  const lastK = marks.length ? marks[marks.length - 1][1] : 1;
  for (const [mi, k] of marks) {
    if (mi < a || mi > z) continue;
    const x = X(mi), isMeasured = mi === tok.si;
    g.strokeStyle = sp; g.lineWidth = isMeasured ? 1.5 : 1;
    g.beginPath(); g.moveTo(x, Y(d.h[mi])); g.lineTo(x, Y(d.l[mi])); g.stroke();
    const yo = Y(d.o[mi]), yc = Y(d.c[mi]);
    const y0 = Math.min(yo, yc), hh = Math.max(2, Math.abs(yc - yo));
    if (isMeasured) { g.fillStyle = sp; g.fillRect(x - bw / 2 - 1, y0, bw + 2, hh); }
    else { g.fillStyle = surf; g.fillRect(x - bw / 2 - 1, y0, bw + 2, hh);
           g.strokeRect(x - bw / 2 - .5, y0 + .5, bw + 1, hh - 1); }
    const top = Y(d.h[mi]) - 7;
    g.beginPath(); g.moveTo(x, top);
    g.lineTo(x - 4.5, top - 7); g.lineTo(x + 4.5, top - 7); g.closePath();
    if (isMeasured) { g.fillStyle = sp; g.fill(); }
    else { g.fillStyle = surf; g.fill(); g.stroke(); }
    g.fillStyle = sp;
    g.font = (isMeasured ? '700 ' : '500 ') + '9px JetBrains Mono, monospace';
    g.textAlign = 'center';
    g.fillText(marks.length > 1 ? '#' + k : 'SPIKE', x, top - 11);
  }

  // volume
  for (let i = a; i <= z; i++) {
    const isMk = (tok.mk || [[tok.si, 1]]).some(mm => mm[0] === i);
    g.fillStyle = isMk ? sp : (d.c[i] >= d.o[i] ? up : dn);
    g.globalAlpha = isMk ? 1 : .5;
    const y = VY(d.v[i]); g.fillRect(X(i) - bw / 2, y, bw, VB - y);
  }
  g.globalAlpha = 1;
  g.fillStyle = ink3; g.textAlign = 'right';
  g.font = '10px JetBrains Mono, monospace';
  g.fillText('vol', PADL - 7, PADT + PH + 34);

  // ---- the three outcome points ------------------------------------------
  const ref = e < n ? (d.h[e] + d.l[e]) / 2 : d.o[e - 1];
  function mark(i, price, label, pct, colour, above) {
    if (i < a || i > z) return;
    const x = X(i), y = Y(price);
    const ty = above ? y - 10 : y + 10;
    g.strokeStyle = colour; g.fillStyle = colour; g.lineWidth = 1.5;
    g.beginPath();                                  // arrow pointing at the bar
    if (above) { g.moveTo(x, y - 3); g.lineTo(x - 4, y - 10); g.lineTo(x + 4, y - 10); }
    else { g.moveTo(x, y + 3); g.lineTo(x - 4, y + 10); g.lineTo(x + 4, y + 10); }
    g.closePath(); g.fill();
    g.font = '700 9.5px JetBrains Mono, monospace';
    const txt = label + ' ' + pct;
    const wpx = g.measureText(txt).width;
    let lx = Math.min(Math.max(x - wpx / 2, PADL + 2), W - PADR - wpx - 2);
    const ly = above ? ty - 12 : ty + 16;
    g.fillStyle = surf; g.globalAlpha = .82;
    g.fillRect(lx - 3, ly - 9, wpx + 6, 12);
    g.globalAlpha = 1; g.fillStyle = colour;
    g.textAlign = 'left'; g.fillText(txt, lx, ly);
  }
  // ENTRY gets a ringed dot rather than an arrow. It sits on the bar next to
  // the spike caret, and a fourth arrowhead there would crowd into it — a dot
  // on the dashed reference line reads as "this is the price everything else is
  // measured from", which is what it is.
  if (e >= a && e <= z) {
    const ex = X(e), ey = Y(ref);
    g.beginPath(); g.arc(ex, ey, 5.5, 0, Math.PI * 2);
    g.fillStyle = surf; g.fill();
    g.strokeStyle = ink; g.lineWidth = 2; g.stroke();
    g.beginPath(); g.arc(ex, ey, 2, 0, Math.PI * 2);
    g.fillStyle = ink; g.fill();
    g.font = '700 9.5px JetBrains Mono, monospace';
    const lbl = 'ENTRY ' + ref.toPrecision(5);
    const lw = g.measureText(lbl).width;
    // place it on whichever side has room, biased right
    let lx = ex + 10;
    if (lx + lw > W - PADR - 2) lx = ex - 10 - lw;
    lx = Math.max(PADL + 2, lx);
    g.fillStyle = surf; g.globalAlpha = .85;
    g.fillRect(lx - 3, ey - 6, lw + 6, 12);
    g.globalAlpha = 1; g.fillStyle = ink;
    g.textAlign = 'left'; g.fillText(lbl, lx, ey + 3.5);
  }

  const pct = p => ((p / ref - 1) * 100).toFixed(1) + '%';
  const pk = tok.pk, en = tok.en;
  const wpre = tok.wpre, wpost = tok.wpost;
  mark(pk, d.h[pk], 'PEAK', pct(d.h[pk]), okc, true);
  mark(wpre, d.l[wpre], 'W-PRE', pct(d.l[wpre]), badc, false);
  if (wpost !== wpre) mark(wpost, d.l[wpost], 'W-POST', pct(d.l[wpost]), badc, false);
  mark(en, d.c[en], '+24h', pct(d.c[en]), ink, true);

  // time axis
  g.fillStyle = ink3; g.textAlign = 'center';
  g.font = '10px JetBrains Mono, monospace';
  for (let k = 0; k <= 6; k++) {
    const i = Math.min(z, Math.round(a + k * (m - 1) / 6));
    const t = new Date(tok.t0 + i * 60000);
    g.fillText(String(t.getUTCDate()).padStart(2, '0') + ' ' +
               String(t.getUTCHours()).padStart(2, '0') + ':' +
               String(t.getUTCMinutes()).padStart(2, '0'), X(i), H - 6);
  }
  g.textAlign = 'right'; g.fillStyle = ink3; g.font = '9px JetBrains Mono, monospace';
  const extra = (tok.nm > 1)
    ? '· ' + tok.nm + ' spikes that day, #' + (tok.sn || tok.nm) + ' measured '
    : '';
  g.fillText(m + ' of ' + n + ' min ' + extra +
             '· wheel to zoom, drag to pan, double-click to reset',
             W - PADR, PADT - 4);

  // ---- interaction --------------------------------------------------------
  if (!host._wired) {
    host._wired = true;
    cv.addEventListener('wheel', ev => {
      ev.preventDefault();
      const r = cv.getBoundingClientRect();
      const vw = host._view, mm = vw.i1 - vw.i0 + 1;
      const frac = Math.max(0, Math.min(1, (ev.clientX - r.left - PADL) / (W - PADL - PADR)));
      const at = vw.i0 + frac * mm;
      const f = ev.deltaY > 0 ? 1.25 : 0.8;
      const nm = Math.max(20, Math.min(n, Math.round(mm * f)));
      draw(host, tok, { i0: Math.round(at - frac * nm), i1: Math.round(at - frac * nm) + nm - 1 });
    }, { passive: false });
    let drag = null;
    cv.addEventListener('pointerdown', ev => {
      drag = { x: ev.clientX, i0: host._view.i0, i1: host._view.i1 };
      cv.setPointerCapture(ev.pointerId);
    });
    cv.addEventListener('pointerup', () => { drag = null; });
    cv.addEventListener('dblclick', () => draw(host, tok, { i0: 0, i1: n - 1 }));
    cv.addEventListener('pointermove', ev => {
      const r = cv.getBoundingClientRect();
      if (drag) {
        const mm = drag.i1 - drag.i0 + 1;
        const shift = Math.round((drag.x - ev.clientX) / ((W - PADL - PADR) / mm));
        draw(host, tok, { i0: drag.i0 + shift, i1: drag.i1 + shift });
        return;
      }
      const vw = host._view, mm2 = vw.i1 - vw.i0 + 1;
      const iw2 = (W - PADL - PADR) / mm2;
      const i = Math.max(vw.i0, Math.min(vw.i1,
        vw.i0 + Math.floor((ev.clientX - r.left - PADL) / iw2)));
      const t = new Date(tok.t0 + i * 60000);
      const ch = ((d.c[i] / d.o[i] - 1) * 100).toFixed(2);
      const vs = ((d.c[i] / ref - 1) * 100).toFixed(2);
      tip.innerHTML = '<b>' + t.toUTCString().slice(5, 22) + '</b><br>' +
        'O ' + d.o[i].toPrecision(5) + ' H ' + d.h[i].toPrecision(5) + '<br>' +
        'L ' + d.l[i].toPrecision(5) + ' C ' + d.c[i].toPrecision(5) + '<br>' +
        'bar ' + ch + '% · vs entry ' + vs + '%<br>vol $' +
        Math.round(d.v[i]).toLocaleString();
      tip.hidden = false;
      const tw = tip.offsetWidth;
      tip.style.left = Math.min(Math.max(6, ev.clientX - r.left + 14), W - tw - 6) + 'px';
      tip.style.top = Math.min(H - 96, Math.max(6, ev.clientY - r.top - 70)) + 'px';
    });
    cv.addEventListener('pointerleave', () => { tip.hidden = true; drag = null; });
  }
}
