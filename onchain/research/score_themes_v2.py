"""
score_themes_v2.py — comprehensive BNB-chain meme theme analysis.

Extends v1 theme scoring with:
  - Specific BNB-chain narratives (CZ "freedom of money", Heiyi "Binance is life")
  - Chinese aliases for every theme
  - Korean / Japanese / Russian / political subthemes
  - Crypto-native narratives (BUIDL, gm, degen, etc.)
  - Animal/character variants
  - Tech-billionaire variants
  - Recent-event triggers (DeepSeek, Squid Game, Olympic, etc.)

For each theme, compute on the 556k named tokens:
  - n_tokens with the theme
  - KOL attract rate (% with any priority KOL in first 10 blocks)
  - migration rate
  - sample tokens
"""
import json, re, sys, csv
from collections import Counter, defaultdict
from pathlib import Path
sys.path.insert(0, "/home/kyi/LuminaV2/onchain/launchpad-snipe/tools")
from db import get_client

ROOT = Path("/home/kyi/LuminaV2/onchain/research")

# ─────────────────────────────────────────────────────────────────────────────
# THEME DICTIONARY — multi-alias, English + Chinese where relevant
# Compile to (theme_name, list of regexes) pairs
# ─────────────────────────────────────────────────────────────────────────────
THEMES_RAW = {
    # ── BNB CHAIN SPECIFIC NARRATIVES ─────────────────────────
    "cz_freedom_of_money":  [r"freedom\s*of\s*money", r"财富自由", r"金融自由", r"money\s*freedom"],
    "cz_general":           [r"\bcz\b", r"changpeng", r"赵长鹏", r"赵长平", r"changpeng zhao"],
    "cz_4":                 [r"4444", r"四四四"],   # CZ's lucky number, ends with 4
    "cz_buidl":             [r"\bbuidl\b", r"build\s*on\s*bnb"],
    "cz_ignore_fud":        [r"ignore\s*(the\s*)?fud", r"ignore\s*fud"],
    "heiyi_life":           [r"binance\s*is\s*life", r"币安(就|是|即)\s*生命", r"币安是生命"],
    "heiyi_general":        [r"\bheyi\b", r"\bhe\s*yi\b", r"何一", r"\bheiyi\b"],
    "yzi_labs":             [r"yzi\s*labs", r"\byzi\b"],   # CZ's family office
    "binance":              [r"binance", r"币安", r"\bbnb\b", r"bsc\s*chain", r"build\s*and\s*build"],
    "bnb_season":           [r"bnb\s*season", r"bsc\s*spring", r"bnb\s*chain", r"bsc\s*memecoin"],

    # ── POLITICAL / GEOPOLITICAL ──────────────────────────────
    "trump":                [r"trump", r"特朗普", r"\bdonald\b"],
    "xi_jinping":           [r"xi\s*jinping", r"习近平", r"jinping"],
    "china_general":        [r"china", r"chinese", r"中国", r"中華", r"中华"],
    "taiwan":               [r"taiwan", r"台湾", r"台灣"],
    "tiktok":               [r"tiktok", r"抖音"],
    "tiktok_ban":           [r"tiktok\s*ban", r"banned\s*in\s*us"],
    "russia":               [r"russia", r"\bputin\b", r"普京", r"俄罗斯"],
    "ukraine":              [r"ukraine", r"乌克兰", r"zelensk"],
    "korea":                [r"\bkorea\b", r"\bkorean\b", r"韩国", r"\bkim\b"],
    "japan":                [r"\bjapan\b", r"\bjapanese\b", r"日本", r"nippon"],
    "india":                [r"\bindia\b", r"indian", r"印度", r"modi"],
    "europe":               [r"europe", r"european", r"euro\b"],

    # ── PERSONALITIES / TECH ──────────────────────────────────
    "elon_musk":            [r"elon", r"musk", r"spacex", r"tesla", r"\bx\b\s*\bcorp\b"],
    "sam_altman":           [r"sam\s*altman", r"openai", r"\bgpt\b"],
    "vitalik":              [r"vitalik", r"\bvit\b\s*buterin"],
    "sbf":                  [r"\bsbf\b", r"sam\s*bankman", r"\bftx\b"],
    "powell":               [r"\bpowell\b", r"\bfed\b", r"federal\s*reserve"],
    "biden_harris":         [r"\bbiden\b", r"harris", r"jill\s*biden"],
    "bezos":                [r"bezos", r"\bamazon\b"],
    "zuck":                 [r"\bzuck\b", r"zuckerberg", r"\bmeta\b"],

    # ── CRYPTO BRANDS / MEMES ─────────────────────────────────
    "pepe":                 [r"\bpepe\b"],
    "wojak":                [r"wojak"],
    "chad_sigma":           [r"\bchad\b", r"\bsigma\b", r"\balpha\b\s*male"],
    "doge_general":         [r"\bdoge\b", r"dogecoin"],
    "shiba":                [r"\bshib", r"shiba\s*inu"],
    "floki":                [r"\bfloki\b"],
    "bonk_wif":             [r"\bbonk\b", r"\bwif\b", r"dogwifhat"],
    "memecoin_generic":     [r"meme", r"\bcoin\b", r"\binu\b", r"token"],
    "bitcoin":              [r"bitcoin", r"\bbtc\b", r"satoshi"],
    "ethereum":             [r"ethereum", r"\beth\b", r"\bvitalik\b"],
    "rug_scam":             [r"\brug\b", r"\bscam\b", r"ponzi"],
    "wagmi_gm":             [r"wagmi", r"\bgm\b", r"\bngmi\b", r"\bdegen\b"],

    # ── ANIMAL THEMES ─────────────────────────────────────────
    "frog":                 [r"\bfrog\b", r"toad", r"青蛙", r"蛤蟆"],
    "cat":                  [r"\bcat\b", r"kitten", r"\bkitty\b", r"猫", r"喵"],
    "dog_general":          [r"\bdog\b", r"\bpuppy\b", r"\bwoof\b", r"狗", r"狗狗"],
    "monkey_ape":           [r"\bape\b", r"monkey", r"chimp", r"猴", r"猩猩"],
    "panda":                [r"panda", r"熊猫"],
    "dragon":               [r"dragon", r"\bdrak\b", r"龙", r"龍"],
    "tiger":                [r"\btiger\b", r"老虎"],
    "rabbit":               [r"rabbit", r"\bbunny\b", r"兔"],
    "capybara":             [r"capybara", r"水豚"],
    "hippo":                [r"hippo"],
    "sloth":                [r"\bsloth\b"],
    "fish":                 [r"\bfish\b", r"鱼"],
    "bear":                 [r"\bbear\b", r"熊"],
    "elephant":             [r"elephant", r"大象"],
    "owl":                  [r"\bowl\b", r"猫头鹰"],
    "horse":                [r"\bhorse\b", r"\bpony\b", r"马"],

    # ── ANIME / POP CULTURE ───────────────────────────────────
    "anime_general":        [r"anime", r"動漫", r"动漫"],
    "naruto":               [r"naruto", r"sasuke", r"sakura"],
    "dragonball":           [r"dragon\s*ball", r"goku", r"vegeta", r"七龙珠"],
    "onepiece":             [r"one\s*piece", r"\bluffy\b", r"\bzoro\b", r"海贼"],
    "pokemon":              [r"pokemon", r"pikachu", r"charizard"],
    "ghibli":               [r"ghibli", r"totoro", r"chihiro"],
    "kpop":                 [r"\bbts\b", r"blackpink", r"kpop", r"\bk[\s-]*pop\b"],
    "kdrama_squid":         [r"squid\s*game", r"鱿鱼游戏", r"魷魚遊戲"],

    # ── CHINESE INTERNET / CULTURE ───────────────────────────
    "douyin_china":         [r"douyin", r"抖音", r"小红书", r"微信"],
    "dragon_lucky":         [r"福", r"lucky", r"财神", r"财富", r"红包"],
    "chinese_zodiac":       [r"zodiac", r"生肖", r"鼠", r"牛", r"虎", r"龙", r"蛇"],
    "kungfu_wuxia":         [r"kungfu", r"kung\s*fu", r"功夫", r"武侠", r"江湖"],
    "weibo":                [r"weibo", r"微博"],
    "moutai":               [r"moutai", r"茅台"],

    # ── EVENTS / TRENDS ───────────────────────────────────────
    "deepseek":             [r"deepseek", r"deep\s*seek"],
    "olympic":              [r"olympic", r"奥运", r"奥林匹克"],
    "world_cup":            [r"world\s*cup", r"世界杯"],
    "election":             [r"election", r"president", r"vote"],
    "ufo_alien":            [r"\bufo\b", r"alien", r"外星", r"\buap\b"],
    "spacex_mars":          [r"spacex", r"\bmars\b", r"火星"],
    "asteroid_meteor":      [r"asteroid", r"meteor", r"小行星", r"陨石"],

    # ── ABSTRACT / VIBE ───────────────────────────────────────
    "love_heart":           [r"\blove\b", r"\bheart\b", r"\bvalentine\b", r"爱"],
    "money_wealth":         [r"\bmoney\b", r"\bwealth\b", r"\brich\b", r"钱", r"富"],
    "world_peace":          [r"world\s*peace", r"\bpeace\b", r"和平"],
    "savior_god":           [r"\bgod\b", r"\bjesus\b", r"savior", r"messiah", r"上帝", r"耶稣"],
    "satan_devil":          [r"\bsatan\b", r"\bdevil\b", r"hell", r"恶魔"],
    "ai_buzz":              [r"\bai\b", r"artificial\s*intel", r"openai", r"claude", r"gemini", r"\bagi\b"],
    "robot":                [r"robot", r"machine", r"机器人"],
    "music_song":           [r"\bmusic\b", r"\bsong\b", r"音乐"],
    "art_paint":            [r"\bart\b", r"paint", r"\bartist\b"],
    "food":                 [r"\bfood\b", r"\bpizza\b", r"\bsushi\b", r"food", r"美食"],
    "alcohol":              [r"\bbeer\b", r"\bwine\b", r"vodka", r"whisky", r"啤酒"],
    "drug":                 [r"\bweed\b", r"\bcoke\b", r"\bdrug\b", r"smoke"],

    # ── EXPLICIT / EDGY ───────────────────────────────────────
    "edgy_explicit":        [r"\bf[u\*]ck\b", r"\bsex\b", r"\bporn\b", r"naked", r"\bass\b", r"\bdick\b"],
    "racism_edgy":          [r"\bnigg\w*", r"\bjew\b", r"\bhitler\b"],
}

def compile_themes():
    out = {}
    for theme, patterns in THEMES_RAW.items():
        out[theme] = [re.compile(p, re.IGNORECASE | re.UNICODE) for p in patterns]
    return out


def main():
    c = get_client()
    c.command("SET max_memory_usage=15000000000")
    print("Pulling named tokens with KOL/migration features…")
    rows = c.query("""
      SELECT tm.name, tm.symbol, f.curated_kols_b10, f.is_mig
      FROM lumina.token_metadata tm
      INNER JOIN lumina.features_mig f ON tm.token_addr = f.token_addr
      WHERE tm.name != ''
    """).result_rows
    n_total = len(rows)
    n_kol_total = sum(1 for r in rows if int(r[2] or 0) >= 1)
    n_mig_total = sum(1 for r in rows if int(r[3] or 0) == 1)
    print(f"  {n_total:,} named tokens")
    print(f"  baseline KOL hit rate: {100*n_kol_total/n_total:.2f}%")
    print(f"  baseline migration:    {100*n_mig_total/n_total:.2f}%")
    print()

    themes = compile_themes()
    stats = {}
    examples = defaultdict(list)
    for theme, regexes in themes.items():
        n_match = 0
        n_kol = 0
        n_mig = 0
        for r in rows:
            full = (r[0] or "") + " " + (r[1] or "")
            if any(rgx.search(full) for rgx in regexes):
                n_match += 1
                if int(r[2] or 0) >= 1: n_kol += 1
                if int(r[3] or 0) == 1: n_mig += 1
                if len(examples[theme]) < 3:
                    examples[theme].append((r[0] or "")[:35])
        stats[theme] = {"n": n_match, "n_kol": n_kol, "n_mig": n_mig}

    # Compute lift over baseline + significance
    base_kol = n_kol_total / n_total
    base_mig = n_mig_total / n_total

    out_rows = []
    for theme, s in stats.items():
        n = s["n"]
        if n == 0: continue
        kol_rate = s["n_kol"] / n
        mig_rate = s["n_mig"] / n
        kol_lift_pp = (kol_rate - base_kol) * 100
        mig_lift_pp = (mig_rate - base_mig) * 100
        out_rows.append({
            "theme": theme,
            "n_tokens": n,
            "kol_hit_pct": round(100 * kol_rate, 2),
            "kol_lift_pp": round(kol_lift_pp, 2),
            "mig_pct": round(100 * mig_rate, 2),
            "mig_lift_pp": round(mig_lift_pp, 2),
            "examples": " | ".join(examples[theme]),
        })

    # Sort by KOL lift
    out_rows.sort(key=lambda x: -x["kol_lift_pp"])
    print(f"{'theme':<25} {'n':>7} {'KOL%':>7} {'lift_pp':>9} {'MIG%':>6} {'lift_pp':>8}")
    print("-" * 110)
    for r in out_rows:
        print(f"{r['theme']:<25} {r['n_tokens']:>7,} "
              f"{r['kol_hit_pct']:>6.1f}% {r['kol_lift_pp']:>+8.2f} "
              f"{r['mig_pct']:>5.2f}% {r['mig_lift_pp']:>+7.2f}")

    # Save CSV
    out_csv = ROOT / "2026-05-01_themes_v2.csv"
    fields = list(out_rows[0].keys())
    with open(out_csv, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(out_rows)
    print(f"\nWrote {out_csv}")
    print(f"Baseline: KOL_hit={100*base_kol:.2f}%  Mig={100*base_mig:.2f}%")


if __name__ == "__main__":
    main()
