import asyncio
import os
import queue
import random
import re
import shutil
import subprocess
import sys
import time
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from playwright.async_api import async_playwright

from nexly_utils import log_activity, save_lead

# ==========================================
# REGEX & CONFIG (From Elite Scraper)
# ==========================================
EMAIL_REGEX = re.compile(r'[a-zA-Z0-9._%+-]+(?:\s*@\s*|\s*\[at\]\s*|\s*\(at\)\s*)[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}', re.IGNORECASE)
LINKEDIN_REGEX = re.compile(r"https?://(?:www\.)?linkedin\.com/in/[a-zA-Z0-9\-_%]+/?", re.IGNORECASE)
PHONE_REGEX = re.compile(r"(?:\+?1[\s\-.]?)?\(?\d{3}\)?[\s\-.]?\d{3}[\s\-.]?\d{4}")

CRAWL_KEYWORDS = ["contact", "about", "team", "staff", "meet", "owner", "leadership", "founder", "bio"]
JUNK_DOMAINS = {"example.com", "sentry.io", "wix.com", "google.com", "facebook.com", "instagram.com"}
JUNK_EMAIL_DOMAINS = {
    "example.com", "domain.com", "email.com", "yourdomain.com", "yourmail.com",
    "sentry.io", "wixpress.com", "sentry-next.wixpress.com", "test.com",
}
SEARCH_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}
NOMINATIM_HEADERS = {
    "User-Agent": "NexlyHunter/1.0 (local lead research)",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept": "application/json",
}

_PLAYWRIGHT_INSTALL_ATTEMPTED = False


class NexlyHunter:
    def __init__(self, headless=True, config=None):
        self.headless = headless
        self.config = config or {}
        self.playwright = None
        self.browser = None
        self.context = None
        self.user_agents = [
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ]
        self.frame_errors = 0

    async def _ensure_chromium(self):
        default_path = None
        try:
            default_path = self.playwright.chromium.executable_path
        except Exception:
            pass

        if default_path and os.path.exists(default_path):
            log_activity("Hunter", "Browser", f"Using Playwright Chromium: {default_path}")
            return default_path

        for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "chrome"):
            found = shutil.which(name)
            if found:
                log_activity("Hunter", "Browser", f"Using system Chromium: {found}")
                return found

        global _PLAYWRIGHT_INSTALL_ATTEMPTED
        if not _PLAYWRIGHT_INSTALL_ATTEMPTED:
            _PLAYWRIGHT_INSTALL_ATTEMPTED = True
            log_activity("Hunter", "Browser", "Chromium missing. Running playwright install chromium once.")
            await asyncio.to_thread(
                subprocess.run,
                [sys.executable, "-m", "playwright", "install", "chromium"],
                check=False,
            )

        try:
            default_path = self.playwright.chromium.executable_path
        except Exception:
            default_path = None
        if default_path and os.path.exists(default_path):
            log_activity("Hunter", "Browser", f"Installed Playwright Chromium: {default_path}")
            return default_path

        log_activity("Hunter", "Browser", "No Chromium executable found. HTTP fallback will be used.")
        return None

    async def start(self):
        log_activity("Hunter", "Engine", "Initializing Stealth Engine...")
        try:
            self.playwright = await async_playwright().start()
            executable = await self._ensure_chromium()

            headless = bool(self.headless)
            if not headless and (sys.platform.startswith("linux") or not os.environ.get("DISPLAY")):
                log_activity("Hunter", "Display", "No desktop display detected. Using headless live frames.")
                headless = True

            args = ["--disable-blink-features=AutomationControlled", "--no-sandbox"]
            if sys.platform.startswith("linux"):
                args.extend(["--disable-dev-shm-usage", "--disable-gpu"])

            launch_kwargs = {"headless": headless, "args": args}
            if executable:
                launch_kwargs["executable_path"] = executable

            self.browser = await self.playwright.chromium.launch(**launch_kwargs)
            self.context = await self.browser.new_context(
                viewport={"width": 1440, "height": 900},
                user_agent=random.choice(self.user_agents)
            )
            await self.context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
            log_activity("Hunter", "Engine", "Browser engine ready.")
        except Exception as exc:
            log_activity("Hunter", "Browser", f"Launch unavailable: {exc}. HTTP fallback ready.", "Error")
            await self.stop()
            self.playwright = None
            self.browser = None
            self.context = None

    async def stop(self):
        try:
            if self.browser:
                await self.browser.close()
        except Exception:
            pass
        try:
            if self.playwright:
                await self.playwright.stop()
        except Exception:
            pass
        log_activity("Hunter", "Engine", "Shutdown.")

    async def _emit_frame(self, page, screenshot_callback):
        if not screenshot_callback:
            return
        try:
            if page.is_closed():
                return
            frame = await page.screenshot(type="jpeg", quality=65)
            screenshot_callback(frame)
        except Exception as exc:
            self.frame_errors += 1
            if self.frame_errors <= 3:
                log_activity("Hunter", "Preview", f"Frame skipped: {exc}")

    def _clean_email(self, value):
        email = re.sub(r"\s+", "", str(value or "")).lower()
        if not re.match(r"^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$", email):
            return None
        domain = email.split("@", 1)[1]
        if any(junk in domain for junk in JUNK_EMAIL_DOMAINS):
            return None
        if domain.endswith((".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")):
            return None
        return email

    def _clean_phone(self, value):
        phone = re.sub(r"\s+", " ", str(value or "")).strip()
        if len(re.sub(r"\D", "", phone)) < 10:
            return None
        return phone

    def _extract_contacts(self, html, page_url=""):
        soup = BeautifulSoup(html or "", "html.parser")
        contacts = {"emails": set(), "linkedin": set(), "phones": set()}

        for link in soup.select('a[href^="mailto:"]'):
            href = link.get("href", "")
            email = self._clean_email(href.split(":", 1)[-1].split("?", 1)[0])
            if email:
                contacts["emails"].add(email)

        text = soup.get_text(" ")
        for raw in EMAIL_REGEX.findall(text) + EMAIL_REGEX.findall(html or ""):
            email = self._clean_email(raw)
            if email:
                contacts["emails"].add(email)
        for raw in PHONE_REGEX.findall(text):
            phone = self._clean_phone(raw)
            if phone:
                contacts["phones"].add(phone)
        for url in LINKEDIN_REGEX.findall(html or ""):
            if urlparse(url).netloc.endswith("linkedin.com"):
                contacts["linkedin"].add(url)

        return {key: sorted(values) for key, values in contacts.items()}

    def _contact_links(self, html, page_url):
        soup = BeautifulSoup(html or "", "html.parser")
        base_domain = urlparse(page_url).netloc
        links = []
        for link in soup.find_all("a", href=True):
            href = link["href"].strip()
            label = link.get_text(" ", strip=True).lower()
            target = urljoin(page_url, href)
            parsed = urlparse(target)
            if parsed.scheme not in ("http", "https"):
                continue
            if parsed.netloc != base_domain:
                continue
            haystack = (href + " " + label).lower()
            if any(keyword in haystack for keyword in CRAWL_KEYWORDS):
                if target not in links:
                    links.append(target)
        return links[:4]

    def _fetch(self, url, timeout=12):
        response = requests.get(url, headers=SEARCH_HEADERS, timeout=timeout, allow_redirects=True)
        response.raise_for_status()
        content_type = response.headers.get("content-type", "")
        if "html" not in content_type.lower():
            return ""
        return response.text[:2_500_000]

    def _nominatim_search(self, niche, city, max_results=40):
        """Find real local businesses through OpenStreetMap Nominatim."""
        terms = [niche]
        if niche.upper().endswith("S"):
            terms.append(niche[:-1])
        areas = [city]
        if "new york" in city.lower():
            areas.extend(["Brooklyn", "Queens", "Manhattan", "Bronx", "Staten Island"])
        queries = []
        for term in dict.fromkeys(terms):
            for area in dict.fromkeys(areas):
                queries.append(f"{term} {area}")

        results = []
        seen = set()
        for query in queries:
            if len(results) >= max_results:
                break
            try:
                response = None
                for attempt in range(3):
                    response = requests.get(
                        "https://nominatim.openstreetmap.org/search",
                        params={
                            "q": query,
                            "format": "jsonv2",
                            "limit": 20,
                            "extratags": 1,
                        },
                        headers=NOMINATIM_HEADERS,
                        timeout=25,
                    )
                    if response.status_code == 200:
                        break
                    log_activity(
                        "Hunter",
                        "Fallback",
                        f"Nominatim status {response.status_code} for {query}; retrying.",
                    )
                    time.sleep(2 + attempt * 2)
                if response is None or response.status_code != 200:
                    continue
                for item in response.json():
                    tags = item.get("extratags") or {}
                    website = tags.get("website") or tags.get("contact:website") or tags.get("url") or ""
                    email = self._clean_email(tags.get("email") or tags.get("contact:email") or "")
                    phone = self._clean_phone(tags.get("phone") or tags.get("contact:phone") or "")
                    if website and not website.startswith(("http://", "https://")):
                        website = "https://" + website
                    if not website and not email:
                        continue
                    key = (website or email).lower()
                    if key in seen:
                        continue
                    seen.add(key)
                    results.append({
                        "url": website,
                        "title": (item.get("display_name") or "").split(",")[0].strip(),
                        "snippet": item.get("display_name") or "",
                        "email": email or "",
                        "phone": phone or "",
                    })
                    if len(results) >= max_results:
                        break
            except Exception as exc:
                log_activity("Hunter", "Fallback", f"Nominatim failed for {query}: {exc}", "Error")
            time.sleep(1.1)
        return results

    def _business_name(self, title, url):
        name = re.split(r"\s+[|\-]\s+", title or "")[0].strip()
        if len(name) < 3:
            name = urlparse(url).netloc.replace("www.", "").split(".")[0].replace("-", " ").title()
        return (name or "Unknown Business")[:120]

    def _http_hunt_sync(self, niche, city, limit, campaign_id, progress_callback=None):
        req_email = self.config.get("emails", True)
        req_phone = self.config.get("phones", False)
        req_li = self.config.get("linkedin", False)

        log_activity("Hunter", "Fallback", f"Searching local businesses for {niche} in {city}.")
        candidates = self._nominatim_search(niche, city, max_results=max(20, limit * 8))
        if not candidates:
            log_activity("Hunter", "Fallback", "No local business candidates found.", "Error")
            return 0

        found = 0
        seen_domains = set()
        for result in candidates:
            if found >= limit:
                break
            url = result.get("url") or ""
            domain = urlparse(url).netloc.lower().replace("www.", "") if url else ""
            key = domain or (result.get("email") or "").lower()
            if not key or key in seen_domains:
                continue
            if domain and any(junk in domain for junk in JUNK_DOMAINS):
                continue
            seen_domains.add(key)

            try:
                log_activity("Hunter", "Fallback", f"Scanning: {url or result.get('email')}")
                contacts = {"emails": [], "linkedin": [], "phones": []}
                if url:
                    html = self._fetch(url)
                    contacts = self._extract_contacts(html, url)
                    snippet_contacts = self._extract_contacts(result.get("snippet", ""), url)
                    for contact_key in contacts:
                        contacts[contact_key] = sorted(
                            set(contacts[contact_key]) | set(snippet_contacts[contact_key])
                        )
                if result.get("email"):
                    contacts["emails"] = sorted(set(contacts["emails"]) | {result["email"]})
                if result.get("phone"):
                    contacts["phones"] = sorted(set(contacts["phones"]) | {result["phone"]})

                if url and req_email and not contacts["emails"]:
                    for contact_url in self._contact_links(html, url):
                        try:
                            contact_html = self._fetch(contact_url)
                            extra = self._extract_contacts(contact_html, contact_url)
                            for key in contacts:
                                contacts[key] = sorted(set(contacts[key]) | set(extra[key]))
                            if contacts["emails"]:
                                break
                        except Exception as exc:
                            log_activity("Hunter", "Fallback", f"Contact page skipped: {contact_url} ({exc})")

                has_email = bool(contacts["emails"])
                has_phone = bool(contacts["phones"])
                has_li = bool(contacts["linkedin"])
                meets = True
                if req_email and not has_email:
                    meets = False
                if req_phone and not has_phone:
                    meets = False
                if req_li and not has_li:
                    meets = False
                if not meets:
                    log_activity("Hunter", "Skip", f"{key} (missing required contact data)")
                    continue

                lead_data = {
                    "campaign_id": campaign_id,
                    "business_name": self._business_name(result.get("title"), url),
                    "email": contacts["emails"][0] if has_email else "N/A",
                    "phone": contacts["phones"][0] if has_phone else "N/A",
                    "website": url or "N/A",
                    "linkedin_url": contacts["linkedin"][0] if has_li else "N/A",
                    "niche": niche,
                    "city": city,
                    "status": "Found",
                }
                if save_lead(lead_data):
                    found += 1
                    log_activity("Hunter", "Success", f"Fallback lead saved: {lead_data['business_name']}")
                    if progress_callback:
                        progress_callback(found / limit)
            except Exception as exc:
                log_activity("Hunter", "Fallback", f"Scan skipped: {url or result.get('email')} ({exc})")

        log_activity("Hunter", "Fallback", f"HTTP fallback complete. {found} leads captured.")
        return found

    async def http_hunt(self, niche, city, limit=10, campaign_id=None, progress_callback=None):
        updates = queue.Queue()
        task = asyncio.create_task(
            asyncio.to_thread(
                self._http_hunt_sync,
                niche,
                city,
                limit,
                campaign_id,
                updates.put,
            )
        )
        while not task.done():
            try:
                value = updates.get_nowait()
            except queue.Empty:
                await asyncio.sleep(0.2)
                continue
            if progress_callback:
                progress_callback(value)
        while True:
            try:
                value = updates.get_nowait()
            except queue.Empty:
                break
            if progress_callback:
                progress_callback(value)
        return await task

    async def recursive_web_crawler(self, start_url, screenshot_callback=None):
        results = {"emails": [], "linkedin": [], "phones": []}
        visited = set()
        base_domain = urlparse(start_url).netloc
        if not base_domain:
            return results

        pages_to_visit = [start_url]
        page = None
        try:
            page = await self.context.new_page()
            await page.goto(start_url, wait_until="domcontentloaded", timeout=20000)
            await self._emit_frame(page, screenshot_callback)
            links = await page.locator("a").all()
            for link in links:
                href = await link.get_attribute("href")
                if href:
                    full_url = urljoin(start_url, href)
                    if any(kw in full_url.lower() for kw in CRAWL_KEYWORDS) and urlparse(full_url).netloc == base_domain:
                        pages_to_visit.append(full_url)
        except Exception as exc:
            log_activity("Hunter", "Crawl", f"Seed page skipped: {start_url} ({exc})")
        finally:
            if page:
                try:
                    await page.close()
                except Exception:
                    pass

        pages_to_visit = list(dict.fromkeys(pages_to_visit))[:5]

        for url in pages_to_visit:
            if url in visited:
                continue
            visited.add(url)
            page = None
            try:
                page = await self.context.new_page()
                log_activity("Hunter", "Crawl", f"Scanning: {url}")
                await page.goto(url, wait_until="domcontentloaded", timeout=15000)
                await self._emit_frame(page, screenshot_callback)
                content = await page.content()
                contacts = self._extract_contacts(content, url)
                results["emails"].extend(contacts["emails"])
                results["linkedin"].extend(contacts["linkedin"])
                results["phones"].extend(contacts["phones"])
                if results["emails"] and results["linkedin"]:
                    break
            except Exception as exc:
                log_activity("Hunter", "Crawl", f"Page skipped: {url} ({exc})")
                continue
            finally:
                if page:
                    try:
                        await page.close()
                    except Exception:
                        pass

        results["emails"] = sorted(set(results["emails"]))
        results["linkedin"] = sorted(set(results["linkedin"]))
        results["phones"] = sorted(set(results["phones"]))
        return results

    async def _browser_hunt(self, niche, city, limit, campaign_id, progress_callback, screenshot_callback):
        page = await self.context.new_page()
        query = f"{niche} in {city}"
        url = f"https://www.google.com/maps/search/{query.replace(' ', '+')}"
        found_leads = 0
        processed_names = set()

        req_email = self.config.get("emails", True)
        req_phone = self.config.get("phones", False)
        req_li = self.config.get("linkedin", False)

        try:
            log_activity("Hunter", "Maps", f"Seeding Search: {query}")
            await page.goto(url, wait_until="domcontentloaded", timeout=30000)
            await asyncio.sleep(3)
            await self._emit_frame(page, screenshot_callback)

            for _ in range(5):
                try:
                    feed = page.locator('div[role="feed"]')
                    await feed.evaluate("el => el.scrollTop += 3000")
                    await asyncio.sleep(1.5)
                except Exception:
                    break
            await self._emit_frame(page, screenshot_callback)

            links = await page.locator("a.hfpxzc").all()
            log_activity("Hunter", "Radar", f"Acquired {len(links)} targets. Filtering...")

            for i in range(min(len(links), limit * 3)):
                if found_leads >= limit:
                    break
                try:
                    link = links[i]
                    name = await link.get_attribute("aria-label")
                    if not name or name in processed_names:
                        continue
                    processed_names.add(name)

                    log_activity("Hunter", "Target", f"Opening Case: {name}")
                    await link.click(timeout=5000)
                    await asyncio.sleep(2)
                    await self._emit_frame(page, screenshot_callback)

                    phone = "N/A"
                    try:
                        p_btn = page.locator('button[aria-label^="Phone:"]')
                        if await p_btn.count() > 0:
                            phone = (await p_btn.first.get_attribute("aria-label")).replace("Phone: ", "").strip()
                    except Exception:
                        pass

                    website = "N/A"
                    try:
                        w_link = page.locator('a[aria-label^="Website:"]')
                        if await w_link.count() > 0:
                            website = await w_link.first.get_attribute("href")
                    except Exception:
                        pass

                    intel = {"emails": [], "linkedin": [], "phones": [phone] if phone != "N/A" else []}
                    if website != "N/A":
                        log_activity("Hunter", "DeepScan", f"Running recursive crawl on {website}")
                        deep_data = await self.recursive_web_crawler(website, screenshot_callback)
                        intel["emails"].extend(deep_data["emails"])
                        intel["linkedin"].extend(deep_data["linkedin"])
                        intel["phones"].extend(deep_data["phones"])

                    has_email = len(intel["emails"]) > 0
                    has_phone = len(intel["phones"]) > 0
                    has_li = len(intel["linkedin"]) > 0

                    meets = True
                    if req_email and not has_email:
                        meets = False
                    if req_phone and not has_phone:
                        meets = False
                    if req_li and not has_li:
                        meets = False

                    if meets:
                        lead_data = {
                            "campaign_id": campaign_id,
                            "business_name": name,
                            "email": intel["emails"][0] if has_email else "N/A",
                            "phone": intel["phones"][0] if has_phone else "N/A",
                            "website": website,
                            "linkedin_url": intel["linkedin"][0] if has_li else "N/A",
                            "niche": niche,
                            "city": city,
                            "status": "Found",
                        }
                        if save_lead(lead_data):
                            found_leads += 1
                            log_activity("Hunter", "Success", f"Lead Saved: {name}")
                            if progress_callback:
                                progress_callback(found_leads / limit)
                    else:
                        log_activity("Hunter", "Skip", f"{name} (Missing required data)")

                except Exception as exc:
                    log_activity("Hunter", "Target", f"Target skipped: {exc}")
                    continue
        finally:
            try:
                await page.close()
            except Exception:
                pass

        return found_leads

    async def hunt(self, niche, city, limit=10, campaign_id=None, progress_callback=None, screenshot_callback=None):
        """Run the browser hunt, then fall back to HTTP search when needed."""
        if not self.context:
            log_activity("Hunter", "Fallback", "Browser context unavailable. Starting HTTP search fallback.")
            found = await self.http_hunt(niche, city, limit, campaign_id, progress_callback)
            log_activity("Hunter", "Mission", f"Mission Complete. {found} leads captured.")
            return found

        try:
            found = await self._browser_hunt(
                niche, city, limit, campaign_id, progress_callback, screenshot_callback
            )
        except Exception as exc:
            log_activity("Hunter", "Browser", f"Browser hunt failed: {exc}. Starting HTTP fallback.", "Error")
            found = 0

        if found == 0:
            log_activity("Hunter", "Fallback", "Browser hunt returned 0 leads. Starting HTTP search fallback.")
            found = await self.http_hunt(niche, city, limit, campaign_id, progress_callback)

        log_activity("Hunter", "Mission", f"Mission Complete. {found} leads captured.")
        return found
