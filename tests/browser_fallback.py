import base64, json, time, sys
from selenium import webdriver
from selenium.webdriver.firefox.service import Service
opts = webdriver.FirefoxOptions(); opts.add_argument("--headless")
d = webdriver.Firefox(options=opts, service=Service("/snap/bin/geckodriver"))
B, Q = "http://127.0.0.1:4000", "/?q=what+is+a+native+vlan"
fails = 0
def check(name, ok, detail=""):
    global fails; fails += not ok; print(("PASS " if ok else "FAIL ") + name, detail)
def state():
    return d.execute_script("var a = document.querySelector('.answer[data-fallback]'), o = document.getElementById('overview');"
                            "return {passage_hidden: a ? a.hidden : 'missing', overview_hidden: o.hidden,"
                            " ai_text: !!o.querySelector('.ov-text'), retry: !!o.querySelector('.ov-body .ov-go')};")
def wait_for_ai():
    for _ in range(90):
        if d.execute_script("return !!document.querySelector('#overview .ov-text')"): return True
        time.sleep(1)
    return False
try:
    d.get(B + "/help")
    d.add_cookie({"name": "ft_prefs", "value": base64.urlsafe_b64encode(json.dumps({"answer_style": "ai"}).encode()).decode()})
    # 1. the real AI answers: the passage stays hidden
    d.get(B + Q)
    check("page loads with the passage hidden", state()["passage_hidden"] is True, str(state()))
    check("real AI answer arrives", wait_for_ai())
    s = state(); check("AI answered: passage stays hidden", s["passage_hidden"] is True and s["ai_text"], str(s))
    # 2./3. the same page, run again with a fake reply from /overview
    for reply, label in [({"none": "Your documents don't seem to answer this directly."}, "AI has nothing"),
                         ({"error": "AI overview unavailable: test"}, "AI errors")]:
        d.get(B + Q); wait_for_ai()
        d.execute_script("""
          var reply = arguments[0], real = window.fetch;
          window.fetch = function (u, o) {
            return String(u).indexOf('/overview') === 0
              ? Promise.resolve(new Response(JSON.stringify(reply), {headers: {'Content-Type': 'application/json'}}))
              : real(u, o);
          };
          var s = document.createElement('script'); s.src = '/static/overview.js?again=' + Date.now(); document.body.appendChild(s);
        """, reply)
        time.sleep(1.5)
        s = state()
        check(label + ": passage is shown", s["passage_hidden"] is False, str(s))
        if "nothing" in label:
            check(label + ": overview box is hidden", s["overview_hidden"] is True, str(s))
        else:
            check(label + ": overview box stays, with Try again", s["overview_hidden"] is False and s["retry"], str(s))
finally:
    d.quit()
print("\nall passed" if not fails else "\n%d failed" % fails); sys.exit(1 if fails else 0)
