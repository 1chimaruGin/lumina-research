"""
The stylesheet, shared.

It lives in its own module for the same reason the candlestick renderer does:
two pages that are meant to look identical will not stay identical if each keeps
its own copy. Every rule here is already un-doubled plain CSS — the pages that
build their HTML inside an f-string must NOT re-double it.
"""

STYLE = """:root{--bg:#f4f4f2;--surface:#fcfcfb;--surface2:#ececea;--hair:#d9d9d4;
 --ink:#0b0b0b;--ink2:#52514e;--ink3:#83827c;--up:#2a78d6;--dn:#d03b3b;
 --spike:#7a5af5;--spike-sf:#eae5fe;
 --ok:#0a6b0a;--ok-sf:#e2f3e2;--warn:#7a5200;--warn-sf:#fdf0d5;
 --bad:#a82f2f;--bad-sf:#f9e3e1;
 --pred:#0f766e;--pred-sf:#dcf1ee;
 --shadow:0 1px 2px rgba(11,11,11,.05),0 8px 24px rgba(11,11,11,.06);}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){
 --bg:#111110;--surface:#1a1a19;--surface2:#232322;--hair:#32322f;
 --ink:#fff;--ink2:#c3c2b7;--ink3:#8b8a82;--up:#3987e5;--dn:#e8615c;
 --spike:#8a6ef2;--spike-sf:#241d3f;
 --ok:#6fd39a;--ok-sf:#12301f;--warn:#fab219;--warn-sf:#33250a;
 --bad:#f08b85;--bad-sf:#3a1c18;
 --pred:#4fd1c5;--pred-sf:#0f2f2c;
 --shadow:0 1px 2px rgba(0,0,0,.5),0 8px 24px rgba(0,0,0,.45);}}
:root[data-theme="dark"]{--bg:#111110;--surface:#1a1a19;--surface2:#232322;
 --hair:#32322f;--ink:#fff;--ink2:#c3c2b7;--ink3:#8b8a82;--up:#3987e5;
 --dn:#e8615c;--spike:#8a6ef2;--spike-sf:#241d3f;
 --ok:#6fd39a;--ok-sf:#12301f;--warn:#fab219;--warn-sf:#33250a;
 --bad:#f08b85;--bad-sf:#3a1c18;
 --pred:#4fd1c5;--pred-sf:#0f2f2c;
 --shadow:0 1px 2px rgba(0,0,0,.5),0 8px 24px rgba(0,0,0,.45);}
*{box-sizing:border-box}
body{background:var(--bg);color:var(--ink);margin:0;padding:0 18px 80px;
 font-family:"Inter Tight",ui-sans-serif,system-ui,sans-serif;font-size:15px;
 line-height:1.5;-webkit-font-smoothing:antialiased}
.wrap{max-width:1060px;margin:0 auto}
header{padding:54px 0 22px;border-bottom:1px solid var(--hair);margin-bottom:8px}
.eyebrow{font-family:"JetBrains Mono",monospace;font-size:11px;letter-spacing:.13em;
 text-transform:uppercase;color:var(--spike);margin:0 0 14px}
h1{font-size:clamp(1.9rem,4.6vw,2.7rem);font-weight:700;letter-spacing:-.025em;
 margin:0 0 12px;line-height:1.1}
h1 .wk{display:block;font-size:.4em;font-weight:500;letter-spacing:0;
 color:var(--ink3);margin-top:8px;font-family:"JetBrains Mono",monospace}
.sub{color:var(--ink2);margin:0;max-width:72ch}
.cond{display:flex;flex-wrap:wrap;gap:8px;margin-top:16px}
.cond span{font-family:"JetBrains Mono",monospace;font-size:11.5px;
 background:var(--surface2);border:1px solid var(--hair);border-radius:3px;
 padding:4px 9px;color:var(--ink2)}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(146px,1fr));
 gap:1px;background:var(--hair);border:1px solid var(--hair);border-radius:5px;
 overflow:hidden;margin:26px 0 6px;box-shadow:var(--shadow)}
.stat{background:var(--surface);padding:14px 16px}
.stat b{display:block;font-family:"JetBrains Mono",monospace;font-size:1.5rem;
 font-weight:700;letter-spacing:-.02em;font-variant-numeric:tabular-nums}
.stat i{font-style:normal;font-size:10.5px;letter-spacing:.07em;
 text-transform:uppercase;color:var(--ink3);display:block;margin-top:3px}
h2{font-size:1.3rem;font-weight:700;letter-spacing:-.02em;margin:0}
.whead{display:flex;align-items:baseline;justify-content:space-between;gap:14px;
 flex-wrap:wrap;border-bottom:2px solid var(--ink);padding-bottom:7px;
 margin:34px 0 12px}
.per{font-family:"JetBrains Mono",monospace;font-size:.62em;font-weight:400;
 color:var(--ink3);margin-left:10px}
.qual{font-family:"JetBrains Mono",monospace;font-size:11.5px;color:var(--ink2);
 background:var(--surface2);border-radius:3px;padding:3px 9px}
.tscroll{overflow-x:auto;border:1px solid var(--hair);border-radius:5px;
 background:var(--surface);box-shadow:var(--shadow)}
table{border-collapse:collapse;width:100%;font-size:13.5px}
th,td{padding:8px 13px;text-align:right;white-space:nowrap}
th:nth-child(2),td:nth-child(2),th:last-child,td:last-child{text-align:left}
thead th{font-family:"JetBrains Mono",monospace;font-size:10px;letter-spacing:.09em;
 text-transform:uppercase;color:var(--ink3);font-weight:500;
 border-bottom:1px solid var(--hair);background:var(--surface2)}
tbody tr+tr td{border-top:1px solid var(--hair)}
tbody tr:hover td{background:var(--surface2)}
td.n,td.t{font-family:"JetBrains Mono",monospace;font-variant-numeric:tabular-nums}
td.rk{font-family:"JetBrains Mono",monospace;color:var(--ink3);width:38px;
 text-align:left}
td.sym{font-weight:600;text-align:left}
.q{color:var(--ink3);font-weight:400;font-size:.82em}
.up{color:var(--up)} .dn{color:var(--dn)}
td.sevcell{padding-top:5px;padding-bottom:5px}
.corrwrap{display:grid;grid-template-columns:repeat(auto-fit,minmax(310px,1fr));
 gap:14px;margin:16px 0 0}
.corrlab{font-family:"JetBrains Mono",monospace;font-size:10px;letter-spacing:.09em;
 text-transform:uppercase;color:var(--ink3);padding:9px 13px 0}
table.corr td.n{color:var(--ink2)}
table.corr td.strong{color:var(--spike);font-weight:700;background:var(--spike-sf)}
table.corr td.diag{color:var(--ink3);opacity:.45}
table.corr th{text-align:right}
table.corr th:first-child{text-align:left}
td.dircell{padding-top:5px;padding-bottom:5px}
.dir{display:inline-flex;align-items:center;gap:5px;padding:2px 8px;
 border-radius:3px;font-weight:600;font-variant-numeric:tabular-nums;
 color:var(--ink3)}
.dir i{font-style:normal;font-size:9px;line-height:1}
.dir-up{color:var(--up);background:color-mix(in srgb,var(--up) 12%,transparent)}
.dir-dn{color:var(--dn);background:color-mix(in srgb,var(--dn) 12%,transparent)}
tr.row{cursor:pointer}
tr.row:focus-visible{outline:2px solid var(--spike);outline-offset:-2px}
tr.row td.rk{position:relative;padding-left:22px}
.chev{position:absolute;left:8px;color:var(--ink3);display:inline-block;
 transition:transform .14s ease;font-size:14px;line-height:1}
tr.row.on .chev{transform:rotate(90deg);color:var(--spike)}
tr.row.on td{background:var(--spike-sf)}
tr.chartrow td{padding:4px 10px 12px;background:var(--surface)}
tr.chartrow figure.chart{margin:0;position:relative}
tr.chartrow canvas{width:100%;display:block;cursor:crosshair;touch-action:none}
tr.chartrow canvas:active{cursor:grabbing}
.tip{position:absolute;pointer-events:none;background:var(--surface);
 border:1px solid var(--hair);border-radius:4px;padding:7px 10px;font-size:11.5px;
 font-family:"JetBrains Mono",monospace;box-shadow:var(--shadow);z-index:4;
 line-height:1.45;white-space:nowrap}
@media (prefers-reduced-motion:reduce){.chev{transition:none}}
.sev{display:inline-flex;align-items:center;gap:5px;padding:2px 8px;
 border-radius:3px;font-weight:600;font-variant-numeric:tabular-nums;
 color:var(--ink3)}
.sev i{font-style:normal;font-size:9px;line-height:1}
.sev-ok{color:var(--ok);background:var(--ok-sf)}
.sev-warn{color:var(--warn);background:var(--warn-sf)}
.sev-bad{color:var(--bad);background:var(--bad-sf)}
.bands{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin:12px 0 0;
 font-size:12.5px;color:var(--ink3)}
.stat .sev{font-size:1.15rem;padding:1px 8px}
td.spk b{color:var(--spike)}
.rep{font-family:"JetBrains Mono",monospace;font-size:10px;color:var(--spike);
 background:var(--spike-sf);border-radius:3px;padding:1px 5px;margin-left:6px}
.note{background:var(--surface);border-left:3px solid var(--spike);
 border-radius:0 4px 4px 0;padding:13px 16px;margin:20px 0 0;font-size:13.5px;
 color:var(--ink2)}
.hint{color:var(--ink3);font-size:13px;margin:10px 0 0}
footer{margin-top:36px;padding-top:18px;border-top:1px solid var(--hair);
 color:var(--ink3);font-size:12.5px}
/* proportion bar — used where a rate is easier to compare by length than by
   reading four digits. The number stays; the bar is the redundant encoding. */
.pb{position:relative;display:block;height:3px;border-radius:2px;
 background:var(--surface2);margin-top:3px}
.pb i{position:absolute;left:0;top:0;bottom:0;border-radius:2px;background:var(--ink3)}
.pb.g i{background:var(--up)} .pb.r i{background:var(--dn)}
td.pcell{min-width:92px}
.vd{display:inline-flex;align-items:center;gap:5px;padding:2px 8px;border-radius:3px;
 font-family:"JetBrains Mono",monospace;font-size:10.5px;letter-spacing:.06em;
 text-transform:uppercase;font-weight:700}
.vd-keep{color:var(--ok);background:var(--ok-sf)}
.vd-drop{color:var(--bad);background:var(--bad-sf)}
.vd-none{color:var(--ink3);background:var(--surface2)}
.lead{color:var(--ink2);font-size:13.5px;margin:8px 0 12px;max-width:80ch}
.base{font-family:"JetBrains Mono",monospace;font-size:11.5px;color:var(--ink3)}
tr.baseline td{background:var(--surface2);font-weight:600}
.two{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:14px}
td.xvcell{padding-top:5px;padding-bottom:5px}
.xv{display:inline-flex;align-items:center;gap:2px;font-family:"JetBrains Mono",monospace;
 font-size:10.5px;padding:1px 5px;border-radius:3px;margin-right:3px;color:var(--ink3)}
.xv i{font-style:normal;font-size:9px}
.xv-spk{color:var(--spike);background:var(--spike-sf);font-weight:700}
.xv-rx{color:var(--ink2);background:var(--surface2)}
.xv-quiet{color:var(--ink3)}
.xv-none{color:var(--ink3);opacity:.5}
tr.row.pred td{background:var(--pred-sf)}
tr.row.pred td:first-child{box-shadow:inset 3px 0 0 var(--pred)}
tr.row.pred:hover td{background:color-mix(in srgb,var(--pred) 22%,var(--surface))}
.call{display:inline-flex;align-items:center;gap:4px;padding:1px 7px;border-radius:3px;
 font-family:"JetBrains Mono",monospace;font-size:11px;font-weight:700}
.call-hit{color:var(--pred);background:color-mix(in srgb,var(--pred) 16%,transparent)}
.call-miss{color:var(--bad);background:var(--bad-sf)}
tr.row.pred.on td{background:var(--spike-sf)}
"""

# Sortable column heads: the arrow marks the active column and direction.
STYLE += """
section.week th.sortable { cursor: pointer; user-select: none; }
section.week th.sortable:hover { color: var(--fg); }
section.week th.sorted { color: var(--fg); }
section.week th.sorted::after { content: ' \\2193'; font-size: .85em; }
section.week th.sorted[data-dir="asc"]::after { content: ' \\2191'; }
section.week th.sortable:focus-visible { outline: 2px solid var(--pred); outline-offset: -2px; }
"""
