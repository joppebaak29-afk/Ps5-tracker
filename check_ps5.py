import os, re, json, time, requests
from playwright.sync_api import sync_playwright

PRODUCTS = [
    {"name": "PS5 Slim Disc (Certified Refurbished)",
     "url": "https://www.playstation.com/nl-nl/ps5/certified-refurbished-ps5-slim/product/PSD001-PSDE00233_59-PS5GRADEDCLIZSLE/"},
    {"name": "PS5 Disc (Certified Refurbished)",
     "url": "https://www.playstation.com/nl-nl/ps5/certified-refurbished/product/PSD001-PSDE01840_63-PS5GRADEDCEC7XZE/"},
]
TOPIC = os.environ["NTFY_TOPIC"].strip().replace("https://", "").replace("ntfy.sh/", "").strip("/")
LOOP_MINUTES = float(os.environ.get("LOOP_MINUTES", "20"))
INTERVAL = 15          # seconden rust tussen twee rondes
REMIND_AFTER = 600     # herinnering elke 10 min zolang hij beschikbaar blijft
STATE_FILE = "state.json"

BUY_RE = re.compile(r"toevoegen aan (winkel)?(wagen|mandje)|in (de )?winkelwagen|add to (cart|basket)|nu kopen|buy now|bestel", re.I)
OOS_RE = re.compile(r"niet op voorraad|uitverkocht|niet beschikbaar|tijdelijk niet|momenteel niet|out of stock|sold out|binnenkort", re.I)


def notify(title, msg, url=None, priority="urgent"):
    headers = {"Title": title, "Priority": priority, "Tags": "video_game"}
    if url:
        headers["Click"] = url
    try:
        requests.post(f"https://ntfy.sh/{TOPIC}", data=msg.encode("utf-8"), headers=headers, timeout=20).raise_for_status()
    except Exception as e:
        print("  melding mislukt:", e)


def read_page(page, url):
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(5000)
    data = page.evaluate(
        """() => ({
            buttons: Array.from(document.querySelectorAll('button')).map(b => ({
                t: (b.innerText || '').trim(),
                d: b.disabled || b.getAttribute('aria-disabled') === 'true'})),
            text: ((document.querySelector('main') || document.body).innerText || '')
        })"""
    )
    buttons = [b for b in data["buttons"] if b["t"]]
    if not data["buttons"] and not data["text"]:
        return None
    buy = any(BUY_RE.search(b["t"]) and not b["d"] for b in buttons)
    keys = {f"{b['t']}|{'uit' if b['d'] else 'aan'}" for b in buttons}
    oos = sorted({m.lower() for m in OOS_RE.findall(data["text"])})
    return buy, keys, oos, data["text"]


def main():
    if os.environ.get("TEST") == "true":
        notify("Test PS5 tracker", "Als je dit ziet, werken de meldingen!")
        print("Testmelding verstuurd.")
        return

    state = json.load(open(STATE_FILE)) if os.path.exists(STATE_FILE) else {}
    fails = {}
    first_round = True
    end = time.time() + LOOP_MINUTES * 60

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(
            locale="nl-NL",
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
        )
        page = ctx.new_page()
        try:
            while True:
                for prod in PRODUCTS:
                    name, url = prod["name"], prod["url"]
                    try:
                        res = read_page(page, url)
                    except Exception as e:
                        print(f"{name}: fout: {e}")
                        res = None
                        try:
                            page.close()
                        except Exception:
                            pass
                        page = ctx.new_page()
                    if res is None:
                        fails[url] = fails.get(url, 0) + 1
                        warned = state.get("_warn", 0)
                        if fails[url] >= 6 and time.time() - warned > 6 * 3600:
                            notify("PS5 tracker: pagina niet leesbaar",
                                   f"{name} kon al een paar minuten niet geladen worden.", priority="default")
                            state["_warn"] = time.time()
                        continue
                    fails[url] = 0
                    buy, keys, oos, text = res

                    if first_round:
                        print(f"{name}\n  koopknop: {buy}\n  uitverkocht-tekst: {oos}\n  knoppen: {sorted(keys)}")
                        print("  paginatekst:", text[:600].replace("\n", " | "))

                    st = state.get(url)
                    if not isinstance(st, dict):
                        st = {"available": False, "seen": None, "oos": [], "last": 0}
                    now = time.time()
                    alerted = False

                    if buy and not st["available"]:
                        notify(f"{name} is beschikbaar!", "Snel kopen bij PlayStation Direct.", url)
                        st["available"], st["last"], alerted = True, now, True
                    elif buy and now - st.get("last", 0) > REMIND_AFTER:
                        notify(f"{name} nog steeds beschikbaar!", "Snel kopen bij PlayStation Direct.", url)
                        st["last"] = now
                    elif not buy:
                        st["available"] = False

                    if st["seen"] is not None and not alerted:
                        new = sorted(keys - set(st["seen"]))
                        if new:
                            notify(f"Let op: {name} is veranderd",
                                   "Nieuwe knop: " + ", ".join(new)[:200] + ". Check de pagina!", url)
                            alerted = True
                    if st["oos"] and not oos and not buy and not alerted:
                        notify(f"Let op: {name} mogelijk beschikbaar",
                               "De uitverkocht-tekst is van de pagina verdwenen. Check snel!", url)
                    st["seen"] = sorted(set(st["seen"] or []) | keys)
                    st["oos"] = oos
                    state[url] = st

                first_round = False
                if time.time() + INTERVAL + 25 > end:
                    break
                time.sleep(INTERVAL)
        finally:
            browser.close()
            json.dump(state, open(STATE_FILE, "w"), indent=2)


main()
