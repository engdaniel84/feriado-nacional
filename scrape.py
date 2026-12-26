#!/usr/bin/env python3
"""Coleta preços de cerveja, carne e spirit e grava o arquivo deals.json.

Roda todo dia pelo GitHub Actions (.github/workflows/atualizar-precos.yml).
Também dá para rodar na mão:  python scrape.py
Para testar com outras páginas:  python scrape.py --sources minhas_fontes.json --out teste.json
"""
import argparse
import asyncio
import datetime
import json
import os
import re
import sys
import time
import unicodedata
import urllib.request
from zoneinfo import ZoneInfo

from playwright.async_api import async_playwright

CONCURRENCY = 3
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# ---------------------------------------------------------------- o que coletar

QUERIES = {
    "beer": ["lager", "stout", "ale", "ipa"],
    "meat": ["beef", "steak", "mince", "chicken", "pork", "bacon", "sausages", "lamb"],
    "spirit": ["whiskey", "vodka", "gin", "rum", "brandy", "tequila", "liqueur"],
}
SV = "https://shop.supervalu.ie/sm/delivery/rsid/5550/results?q={}"
DN = "https://www.dunnesstoresgrocery.com/sm/delivery/rsid/200/results?q={}"
TC = "https://www.tesco.ie/groceries/en-IE/search?query={}"
TESCO_SHELF = "https://www.tesco.ie/groceries/en-IE/shop/drinks/beer-and-cider/"


def default_sources():
    s = [{"type": "obriens"}]
    s.append({"store": "SuperValu", "cat": "beer",
              "url": "https://shop.supervalu.ie/sm/delivery/rsid/5550/beer-offers", "pages": 1})
    s.append({"store": "SuperValu", "cat": "spirit",
              "url": "https://shop.supervalu.ie/sm/delivery/rsid/5550/spirit-offers", "pages": 1})
    for cat, qs in QUERIES.items():
        for q in qs:
            s.append({"store": "SuperValu", "cat": cat, "url": SV.format(q), "pages": 1})
            s.append({"store": "Dunnes", "cat": cat, "url": DN.format(q), "pages": 1})
    for q in ("whisky", "irish whiskey"):
        s.append({"store": "SuperValu", "cat": "spirit", "url": SV.format(q), "pages": 1})
    s.append({"store": "Tesco", "cat": "beer", "url": TESCO_SHELF + "lager", "pages": 12})
    s.append({"store": "Tesco", "cat": "beer", "url": TESCO_SHELF + "craft-beer", "pages": 6})
    s.append({"store": "Tesco", "cat": "beer", "url": TESCO_SHELF + "all", "pages": 15})
    for cat, qs in QUERIES.items():
        if cat != "beer":
            for q in qs:
                s.append({"store": "Tesco", "cat": cat, "url": TC.format(q), "pages": 3})
    ALDI = "https://www.aldi.ie/products/"
    s.append({"store": "Aldi", "cat": "beer", "url": ALDI + "alcohol/beers-ciders/k/1588161416978080001", "pages": 10})
    s.append({"store": "Aldi", "cat": "spirit", "url": ALDI + "alcohol/spirits-liqueurs/k/1588161416978080002", "pages": 8})
    for slug, code in [("poultry", "004"), ("beef", "005"), ("lamb", "008"), ("pork-ham", "006"), ("bacon-sausages", "007")]:
        s.append({"store": "Aldi", "cat": "meat", "pages": 6,
                  "url": f"{ALDI}fresh-food/{slug}/k/1588161416978075{code}"})
    s.append({"store": "Carry Out", "cat": "beer",
              "url": "https://www.carryout.ie/c/beer-and-cider-offers/84", "pages": 3})
    return s


# ---------------------------------------------------------------- leitura do texto das páginas

SPIRIT_RE = re.compile(
    r"whiskey|whisky|vodka|\bgin\b|\brum\b|brandy|tequila|cognac|liqueur|bourbon|poitín|"
    r"jameson|jack daniel|smirnoff|gordon|baileys|jagermeister|jägermeister|captain morgan|bacardi|"
    r"tanqueray|absolut|glenfiddich|jim beam|powers|bushmills|teeling|tullamore|hendrick|malibu|"
    r"southern comfort",
    re.I,
)
NOT_BEER_RE = re.compile(
    r"ginger|tonic|\bcola\b|lemonade|juice|squash|\bwater\b|cider|bulmers|magners|strongbow|orchard thieves|kopparberg|rekorderlig",
    re.I,
)
JUNK_RE = re.compile(
    r"^(open product description|save\b|only\b|add\b|age restricted|was\b|view\b|out of stock|"
    r"sponsored|clubcard|offer|multibuy|buy\b|from\b|reviews?\b|write a review|alcohol can only|"
    r"this product|showing|sorted|basket|checkout|groceries|reserve|"
    r"\d+(\.\d+)?(\s*\(\d+\))?$|\+)",
    re.I,
)
SIZED_RE = re.compile(r"\d\s*(ml|cl|ltr|litre|l)\b|pack|\bx\s*\d", re.I)
PER_RE = re.compile(r"€\s?(\d+(?:\.\d+)?)\s*(?:/|per\s)\s*(l|ltr|litre|liter|kg|kilo|kilogram)\b", re.I)
EURO_RE = re.compile(r"€\s?(\d+(?:\.\d+)?)")
PRICE_RE = re.compile(r"^€\s?(\d+(?:\.\d+)?)(?:\s+was\s+€.*)?$")


def litres(title):
    """Volume total em litros, lido do título. Ex.: '12 Pack (33cl Bottles)' = 3,96 L."""
    t = title.lower().replace(",", ".")
    m = re.search(r"(\d+)\s*x\s*(\d+(?:\.\d+)?)\s*(cl|ml)", t)
    if m:
        return int(m[1]) * float(m[2]) / (100 if m[3] == "cl" else 1000)
    p = re.search(r"(\d+)\s*-?\s*(?:pack|pk)", t)
    n = int(p[1]) if p else 1
    v = re.search(r"(\d+(?:\.\d+)?)\s*(cl|ml)", t)
    if v:
        return n * float(v[1]) / (100 if v[2] == "cl" else 1000)
    lt = re.search(r"(?<![a-z0-9.])(\d+(?:\.\d+)?)\s*(?:l|ltr|litre|liter)s?\b", t)
    if lt:
        return n * float(lt[1])
    return None


def parse_shop_text(store, text, cat):
    """Lê o texto da página e acha nome, preço e preço por litro ou por quilo."""
    out, seen = [], set()
    name, price = None, None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        per = PER_RE.search(line)
        if per:
            amounts = [float(a) for a in EURO_RE.findall(line)]
            pl = float(per.group(1))
            p = amounts[0] if len(amounts) > 1 and amounts[0] != pl else price
            if name and p is not None and pl > 0:
                unit = "kg" if per.group(2).lower().startswith("k") else "L"
                ok = (
                    bool(SPIRIT_RE.search(name)) if cat == "spirit"
                    else not NOT_BEER_RE.search(name) if cat == "beer"
                    else True
                )
                if ok and (name, p) not in seen:
                    seen.add((name, p))
                    out.append({"store": store, "name": name, "price": p,
                                "qty": round(p / pl, 4), "per": pl, "image": None,
                                "cat": cat, "unit": unit})
            name, price = None, None
            continue
        pr = PRICE_RE.match(line)
        if pr:
            price = float(pr.group(1))
            continue
        if len(line) < 6 or "€" in line or JUNK_RE.search(line):
            continue
        if cat != "meat" and not SIZED_RE.search(line):
            continue
        name = re.sub(r"(?i)open product description", "", line).strip()
    return out


ALDI_RE = re.compile(r"\(\s*€\s?(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*(KG|G|L|LTR|ML|CL)\s*\)", re.I)
ALDI_TO_BASE = {"kg": ("kg", 1.0), "g": ("kg", 0.001), "l": ("L", 1.0), "ltr": ("L", 1.0), "ml": ("L", 0.001), "cl": ("L", 0.01)}


def _drop_repeat(words):
    """O Aldi repete o título no cartão ('Ginger NATURE'S PICK Ginger 125 g'): tira a repetição do começo."""
    low = [w.lower() for w in words]
    for k in range(min(5, len(words) - 1), 0, -1):
        for i in range(k, len(words) - k + 1):
            if low[i:i + k] == low[:k]:
                words = words[k:]
                low = low[k:]
                break
        else:
            continue
        break
    if len(words) > 1 and words[0].lower() == words[1].lower():   # 'IRISH Irish Beef Mince'
        words = words[1:]
    return words


def aldi_price(tail):
    """Preço atual logo depois de '(€x/1 L)': ignora o preço antigo ('was') e o depósito das latas/garrafas."""
    tail = re.split(r"\(", tail[:80])[0]
    found = []
    for m in re.finditer(r"(\+\s*)?€\s?(\d+(?:\.\d+)?)(\s*(?:deposit|was))?", tail, re.I):
        before = tail[max(0, m.start() - 8):m.start()].lower()
        if m.group(1) or "deposit" in (m.group(3) or "").lower() or "plus" in before:
            continue
        found.append((float(m.group(2)), "was" in before or "was" in (m.group(3) or "").lower()))
    now = [v for v, was in found if not was]
    if now:
        return now[0]
    return min((v for v, _ in found), default=None)


def _aldi_item(store, cat, seg, per_raw, n, unit, price, seen):
    seg = re.sub(r"(?i)€\s?\d+(?:\.\d+)?|\bplus\b|\bdeposit\b|\badd to (trolley|basket)\b|\bwas\b|\bsave\b|\bnew\b", " ", seg)
    name = " ".join(_drop_repeat(seg.split()[-14:])).strip(" ,-")
    if len(name) < 4 or per_raw <= 0 or n <= 0 or price <= 0:
        return None
    base, factor = ALDI_TO_BASE[unit]
    per = round(per_raw / (n * factor), 4)           # preço por litro ou por kg
    if base == "L" and cat == "beer" and NOT_BEER_RE.search(name):
        return None
    if (name, price) in seen:
        return None
    seen.add((name, price))
    return {"store": store, "name": name, "price": price, "qty": round(price / per, 4), "per": per,
            "image": None, "cat": cat, "unit": base}


def parse_aldi_cards(store, cards, cat):
    """cards = [{text, img}], um por produto, lidos da estrutura da página."""
    out, seen = [], set()
    for c in cards:
        flat = re.sub(r"\s+", " ", c.get("text", ""))
        m = ALDI_RE.search(flat)
        if not m:
            continue
        price = aldi_price(flat[m.end():])
        d = _aldi_item(store, cat, flat[:m.start()], float(m[1]), float(m[2]), m[3].lower(), price or 0, seen)
        if d:
            d["image"] = c.get("img") or None
            out.append(d)
    return out


def parse_aldi_text(store, text, cat):
    """Reserva: lê o texto corrido da página inteira quando os cartões não são achados."""
    flat = re.sub(r"\s+", " ", text)
    out, seen, pos = [], set(), 0
    for m in ALDI_RE.finditer(flat):
        price = aldi_price(flat[m.end():])
        d = _aldi_item(store, cat, flat[pos:m.start()], float(m[1]), float(m[2]), m[3].lower(), price or 0, seen)
        pos = m.end()
        if d:
            out.append(d)
    return out


# Aldi: um cartão por produto = o maior bloco que ainda tem um só '(€x/1 L)'.
ALDI_CARDS_JS = """() => {
  const re = /\\(\\s*€\\s*[\\d.]+\\s*\\/\\s*[\\d.]+\\s*(KG|G|L|LTR|ML|CL)\\s*\\)/i;
  const count = (t) => (t.match(/\\(\\s*€/g) || []).length;
  const cards = [], seen = new Set();
  for (const el of document.querySelectorAll('body *')) {
    const t = el.innerText || '';
    if (!re.test(t) || count(t) !== 1) continue;
    let card = el;
    for (let d = 0; d < 8 && card.parentElement; d++) {
      const pt = card.parentElement.innerText || '';
      if (count(pt) !== 1) break;
      card = card.parentElement;
    }
    if (seen.has(card)) continue;
    seen.add(card);
    const im = card.querySelector('img');
    const src = im ? (im.currentSrc || im.src || im.getAttribute('data-src') || '') : '';
    cards.push({text: card.innerText || '', img: src.indexOf('http') === 0 ? src : ''});
  }
  return cards;
}"""

# Para cada nome, acha a primeira foto no mesmo cartão da página.
IMG_JS = """(names) => {
  const out = {}; const leaves = [];
  for (const e of document.body.getElementsByTagName('*')) {
    if (e.children.length === 0) {
      const t = (e.textContent || '').replace(/\\s+/g, ' ').trim().toLowerCase();
      if (t.length > 5) leaves.push([t, e]);
    }
  }
  for (const n of names) {
    const k = n.replace(/\\s+/g, ' ').trim().toLowerCase();
    for (const [t, el] of leaves) {
      if (t === k || t.indexOf(k) === 0 || (k.indexOf(t) === 0 && t.length >= k.length * 0.8)) {
        let a = el;
        for (let d = 0; d < 8 && a && !out[n]; d++) {
          for (const im of a.querySelectorAll('img')) {
            const s = im.currentSrc || im.src || im.getAttribute('data-src') || '';
            if (s.indexOf('http') === 0) { out[n] = s; break; }
          }
          a = a.parentElement;
        }
        if (out[n]) break;
      }
    }
  }
  return out;
}"""

# ---------------------------------------------------------------- O'Briens (dados organizados)

OB_BASE = "https://www.obrienswine.ie/collections/{}.oembed?page={}"
OB_COLLECTIONS = [("beer-4-packs", "beer"), ("beer-6-packs", "beer"), ("beer-8-packs", "beer"),
                  ("beer-12-packs", "beer"), ("offers", "spirit")]


def obriens():
    items, seen, last_err = [], set(), None
    for col, cat in OB_COLLECTIONS:
        for page in range(1, 11):
            try:
                req = urllib.request.Request(OB_BASE.format(col, page), headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=30) as r:
                    data = json.load(r)
            except Exception as e:  # noqa: BLE001
                last_err = e
                break
            new = [p for p in data.get("products", []) if p["product_id"] not in seen]
            if not new:
                break
            for p in new:
                seen.add(p["product_id"])
                offer = p["offers"][0]
                if not offer.get("in_stock"):
                    continue
                title = p["title"]
                if cat == "spirit" and not SPIRIT_RE.search(title):
                    continue
                vol = litres(title)
                price = offer["price"]
                img = p.get("thumbnail_url") or None
                if img and img.startswith("//"):
                    img = "https:" + img
                items.append({"store": "O'Briens", "name": title, "price": price,
                              "qty": vol, "per": round(price / vol, 4) if vol else None,
                              "image": img, "cat": cat, "unit": "L"})
            time.sleep(1)
    return items, (str(last_err) if last_err and not items else "")


# ---------------------------------------------------------------- páginas com JavaScript

def page_url(url, n):
    if n == 1:
        return url
    return url + ("&" if "?" in url else "?") + f"page={n}"


async def scroll_until_stable(page, max_rounds=25):
    last, same = -1, 0
    for _ in range(max_rounds):
        h = await page.evaluate("document.body.scrollHeight")
        await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        await page.wait_for_timeout(1200)
        same = same + 1 if h == last else 0
        last = h
        if same >= 3:
            break


async def scrape_source(ctx, src, sem):
    label = f"{src['store']} · {src['cat']} ({src['url'].split('=')[-1].split('/')[-1]})"
    items, seen, error = [], set(), ""
    last_text = ""
    async with sem:
        page = await ctx.new_page()
        try:
            for n in range(1, src.get("pages", 1) + 1):
                url = page_url(src["url"], n)
                for attempt in (1, 2):
                    try:
                        resp = await page.goto(url, wait_until="domcontentloaded", timeout=45000)
                        if resp is not None and resp.status >= 400:
                            raise RuntimeError(f"HTTP {resp.status}")
                        break
                    except Exception:  # noqa: BLE001
                        if attempt == 2:
                            raise
                        await page.wait_for_timeout(3000)
                await page.wait_for_timeout(3000)
                await scroll_until_stable(page, 25 if src.get("pages", 1) == 1 else 6)
                text = await page.evaluate("document.body.innerText")
                last_text = text
                if src["store"] == "Aldi":
                    cards = await page.evaluate(ALDI_CARDS_JS)
                    found = parse_aldi_cards(src["store"], cards, src["cat"]) or parse_aldi_text(src["store"], text, src["cat"])
                    imgs = {}
                else:
                    found = parse_shop_text(src["store"], text, src["cat"])
                    imgs = await page.evaluate(IMG_JS, [d["name"] for d in found]) if found else {}
                gained = 0
                for d in found:
                    d["image"] = imgs.get(d["name"]) or d.get("image") or None
                    key = (d["name"], d["price"])
                    if key not in seen:
                        seen.add(key)
                        items.append(d)
                        gained += 1
                m = re.search(r"Showing\s+\d+\s+to\s+(\d+)\s+of\s+(\d+)", text)
                last = bool(m) and int(m.group(1)) >= int(m.group(2))
                if gained == 0 or last:
                    break
        except Exception as e:  # noqa: BLE001
            error = f"{type(e).__name__}: {str(e)[:120]}"
        finally:
            await page.close()
    if not items and not error:
        error = "nenhuma oferta lida"
        flat = re.sub(r"\s+", " ", last_text)   # mostra um trecho da página para eu ver o formato
        i = flat.find("€")
        a = max(0, i - 120) if i >= 0 else 0
        error += f": «{flat[a:a + 260]}»" if flat else ": página vazia"
    for d in items:
        d["src"] = label
    return label, src, items, error


# ---------------------------------------------------------------- agrupar produtos iguais

# Palavras que não mudam o produto e variam de loja para loja.
STOP = {
    "lager", "beer", "can", "cans", "bottle", "bottles", "btl", "nrb", "pack", "pk", "x", "ml", "cl",
    "l", "ltr", "litre", "litres", "liter", "premium", "the", "of", "and", "with", "multipack", "vol",
    "abv", "stout",
}
STORE_WORDS = {"tesco", "dunnes", "stores", "supervalu"}   # só a marca da loja; "finest", "signature" etc. ficam
VOL_UNITS = {"cl": 10, "ml": 1, "l": 1000, "ltr": 1000, "litre": 1000, "litres": 1000, "liter": 1000}
UNIT_RE = r"(cl|ml|ltr|litres?|liter|l)"


def parse_size(name):
    """Tamanho do produto: ('v', quantidade, ml) para bebida ou ('w', quantidade, gramas) para carne."""
    t = name.lower().replace(",", ".")
    m = re.search(r"(\d+)\s*x\s*(\d+(?:\.\d+)?)\s*" + UNIT_RE + r"\b", t)
    if m:
        return ("v", int(m[1]), float(m[2]) * VOL_UNITS[m[3]])
    m = re.search(r"(\d+)\s*x\s*(\d+(?:\.\d+)?)\s*(kg|g)\b", t)
    if m:
        return ("w", int(m[1]), float(m[2]) * (1000 if m[3] == "kg" else 1))
    m = re.search(r"(\d+(?:\.\d+)?)\s*" + UNIT_RE + r"\s*x\s*(\d+)\b", t)   # "568ml x 6"
    if m:
        return ("v", int(m[3]), float(m[1]) * VOL_UNITS[m[2]])
    p = re.search(r"(\d+)\s*-?\s*(?:pack|pk)\b", t)
    n = int(p[1]) if p else 1
    v = re.search(r"(\d+(?:\.\d+)?)\s*" + UNIT_RE + r"\b", t)
    if v:
        return ("v", n, float(v[1]) * VOL_UNITS[v[2]])
    w = re.search(r"(\d+(?:\.\d+)?)\s*(kg|g)\b", t)
    if w:
        return ("w", n, float(w[1]) * (1000 if w[2] == "kg" else 1))
    return None


def pack_label(size):
    if not size:
        return ""
    kind, n, amount = size
    if kind == "v":
        one = f"{amount / 1000:g} L" if amount >= 1000 else f"{amount:g} ml"
    else:
        one = f"{amount / 1000:g} kg" if amount >= 1000 else f"{amount:g} g"
    return f"{n} x {one}" if n > 1 else one


def name_key(name, cat):
    """Marca e tipo do produto, sem tamanho, embalagem nem palavras de enfeite."""
    t = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower().replace(",", ".")
    if cat != "meat":   # em carne, "5% fat" e "20% fat" são produtos diferentes
        t = re.sub(r"\d+(\.\d+)?\s*%(\s*vol)?", " ", t)
    t = re.sub(r"\bn\.?i\.?\s*can\b", " ", t)
    t = re.sub(r"\d+\s*x\s*\d+(\.\d+)?\s*" + UNIT_RE + r"\b", " ", t)
    t = re.sub(r"\d+(\.\d+)?\s*" + UNIT_RE + r"\s*x\s*\d+\b", " ", t)
    t = re.sub(r"\d+\s*x\s*\d+(\.\d+)?\s*(kg|g)\b", " ", t)
    t = re.sub(r"\d+(\.\d+)?\s*(" + UNIT_RE[1:-1] + r"|kg|g)\b", " ", t)
    t = re.sub(r"\d+\s*-?\s*(pack|pk)\b", " ", t)
    return " ".join(w for w in re.findall(r"[a-z0-9]+", t) if w not in STOP and w not in STORE_WORDS)


def group_items(items):
    """Junta o mesmo produto de lojas diferentes. Cada grupo lista as lojas do mais barato ao mais caro."""
    groups = {}
    for d in items:
        size = parse_size(d["name"])
        sk = f"{size[0]}{size[1]}x{size[2]:g}" if size else "?"
        nk = name_key(d["name"], d["cat"])
        key = f'{d["cat"]}|{nk}|{sk}'
        if not nk or sk == "?":
            key += f'|{d["store"]}|{d["name"]}'   # sem dados para comparar com segurança: fica sozinho
        g = groups.setdefault(key, {"key": key, "cat": d["cat"], "unit": d["unit"],
                                    "pack": pack_label(size), "offers": []})
        g["offers"].append({"store": d["store"], "price": d["price"], "per": d.get("per"),
                            "qty": d.get("qty"), "name": d["name"], "stale": bool(d.get("stale")),
                            "image": d.get("image")})
    out = []
    for g in groups.values():
        offers = sorted(g["offers"], key=lambda o: (o["price"], o["store"]))
        seen, uniq = set(), []
        for o in offers:          # uma oferta por loja: a mais barata
            if o["store"] not in seen:
                seen.add(o["store"])
                uniq.append(o)
        g["title"] = uniq[0]["name"]
        g["image"] = next((o["image"] for o in uniq if o["image"]), None)
        for o in uniq:
            o.pop("image", None)
        g["offers"] = uniq
        out.append(g)
    out.sort(key=lambda g: (g["cat"], min((o["per"] for o in g["offers"] if o["per"]), default=1e9), g["title"]))
    return out


# ---------------------------------------------------------------- principal

async def run(sources):
    sem = asyncio.Semaphore(CONCURRENCY)
    web = [s for s in sources if s.get("type") != "obriens"]
    results = []
    ob_task = None
    if any(s.get("type") == "obriens" for s in sources):
        ob_task = asyncio.create_task(asyncio.to_thread(obriens))
    if web:
        async with async_playwright() as p:
            browser = await p.chromium.launch()
            ctx = await browser.new_context(
                user_agent=UA, locale="en-IE", timezone_id="Europe/Dublin",
                viewport={"width": 1280, "height": 1800},
            )
            await ctx.route(
                "**/*",
                lambda route: route.abort()
                if route.request.resource_type in ("image", "font", "media")
                else route.continue_(),
            )
            tasks = [scrape_source(ctx, s, sem) for s in web]
            for coro in asyncio.as_completed(tasks):
                label, src, items, error = await coro
                print(f"{label}: {len(items)} ofertas {('- ' + error) if error else ''}", flush=True)
                results.append((label, src, items, error))
            await browser.close()
    if ob_task:
        items, error = await ob_task
        for d in items:
            d["src"] = "O'Briens"
        print(f"O'Briens: {len(items)} ofertas {('- ' + error) if error else ''}", flush=True)
        results.append(("O'Briens", {"store": "O'Briens", "cat": "mixed"}, items, error))
    return results


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sources", help="arquivo JSON com a lista de fontes (para testes)")
    ap.add_argument("--out", default="deals.json")
    args = ap.parse_args()
    sources = json.load(open(args.sources, encoding="utf-8")) if args.sources else default_sources()

    results = asyncio.run(run(sources))

    previous = []
    if os.path.exists(args.out):
        try:
            previous = json.load(open(args.out, encoding="utf-8")).get("items", [])
        except Exception:  # noqa: BLE001
            previous = []

    items, seen, info = [], set(), []
    for label, src, got, error in results:
        stale = False
        if not got:
            got = [dict(d, stale=True) for d in previous if d.get("src") == label]
            stale = bool(got)
        for d in got:
            key = (d["store"], d["name"], d["price"])
            if key in seen:
                continue
            seen.add(key)
            d.setdefault("stale", False)
            items.append(d)
        info.append({"label": label, "store": src["store"], "cat": src["cat"], "count": len(got),
                     "error": error, "stale": stale})

    if not items:
        print("Nenhuma oferta coletada: o arquivo anterior foi mantido.", file=sys.stderr)
        sys.exit(1)

    now = datetime.datetime.now(ZoneInfo("Europe/Dublin"))
    out = {
        "generated": now.isoformat(timespec="seconds"),
        "generated_label": now.strftime("%d/%m %H:%M"),
        "items": items,
        "groups": group_items(items),
        "sources": sorted(info, key=lambda s: s["label"]),
    }
    tmp = args.out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, args.out)
    old = sum(1 for s in info if s["stale"])
    bad = sum(1 for s in info if s["error"] and not s["count"])
    print(f"\n{len(items)} ofertas de {len(info)} fontes gravadas em {args.out} "
          f"({old} com dados antigos, {bad} sem nenhum dado)")


if __name__ == "__main__":
    main()
