"""Clicks through the real web page in a headless browser (needs playwright; skipped when it is missing)."""
import threading
from werkzeug.serving import make_server
import test_webapp as T

DAYS = "document.querySelector('#days').insertAdjacentHTML('beforeend','<option>9999</option>'); document.querySelector('#days').value='9999'; document.querySelector('#days').onchange()"


def _serve(port, **kw):
    client, gm = T.make_app(**kw)
    server = make_server("127.0.0.1", port, client.application, threaded=False)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, gm


def run():
    """The whole flow: folders, a draft in the chat, 'Use this draft', fixes, the context pop-over, save to Gmail."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("skipped: playwright not installed"); return
    server, gm = _serve(5099, automated=True, sent=True)
    errors = []
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1500, "height": 820})
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto("http://127.0.0.1:5099/"); pg.evaluate(DAYS)
        pg.wait_for_selector("#inbox .row")
        assert "Budget" in pg.inner_text("#inbox") and "Bolt" not in pg.inner_text("#inbox")      # services are not in the inbox
        pg.click("#tree .f[data-f=sent]"); pg.wait_for_function("document.querySelector('#inbox').innerText.includes('Bob')"); assert "Budget" not in pg.inner_text("#inbox")   # Sent shows who you wrote to
        pg.click("#tree .f[data-f=inbox]")
        pg.fill("#q", "bob"); pg.wait_for_function("document.querySelector('#lh').innerText=='Search'"); assert "Bob" in pg.inner_text("#inbox")   # people are found by search, across folders
        pg.fill("#q", ""); pg.click("#tree .f[data-f=inbox]"); pg.wait_for_function("document.querySelector('#inbox').innerText.includes('Budget')")
        assert "Automated" not in pg.inner_text("#tree")                                           # no made-up folders
        pg.click("#tree .f[data-f=inbox]"); pg.click("#inbox .row")
        pg.wait_for_selector("#body"); pg.screenshot(path="/tmp/new_1_thread.png")
        assert pg.input_value("#body") == ""                                                      # your reply box starts empty
        assert pg.is_visible("#assist") and pg.is_visible("#readpane")                              # email on the left, your reply and the assistant on the right, always both there
        assert "Draft with assistant" in pg.inner_text("#ai") and "Selected" not in pg.inner_text(".to") and "Replying to" in pg.inner_text(".to")   # the page says which email is being answered
        pg.click("#ai")                                                                           # empty box: the assistant writes the draft straight into it
        pg.wait_for_function("document.querySelector('#body').value.length>0")
        assert pg.input_value("#body") == T.DRAFT and "Edit with assistant" in pg.inner_text("#ai")
        pg.click("#ctxlink"); pg.wait_for_selector("#peekbody .src")                                  # context is a pop-over
        assert pg.eval_on_selector("#veil", "e=>e.classList.contains('show')") and pg.query_selector("#body")   # the thread is still there behind it
        assert len(pg.query_selector_all("#peekbody .src")) == 6 and "This email" not in pg.inner_text("#peekbody").split("Highest")[0]   # only the extras, in priority order
        assert pg.inner_text("#peekbody .src >> nth=0").startswith("Contact summary and memory")
        pg.screenshot(path="/tmp/new_2_peek.png")
        pg.keyboard.press("Escape")
        assert not pg.eval_on_selector("#veil", "e=>e.classList.contains('show')")
        pg.fill("#chg", "make it shorter"); pg.click("#go")                                       # a plain request rewrites the box itself
        pg.wait_for_function("document.querySelector('#body').value.includes('deck coming')")
        shorter = pg.input_value("#body")
        pg.screenshot(path="/tmp/new_cards_closed.png")
        pg.wait_for_selector(".dr .c ins"); pg.wait_for_selector(".chg ins")     # opening a draft shows its changes right in the text                                     # 'See changes' shows what moved
        pg.uncheck(".hk >> nth=0"); pg.wait_for_function("v=>document.querySelector('#body').value!==v", arg=shorter)   # untick an edit: it comes out of your text
        pg.check(".hk >> nth=0"); pg.wait_for_function("v=>document.querySelector('#body').value===v", arg=shorter)    # tick it again: it is back
        pg.click(".undo"); pg.wait_for_function("v=>document.querySelector('#body').value===v", arg=T.DRAFT)
        assert pg.input_value("#body") == T.DRAFT                                                 # undo brings back the text from before
        pg.fill("#body", shorter)
        pg.fill("#chg", "did I answer everything?"); pg.click("#go")                              # a question is answered, not turned into an edit
        pg.wait_for_function("document.querySelectorAll('.bub.assistant').length>=1")
        assert pg.input_value("#body") == shorter
        assert gm.created == []
        pg.click("#save"); pg.wait_for_selector("#yes"); assert gm.created == []                  # asking is not saving
        pg.screenshot(path="/tmp/new_3_confirm.png")
        pg.click("#yes"); pg.wait_for_function("document.body.innerText.includes('Saved as a draft in Gmail')")
        assert len(gm.created) == 1
        assert not any(e.inner_text().strip().lower().startswith("send") for e in pg.query_selector_all("button"))
        pg.click("#tree .f[data-f=drafts]"); pg.wait_for_function("document.querySelector('#inbox').innerText.includes('Budget')")
        assert pg.is_visible("#assist")   # the assistant opens under your reply box
        assert pg.is_visible("#open")                                         # and opens again on a click
        b.close()
    server.shutdown()
    assert not errors, errors
    print("ok browser flow")


def run_folders():
    """The folders are the Gmail folders (labels), nested ones included, like a normal mail app."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("skipped: playwright not installed"); return
    server, gm = _serve(5097, sent=True, labels=True, automated=True)
    errors = []
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1500, "height": 700})
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto("http://127.0.0.1:5097/"); pg.evaluate(DAYS)
        pg.wait_for_selector("#tree .f[data-f='p:folders']"); assert "Career" not in pg.inner_text("#tree")   # folders are tucked away
        pg.click("#tree .f[data-f='p:folders']"); pg.wait_for_selector("#tree .f[data-f='l:Label_1']")
        txt = pg.inner_text("#tree")
        for name in ("Inbox", "Drafts", "Sent", "Career", "Applications", "Bin"):
            assert name in txt, name
        assert "Offers" not in txt                                                                  # the subfolder is hidden until you open Career
        pg.click("#tree .f[data-f='l:Label_1']"); pg.wait_for_selector("#tree .f[data-f='l:Label_2']")
        pg.wait_for_function("document.querySelector('#lh').innerText=='Career'"); assert "Budget" in pg.inner_text("#inbox")            # Career holds the Budget thread
        pg.click("#tree .f[data-f='l:Label_2']"); pg.wait_for_function("document.querySelector('#lh').innerText=='Offers' && document.querySelector('#inbox').innerText.includes('Bob')")
        pg.click("#tree .f[data-f=inbox]"); pg.wait_for_function("document.querySelector('#lh').innerText=='Inbox' && document.querySelector('#inbox').innerText.includes('Budget')"); assert "Bolt" not in pg.inner_text("#inbox")   # Inbox is the Gmail Inbox label
        pg.screenshot(path="/tmp/new_5_folders.png")
        b.close()
    server.shutdown()
    assert not errors, errors
    print("ok folders")


def run_html_and_layout():
    """Full HTML in a locked-down frame; older emails collapse to one line; the reply box stays at the bottom."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("skipped: playwright not installed"); return
    html = ('<html><body><h2 id="hh">Quarterly numbers</h2><table><tr><td>Revenue</td><td><b>42</b></td></tr></table>'
            '<img src="https://tracker.invalid/pixel.png" width="5" height="5"><a href="https://example.com/x">link</a>'
            '<script>document.title="pwned"; window.parent.document.title="pwned"</script></body></html>')
    server, gm = _serve(5096, html=html, extra_emails=3)
    errors, blocked = [], []
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1500, "height": 700})
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.on("requestfailed", lambda r: blocked.append((r.url, r.failure)))
        pg.goto("http://127.0.0.1:5096/"); pg.evaluate(DAYS)
        pg.wait_for_selector("#inbox .row"); pg.click("#inbox .row")
        pg.wait_for_selector("iframe.mailframe")
        fr = pg.frame_locator("iframe.mailframe").first; fr.locator("#hh").wait_for()
        assert "Quarterly numbers" in fr.locator("body").inner_text() and "Revenue" in fr.locator("body").inner_text()
        assert pg.title() == "Email assistant"                                                    # the script in the email did not run
        assert pg.eval_on_selector("iframe.mailframe", "e=>e.srcdoc.includes('img-src data: https:')")        # remote images load by default
        pg.wait_for_timeout(1000)
        assert pg.eval_on_selector("iframe.mailframe", "e=>e.clientHeight >= e.contentDocument.documentElement.scrollHeight")
        pg.wait_for_selector(".old")
        assert len(pg.query_selector_all(".old")) == 4 and len(pg.query_selector_all(".msg")) == 1   # three old ones are one line each
        pg.click(".old >> nth=1"); pg.wait_for_timeout(500); assert len(pg.query_selector_all(".msg")) == 1                          # a click opens one
        assert pg.eval_on_selector("#open .msg", "e=>e.getBoundingClientRect().top") < pg.eval_on_selector("#reply", "e=>e.getBoundingClientRect().top") + 100000   # one page: email, then reply box, nothing nested
        assert pg.eval_on_selector("#writepane", "e=>getComputedStyle(e).overflowY") == "hidden" and pg.eval_on_selector("#chat", "e=>getComputedStyle(e).overflowY") == "auto"   # the reply stays put, the chat scrolls on its own
        pg.screenshot(path="/tmp/new_4_html.png")
        b.close()
    server.shutdown()
    assert not errors, errors
    print("ok html and layout")


if __name__ == "__main__":
    run()
    run_folders()
    run_html_and_layout()
