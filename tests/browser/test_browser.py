"""Exercise the deployed dashboard. A console test sends one CR at a login prompt."""

import os
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "https://127.0.0.1:8443"
NODE = BASE + "/api/v1/nodes/node-arm-01"
errors = []


def login(browser, role):
    page = browser.new_page(
        ignore_https_errors=True,
        http_credentials={
            "username": role,
            "password": Path("/passwords", role).read_text().strip(),
        },
        viewport={"width": 1440, "height": 1040},
    )
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(BASE, wait_until="domcontentloaded")
    page.locator(".chart").wait_for(timeout=15000)
    return page


def select(page, name):
    page.get_by_role("button", name=name, exact=True).click()


def readiness(page):
    assert page.locator(".readiness code").all_text_contents() == [
        "./labctl qualify doctor", "./labctl rollout doctor --live"
    ]
    assert page.locator("#readinessState").inner_text() == ""
    with page.expect_response(BASE + "/api/v1/readiness", timeout=20000) as pending:
        select(page, "Check readiness")
    response = pending.value
    assert response.request.method == "GET" and response.status == 200
    result = response.json()
    badge = page.locator("#readinessState .pill")
    badge.wait_for()
    assert badge.inner_text() == ("Ready" if result["ready"] else "Blocked")
    assert page.locator("#blockers li").all_text_contents() == result["blockers"]
    assert page.locator("#checkReadiness").is_enabled()


def console(page):
    frames, sent = [], []
    page.on("websocket", lambda ws: ws.on("framesent", lambda data: sent.append(data)))
    page.on("websocket", lambda ws: ws.on("framereceived", lambda data: frames.append(data)))
    page.locator("#connect").click()

    def received(text):
        for _ in range(100):
            if text in b"".join(frames):
                return
            page.wait_for_timeout(100)
        raise AssertionError(f"SOL did not return {text!r} in {len(frames)} frames")

    received(b"SOL Session operational")
    page.wait_for_timeout(750)
    frames.clear()
    page.locator(".xterm-helper-textarea").press("Enter")
    page.wait_for_timeout(500)
    assert "\r" in sent, (len(sent), errors)
    received(b"node-arm-01 login:")
    page.locator("#disconnect").click()
    print("Browser SOL connected and received a new guest login prompt")


with sync_playwright() as p:
    browser = p.chromium.launch(
        executable_path="/usr/bin/chromium", args=["--no-sandbox", "--disable-dev-shm-usage"]
    )
    page = login(browser, "admin")
    page.screenshot(path="/tmp/dashboard.png")
    for tab in [
        "Inventory",
        "Events",
        "Provisioning",
        "Workloads",
        "Faults",
        "Console",
        "Hosts",
        "Overview",
    ]:
        select(page, tab)
        if tab == "Inventory":
            page.locator("#fru pre").wait_for(timeout=10000)
            assert "node-arm-01" in page.locator("#fru").inner_text()
        if tab == "Console" and os.getenv("TEST_SOL") == "1":
            console(page)
        if tab == "Hosts":
            readiness(page)
    page.locator('[data-node="1"]').click()
    assert "node-x86-01" in page.locator("#current").inner_text()
    page.set_viewport_size({"width": 390, "height": 844})
    page.locator(".chart").wait_for(timeout=12000)
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    page.close()
    print("Chromium desktop and mobile navigation passed")
    for role in ("viewer", "operator"):
        page = login(browser, role)
        assert page.locator("#power").is_disabled() == (role == "viewer")
        select(page, "Faults")
        assert page.locator("#inject").is_disabled()
        denied = ["faults", "undeploy"]
        if role == "viewer":
            page.set_viewport_size({"width": 390, "height": 844})
            select(page, "Hosts")
            readiness(page)
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            assert page.request.get(NODE + "/console").status == 403
            denied.append("terminal")
        for action in denied:
            response = page.request.post(NODE + "/" + action, headers={"X-Lab": "1"}, data={})
            assert response.status == 403, (role, action, response.status)
        page.close()
    assert not errors, errors
    print("Dashboard role restrictions passed")
    browser.close()
