"""Drive headless Firefox through fetchthing's / commands and report what happens."""
import os
import sys
import time
from urllib.parse import parse_qs, urlparse

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.firefox.service import Service

BASE = os.environ.get("BASE", "http://127.0.0.1:4200")    # the dev copy, with tests/dummy_files.py
SHOTS = os.path.expanduser("~/snap/firefox/common/cmdtest")  # snap Firefox can write here
os.makedirs(SHOTS, exist_ok=True)

opts = webdriver.FirefoxOptions()
opts.add_argument("--headless")
opts.add_argument("--width=1100")
opts.add_argument("--height=800")
d = webdriver.Firefox(options=opts, service=Service("/snap/bin/geckodriver"))
fails = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (" -- " + detail if detail else ""))
    if not ok:
        fails.append(name)


def box():
    return d.find_element(By.CSS_SELECTOR, "input.box[name=q]")


def rows():
    return [li.text.replace("\n", " ") for li in d.find_elements(By.CSS_SELECTOR, "ul.sugg li") if li.is_displayed()]


def chips():
    # the tag in capitals, whatever the style does with it: "TYPE Slides"
    out = []
    for c in d.find_elements(By.CSS_SELECTOR, ".cmdchip"):
        text = c.find_elements(By.CSS_SELECTOR, ".cmdchip-text")
        out.append((c.find_element(By.CSS_SELECTOR, ".cmdchip-tag").text.upper() + " " + (text[0].text if text else "")).strip())
    return out


def params():
    return {k: v[0] for k, v in parse_qs(urlparse(d.current_url).query).items()}


def typ(text):
    box().send_keys(text)
    time.sleep(0.35)


try:
    # 1. "/" shows the 8 commands
    d.get(BASE + "/")
    typ("/")
    r = rows()
    check("slash lists 10 commands", len(r) == 10 and r[0].startswith("/folder"), str(r[:2]))
    d.save_screenshot(SHOTS + "/1-commands.png")

    # 2. "/fo" narrows to /folder; Enter opens its options
    typ("fo")
    check("/fo narrows to /folder", rows() and rows()[0].startswith("/folder") and len(rows()) == 1, str(rows()))
    box().send_keys(Keys.ENTER); time.sleep(0.3)
    check("Enter on /folder shows classes and folders", box().get_attribute("value") == "/folder " and
          any(x.endswith("class") for x in rows()), str(rows()[:3]))
    d.save_screenshot(SHOTS + "/2-folder-options.png")

    # 3. filter the options, pick one -> chip, empty box, "Search" placeholder
    typ("manu")
    check("typing filters folder options", all("manu" in x.lower() for x in rows()), str(rows()))
    box().send_keys(Keys.ENTER); time.sleep(0.3)
    check("picking a folder makes an IN chip", chips() == ["IN Manuals"], str(chips()))
    check("box is empty with 'Search' placeholder", box().get_attribute("value") == "" and
          box().get_attribute("placeholder").startswith("Search, or press Enter"), box().get_attribute("placeholder"))

    # 4. type a keyword: normal suggestions still work, Enter searches inside the class
    typ("hsr")
    time.sleep(0.4)
    check("word suggestions still appear after a chip", len(rows()) > 0, str(rows()[:3]))
    d.save_screenshot(SHOTS + "/3-chip-and-suggestions.png")
    box().send_keys(Keys.ESCAPE); box().send_keys("p"); box().send_keys(Keys.ENTER); time.sleep(1.2)
    p = params()
    check("search goes to results with in=Manuals", p.get("q") == "hsrp" and p.get("in") == "Manuals", str(p))
    check("results page shows the IN chip", chips() == ["IN Manuals"], str(chips()))
    d.save_screenshot(SHOTS + "/4-results-with-chip.png")

    # 5. on the results page: x on the chip searches again everywhere
    d.find_element(By.CSS_SELECTOR, ".cmdchip-x").click(); time.sleep(1.2)
    p = params()
    check("removing the chip searches everywhere", p.get("q") == "hsrp" and not p.get("in"), str(p))

    # 5b. a folder on its own, without a keyword, lists its files
    d.get(BASE + "/")
    typ("/folder manu"); box().send_keys(Keys.ENTER); time.sleep(0.3); box().send_keys(Keys.ENTER); time.sleep(1.2)
    check("a folder without a keyword lists its files", params().get("in") == "Manuals" and
          "in Manuals" in d.find_element(By.CSS_SELECTOR, ".stats").get_attribute("textContent"), d.current_url)
    row, tools = d.find_element(By.ID, "toolrow"), d.find_element(By.ID, "tools")
    check("the tools are hidden until asked for", not row.is_displayed() and tools.is_displayed())
    tools.click(); time.sleep(0.2)
    check("Tools shows them", row.is_displayed())
    menus = d.find_elements(By.CSS_SELECTOR, "#filters .dmenu")
    opened = lambda: [m.find_element(By.TAG_NAME, "summary").text for m in menus if m.get_attribute("open")]
    check("the filters start closed", len(menus) == 5 and opened() == [], str(opened()))
    menus[2].find_element(By.TAG_NAME, "summary").click(); time.sleep(0.2)
    menus[1].find_element(By.TAG_NAME, "summary").click(); time.sleep(0.2)
    check("only one menu is open at a time", opened() == ["Any folder"], str(opened()))
    d.find_element(By.TAG_NAME, "body").send_keys(Keys.ESCAPE); time.sleep(0.2)
    check("Esc closes it", opened() == [], str(opened()))
    menus[1].find_element(By.TAG_NAME, "summary").click(); time.sleep(0.2)
    d.find_element(By.PARTIAL_LINK_TEXT, "(top of the").click(); time.sleep(1.2)
    check("(top of the folder) shows only the files right in it", chips() == ["IN Manuals / (top)"] and
          "About 3 results" in d.find_element(By.CSS_SELECTOR, ".stats").get_attribute("textContent"), str(chips()))
    d.save_screenshot(SHOTS + "/7-folder-only.png")
    d.find_element(By.CSS_SELECTOR, ".cmdchip-x").click(); time.sleep(1.2)
    check("removing it goes back home", not params().get("in") and not params().get("folder"), d.current_url)

    # 6. /type and /new combine; Backspace removes the last chip
    d.get(BASE + "/")
    typ("/type "); box().send_keys(Keys.ENTER); time.sleep(0.3)
    typ("/new "); box().send_keys(Keys.ARROW_DOWN); box().send_keys(Keys.ENTER); time.sleep(0.3)
    check("/type and /new chips", chips() == ["TYPE Slides", "NEW Past month"], str(chips()))
    box().send_keys(Keys.BACKSPACE); time.sleep(0.2)
    check("Backspace in empty box removes the last chip", chips() == ["TYPE Slides"], str(chips()))
    typ("vlan"); box().send_keys(Keys.ESCAPE); box().send_keys(Keys.ENTER); time.sleep(1.2)
    p = params()
    check("/type slides searches with kind=slides", p.get("kind") == "slides" and p.get("q") == "vlan" and "when" not in p, str(p))

    # 7. /compare hsrp vrrp -> "hsrp vs vrrp"
    d.get(BASE + "/")
    typ("/compare"); box().send_keys(Keys.ENTER); time.sleep(0.3)
    check("/compare makes a mode chip", chips() == ["COMPARE"], str(chips()))
    check("/compare placeholder", "hsrp vrrp" in box().get_attribute("placeholder"), box().get_attribute("placeholder"))
    typ("hsrp vrrp"); box().send_keys(Keys.ESCAPE); box().send_keys(Keys.ENTER); time.sleep(1.5)
    check("/compare searches 'hsrp vs vrrp'", params().get("q") == "hsrp vs vrrp", str(params()))
    d.save_screenshot(SHOTS + "/5-compare.png")

    # 8. /facts
    d.get(BASE + "/")
    typ("/facts"); box().send_keys(Keys.ENTER); typ("hsrp"); box().send_keys(Keys.ESCAPE); box().send_keys(Keys.ENTER); time.sleep(1.5)
    check("/facts searches 'hsrp facts'", params().get("q") == "hsrp facts", str(params()))

    # 9. /open jumps straight to a document
    d.get(BASE + "/")
    typ("/open"); box().send_keys(Keys.ENTER); typ("ups manual")
    box().send_keys(Keys.ESCAPE); box().send_keys(Keys.ENTER); time.sleep(2)
    check("/open lands on a document", "/view/" in d.current_url or "/zipview/" in d.current_url, d.current_url)

    # 10. /images goes to the Images page, which starts with the Images chip
    d.get(BASE + "/")
    typ("/images"); box().send_keys(Keys.ENTER); typ("topology"); box().send_keys(Keys.ESCAPE); box().send_keys(Keys.ENTER); time.sleep(1.5)
    check("/images goes to the images page", urlparse(d.current_url).path == "/images" and params().get("q") == "topology", d.current_url)
    check("images page shows IMAGES chip", chips() == ["IMAGES"], str(chips()))

    # 11. an unknown command never gets searched for
    d.get(BASE + "/")
    typ("/zzz"); box().send_keys(Keys.ENTER); time.sleep(0.5)
    check("unknown /command doesn't search", urlparse(d.current_url).path == "/" and not params().get("q"), d.current_url)

    # 12. /help opens the help page
    d.get(BASE + "/")
    typ("/he"); box().send_keys(Keys.ENTER); time.sleep(1.2)
    check("/help opens the help page", urlparse(d.current_url).path == "/help", d.current_url)
    check("help page has the commands section", len(d.find_elements(By.ID, "commands")) == 1)
    d.set_window_size(1100, 1500)
    d.save_screenshot(SHOTS + "/6-help.png")
finally:
    d.quit()
print("\n%d failed" % len(fails) if fails else "\nall passed")
sys.exit(1 if fails else 0)
