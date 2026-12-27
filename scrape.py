#!/usr/bin/env python3
"""Bank Holiday price collector: beer, meat and spirits in Ireland, saved to deals.json.

Runs every day on GitHub Actions (.github/workflows/atualizar-precos.yml).
By hand:                 python scrape.py
With other pages (test): python scrape.py --sources my_sources.json --out test.json
"""
import argparse
import asyncio
import base64
import datetime
import json
import os
import re
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

from playwright.async_api import async_playwright

CONCURRENCY = 3
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# ---------------------------------------------------------------- what to collect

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
    sv = "https://shop.supervalu.ie/sm/delivery/rsid/5550/"
    s.append({"store": "SuperValu", "cat": "beer", "name": "beer offers", "url": sv + "beer-offers", "pages": 1})
    s.append({"store": "SuperValu", "cat": "spirit", "name": "spirit offers", "url": sv + "spirit-offers", "pages": 1})
    for cat, qs in QUERIES.items():
        for q in qs:
            s.append({"store": "SuperValu", "cat": cat, "name": q, "url": SV.format(q), "pages": 4})
            s.append({"store": "Dunnes", "cat": cat, "name": q, "url": DN.format(q), "pages": 1})
    s.append({"store": "SuperValu", "cat": "spirit", "name": "whisky", "url": SV.format("whisky"), "pages": 4})
    for shelf, pages in (("lager", 12), ("craft-beer", 6), ("all", 15)):
        s.append({"store": "Tesco", "cat": "beer", "name": shelf, "url": TESCO_SHELF + shelf, "pages": pages})
    for cat, qs in QUERIES.items():
        if cat != "beer":
            for q in qs:
                s.append({"store": "Tesco", "cat": cat, "name": q, "url": TC.format(q), "pages": 3})
    aldi = "https://www.aldi.ie/products/"
    s.append({"store": "Aldi", "cat": "beer", "name": "beers & ciders", "pages": 10,
              "url": aldi + "alcohol/beers-ciders/k/1588161416978080001"})
    s.append({"store": "Aldi", "cat": "spirit", "name": "spirits & liqueurs", "pages": 8,
              "url": aldi + "alcohol/spirits-liqueurs/k/1588161416978080002"})
    for slug, code in [("poultry", "004"), ("beef", "005"), ("lamb", "008"), ("pork-ham", "006"), ("bacon-sausages", "007")]:
        s.append({"store": "Aldi", "cat": "meat", "name": slug, "pages": 6,
                  "url": f"{aldi}fresh-food/{slug}/k/1588161416978075{code}"})
    s.append({"store": "Carry Out", "cat": "beer", "name": "beer & cider offers", "pages": 4,
              "url": "https://www.carryout.ie/c/beer-and-cider-offers/84/perpage_240"})
    s.append({"store": "Carry Out", "cat": "spirit", "name": "all offers", "pages": 4,
              "url": "https://www.carryout.ie/c/offers/9/perpage_240"})
    return s


# ---------------------------------------------------------------- reading the pages

SPIRIT_RE = re.compile(
    r"whiskey|whisky|vodka|\bgin\b|\brum\b|brandy|tequila|cognac|liqueur|bourbon|poitín|"
    r"jameson|jack daniel|smirnoff|gordon|baileys|jagermeister|jägermeister|captain morgan|bacardi|"
    r"tanqueray|absolut|glenfiddich|jim beam|powers|bushmills|teeling|tullamore|hendrick|malibu|"
    r"southern comfort",
    re.I,
)
NOT_SPIRIT_RE = re.compile(
    r"marmalade|\bcake|sauce|(brandy|rum|whipped|fresh) cream|\bbutter\b(?!.*(whiskey|liqueur))|pudding|rasher|seasoning|mince pie|"
    r"chocolates|truffle|\bwine\b|glaze",
    re.I,
)
NOT_MEAT_RE = re.compile(
    r"(steak|meat|chicken|fajita) seasoning|\bpies?\b|fray bentos|gravy (mix|granules)|stock (cube|pot)|\bsoup|crisps|noodle|"
    r"\b(dog|cat|puppy|kitten) (food|treat)|pedigree|whiskas|felix|lasagne|pizza|sandwich|\bwrap\b|mealmaker|"
    r"bisto|oxo|knorr|vegan|vegetarian|plant.based|meat.free|quorn|linda mccartney|fries|potato",
    re.I,
)
# Alcohol-free beer and ready-mixed cans stay in the list, but never win "best price".
FREE_RE = re.compile(r"(?<![\d.])0([.,]0)?\s*%|\b0\.0\b|alcohol.free|non.alcoholic|\bzero\b|\bcero\b|\baf\b", re.I)
MIXED_RE = re.compile(
    r"tonic|\bcans?\b|\bcola\b|lemonade|soda|spritz|cocktail|pre.?mix|ginger ale|\bice\b|breezer|\bcrush\b|\bwkd\b|\bvk\b|"
    r"buzzball|vodka mix|mojito|daiquiri|margarita|martini|paloma|cosmopolitan|freeze|mixed fruit",
    re.I,
)
NOT_BEER_RE = re.compile(
    r"ginger|tonic|\bcola\b|lemonade|juice|squash|\bwater\b|cider|bulmers|magners|strongbow|orchard thieves|kopparberg|rekorderlig",
    re.I,
)
JUNK_RE = re.compile(
    r"^(open product description|real rewards|rewards price|save\b|only\b|add\b|age restricted|was\b|view\b|out of stock|"
    r"sponsored|clubcard|offer|multibuy|buy\b|from\b|reviews?\b|write a review|alcohol can only|"
    r"this product|showing|sorted|basket|checkout|groceries|reserve|"
    r"\d+(\.\d+)?(\s*\(\d+\))?$|\+)",
    re.I,
)
SIZED_RE = re.compile(r"\d\s*(ml|cl|ltr|litre|l)\b|pack|\bx\s*\d", re.I)
# "€4.38/l", "€12.81/kg", "€30.00/70cl" (70 cl is how the shops quote spirits)
PER_RE = re.compile(
    r"€\s?(\d+(?:\.\d+)?)\s*(?:/|per\s)\s*(\d+(?:\.\d+)?)?\s*(litre|liter|ltr|l|kilogram|kilo|kg|g|cl|ml)\b", re.I)
BASE = {"l": ("L", 1), "ltr": ("L", 1), "litre": ("L", 1), "liter": ("L", 1), "cl": ("L", 0.01), "ml": ("L", 0.001),
        "kg": ("kg", 1), "kilo": ("kg", 1), "kilogram": ("kg", 1), "g": ("kg", 0.001)}


def per_unit(m):
    """Match of PER_RE -> (price per litre or kilo, "L" or "kg")."""
    unit, factor = BASE[m.group(3).lower()]
    return round(float(m.group(1)) / (float(m.group(2) or 1) * factor), 4), unit


def wanted(name, cat, unit):
    """Drops what the shops' own search mixes in (marmalade under whiskey, pies under steak...)."""
    if cat == "meat":
        return unit == "kg" and not NOT_MEAT_RE.search(name)
    if unit != "L":
        return False
    if cat == "spirit":
        return bool(SPIRIT_RE.search(name)) and not NOT_SPIRIT_RE.search(name)
    return not NOT_BEER_RE.search(name)


EURO_RE = re.compile(r"€\s?(\d+(?:\.\d+)?)")
PRICE_RE = re.compile(r"^€\s?(\d+(?:\.\d+)?)(?:\s+was\s+€.*)?$")


def litres(title):
    """Total volume in litres read from the title: '12 Pack (33cl Bottles)' = 3.96 L."""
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
    """Reads the page text line by line: name, price, price per litre or kilo."""
    out, seen = [], set()
    name, price = None, None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        per = PER_RE.search(line)
        if per:
            amounts = [float(a) for a in EURO_RE.findall(line)]
            pl, unit = per_unit(per)
            p = amounts[0] if len(amounts) > 1 and amounts[0] != float(per.group(1)) else price
            if name and p is not None and pl > 0:
                ok = wanted(name, cat, unit)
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


def make_item(store, cat, name, price, per, unit, **extra):
    d = {"store": store, "name": name, "price": price, "qty": round(price / per, 4) if per else None, "per": per,
         "image": None, "cat": cat, "unit": unit}
    d.update({k: v for k, v in extra.items() if v})
    return d


def parse_supervalu_cards(store, cards, cat):
    """One card per product. The price used is the Real Rewards price when there is one ("member": true)."""
    out = []
    for c in cards:
        text = c.get("text", "")
        name = (c.get("name") or "").strip()
        if not name:
            m = re.match(r"\s*(.+?),\s*€", text)
            name = m.group(1).strip() if m else ""
        if not name:
            continue
        body = re.split(r"(?i)open product description", text)[-1]
        body = re.split(r"(?i)add to trolley", body)[0]
        lines = [x.strip() for x in body.splitlines() if x.strip()]
        cutoff = next((i for i, x in enumerate(lines) if re.match(r"(?i)real rewards", x)), len(lines))

        def read(part):
            price = per = None
            for x in part:
                if re.match(r"(?i)was\b", x):
                    continue
                m = PER_RE.search(x)
                if m:
                    per = per or per_unit(m)
                if price is None and x.startswith("€"):
                    price = float(EURO_RE.search(x).group(1))
            return price, per
        price, per = read(lines[:cutoff])
        rr_price, rr_per = read(lines[cutoff:])
        was = next((float(EURO_RE.search(x).group(1)) for x in lines if re.match(r"(?i)was\s*€", x)), None)
        member = rr_price is not None and rr_per is not None
        if member:
            was, price, per = price, rr_price, rr_per
        if not price or not per or not wanted(name, cat, per[1]):
            continue
        multi = re.search(r"\b\d+ for €\s?\d+(?:\.\d+)?", text)
        out.append(make_item(store, cat, name, price, per[0], per[1], member=member,
                             was=was if was and was > price else None,
                             deal=multi.group(0) if multi else None,
                             image=c.get("img"), url=c.get("url") or SV.format(urllib.parse.quote(name))))
    return out


def parse_carryout_cards(store, cards, cat):
    out = []
    for c in cards:
        name = re.sub(r"\s+", " ", (c.get("name") or "").split("|")[0]).strip()
        words = _drop_repeat(name.split())
        name = " ".join(words)
        if len(words) > 1 and re.sub(r"\W", "", words[0]).lower() == re.sub(r"\W", "", words[1]).lower():
            name = " ".join(words[1:])                 # "Gordon's Gordon's Pink Gin"
        prices = [float(x) for x in EURO_RE.findall(c.get("price") or c.get("text", ""))]
        vol = litres(name)
        if not name or not prices or not vol or not wanted(name, cat, "L"):
            continue
        price = prices[1] if len(prices) > 1 else prices[0]      # "€17.49 €15.99" = before, now
        out.append(make_item(store, cat, name, price, round(price / vol, 4), "L",
                             was=prices[0] if prices[0] > price else None,
                             image=c.get("img"), url=c.get("url")))
    return out


ALDI_RE = re.compile(r"\(\s*€\s?(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*(KG|G|L|LTR|ML|CL)\s*\)", re.I)
ALDI_TO_BASE = {"kg": ("kg", 1.0), "g": ("kg", 0.001), "l": ("L", 1.0), "ltr": ("L", 1.0), "ml": ("L", 0.001), "cl": ("L", 0.01)}


def _drop_repeat(words):
    """Aldi repeats the title on the card ('GUINNESS Guinness 8 Pack'): drops the repetition."""
    low = [unicodedata.normalize("NFKD", w).encode("ascii", "ignore").decode().lower() for w in words]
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
    """Current price, right after '(€x/1 L)': ignores the old price and the can/bottle deposit."""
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
    seg = re.sub(r"(?i)while stocks? lasts?|\bsave\s+\d+\s*%|\bsuper \d+\b", " ", seg)
    seg = re.sub(r"(?i)€\s?\d+(?:\.\d+)?|\bplus\b|\bdeposit\b|\badd to (trolley|basket)\b|\bwas\b|\bsave\b|\bnew\b", " ", seg)
    name = " ".join(_drop_repeat(seg.split()[-14:])).strip(" ,-")
    if len(name) < 4 or per_raw <= 0 or n <= 0 or price <= 0:
        return None
    base, factor = ALDI_TO_BASE[unit]
    per = round(per_raw / (n * factor), 4)           # price per litre or per kg
    if cat != "spirit" and not wanted(name, cat, base):
        return None
    if (name, price) in seen:
        return None
    seen.add((name, price))
    return {"store": store, "name": name, "price": price, "qty": round(price / per, 4), "per": per,
            "image": None, "cat": cat, "unit": base}


def parse_aldi_cards(store, cards, cat):
    """cards = [{text, img, url}], one per product."""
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
            if c.get("url"):
                d["url"] = c["url"]
            out.append(d)
    return out


def parse_aldi_text(store, text, cat):
    """Fallback: reads the running text when no card is found."""
    flat = re.sub(r"\s+", " ", text)
    out, seen, pos = [], set(), 0
    for m in ALDI_RE.finditer(flat):
        price = aldi_price(flat[m.end():])
        d = _aldi_item(store, cat, flat[pos:m.start()], float(m[1]), float(m[2]), m[3].lower(), price or 0, seen)
        pos = m.end()
        if d:
            out.append(d)
    return out


# Finds the real product photo inside a card. Skips placeholders, icons and badges.
PIC_JS = """
  const BAD = /missing|fallback|placeholder|loading|spinner|sprite|blank|\\/icons?\\/|badge|logo|\\.svg(\\?|$)/i;
  const squash = (t) => (t || '').replace(/\\s+/g, ' ').trim().toLowerCase();
  const good = (u) => {
    if (!u) return '';
    try { u = new URL(u.trim().split(/\\s+/)[0], location.href).href; } catch (e) { return ''; }
    return u.indexOf('http') === 0 && !BAD.test(u) ? u : '';
  };
  const fromImg = (im) => {
    const list = [im.getAttribute('src'), im.currentSrc, im.dataset.src, im.dataset.original, im.dataset.lazy,
                  im.getAttribute('srcset'), im.dataset.srcset];
    if (im.parentElement && im.parentElement.tagName === 'PICTURE')
      for (const s of im.parentElement.querySelectorAll('source')) list.push(s.getAttribute('srcset'), s.dataset.srcset);
    for (const u of list) { const g = good(u); if (g) return g; }
    return '';
  };
  const pic = (card, name) => {
    const imgs = Array.from(card.querySelectorAll('img')), n = squash(name);
    const same = n ? imgs.filter((i) => { const a = squash(i.alt || i.title); return a && (a.indexOf(n) >= 0 || n.indexOf(a) >= 0); }) : [];
    for (const im of same.concat(imgs)) { const g = fromImg(im); if (g) return g; }
    for (const e of card.querySelectorAll('[style*="background-image"]')) {
      const m = /url\\(["']?([^"')]+)/.exec(e.style.backgroundImage), g = m ? good(m[1]) : '';
      if (g) return g;
    }
    return '';
  };
"""

# Aldi: a product card = the biggest block that still holds a single "(€x/1 L)".
ALDI_CARDS_JS = "() => {" + PIC_JS + """
  const re = /\\(\\s*€\\s*[\\d.]+\\s*\\/\\s*[\\d.]+\\s*(KG|G|L|LTR|ML|CL)\\s*\\)/i;
  const count = (t) => (t.match(/\\(\\s*€/g) || []).length;
  const cards = [], seen = new Set();
  for (const el of document.querySelectorAll('body *')) {
    const t = el.innerText || '';
    if (!re.test(t) || count(t) !== 1) continue;
    let card = el;
    for (let d = 0; d < 12 && card.parentElement; d++) {
      if (count(card.parentElement.innerText || '') !== 1) break;
      card = card.parentElement;
    }
    if (seen.has(card)) continue;
    seen.add(card);
    const a = card.matches('a[href]') ? card : card.querySelector('a[href*="/product/"]');
    cards.push({text: card.innerText || '', img: pic(card, ''), url: a ? a.href : ''});
  }
  return cards;
}"""

# SuperValu and Carry Out: one <article> per product.
ARTICLE_JS = "() => {" + PIC_JS + """
  return Array.from(document.querySelectorAll('article, [role=article]')).map((c) => {
    const h = c.querySelector('h3'), p = c.querySelector('h4'), a = c.querySelector('a[href*="/p/"], a[href*="/product/"]');
    // Brand and product sit in separate elements: join them with a space ("Heineken" + "Lager").
    const bits = []; if (h) { const w = document.createTreeWalker(h, NodeFilter.SHOW_TEXT); while (w.nextNode()) bits.push(w.currentNode.data); }
    const name = h ? bits.join(' ').replace(/\\s+/g, ' ').replace(/open product description/i, '').trim() : '';
    return {text: c.innerText || '', name: name, price: p ? p.innerText : '', img: pic(c, name), url: a ? a.href : ''};
  });
}"""

# Other shops: for each name, the first real photo close to it on the page.
IMG_JS = "(names) => {" + PIC_JS + """
  const out = {}, leaves = [];
  for (const e of document.body.getElementsByTagName('*'))
    if (e.children.length === 0) { const t = squash(e.textContent); if (t.length > 5) leaves.push([t, e]); }
  for (const n of names) {
    const k = squash(n);
    for (const [t, el] of leaves) {
      if (t === k || t.indexOf(k) === 0 || (k.indexOf(t) === 0 && t.length >= k.length * 0.8)) {
        let a = el;
        for (let d = 0; d < 8 && a && !out[n]; d++) { const g = pic(a, n); if (g) out[n] = g; a = a.parentElement; }
        if (out[n]) break;
      }
    }
  }
  return out;
}"""

# ---------------------------------------------------------------- O'Briens (structured data)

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
                pid = str(p["product_id"])
                link = ("https://www.obrienswine.ie/search?q=" + urllib.parse.quote(title) if pid.isdigit()
                        else "https://www.obrienswine.ie/products/" + pid)
                items.append({"store": "O'Briens", "name": title, "price": price,
                              "qty": vol, "per": round(price / vol, 4) if vol else None,
                              "image": img, "cat": cat, "unit": "L", "url": link})
            time.sleep(1)
    return items, (str(last_err) if last_err and not items else "")


# ---------------------------------------------------------------- pages with JavaScript

PIXEL = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=")


async def save_traffic(route):
    """Photos are not downloaded, but the page must think they loaded: when they fail, SuperValu and
    others swap the photo's address for a "missing image" drawing, and the app ends up with no photo."""
    kind = route.request.resource_type
    if kind == "image":
        await route.fulfill(status=200, content_type="image/png", body=PIXEL)
    elif kind in ("font", "media"):
        await route.abort()
    else:
        await route.continue_()


def page_url(src, n):
    url = src["url"]
    if n == 1:
        return url
    url += ("&" if "?" in url else "?") + f"page={n}"
    return url + f"&skip={30 * (n - 1)}" if src["store"] == "SuperValu" else url


async def scroll_page(page, max_steps=80):
    """Goes down one screen at a time: photos only get their address when they come into view."""
    still = 0
    for _ in range(max_steps):
        before = await page.evaluate("[window.scrollY, document.body.scrollHeight]")
        await page.evaluate("window.scrollBy(0, window.innerHeight * 0.8)")
        await page.wait_for_timeout(350)
        after = await page.evaluate("[window.scrollY, document.body.scrollHeight]")
        still = still + 1 if before == after else 0
        if still >= 3:
            break


class Refused(Exception):
    """The shop answered that it does not accept automatic access."""


REFUSED = "the shop refuses automatic access"


async def scrape_source(ctx, src, sem, refused):
    label = f"{src['store']} · {src['cat']} ({src.get('name') or src['url'].split('=')[-1].split('/')[-1]})"
    items, seen, error, last_text = [], set(), "", ""
    async with sem:
        if src["store"] in refused:      # it already said no today: do not insist
            return label, src, [], refused[src["store"]]
        page = await ctx.new_page()
        try:
            url = src["url"]
            for n in range(1, src.get("pages", 1) + 1):
                if n > 1 and src["store"] != "Carry Out":
                    url = page_url(src, n)
                for attempt in (1, 2):
                    try:
                        resp = await page.goto(url, wait_until="domcontentloaded", timeout=45000)
                        if resp is not None and resp.status in (401, 403, 429):
                            raise Refused(f"{REFUSED} (HTTP {resp.status})")
                        if resp is not None and resp.status >= 400:
                            raise RuntimeError(f"HTTP {resp.status}")
                        break
                    except Refused:
                        raise
                    except Exception:  # noqa: BLE001
                        if attempt == 2:
                            raise
                        await page.wait_for_timeout(3000)
                await page.wait_for_timeout(3000)
                await scroll_page(page)
                text = last_text = await page.evaluate("document.body.innerText")
                store, cat = src["store"], src["cat"]
                if store == "Aldi":
                    found = parse_aldi_cards(store, await page.evaluate(ALDI_CARDS_JS), cat) or parse_aldi_text(store, text, cat)
                elif store == "Carry Out":
                    found = parse_carryout_cards(store, await page.evaluate(ARTICLE_JS), cat)
                elif store == "SuperValu":
                    found = parse_supervalu_cards(store, await page.evaluate(ARTICLE_JS), cat)
                else:
                    found = []
                if not found and store not in ("Aldi", "Carry Out"):
                    found = parse_shop_text(store, text, cat)
                    imgs = await page.evaluate(IMG_JS, [d["name"] for d in found]) if found else {}
                    for d in found:
                        d["image"] = imgs.get(d["name"])
                for d in found:
                    key = d["url"] if store == "Carry Out" and d.get("url") else (d["name"], d["price"])
                    if key not in seen:
                        seen.add(key)
                        items.append(d)
                m = re.search(r"Showing\s+\d+\s+to\s+(\d+)\s+of\s+(\d+)", text)
                if m and int(m.group(1)) >= int(m.group(2)):
                    break
                if store == "SuperValu":
                    m = re.search(r"\b(\d+) Results\b", text)
                    if m and int(m.group(1)) <= 30 * n:
                        break
                if store == "Carry Out":
                    m = re.search(r"\((\d+) items\)|\b(\d+) items\b(?! - )", text)
                    if m and int(m.group(1) or m.group(2)) <= 240 * n:
                        break
                    url = await page.evaluate(
                        "(n) => { const a = Array.from(document.querySelectorAll('a[href]'))"
                        ".find((x) => new RegExp('/page_' + n + '(/|$)').test(x.getAttribute('href')));"
                        " return a ? a.href : ''; }", n + 1)
                    if not url:
                        break
                # No product at all = past the last page. (A page can hold only filtered-out ones.)
                if not found and "€" not in text.replace("€0.00", ""):
                    break
                if not found and store != "SuperValu" and store != "Carry Out":
                    break
        except Refused as e:
            error = str(e)
            refused[src["store"]] = error
        except Exception as e:  # noqa: BLE001
            error = f"{type(e).__name__}: {str(e)[:120]}"
        finally:
            await page.close()
    if not items and not error:
        error = "no offer could be read"
        flat = re.sub(r"\s+", " ", last_text)   # keeps a sample so the page format can be checked
        i = flat.find("€")
        a = max(0, i - 120) if i >= 0 else 0
        error += f": «{flat[a:a + 260]}»" if flat else ": empty page"
    for d in items:
        d["src"] = label
    return label, src, items, error


# ---------------------------------------------------------------- grouping equal products

# Words that do not change the product and vary from shop to shop.
STOP = {
    "lager", "beer", "can", "cans", "bottle", "bottles", "btl", "nrb", "pack", "pk", "x", "ml", "cl",
    "l", "ltr", "litre", "litres", "liter", "premium", "the", "of", "and", "with", "multipack", "vol",
    "abv", "stout",
}
BEER_STOP = {"irish", "danish", "draught", "pilsner", "pils"}   # "Carlsberg Danish Pilsner" = "Carlsberg"
STORE_WORDS = {"tesco", "dunnes", "stores", "supervalu"}   # only the shop's name; "finest", "signature" etc. stay
VOL_UNITS = {"cl": 10, "ml": 1, "l": 1000, "ltr": 1000, "litre": 1000, "litres": 1000, "liter": 1000}
UNIT_RE = r"(cl|ml|ltr|litres?|liter|l)"


def _raw_size(name):
    """Size: ('v', count, ml) for drinks or ('w', count, grams) for meat."""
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


def parse_size(name, qty=None):
    """Same, but understands "8 Pack 4 l" and "Steak 2 Pack (420 g)", where the size is the total and not each one."""
    size = _raw_size(name)
    if not size:
        return None
    kind, n, amount = size
    if n > 1 and qty and not re.search(r"\d\s*x\s*\d", name.lower()) and abs(amount / 1000 - qty) <= 0.03 * qty:
        amount = float(f"{amount / n:.4g}")
    return kind, n, amount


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
    """Brand and type, without size, packaging or filler words."""
    t = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower().replace(",", ".")
    free = cat != "meat" and bool(FREE_RE.search(t))   # Guinness 0.0 is not the same product as Guinness
    if free:
        t = re.sub(r"\b0[.,]0\b|alcohol.free|non.alcoholic|\bzero\b|\bcero\b|\baf\b", " ", t)
    if cat != "meat":   # in meat, "5% fat" and "20% fat" are different products
        t = re.sub(r"\d+(\.\d+)?\s*%(\s*vol)?", " ", t)
    t = re.sub(r"\bn\.?i\.?\s*can\b", " ", t)
    t = re.sub(r"\d+\s*x\s*\d+(\.\d+)?\s*" + UNIT_RE + r"\b", " ", t)
    t = re.sub(r"\d+(\.\d+)?\s*" + UNIT_RE + r"\s*x\s*\d+\b", " ", t)
    t = re.sub(r"\d+\s*x\s*\d+(\.\d+)?\s*(kg|g)\b", " ", t)
    t = re.sub(r"\d+(\.\d+)?\s*(" + UNIT_RE[1:-1] + r"|kg|g)\b", " ", t)
    t = re.sub(r"\d+\s*-?\s*(pack|pk)\b", " ", t)
    t = t.replace("'", "")
    words = [w for w in re.findall(r"[a-z0-9]+", t) if w not in STOP and w not in STORE_WORDS
             and not (cat == "beer" and w in BEER_STOP)]
    return " ".join(list(dict.fromkeys(words)) + (["alcoholfree"] if free else []))


def group_items(items):
    """Puts the same product from different shops together, cheapest shop first."""
    groups = {}
    for d in items:
        size = parse_size(d["name"], d.get("qty"))
        sk = f"{size[0]}{size[1]}x{size[2]:g}" if size else "?"
        nk = name_key(d["name"], d["cat"])
        key = f'{d["cat"]}|{nk}|{sk}'
        if not nk or sk == "?":
            key += f'|{d["store"]}|{d["name"]}'   # not enough to compare safely: stays alone
        g = groups.setdefault(key, {"key": key, "cat": d["cat"], "unit": d["unit"],
                                    "pack": pack_label(size), "offers": [], "q": nk})
        g["offers"].append({"store": d["store"], "price": d["price"], "per": d.get("per"),
                            "qty": d.get("qty"), "name": d["name"], "stale": bool(d.get("stale")),
                            "image": d.get("image"), "url": d.get("url"), "was": d.get("was"),
                            "member": bool(d.get("member")), "deal": d.get("deal")})
    out = []
    for g in groups.values():
        offers = sorted(g["offers"], key=lambda o: (o["price"], o["store"]))
        seen, uniq = set(), []
        for o in offers:          # one offer per shop: the cheapest
            if o["store"] not in seen:
                seen.add(o["store"])
                uniq.append(o)
        g["title"] = uniq[0]["name"]
        g["image"] = next((o["image"] for o in uniq if o["image"]), None)
        for o in uniq:
            o.pop("image", None)
        g["offers"] = uniq
        names = " ".join(o["name"] for o in uniq)
        g["nobest"] = bool((g["cat"] == "beer" and FREE_RE.search(names)) or (g["cat"] == "spirit" and MIXED_RE.search(names)))
        out.append(g)
    out.sort(key=lambda g: (g["cat"], min((o["per"] for o in g["offers"] if o["per"]), default=1e9), g["title"]))
    return out


# ---------------------------------------------------------------- main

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
            await ctx.route("**/*", save_traffic)
            refused = {}
            tasks = [scrape_source(ctx, s, sem, refused) for s in web]
            for coro in asyncio.as_completed(tasks):
                label, src, items, error = await coro
                print(f"{label}: {len(items)} offers {('- ' + error) if error else ''}", flush=True)
                results.append((label, src, items, error))
            await browser.close()
    if ob_task:
        items, error = await ob_task
        for d in items:
            d["src"] = "O'Briens"
        print(f"O'Briens: {len(items)} offers {('- ' + error) if error else ''}", flush=True)
        results.append(("O'Briens", {"store": "O'Briens", "cat": "mixed"}, items, error))
    return results


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sources", help="JSON file with the list of sources (for tests)")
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

    # A photo seen before is kept if today's page did not give one.
    photos = {(d["store"], d["name"]): d["image"] for d in previous
              if d.get("image") and "missing" not in d["image"] and "allback" not in d["image"] and ".svg" not in d["image"]}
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
            d["image"] = d.get("image") or photos.get((d["store"], d["name"]))
            items.append(d)
        info.append({"label": label, "store": src["store"], "cat": src["cat"], "count": len(got),
                     "error": error, "stale": stale})

    # A shop that refuses everything shows up once, not once per search.
    for store in {i["store"] for i in info}:
        rows = [i for i in info if i["store"] == store]
        if len(rows) > 1 and all(i["error"].startswith(REFUSED) and not i["count"] for i in rows):
            info = [i for i in info if i["store"] != store] + [dict(rows[0], label=store, cat="all")]

    if not items:
        print("No offer collected: the previous file was kept.", file=sys.stderr)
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
    print(f"\n{len(items)} offers from {len(info)} sources saved to {args.out} "
          f"({old} with older data, {bad} with no data)")


if __name__ == "__main__":
    main()
