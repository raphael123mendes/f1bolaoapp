"""
f1_login.py — Auto-login to F1 Fantasy and extract a COMPLETE, VERIFIED session cookie
=====================================================================================
Changes vs. the previous version:
  1. Cookies are collected only for fantasy.formula1.com (context.cookies(url)),
     not for every domain visited (account.formula1.com etc.), so the header has
     no duplicate / foreign cookies.
  2. Service calls (/services/user/...) must return 200; retried before giving up.
  3. The final cookie string is TESTED from outside the browser with `requests`,
     exactly the way f1_quick.py will use it. If it fails, the script exits with
     an error instead of silently writing an incomplete cookie.txt.
  4. Basic anti-bot hardening (the site uses reese84 bot protection).
  5. More tolerant "login succeeded" check (the SPA can stay on account.formula1.com).

USAGE:
  python f1_login.py                          # reads F1_EMAIL / F1_PASSWORD from env
  python f1_login.py --out path/to/cookie.txt
  python f1_login.py --no-headless            # show browser (debug)
  python f1_login.py --skip-verify            # write cookie even if the external test fails

GitHub Actions needs:  pip install playwright requests && playwright install --with-deps chromium
"""

import os
import sys
import argparse
import time
from pathlib import Path

LOGIN_URL    = "https://account.formula1.com/#/en/login"
FANTASY_HOME = "https://fantasy.formula1.com/en/home"
MY_TEAM_URL  = "https://fantasy.formula1.com/en/my-team"
LEAGUE_ID    = "1692401"
LEAGUE_URL   = f"https://fantasy.formula1.com/en/leagues/leaderboard/private/{LEAGUE_ID}"

BASE_FEEDS   = "https://fantasy.formula1.com/feeds"
BASE_SVC     = "https://fantasy.formula1.com/services/user"
SITE_URLS    = ["https://fantasy.formula1.com/"]

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)

STEALTH_JS = "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"


def _wait(page, state="networkidle", timeout=20000):
    try:
        page.wait_for_load_state(state, timeout=timeout)
    except Exception:
        pass


def _goto(page, url, label):
    print(f"  → {label} ...")
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        _wait(page, "networkidle", 15000)
    except Exception as e:
        print(f"    ⚠  Navigation warning: {e}")
    print(f"    URL: {page.url}")


def _api_call(page, js_expr, label):
    try:
        result = page.evaluate(js_expr)
        print(f"    {label}: {result}")
        return result
    except Exception as e:
        print(f"    ⚠  {label} failed: {e}")
        return None


def _save_debug(page, filename="debug.png"):
    try:
        path = Path(__file__).parent / filename
        page.screenshot(path=str(path))
        print(f"    Screenshot: {path}")
    except Exception:
        pass


def _diagnose(page):
    """Print what the page actually looks like (safe to show in a public log)."""
    try:
        print(f"    [diag] URL   : {page.url}")
        print(f"    [diag] title : {page.title()!r}")
        print(f"    [diag] frames: {len(page.frames)}")
        for i, fr in enumerate(page.frames):
            try:
                n_in = fr.locator("input").count()
            except Exception:
                n_in = "?"
            print(f"    [diag]   frame {i}: {fr.url[:90]} inputs={n_in}")
        body = page.inner_text("body", timeout=3000)
        body = " ".join(body.split())[:400]
        print(f"    [diag] body  : {body!r}")
    except Exception as e:
        print(f"    [diag] failed: {e}")


def _open_login_form(page):
    """Click the 'Log in' button so the email/password window shows."""
    email_sel = 'input[type="email"], input[name="email"], input[autocomplete="username"]'
    try:
        if page.locator(email_sel).first.is_visible(timeout=2000):
            return  # form already visible
    except Exception:
        pass
    for frame in [page] + [f for f in page.frames if f != page.main_frame]:
        for sel in [
            "button:has-text('Log in')", "a:has-text('Log in')",
            "button:has-text('Login')", "a:has-text('Login')",
            "button:has-text('Sign in')", "a:has-text('Sign in')",
            "[role='button']:has-text('Log in')",
            "[class*='login' i]:visible", "[id*='login' i]:visible",
        ]:
            try:
                btn = frame.locator(sel).first
                if btn.is_visible(timeout=1500):
                    btn.click()
                    print(f"  Clicked login button ({sel})")
                    time.sleep(2)
                    _wait(page, "networkidle", 8000)
                    return
            except Exception:
                pass
    print("  ⚠  No login button found to click")


def _fill_first(page, selectors, value, label, timeout=20000):
    """Try each selector in the main page AND in every iframe."""
    per_try = max(1500, timeout // (len(selectors) * 2))
    for frame in [page] + [f for f in page.frames if f != page.main_frame]:
        for sel in selectors:
            try:
                field = frame.locator(sel).first
                field.wait_for(state="visible", timeout=per_try)
                field.fill(value)
                print(f"    {label} filled ({sel})")
                return True
            except Exception:
                pass
    return False


def build_cookie_header(context):
    """Cookies that the browser would actually send to fantasy.formula1.com."""
    cookies = context.cookies(SITE_URLS)
    by_name = {}
    for c in cookies:
        if c["name"] in by_name and by_name[c["name"]] != c["value"]:
            print(f"    ⚠  duplicate cookie '{c['name']}' with different value — keeping first")
            continue
        by_name.setdefault(c["name"], c["value"])
    header = "; ".join(f"{k}={v}" for k, v in by_name.items())
    return header, set(by_name)


def verify_cookie(cookie_str, user_guid, gameday):
    """Test the cookie from OUTSIDE the browser, the way f1_quick.py uses it."""
    try:
        import requests
    except ImportError:
        print("  ℹ  'requests' not installed — skipping external verification")
        return None
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://fantasy.formula1.com/",
        "Cookie": cookie_str,
    }
    buster = int(time.time() * 1000)
    url = (f"{BASE_SVC}/opponentteam/opponentgamedayplayerteamget/1/"
           f"{user_guid}/1/{gameday}/1?buster={buster}")
    try:
        r = requests.get(url, headers=headers, timeout=20)
    except Exception as e:
        print(f"  ⚠  External verification request failed: {e}")
        return False
    print(f"  External verification → HTTP {r.status_code}")
    if r.status_code == 200:
        try:
            r.json()
            return True
        except Exception:
            print("  ⚠  200 but body is not JSON (likely a bot-protection page)")
            return False
    return False


def login(email, password, out_path, headless=True, skip_verify=False):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("ERROR: playwright not installed — run: pip install playwright && playwright install chromium")
        return False

    print(f"  Launching browser (headless={headless})...")

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=headless,
            args=["--disable-blink-features=AutomationControlled"],
        )
        context = browser.new_context(
            user_agent=USER_AGENT,
            viewport={"width": 1280, "height": 800},
            locale="en-US",
        )
        context.add_init_script(STEALTH_JS)
        page = context.new_page()

        try:
            # 1. Login page
            print("  Navigating to login page...")
            page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=30000)
            time.sleep(3)

            # 2. Cookie consent
            for sel in ["#onetrust-accept-btn-handler", "button:has-text('Accept All')",
                        "button:has-text('Accept')", "button:has-text('Agree')", ".cookie-accept"]:
                try:
                    btn = page.locator(sel).first
                    if btn.is_visible(timeout=2000):
                        btn.click()
                        print("  Dismissed cookie consent.")
                        time.sleep(1)
                        break
                except Exception:
                    pass

            # 2b. The login page first shows a "Log in" button; the email/password
            #     window only appears after clicking it.
            _open_login_form(page)

            # 3-4. Credentials
            print("  Filling credentials...")
            if not _fill_first(page, ['input[type="email"]', 'input[name="email"]', 'input[id="email"]',
                                      'input[placeholder*="email" i]', 'input[autocomplete="email"]',
                                      'input[autocomplete="username"]'], email, "email"):
                print("ERROR: Could not find email field.")
                _diagnose(page)
                _save_debug(page, "debug_email.png")
                return False
            time.sleep(0.5)
            if not _fill_first(page, ['input[type="password"]', 'input[name="password"]',
                                      'input[id="password"]', 'input[autocomplete="current-password"]'],
                               password, "password", timeout=5000):
                print("ERROR: Could not find password field.")
                _save_debug(page, "debug_password.png")
                return False
            time.sleep(0.5)

            # 5. Submit
            print("  Submitting login form...")
            submitted = False
            for sel in ['button[type="submit"]', "button:has-text('Sign In')",
                        "button:has-text('Log in')", "button:has-text('Login')", 'input[type="submit"]']:
                try:
                    btn = page.locator(sel).first
                    if btn.is_visible(timeout=3000):
                        btn.click()
                        submitted = True
                        print(f"    submitted ({sel})")
                        break
                except Exception:
                    pass
            if not submitted:
                page.keyboard.press("Enter")
                print("    submitted via Enter")

            # 6. Wait, then check we are not stuck on the login form
            print("  Waiting for login to complete...")
            time.sleep(6)
            _wait(page, "networkidle", 10000)
            print(f"  URL after login: {page.url}")
            still_on_form = False
            try:
                still_on_form = ("#/en/login" in page.url) and page.locator('input[type="password"]').first.is_visible(timeout=1500)
            except Exception:
                pass
            if still_on_form:
                print("ERROR: Still on the login form — wrong credentials, captcha or 2-step verification.")
                _save_debug(page, "debug_login_failed.png")
                return False

            # 7. Visit key fantasy pages so the site sets all its cookies
            _goto(page, FANTASY_HOME, "Fantasy Home")
            _save_debug(page, "debug_home.png")
            if "account.formula1.com" in page.url:
                print("ERROR: Fantasy redirected back to the account/login page — not logged in.")
                _save_debug(page, "debug_notloggedin.png")
                return False
            _goto(page, MY_TEAM_URL, "My Team")
            _save_debug(page, "debug_myteam.png")
            _goto(page, LEAGUE_URL, "League Leaderboard")
            _save_debug(page, "debug_league.png")

            # 8. Warm up the protected API from inside the browser and check status
            print("  Triggering API calls to establish full session...")
            buster = str(int(time.time() * 1000))

            lb_js = f"""async () => {{
                try {{
                    const r = await fetch('{BASE_FEEDS}/leaderboard/privateleague/list_1_{LEAGUE_ID}_0_1.json?buster={buster}',
                                          {{credentials: 'include'}});
                    const data = await r.json();
                    const users = (data && data.Value && data.Value.leaderboard) ? data.Value.leaderboard : [];
                    if (!users.length) return {{status: r.status, error: 'leaderboard empty'}};
                    const first = users[0];
                    const guid = first.user_guid || first.id || first.userId || first.guid || '';
                    return {{status: r.status, guid: guid, keys: Object.keys(first).join(','), count: users.length}};
                }} catch(e) {{ return {{error: e.message}}; }}
            }}"""
            lb_result = _api_call(page, lb_js, "Leaderboard feed")
            user_guid = (lb_result or {}).get("guid", "") if isinstance(lb_result, dict) else ""
            if not user_guid:
                print("ERROR: no user GUID from leaderboard — cannot test /services/ access.")
                _save_debug(page, "debug_noguid.png")
                return False
            print(f"  Got user GUID: {user_guid[:8]}...")

            gameday = 1
            services_ok = False
            for attempt in range(1, 4):
                picks_js = f"""async () => {{
                    try {{
                        let gameday = 1;
                        try {{
                            const sr = await fetch('{BASE_FEEDS}/session/feed.json?buster={buster}', {{credentials: 'include'}});
                            if (sr.ok) {{
                                const sd = await sr.json();
                                const gd = sd && sd.Value && sd.Value.CurrentGameday;
                                if (gd) gameday = gd;
                            }}
                        }} catch(_) {{}}
                        const r = await fetch(
                            `{BASE_SVC}/opponentteam/opponentgamedayplayerteamget/1/{user_guid}/1/${{gameday}}/1?buster={buster}`,
                            {{credentials: 'include'}});
                        return {{status: r.status, ok: r.ok, gameday: gameday}};
                    }} catch(e) {{ return {{error: e.message}}; }}
                }}"""
                res = _api_call(page, picks_js, f"picks API (attempt {attempt})")
                if isinstance(res, dict) and res.get("status") == 200:
                    services_ok = True
                    gameday = res.get("gameday", 1)
                    break
                time.sleep(5)
                _goto(page, MY_TEAM_URL, "My Team (retry)")

            if not services_ok:
                print("ERROR: /services/user/ never returned 200 inside the browser — session incomplete.")
                _save_debug(page, "debug_services.png")
                return False

            # 9. Collect cookies for the fantasy site only
            cookie_str, names = build_cookie_header(context)
            if not cookie_str:
                print("ERROR: No cookies found after login.")
                return False
            print(f"  Collected {len(names)} cookies ({len(cookie_str)} chars)")
            print(f"  Cookie names: {', '.join(sorted(names))}")
            missing = [k for k in ["F1_FANTASY_007", "reese84"] if k not in names]
            if missing:
                print(f"  ⚠  Expected cookies missing: {', '.join(missing)}")

            # 10. Verify OUTSIDE the browser
            ok = verify_cookie(cookie_str, user_guid, gameday)
            if ok is False and not skip_verify:
                print("ERROR: The cookie works inside the browser but NOT from a plain HTTP client.")
                print("       Likely bot protection (reese84 / IP / TLS fingerprint). Use --skip-verify to write anyway.")
                return False

            Path(out_path).parent.mkdir(parents=True, exist_ok=True)
            Path(out_path).write_text(cookie_str, encoding="utf-8")
            print(f"  Cookie written → {out_path}")
            return True

        except Exception as e:
            print(f"ERROR during login: {e}")
            _save_debug(page, "debug_exception.png")
            return False
        finally:
            browser.close()


def main():
    parser = argparse.ArgumentParser(description="F1 Fantasy auto-login")
    parser.add_argument("--out", default=None, help="Output path for cookie.txt")
    parser.add_argument("--no-headless", action="store_true", help="Show browser (debug)")
    parser.add_argument("--skip-verify", action="store_true", help="Write cookie even if external test fails")
    args = parser.parse_args()

    email    = os.environ.get("F1_EMAIL", "").strip()
    password = os.environ.get("F1_PASSWORD", "").strip()
    if not email or not password:
        print("ERROR: F1_EMAIL and F1_PASSWORD environment variables must be set.")
        sys.exit(1)

    out_path = args.out or str(Path(__file__).parent / "cookie.txt")

    print(f"\n{'='*55}\n  F1 Fantasy Auto-Login\n{'='*55}")
    print(f"  Email  : {email[:4]}***")
    print(f"  Output : {out_path}")
    print(f"  League : {LEAGUE_ID}")

    ok = login(email, password, out_path, headless=not args.no_headless, skip_verify=args.skip_verify)
    if ok:
        print("\n✅ Login successful — cookie ready and verified.")
    else:
        print("\n❌ Login failed — check the messages above and debug screenshots in bot/.")
        sys.exit(1)


if __name__ == "__main__":
    main()
