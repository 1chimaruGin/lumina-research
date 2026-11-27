#!/usr/bin/env python3
"""
track12_magnet_merge.py — merge of dune_magnet_dev + rate_of_kols_by_dev,
applied locally with stricter real-KOL filter + +1blk snipe profitability.

Pipeline (per each of the 100 user-curated devs):
  1. Total launches (all-time local DB)
  2. Total migrations + migration rate
  3. Last 30d local: tokens with REAL KOL buy
     - KOL ∈ _kol_clean \ _spam_devs (excludes dev-sock-puppets)
     - KOL buy quote_in ≥ 0.05 BNB (~$32) → real money, not airdrop dust
  4. unique KOLs attracted (real ones)
  5. KOL-attract rate (tokens_with_real_kol / launches_30d)
  6. +1-block snipe simulation (adaptive trail, 0.03 BNB) on dev's tokens
  7. Recency: last token created (block + days idle vs DB max)

Output:
  research/2026-05-21_magnet_merge.md
  research/2026-05-21_magnet_merge.csv
"""
import json, csv, sys, time, urllib.request
from pathlib import Path
from collections import defaultdict

sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")
from db import get_client

# The 100 curated devs from rate_of_kols_by_dev (id, wallet)
DEVS_100 = [
    (1,"0xd4367bfd77bb1eef476cb8e570ab1cb0a576a66d"),
    (2,"0x8dbef7eee8c691dc802f8e563112eb3adcbb5b23"),
    (3,"0x92d693a469cee71422af071b70df6d24125da075"),
    (4,"0xec6f2d05c0f2e7081cf827460e91a17feb702458"),
    (5,"0x1ef832120aa68c650e84df4769c5d9616d914014"),
    (6,"0x47ae16b879bafb7dd0b91f29e4e8c337fc5d2678"),
    (7,"0x0934524b6d1a3939c0b502c0709196ae44e537e2"),
    (8,"0x147fc5ee41f3c98d46fe190098b4fc28b66d3018"),
    (9,"0xeeefff8ce2710fa490e0fcb794235e873c252d2e"),
    (10,"0xfd89322f0b1566328268e9bf8bb3737d5f5a3baa"),
    (11,"0x049ac9610a0ceddae2b267f06f6a666176184bf6"),
    (12,"0x6a900ee716a579a6ea984015697de9fbf98989fc"),
    (13,"0x3acaf3edb63000b615bee89ffb0effa997bcced8"),
    (14,"0xc694bc91de4b6397abfbabc9d1293c4ffc2f2863"),
    (15,"0x64c5260c9d2f842254db163ac034c61849caa0af"),
    (16,"0xaf02ed92699c10b0d70da0d75474dd4b34655689"),
    (17,"0xe881f671b1ede86d4a8e3315ce13b77257ec7525"),
    (18,"0x99a6a6e20b5c09c120e8ba14831559d504b4f312"),
    (19,"0x9e021739174c058a8947182f2659f9639f6ae8d0"),
    (20,"0xae0ae9487065b20d190a21e870c98aa7912b90bb"),
    (21,"0x543e30a7779866ccaec748cefc997de521d5208f"),
    (22,"0xf38ce55fe4e517e77e1056a54e64f22d43d88c3a"),
    (23,"0x815f173371323a3f8ea9bf15059e91c9577ef7a7"),
    (24,"0x2d5f252bc84d055ff664497208b571917e4f951c"),
    (25,"0xdadca49e762abb5c904223d73388eb9dcceba21c"),
    (26,"0xc82cc3e9af1f87ef89354a26f12f5b0d231893db"),
    (27,"0x3cb4dff559945d85ddd1bb75e00661fd325d3d7a"),
    (28,"0xb49df1498598f12dc3e60c58290bcccd748791c1"),
    (29,"0x23cee3b38998893f880c4c8f8e297e7c77313761"),
    (30,"0xd08751b9bf31d1cb8baa854267c3829aacacb3de"),
    (31,"0x6a4012b20768d9b5df1bdf88b3f8df00ecd4de94"),
    (32,"0x7dcf275735184a51ade69c7c8e6e54c2dd23aeef"),
    (33,"0xd7bc6bc24b0f66cbfa78df2e3d9e62c294363e40"),
    (34,"0x1f6ffc85622304c68340dbaf3f80ddc7bc824de3"),
    (35,"0x8e634413c6c1155f8cb58bfcbf70c7d00a9cea89"),
    (36,"0x170332b75c0859a39bf7288f6cbf0db94bb1f567"),
    (37,"0x78667855f74bbe1e64718a97f33a824fab79ff09"),
    (38,"0xd41feaa24dede516a501862cf1f376defb811772"),
    (39,"0x44a8e81138364637cf8404953f1fd34fbf53696f"),
    (40,"0x8aa9ad83edd1506cd874eefe2b157031a96ce00b"),
    (41,"0xef3a2e8f40257eedb1a51111360bb3f97773cfaa"),
    (42,"0x4c740f8e22fc51c2b96fe3460b90758fe6ec61aa"),
    (43,"0xb83ae281cbd1a3eece0fef1a13ca0a5b268e3c81"),
    (44,"0xd8fe5585797bd20f10c77a1dba203184d3f2ccfb"),
    (45,"0xd44e17d5daeab4ec126e2c8395758b55f959298b"),
    (46,"0x23a8d81a21f9d99c993ff733085cf1fca8062f83"),
    (47,"0xa415512dbf16889959ee526c758eeafccba26da9"),
    (48,"0x7eaf232fff53499fd3ead3c93924671b149e4837"),
    (49,"0xd635f2418ee5083f744d5a2411e1fb649141017b"),
    (50,"0x3338ac5ce491d0eb015c4520baf21e42fe22027c"),
    (51,"0x9a51d9fecd5c7026e2cfa32854f27d0976e6c2d0"),
    (52,"0x694cc4a9203047882539ccdc56bb5d269e83bad4"),
    (53,"0xae8c69909e4395113b8d146247e8eecf489cbd0a"),
    (54,"0x6c8ab6bd67d4df8d131e952edcb00b7e77183b60"),
    (55,"0xa37062d5ad23fca7d41ad83137a9c438ae21349a"),
    (56,"0x7997512bedeb5579c2bb7c4762500391c7ca4ac8"),
    (57,"0x9c8838360d856ad32f26ea91474593de2305ca52"),
    (58,"0x7bddcafff7e86eacb984a94247d41655277fb22b"),
    (59,"0x9c701dec4120629207b519cfc4fca620b8b7de22"),
    (60,"0xa9ee9ef3e0e0bcf6501f117015776bcb3b8cc794"),
    (61,"0xadfce9d91cd52b76819c8d9f71964d51dcb8d263"),
    (62,"0x9398bad8d8b09dd54f5103c12146b27874cc1811"),
    (63,"0x4518bd4fdaab00f6c553cf3b0a0e454af2b96072"),
    (64,"0x4f0f84abd0b2d8a7ae5e252fb96e07946dbbb1a4"),
    (65,"0x0f93496909e0f93424a9db8cfa141b1094c9abb3"),
    (66,"0x064bc046a5c630b932eab7025999493cf4a0be09"),
    (67,"0x11d43e1c7d9756cf371b7ea4b058039d90bdf295"),
    (68,"0x45d869d18fc77159fa1d0c27ab20f576304d57c6"),
    (69,"0x3a87c19862d53c23b55556cbf65b539dac44db4a"),
    (70,"0xd2225bcf148a613a4c31b8477fd7cd9bdca6f220"),
    (71,"0x40eeaefdfc659281144984cd87ae7210b8b5dfe2"),
    (72,"0x2c043867169d0059ac5a34ae6076089d4f0c3f9a"),
    (73,"0x9706688a146aff2d2717e06663d3fd1cbdd11653"),
    (74,"0xd975cd7231d069fe00346a457dda8b9326b8136f"),
    (75,"0x6031e85c1d95c172fc65930e058bb117f82754cc"),
    (76,"0x1f406743ca1022574b403ebf35450cdb12819a40"),
    (77,"0xe810bc023acd1e59c28024e7b14ec2e52c249083"),
    (78,"0x3269f3cccc877e6f1f9ca671e5a735345dee4940"),
    (79,"0x23a6bb06cd1613cf9bc49497f6857dbe31dd990f"),
    (80,"0x509f557472fb6f78782a64fb4785e9463782498e"),
    (81,"0x7eb196384c5dfd9515841636fad826603f1b8e84"),
    (82,"0x195eedd642ae54d60343483704bf7c62af5c8419"),
    (83,"0xa83b73f5644cde337b61da79589f10ea15548811"),
    (84,"0xed4f45c475ca7356c5e0b88d448c0793d029ba30"),
    (85,"0x276dc48f05ac93ae92f7f7f92c47ab5644f35ad0"),
    (86,"0x0644933bb8a1d38a56c3207981950ffd12de0fb2"),
    (87,"0x1ecf819647d0ad03443113d2f9c311c1538cce32"),
    (88,"0xb1bb5b5a92c028240658cd03d3c60d7cd831bf00"),
    (89,"0x789800dedc9ef2d039359122d836482f1f4fc326"),
    (90,"0xf4cebee81e876d7b9c9f53b53b96fcba0fa41b59"),
    (91,"0xe31ca42e1fdf40ffd0648981cf48aee2f2c4856f"),
    (92,"0xac0ca59b4afe2082e0a2a2b3d96e154b364a3ea4"),
    (93,"0xdf2237114d595e0bf4d35cbcdebcdf43c55c4669"),
    (94,"0xba781e8592216bc28f8279b1ff09d9a24ee48705"),
    (95,"0xe9bb280bf415b0d973abd64dbfa7a3a63e444cce"),
    (96,"0xf77011e5c66815fafed85b8b19e85e45611ed7a5"),
    (97,"0x4d8128d04966d817e6772fd6376b5d8d6dd24229"),
    (98,"0x6a9a2d39e2882126363d3cfa35945dfd18e55edc"),
    (99,"0xbca1cf24a02950981d4a25d2ea532f2a131010ff"),
    (100,"0x6b77c6f0326d90ffc73d4fdd0821a5d30aff969b"),
]

BNB_USD = 640.0
SIZE_BNB = 0.03
FEE_PER_SIDE = 0.01
GAS_BNB = 0.00056
TOTAL_SUPPLY = 1_000_000_000
ARM_PCT = 0.20; TRAIL_PCT = 0.10; HARD_SL_PCT = 0.30; MAX_HOLD_BLK = 200

# Real-attract thresholds
MIN_KOL_BNB = 0.05
ATTRACT_WINDOW_BLOCKS = 10
RECENT_DAYS = 30

OUT_CSV = Path("/home/kyi/LuminaV2/onchain/research/2026-05-21_magnet_merge.csv")
OUT_MD  = Path("/home/kyi/LuminaV2/onchain/research/2026-05-21_magnet_merge.md")


def mcap(qi, to, is_bnb):
    if not to or to == 0: return 0
    q = (float(qi)/float(to))*TOTAL_SUPPLY
    return q*BNB_USD if is_bnb else q


def slip(s,m):
    if m <= 0: return 0.5
    return min(0.5, s/(m/BNB_USD))


def pnl(em, ex):
    if em <= 0 or ex <= 0: return 0.0
    si,so = slip(SIZE_BNB,em), slip(SIZE_BNB,ex)
    g = ex/em
    net = g*(1-FEE_PER_SIDE-si)*(1-FEE_PER_SIDE-so)
    return (SIZE_BNB*net - SIZE_BNB - GAS_BNB)*BNB_USD


def sim_adaptive(events, em, is_bnb):
    sl_th = em*(1-HARD_SL_PCT); arm_th = em*(1+ARM_PCT)
    armed=False; peak=em; last=em
    for qi, to in events:
        m = mcap(qi, to, is_bnb)
        if m <= 0: continue
        if m > em*50 and qi < 1e15: continue
        last = m
        if m > peak: peak = m
        if not armed and peak >= arm_th: armed = True
        if m <= sl_th: return pnl(em, m), "sl"
        if armed and m <= peak*(1-TRAIL_PCT): return pnl(em, m), "trail"
    return pnl(em, last), "end"


def main():
    c = get_client(); c.command("SET max_memory_usage=18000000000")
    dev_addrs = [d[1].lower() for d in DEVS_100]
    addr_sql = "','".join(dev_addrs)

    # 1. Per-dev launches, migrations, last_block (all-time + recent)
    print(f"[1/4] Per-dev launch + migration stats…")
    rows = c.query(f"""
        SELECT lower(t.dev_wallet) AS dev,
               count(DISTINCT t.token_addr) AS n_all,
               countDistinctIf(t.token_addr, f.is_mig=1) AS n_mig,
               max(t.create_block) AS last_blk,
               countDistinctIf(t.token_addr,
                   t.create_block > (SELECT max(block) FROM token_buyers) - {int(RECENT_DAYS*86400/0.45)}
               ) AS n_recent
        FROM tokens t
        INNER JOIN features_mig f ON f.token_addr=t.token_addr
        WHERE lower(t.dev_wallet) IN ('{addr_sql}')
        GROUP BY dev
    """).result_rows
    dev_stat = {r[0]: {"n_all":int(r[1]),"n_mig":int(r[2]),
                       "last_blk":int(r[3]),"n_recent":int(r[4])} for r in rows}
    max_blk = c.query("SELECT max(block) FROM token_buyers").result_rows[0][0]
    print(f"  DB max block: {max_blk:,}")

    # 2. Real-KOL attract on these devs' tokens, last RECENT_DAYS local window
    print(f"[2/4] Real-KOL attract (real_kols = _kol_clean \\ _spam_devs, ≥{MIN_KOL_BNB} BNB, first {ATTRACT_WINDOW_BLOCKS} blocks)…")
    blk_lo = max_blk - int(RECENT_DAYS*86400/0.45)
    rows = c.query(f"""
        WITH rk AS (
          SELECT wallet FROM _kol_clean
          WHERE wallet NOT IN (SELECT dev_wallet FROM _spam_devs)
        ),
        tok_attract AS (
          SELECT b.token_addr,
                 countDistinct(b.buyer) AS rk_n,
                 sum(toFloat64(b.quote_in)/1e18) AS rk_bnb
          FROM token_buyers b
          INNER JOIN tokens t ON t.token_addr=b.token_addr
          WHERE b.is_buy=1
            AND b.block - t.create_block <= {ATTRACT_WINDOW_BLOCKS}
            AND b.buyer IN (SELECT wallet FROM rk)
            AND toFloat64(b.quote_in)/1e18 >= {MIN_KOL_BNB}
            AND lower(t.dev_wallet) IN ('{addr_sql}')
            AND t.create_block >= {blk_lo}
          GROUP BY b.token_addr
        )
        SELECT lower(t.dev_wallet) AS dev,
               countIf(k.rk_n >= 1) AS toks_ge1,
               countIf(k.rk_n >= 2) AS toks_ge2,
               countIf(k.rk_n >= 3) AS toks_ge3,
               count(DISTINCT t.token_addr) AS toks_recent
        FROM tokens t
        LEFT JOIN tok_attract k ON k.token_addr=t.token_addr
        WHERE lower(t.dev_wallet) IN ('{addr_sql}')
          AND t.create_block >= {blk_lo}
        GROUP BY dev
    """).result_rows
    for r in rows:
        d = dev_stat.get(r[0], {})
        d["toks_ge1"]=int(r[1]); d["toks_ge2"]=int(r[2])
        d["toks_ge3"]=int(r[3]); d["toks_recent_chk"]=int(r[4])

    # 3. +1blk snipe profitability per dev (use ALL their tokens, adaptive trail)
    print(f"[3/4] +1-block snipe sim (adaptive trail, last {RECENT_DAYS}d local window)…")
    tok_rows = c.query(f"""
        SELECT lower(t.dev_wallet) AS dev, t.token_addr, t.create_block
        FROM tokens t
        WHERE lower(t.dev_wallet) IN ('{addr_sql}')
          AND t.create_block >= {blk_lo}
    """).result_rows
    dev_toks = defaultdict(list)
    tok_cb = {}
    for d, tok, cb in tok_rows:
        dev_toks[d].append(tok); tok_cb[tok] = int(cb)
    all_toks = list(tok_cb.keys())
    print(f"  {len(all_toks):,} tokens to simulate across {len(dev_toks)} devs")

    # batch fetch events + quote
    BATCH = 1500
    ev_by_tok = defaultdict(list); quote_by_tok = {}
    for i in range(0, len(all_toks), BATCH):
        b = all_toks[i:i+BATCH]; tl = "','".join(b)
        evs = c.query(f"""
            SELECT b.token_addr, b.block,
                   toFloat64(b.quote_in) AS qi, toFloat64(b.tokens_out) AS toa
            FROM token_buyers b
            INNER JOIN tokens t ON t.token_addr=b.token_addr
            WHERE b.token_addr IN ('{tl}')
              AND b.block - t.create_block BETWEEN 0 AND {MAX_HOLD_BLK+5}
            ORDER BY b.token_addr, b.block, b.log_index
        """).result_rows
        for tok, blk, qi, toa in evs: ev_by_tok[tok].append((blk, qi, toa))
        qrows = c.query(f"SELECT token_addr, is_bnb_quote FROM _token_quote WHERE token_addr IN ('{tl}')").result_rows
        for tok, q in qrows: quote_by_tok[tok] = int(q)

    # simulate per dev
    for dev, toks in dev_toks.items():
        pnls = []
        for tok in toks:
            cb = tok_cb[tok]
            evs = ev_by_tok.get(tok, [])
            entry = next((e for e in evs if e[0] > cb), None)
            if not entry: continue
            is_bnb = quote_by_tok.get(tok, 1)
            em = mcap(entry[1], entry[2], is_bnb)
            if em <= 0: continue
            eb = entry[0]
            post = [(q,to) for (blk,q,to) in evs if blk > eb and blk-eb <= MAX_HOLD_BLK]
            p, _ = sim_adaptive(post, em, is_bnb)
            pnls.append(p)
        s = dev_stat.setdefault(dev, {})
        s["snipe_n"]=len(pnls); s["snipe_total"]=sum(pnls)
        s["snipe_pertrade"]=sum(pnls)/max(1,len(pnls))
        s["snipe_wins"]=sum(1 for p in pnls if p>0)
        s["snipe_win_pct"]=100*s["snipe_wins"]/max(1,s["snipe_n"])

    span_days = RECENT_DAYS

    # 4. Render
    print("[4/4] Writing output…")
    rows_out = []
    for did, addr in DEVS_100:
        d = dev_stat.get(addr, {})
        n_all = d.get("n_all", 0); n_mig = d.get("n_mig", 0)
        mig_pct = 100*n_mig/max(1,n_all)
        n_recent = d.get("n_recent", 0)
        toks_ge2 = d.get("toks_ge2", 0)
        attract_pct = 100*toks_ge2/max(1,n_recent) if n_recent else 0
        last_blk = d.get("last_blk", 0)
        idle_d = (max_blk - last_blk)*0.45/86400 if last_blk else 999
        sn = d.get("snipe_n", 0); spt = d.get("snipe_pertrade", 0.0)
        st = d.get("snipe_total", 0.0); sw = d.get("snipe_win_pct", 0.0)
        rows_out.append({
            "dev_id": did, "dev": addr, "n_all": n_all, "n_mig": n_mig,
            "mig_pct": round(mig_pct, 1),
            "n_recent_30d": n_recent, "tok_ge1": d.get("toks_ge1", 0),
            "tok_ge2": toks_ge2, "tok_ge3": d.get("toks_ge3", 0),
            "real_attract_pct": round(attract_pct, 1),
            "snipe_n": sn, "snipe_win_pct": round(sw, 1),
            "snipe_pertrade_usd": round(spt, 2),
            "snipe_total_usd": round(st, 2),
            "snipe_perday_usd": round(st/span_days, 2),
            "last_block": last_blk, "days_idle": round(idle_d, 1),
        })

    with open(OUT_CSV, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows_out[0].keys()))
        w.writeheader(); w.writerows(rows_out)

    # Verdict / classification
    # Genuine = real_attract ≥ 10% AND snipe_pertrade ≥ 0.5 AND snipe_win ≥ 35
    #          AND days_idle ≤ 21 AND n_recent ≥ 5
    genuine = [r for r in rows_out
               if r["real_attract_pct"] >= 10
               and r["snipe_pertrade_usd"] >= 0.5
               and r["snipe_win_pct"] >= 35
               and r["days_idle"] <= 21
               and r["n_recent_30d"] >= 5]
    genuine.sort(key=lambda r: -r["snipe_perday_usd"])

    md = ["# Track 12: Magnet-merge — 100 curated devs × real-attract × snipe profit (2026-05-21)\n"]
    md.append("Pipeline: take user's curated 100-dev list, compute real-KOL-attract")
    md.append(f"(KOL ∈ _kol_clean ∖ _spam_devs, ≥{MIN_KOL_BNB} BNB, first {ATTRACT_WINDOW_BLOCKS} blocks),")
    md.append(f"and +1-block snipe profitability over last {RECENT_DAYS} days local data.\n")
    md.append(f"## Genuine devs (real-attract ≥10% AND snipe $/trade ≥ \\$0.50 AND win ≥ 35% AND active ≤21d AND ≥5 recent tokens)\n")
    md.append(f"  qualifying: **{len(genuine)} devs**\n")
    md.append("| # | Dev | Toks 30d | Attract % | Snipe N | Win % | $/trade | $/day | Idle d |")
    md.append("|---|---|---|---|---|---|---|---|---|")
    for r in genuine:
        md.append(f"| {r['dev_id']} | `{r['dev']}` | {r['n_recent_30d']} | "
                  f"{r['real_attract_pct']:.1f}% | {r['snipe_n']} | "
                  f"{r['snipe_win_pct']:.1f}% | **${r['snipe_pertrade_usd']:+.2f}** | "
                  f"**${r['snipe_perday_usd']:+.2f}** | {r['days_idle']:.1f} |")
    # Portfolio
    nt = sum(r["snipe_n"] for r in genuine)
    pt = sum(r["snipe_pertrade_usd"]*r["snipe_n"] for r in genuine)/max(1,nt)
    pd_ = sum(r["snipe_perday_usd"] for r in genuine)
    md.append(f"\n**Portfolio of {len(genuine)} genuine devs:** {nt} trades, "
              f"$/trade-vw=${pt:+.2f}, **$/day total=${pd_:+.2f}** at 0.03 BNB\n")
    md.append(f"## All 100 curated devs — full ranking\n")
    md.append("| # | Dev | n_all | mig % | n 30d | attract % | snipe N | win % | $/trade | $/day | idle d |")
    md.append("|---|---|---|---|---|---|---|---|---|---|---|")
    rows_out.sort(key=lambda r: -r["snipe_perday_usd"])
    for r in rows_out:
        md.append(f"| {r['dev_id']} | `{r['dev'][:14]}…` | {r['n_all']} | "
                  f"{r['mig_pct']:.1f}% | {r['n_recent_30d']} | "
                  f"{r['real_attract_pct']:.1f}% | {r['snipe_n']} | "
                  f"{r['snipe_win_pct']:.1f}% | ${r['snipe_pertrade_usd']:+.2f} | "
                  f"${r['snipe_perday_usd']:+.2f} | {r['days_idle']:.1f} |")
    OUT_MD.write_text("\n".join(md))

    print(f"\nMD:  {OUT_MD}")
    print(f"CSV: {OUT_CSV}")
    print(f"\n=== {len(genuine)} GENUINE devs ===")
    for r in genuine:
        print(f"  #{r['dev_id']:>3}  {r['dev']}  toks30d={r['n_recent_30d']:>4} "
              f"attract={r['real_attract_pct']:>4.1f}%  snipe n={r['snipe_n']:>4} "
              f"win={r['snipe_win_pct']:>4.1f}% $/tr=${r['snipe_pertrade_usd']:+.2f} "
              f"$/day=${r['snipe_perday_usd']:+.2f}  idle={r['days_idle']:.0f}d")
    print(f"\nPortfolio: {nt} trades  $/trade=${pt:+.2f}  $/day=${pd_:+.2f}")


if __name__ == "__main__":
    main()
