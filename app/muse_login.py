"""Battle-tested headless Chromium/Edge auto-login for muse.ai (zero visible windows).

Supports:
- Email / mobile identifier detection across React hydration
- Multi-box & single-box 6-digit OTP via real keyboard events
- Multi-step 2FA Authenticator App / secondary password screens without dropping the browser session
- Full muse.ai cookie-jar scanning + diagnostic hints
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

from app.muse_cookies import extract_muse_header_from_jar, is_allowed_sso_domain, normalize_sso_jar
from app.proxy_utils import (
    Socks5AuthBridge,
    detect_region_lock_text,
    normalize_proxy_url,
    parse_playwright_proxy,
    region_to_browser_profile,
    sanitize_error_text,
)

log = logging.getLogger("majelis.muse_login")

LOGIN_URL = "https://muse.ai/"
WEBDRIVER_INIT = "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"

IDENTIFIER_SELECTORS: tuple[str, ...] = (
    'input[placeholder*="Mobile number or email" i]',
    'input[aria-label*="Mobile number or email" i]',
    'input[placeholder*="Nomor ponsel atau email" i]',
    'input[aria-label*="Nomor ponsel atau email" i]',
    'input[placeholder*="Email" i]',
    'input[autocomplete="username webauthn"]',
    'input[autocomplete="username"]',
    'input[inputmode="email"]',
    'input[type="email"]',
    '[data-testid="native-auth-access-pane"] input[type="text"]',
)

CONTINUE_SELECTORS: tuple[str, ...] = (
    'button:has-text("Continue")',
    'button:has-text("Lanjutkan")',
    'button:has-text("Next")',
    'button:has-text("Berikutnya")',
    'button[type="submit"]',
)

CODE_CHOICE_SELECTORS: tuple[str, ...] = (
    'button:has-text("Use a code")',
    'button:has-text("verification code")',
    'button:has-text("Email me a code")',
    'button:has-text("Send code")',
    'button:has-text("Kirim kode")',
    'a:has-text("Use a code")',
)

CODE_SELECTORS: tuple[str, ...] = (
    'input[autocomplete="one-time-code"]',
    'input[inputmode="numeric"]',
    'input[name="code"]',
    'input[aria-label*="code" i]',
    'input[placeholder*="code" i]',
    'input[placeholder*="kode" i]',
    'input[maxlength="6"]',
    'input[aria-label*="digit" i]',
    'input[placeholder*="Confirmation" i]',
)

PASSWORD_SELECTORS: tuple[str, ...] = ('input[type="password"]',)
BOX_SELECTOR = 'input[inputmode="numeric"], input[aria-label*="digit" i], input[maxlength="1"]'

SUBMIT_SELECTORS: tuple[str, ...] = (
    'button:has-text("Continue")',
    'button:has-text("Verify")',
    'button:has-text("Confirm")',
    'button:has-text("Submit")',
    'button:has-text("Log in")',
    'button:has-text("Sign in")',
    'button:has-text("Lanjutkan")',
    'button:has-text("Verifikasi")',
    'button:has-text("Masuk")',
    'button[type="submit"]',
)

TOTP_KEYWORDS: tuple[str, ...] = (
    "authenticator app",
    "two-factor",
    "2-factor",
    "confirmation code",
    "aplikasi autentikator",
    "autentikasi dua faktor",
)


class BrowserLoginError(RuntimeError):
    """Raised when automated headless login cannot proceed."""


@dataclass
class _LoginSession:
    session_id: str
    email: str
    stage: str = "code"
    proxy_url: str = ""
    created_at: float = field(default_factory=time.monotonic)
    pw: Any = None
    browser: Any = None
    context: Any = None
    page: Any = None
    bridge: Socks5AuthBridge | None = None


def extract_sso_cookie_jar(cookies: Iterable[dict]) -> list[dict[str, Any]]:
    raw = [c for c in cookies if isinstance(c, dict) and is_allowed_sso_domain(str(c.get("domain") or ""))]
    return normalize_sso_jar(raw)


def _extract_muse_cookies(cookies: Iterable[dict]) -> str:
    return extract_muse_header_from_jar(extract_sso_cookie_jar(cookies))


def detect_secondary_stage(hint: str, current_stage: str, *, has_password_input: bool = False) -> tuple[str, str] | None:
    """Detect whether muse.ai transitioned to a secondary 2FA Authenticator App or password step."""
    low = (hint or "").lower()
    if current_stage != "totp" and any(k in low for k in TOTP_KEYWORDS):
        return (
            "totp",
            "muse.ai meminta kode 6 digit dari Authenticator App (2FA). Masukkan kode 2FA di bawah lalu klik Selesaikan.",
        )
    if current_stage == "code" and has_password_input:
        return ("password", "muse.ai meminta password akun. Masukkan password lalu klik Selesaikan.")
    return None


async def _page_hint(page: Any) -> str:
    try:
        text = await page.locator("body").inner_text(timeout=2500)
        return " ".join(str(text).split())[:220]
    except Exception:
        return ""


async def _wait_visible(page: Any, selectors: Sequence[str], timeout_ms: int) -> str | None:
    deadline = time.monotonic() + max(0, timeout_ms) / 1000.0
    while True:
        for sel in selectors:
            try:
                loc = page.locator(sel).first
                if await loc.count() and await loc.is_visible():
                    return sel
            except Exception:
                continue
        if time.monotonic() >= deadline:
            return None
        await asyncio.sleep(0.25)


async def _click_any(page: Any, selectors: Sequence[str], timeout_ms: int) -> bool:
    sel = await _wait_visible(page, selectors, timeout_ms)
    if not sel:
        return False
    try:
        await page.locator(sel).first.click(timeout=10_000)
        return True
    except Exception:
        return False


async def _fill_stable(page: Any, selector: str, value: str) -> bool:
    loc = page.locator(selector).first
    try:
        await loc.click(timeout=8_000)
    except Exception:
        return False
    for attempt in range(2):
        try:
            await loc.fill("")
            await loc.press_sequentially(value, delay=35, timeout=12_000)
        except Exception:
            try:
                await loc.fill(value)
            except Exception:
                return False
        try:
            current = await loc.input_value(timeout=2_000)
        except Exception:
            return True
        if current == value:
            return True
        if attempt == 0:
            await asyncio.sleep(0.5)
            await loc.click(timeout=8_000)
    return False


async def _fill_code(page: Any, code: str) -> bool:
    """Fill 6-digit OTP/TOTP via real keyboard events so React controlled inputs fire onChange."""
    clean = "".join(code.split())
    try:
        boxes = page.locator(BOX_SELECTOR)
        count = await boxes.count()
        if count >= len(clean) and count >= 4:
            for idx, ch in enumerate(clean):
                box = boxes.nth(idx)
                await box.click(timeout=5_000)
                await box.fill("")
                await box.press_sequentially(ch, delay=30, timeout=5_000)
            await boxes.nth(len(clean) - 1).press("Enter")
            return True
    except Exception:
        pass
    sel = await _wait_visible(page, CODE_SELECTORS, 5_000)
    if sel and await _fill_stable(page, sel, clean):
        try:
            await page.locator(sel).first.press("Enter")
        except Exception:
            pass
        return True
    return False


async def _detect_step(page: Any, timeout_ms: int) -> str | None:
    sel = await _wait_visible(page, CODE_SELECTORS + PASSWORD_SELECTORS, timeout_ms)
    if not sel:
        return None
    if sel in PASSWORD_SELECTORS:
        return "password"
    hint = await _page_hint(page)
    if any(k in hint.lower() for k in TOTP_KEYWORDS):
        return "totp"
    return "code"


class BrowserLoginManager:
    def __init__(self, *, ttl_seconds: float = 360.0, completed_ttl_seconds: float = 120.0) -> None:
        self.ttl_seconds = ttl_seconds
        self.completed_ttl_seconds = completed_ttl_seconds
        self._sessions: dict[str, _LoginSession] = {}
        self._completed_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._sweeper: asyncio.Task | None = None

    def start_sweeper(self) -> None:
        if self._sweeper is None or self._sweeper.done():
            self._sweeper = asyncio.create_task(self._sweep_loop())

    def consume_completed(self, session_id: str) -> None:
        """Drop cached post-OTP cookies once account persistence succeeds."""
        self._completed_cache.pop(session_id, None)

    def _get_cached_completed(self, session_id: str) -> dict[str, Any] | None:
        hit = self._completed_cache.get(session_id)
        if not hit:
            return None
        ts, payload = hit
        if (time.monotonic() - ts) > self.completed_ttl_seconds:
            self._completed_cache.pop(session_id, None)
            return None
        return dict(payload)

    async def _sweep_loop(self) -> None:
        while True:
            await asyncio.sleep(30.0)
            now = time.monotonic()
            for sid in [k for k, s in self._sessions.items() if (now - s.created_at) > self.ttl_seconds]:
                await self.cancel(sid)
            for sid in [k for k, (ts, _) in self._completed_cache.items() if (now - ts) > self.completed_ttl_seconds]:
                self._completed_cache.pop(sid, None)

    async def _launch_browser(self, pw: Any, *, proxy: dict[str, str] | None = None) -> Any:
        args = [
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        if proxy:
            args.append("--force-webrtc-ip-handling-policy=disable_non_proxied_udp")
            args.append("--disable-features=WebRtcHideLocalIpsWithMdns")
        for channel in ("msedge", "chrome", None):
            try:
                kw: dict[str, Any] = {"headless": True, "args": args}
                if channel:
                    kw["channel"] = channel
                if proxy:
                    kw["proxy"] = proxy
                return await pw.chromium.launch(**kw)
            except Exception:
                continue
        raise BrowserLoginError("Tidak ada browser Edge/Chrome/Chromium headless yang tersedia.")

    async def _prepare_context(
        self, sess: _LoginSession, norm_proxy: str, region: str
    ) -> None:
        from playwright.async_api import async_playwright

        proxy_cfg, needs_bridge = parse_playwright_proxy(norm_proxy)
        if needs_bridge:
            sess.bridge = Socks5AuthBridge(norm_proxy)
            proxy_cfg = {"server": await sess.bridge.start()}
        sess.pw = await async_playwright().start()
        sess.browser = await self._launch_browser(sess.pw, proxy=proxy_cfg)
        ctx_kw: dict[str, Any] = {"viewport": {"width": 1280, "height": 800}}
        if norm_proxy:
            tz, loc = region_to_browser_profile(region or "US")
            ctx_kw.update(timezone_id=tz, locale=loc)
        sess.context = await sess.browser.new_context(**ctx_kw)

    async def _advance_to_code_step(self, page: Any, identifier: str) -> str:
        field_sel = await _wait_visible(page, IDENTIFIER_SELECTORS, 25_000)
        if not field_sel:
            hint = await _page_hint(page)
            reg_err = detect_region_lock_text(hint)
            if reg_err:
                raise BrowserLoginError(reg_err)
            raise BrowserLoginError(f"Kolom login muse.ai tidak muncul ({hint[:90] or 'timeout'}). Gunakan tab Tempel Cookie.")
        if not await _fill_stable(page, field_sel, identifier):
            raise BrowserLoginError("Gagal mengisi email di halaman muse.ai.")
        if not await _click_any(page, CONTINUE_SELECTORS, 10_000):
            await page.locator(field_sel).first.press("Enter")

        step = await _detect_step(page, 4_000)
        if step is None:
            await _click_any(page, CONTINUE_SELECTORS, 3_000)
            wait_ms = 15_000 if await _click_any(page, CODE_CHOICE_SELECTORS, 3_000) else 20_000
            step = await _detect_step(page, wait_ms)
        if step is None:
            hint = await _page_hint(page)
            raise BrowserLoginError(f"muse.ai belum pindah ke layar kode ({hint[:100]}). Coba ulangi atau pakai Tempel Cookie.")
        return step

    async def start(self, email: str, *, proxy_url: str = "", region: str = "") -> dict[str, Any]:
        identifier = email.strip()
        if not identifier:
            raise BrowserLoginError("Masukkan email atau nomor HP akun muse.ai.")
        try:
            norm_proxy = normalize_proxy_url(proxy_url) if (proxy_url or "").strip() else ""
        except ValueError as exc:
            raise BrowserLoginError(str(exc)) from exc
        try:
            import playwright.async_api  # noqa: F401
        except ImportError as exc:
            raise BrowserLoginError("Playwright belum terpasang; gunakan tab Tempel Cookie.") from exc

        sid = uuid.uuid4().hex[:16]
        sess = _LoginSession(session_id=sid, email=identifier, proxy_url=norm_proxy)
        try:
            await self._prepare_context(sess, norm_proxy, region)
            await sess.context.add_init_script(WEBDRIVER_INIT)
            sess.page = await sess.context.new_page()
            await sess.page.goto(LOGIN_URL, wait_until="load", timeout=45_000)
            try:
                await sess.page.wait_for_load_state("networkidle", timeout=5_000)
            except Exception:
                log.debug('suppressed exception', exc_info=True)
            await asyncio.sleep(0.6)
            step = await self._advance_to_code_step(sess.page, identifier)
            sess.stage = step
            self._sessions[sid] = sess
            return {"session_id": sid, "stage": step, "ttl_seconds": int(self.ttl_seconds)}
        except BrowserLoginError:
            await self._close_session(sess)
            raise
        except Exception as exc:
            await self._close_session(sess)
            raise BrowserLoginError(f"Gagal memulai login Muse: {sanitize_error_text(str(exc))}") from exc

    async def _fill_stage_secret(self, sess: _LoginSession, secret: str) -> bool:
        if sess.stage in ("code", "totp"):
            return await _fill_code(sess.page, secret)
        return bool(
            await _wait_visible(sess.page, PASSWORD_SELECTORS, 5_000)
            and await _fill_stable(sess.page, PASSWORD_SELECTORS[0], secret)
        )

    async def _wait_for_session_or_next_step(self, sess: _LoginSession, session_id: str) -> dict[str, Any] | None:
        nudged = False
        start_wait = time.monotonic()
        deadline = start_wait + 45.0
        while time.monotonic() < deadline:
            jar = extract_sso_cookie_jar(await sess.context.cookies())
            raw = extract_muse_header_from_jar(jar)
            if "hatch_sess=" in raw:
                used_proxy = sess.proxy_url
                used_email = sess.email
                done_payload = {"done": True, "cookies": raw, "sso_jar": jar, "proxy_url": used_proxy, "email": used_email}
                self._completed_cache[session_id] = (time.monotonic(), dict(done_payload))
                await self.cancel(session_id)
                return done_payload
            elapsed = time.monotonic() - start_wait
            if elapsed >= 2.5:
                hint = await _page_hint(sess.page)
                has_pw = bool(await _wait_visible(sess.page, PASSWORD_SELECTORS, 100))
                next_step = detect_secondary_stage(hint, sess.stage, has_password_input=has_pw)
                if next_step is not None:
                    next_stage, prompt = next_step
                    sess.stage = next_stage
                    sess.created_at = time.monotonic()
                    log.info("muse login transitioned to secondary stage=%s sid=%s", next_stage, session_id)
                    return {"done": False, "stage": next_stage, "session_id": session_id, "prompt": prompt}
            if not nudged and elapsed > 8.0:
                nudged = True
                await _click_any(sess.page, SUBMIT_SELECTORS, 1_500)
            await asyncio.sleep(0.5)
        return None

    async def complete(self, session_id: str, code_or_password: str) -> dict[str, Any]:
        """Submit OTP, password, or 2FA TOTP code (reuses cached cookies on rename retry)."""
        cached = self._get_cached_completed(session_id)
        if cached is not None:
            return cached
        sess = self._sessions.get(session_id)
        if not sess:
            raise BrowserLoginError("Sesi login kedaluwarsa. Klik Kirim Kode lagi.")
        secret = code_or_password.strip()
        if not secret:
            raise BrowserLoginError("Masukkan kode verifikasi atau password.")
        try:
            if not await self._fill_stage_secret(sess, secret):
                raise BrowserLoginError("Kolom kode/password tidak ditemukan. Klik Kirim Kode ulang.")
            await _click_any(sess.page, SUBMIT_SELECTORS, 3_000)
            result = await self._wait_for_session_or_next_step(sess, session_id)
            if result is not None:
                return result
            hint = await _page_hint(sess.page)
            names = [c.get("name") for c in await sess.context.cookies() if "muse.ai" in str(c.get("domain", ""))]
            log.warning("muse login timeout url=%s cookies=%s hint=%s", sess.page.url, names, hint)
            detail = f" [muse.ai: {hint[:110]}]" if hint else ""
            raise BrowserLoginError(
                f"hatch_sess belum muncul (cookies: {','.join(names) or 'kosong'}).{detail} "
                "Jika muse.ai meminta verifikasi tambahan/CAPTCHA, pakai tab Tempel Cookie."
            )
        except BrowserLoginError:
            raise
        except Exception as exc:
            await self.cancel(session_id)
            raise BrowserLoginError(f"Verifikasi login gagal: {exc}") from exc

    async def cancel(self, session_id: str) -> None:
        sess = self._sessions.pop(session_id, None)
        if sess:
            await self._close_session(sess)

    @staticmethod
    async def _close_session(sess: _LoginSession) -> None:
        for obj, method in (
            (sess.context, "close"),
            (sess.browser, "close"),
            (sess.pw, "stop"),
            (sess.bridge, "close"),
        ):
            if obj is not None:
                try:
                    await getattr(obj, method)()
                except Exception:
                    pass

    async def aclose(self) -> None:
        if self._sweeper and not self._sweeper.done():
            self._sweeper.cancel()
        for sid in list(self._sessions.keys()):
            await self.cancel(sid)


async def _poll_profile_cookies(ctx: Any, timeout_seconds: float) -> tuple[str, list[dict[str, Any]]] | None:
    deadline = time.monotonic() + min(8.0, timeout_seconds)
    while time.monotonic() < deadline:
        jar = extract_sso_cookie_jar(await ctx.cookies())
        hdr = extract_muse_header_from_jar(jar)
        if "hatch_sess=" in hdr:
            return hdr, jar
        await asyncio.sleep(0.6)
    return None


async def _close_profile_resources(ctx: Any, pw: Any, bridge: Socks5AuthBridge | None) -> None:
    for obj, method in ((ctx, "close"), (pw, "stop"), (bridge, "close")):
        if obj is None:
            continue
        try:
            await getattr(obj, method)()
        except Exception:
            pass


async def _open_persistent_ctx(profile_dir: Path, proxy_url: str, region: str) -> tuple[Any, Any, Socks5AuthBridge | None]:
    from playwright.async_api import async_playwright

    norm_proxy = normalize_proxy_url(proxy_url) if (proxy_url or "").strip() else ""
    proxy_cfg, needs_bridge = parse_playwright_proxy(norm_proxy)
    bridge = Socks5AuthBridge(norm_proxy) if needs_bridge else None
    if bridge is not None:
        proxy_cfg = {"server": await bridge.start()}
    pw = await async_playwright().start()
    launch_kw: dict[str, Any] = {
        "headless": True,
        "args": ["--disable-blink-features=AutomationControlled", "--no-first-run"],
        "viewport": {"width": 1280, "height": 800},
    }
    if proxy_cfg:
        tz, loc = region_to_browser_profile(region or "US")
        launch_kw.update(proxy=proxy_cfg, timezone_id=tz, locale=loc)
    ctx = await pw.chromium.launch_persistent_context(str(profile_dir), **launch_kw)
    return ctx, pw, bridge


async def refresh_from_persistent_profile(
    profile_dir: Path,
    *,
    proxy_url: str = "",
    region: str = "US",
    timeout_seconds: float = 12.0,
) -> tuple[str, list[dict[str, Any]]] | None:
    """Headlessly open one account's persistent Chromium profile to let AYMH silently refresh cookies."""
    if not profile_dir.is_dir():
        return None
    bridge: Socks5AuthBridge | None = None
    pw: Any = None
    ctx: Any = None
    try:
        ctx, pw, bridge = await _open_persistent_ctx(profile_dir, proxy_url, region)
        await ctx.add_init_script(WEBDRIVER_INIT)
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=int(timeout_seconds * 1000))
        return await _poll_profile_cookies(ctx, timeout_seconds)
    except Exception as exc:
        log.debug("persistent profile refresh failed: %s", sanitize_error_text(str(exc)))
        return None
    finally:
        await _close_profile_resources(ctx, pw, bridge)
