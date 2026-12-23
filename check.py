#!/usr/bin/env python3
"""ShopWatch price checker. Runs in GitHub Actions.

fetch  : read every item's store page, save what it saw to observations.json
apply  : merge those observations into the LATEST items.json (so Megan's edits
         made in the app while the check ran are never overwritten)

Only stores that expose Shopify-style product data can be read here. Anything
else (blocked, 403, not Shopify) is marked checker="blocked" so Claude's own
check picks it up.
"""
import json, os, re, sys, time, urllib.error, urllib.request
from urllib.parse import urlparse

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
ITEMS = os.environ.get("SW_ITEMS", "items.json")
OBS = os.environ.get("SW_OBS", "observations.json")
DEALS = os.environ.get("SW_DEALS", "deals.json")


def get(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9"})
    with urllib.request.urlopen(req, timeout=25) as f:
        return f.read().decode("utf-8", "replace")


def clean_product_url(url):
    p = urlparse(url.strip())
    m = re.search(r"/products/([^/?#]+)", p.path)
    if not m:
        return None
    return f"{p.scheme}://{p.netloc}/products/{m.group(1)}"


def size_matches(variant, wanted):
    if not wanted:
        return True
    w = wanted.strip().lower()
    parts = [str(variant.get(k) or "").lower() for k in ("title", "option1", "option2", "option3")]
    toks = set()
    for part in parts:
        toks.update(t.strip() for t in re.split(r"[/,|]", part))
        toks.add(part.strip())
    return w in toks or any(w == t for t in toks)


def read_item(item):
    base = clean_product_url(item.get("url", ""))
    if not base:
        return {"ok": False, "why": "not a product link"}
    try:
        p = json.loads(get(base + ".js"))
    except urllib.error.HTTPError as e:
        return {"ok": False, "why": f"HTTP {e.code}"}
    except Exception as e:
        return {"ok": False, "why": type(e).__name__}
    variants = p.get("variants") or []
    pool = [v for v in variants if size_matches(v, item.get("size", ""))]
    if not pool:
        return {"ok": False, "why": f"size/shade '{item.get('size')}' not found"}
    avail = [v for v in pool if v.get("available")]
    chosen = avail or pool
    price = min(v["price"] for v in chosen) / 100.0
    in_stock = bool(avail)
    return {
        "ok": True, "price": price, "inStock": in_stock,
        "title": p.get("title"), "vendor": p.get("vendor"),
        "type": p.get("type"), "tags": p.get("tags") or [],
        "image": _img(p.get("featured_image") or (p.get("images") or [None])[0]),
    }


def _img(u):
    if not u:
        return None
    u = str(u)
    return "https:" + u if u.startswith("//") else u


def suggest_tags(obs):
    words = []
    for t in [obs.get("vendor"), obs.get("type")] + list(obs.get("tags") or []):
        if not t:
            continue
        t = re.sub(r"[^a-z0-9 \-]", "", str(t).lower()).strip()
        junk = re.search(r"\d", t) or t.startswith(("filter", "badge", "fb-", "all ", "new arrival")) or "-" in t
        if t and t not in words and len(t) <= 24 and not junk:
            words.append(t)
    return words[:8]


def fetch():
    data = json.load(open(ITEMS))
    out = {}
    for it in data["items"]:
        out[it["id"]] = read_item(it)
        time.sleep(1)
    json.dump(out, open(OBS, "w"), indent=2)
    for k, v in out.items():
        print(k, v if not v.get("ok") else {x: v[x] for x in ("price", "inStock")})


def apply():
    now = int(time.time() * 1000)
    data = json.load(open(ITEMS))
    obs = json.load(open(OBS))
    deals = []
    for it in data["items"]:
        o = obs.get(it["id"])
        if o is None:          # item added after the check started: leave it
            continue
        if not o.get("ok"):
            it["checker"] = "blocked"
            continue
        it["checker"] = "github"
        it["lastChecked"] = now
        price, stock = o["price"], o["inStock"]
        changed = (it.get("currentPrice") is None or it.get("currentPrice") != price
                   or it.get("inStock") != stock)
        dis = it.get("dismissed")
        if dis and dis.get("price") == price and dis.get("inStock") == stock:
            changed = False    # Megan already said no to exactly this
        elif dis:
            it["dismissed"] = None
        if changed:
            note = _note(it, price, stock)
            prop = {"price": price, "inStock": stock, "note": note, "at": now}
            if not it.get("name") and o.get("title"):
                prop["name"] = o["title"]
            if not it.get("tags"):
                prop["tags"] = suggest_tags(o)
            if o.get("image") and not it.get("image"):
                prop["image"] = o["image"]
            it["proposal"] = prop
        else:
            it["proposal"] = None
        if o.get("image") and not it.get("image"):
            it["image"] = o["image"]
        if (stock and it.get("maxPrice") is not None and price < it["maxPrice"]
                and it.get("alertedPrice") != price):
            it["alertedPrice"] = price
            deals.append({"id": it["id"], "name": it.get("name"), "price": price,
                          "limit": it["maxPrice"], "url": it.get("url")})
    data["updated"] = now
    json.dump(data, open(ITEMS, "w"), indent=2)
    open(ITEMS, "a").write("\n")
    json.dump(deals, open(DEALS, "w"), indent=2)
    print("deals:", deals)


def _note(it, price, stock):
    cur = it.get("currentPrice")
    if cur is None:
        return f"First check: ${price:g}, " + ("in stock." if stock else "sold out.")
    bits = []
    if cur != price:
        bits.append(f"Price {'dropped' if price < cur else 'rose'} from ${cur:g} to ${price:g}")
    if it.get("inStock") != stock:
        bits.append("Back in stock" if stock else "Now sold out")
    return ". ".join(bits) + "."


if __name__ == "__main__":
    {"fetch": fetch, "apply": apply}[sys.argv[1]]()
