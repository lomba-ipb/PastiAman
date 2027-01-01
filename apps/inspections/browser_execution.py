"""Optional offline mobile tests, run explicitly with Django and Playwright."""

import os
from asyncio import Event, wait_for
from contextlib import asynccontextmanager
from datetime import timedelta
from urllib.parse import urlsplit

from asgiref.sync import sync_to_async
from django.contrib.staticfiles.finders import find
from django.test import Client
from playwright.async_api import async_playwright, expect

from integrations.gemini import GeminiConfigurationError, GeminiUnavailable

from . import services
from .test_agent import ANGLES, SCRATCH, view
from .test_execution_controls import ExecutionControlCase
from .test_quality import DAMAGED_SHOE, INTACT_SHOE


class MobileExecutionCase(ExecutionControlCase):
    async def dispatch(self, request, client=None):
        response = await sync_to_async((client or self.client).generic)(
            request.method, urlsplit(request.url).path, request.post_data_buffer or b"",
            content_type=request.headers.get("content-type", ""), HTTP_HX_REQUEST=request.headers.get("hx-request", ""),
        )
        self.requests.append((request.method, response.status_code))
        return response

    async def serve(self, route, client=None):
        request = route.request
        url = urlsplit(request.url)
        if url.netloc != "testserver":
            return await route.abort()
        if url.path.startswith("/static/"):
            return await route.fulfill(path=find(url.path[8:]))
        if url.path == self.page + "foto/":
            self.covers += 1
            return await route.fulfill(path=DAMAGED_SHOE)
        response = await self.dispatch(request, client)
        await route.fulfill(status=response.status_code, body=response.content, content_type=response["Content-Type"])

    async def open_tab(self, page, client=None):
        await page.route("**/*", lambda route: self.serve(route, client))
        await page.goto("http://testserver" + self.page)
        return page

    @asynccontextmanager
    async def mobile(self):
        self.requests, self.covers = [], 0
        errors = []
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL"))
            context = await browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
            context.on("weberror", lambda error: errors.append(error.error))
            context.set_default_timeout(6000)
            page = await context.new_page()
            await page.clock.install()
            await self.open_tab(page)
            yield page
            self.assertFalse(await page.evaluate("document.documentElement.scrollWidth > innerWidth"))
            self.assertEqual(errors, [])
            await browser.close()

    async def poll(self, page):
        settled = page.locator("#refresh:not(.htmx-settling) #updates")
        previous = await settled.element_handle()
        await page.clock.fast_forward(3100)
        await previous.wait_for_element_state("hidden")
        # A terminal update contains only a screen-reader label and has no visible box.
        await settled.wait_for(state="attached")


class MobileExecutionTests(MobileExecutionCase):
    async def test_one_click_six_views_and_one_cover(self):
        await sync_to_async(self.set_views)(ANGLES)
        self.storage.side_effect = [
            (DAMAGED_SHOE if angle == "right" else INTACT_SHOE).read_bytes() for angle in ANGLES
        ]
        self.inspect.side_effect = [view(a, defects=[SCRATCH] if a == "right" else []) for a in ANGLES]
        async with self.mobile() as page:
            await self.poll(page)
            self.assertEqual(self.requests, [("GET", 200)] * 2)
            await page.locator("#advance").click()
            await expect(page.locator("#guidance")).to_have_attribute("data-action", "READY_FOR_REVIEW")
            await expect(page.locator("#events li")).to_have_count(6)
            await expect(page.locator("#totals")).to_contain_text("1 temuan")
            self.assertEqual(self.requests[2:], [("POST", 204), ("GET", 200)] * 6)
            self.assertEqual(self.covers, 1)
            self.assertEqual(await self.Step.objects.acount(), 6)

    async def test_retry_only_after_server_deadline(self):
        self.inspect.side_effect = [GeminiUnavailable("busy", 90), view("right")]
        async with self.mobile() as page:
            await page.locator("#advance").click()
            await expect(page.locator("#updates")).to_have_attribute("data-execution", "WAIT")
            self.now += timedelta(seconds=89)
            await self.poll(page)
            self.assertEqual(self.inspect.call_count, 1)
            self.now += timedelta(seconds=1)
            await self.poll(page)
            await expect(page.locator("#guidance")).to_have_attribute("data-action", "NEEDS_EVIDENCE")
            self.assertEqual(self.inspect.call_count, 2)
            await expect(page.locator("#events li")).to_have_count(2)

    async def test_lease_race_resumes_same_photo_once_after_expiry(self):
        self.inspect.side_effect = GeminiConfigurationError("private")
        async with self.mobile() as page:
            await sync_to_async(services.acquire_presell_lease)(self.run, self.initial, now=self.now)
            await page.locator("#advance").click()
            await expect(page.locator("#updates")).to_have_attribute("data-execution", "WAIT")
            self.storage.assert_not_called()
            self.now += timedelta(seconds=60)
            await self.poll(page)
            await expect(page.locator("#guidance")).to_have_attribute("data-action", "FAILED")
            await expect(page.locator("#refresh [hx-get], #advance")).to_have_count(0)
            self.assertEqual(self.inspect.call_count, 1)

    async def test_reload_during_wait_requires_new_click(self):
        self.inspect.side_effect = [GeminiUnavailable("busy", 30), view("right", "POSSIBLE_BLUR")]
        async with self.mobile() as page:
            await page.locator("#advance").click()
            await expect(page.locator("#updates")).to_have_attribute("data-execution", "WAIT")
            await page.reload()
            self.now += timedelta(seconds=30)
            await self.poll(page)
            await expect(page.locator("#advance")).to_have_text("Coba lagi")
            await self.poll(page)
            self.assertEqual(self.inspect.call_count, 1)
            await page.locator("#advance").click()
            await expect(page.locator("#totals")).to_contain_text("1 foto ulang")
            await expect(page.locator("#events")).to_contain_text("buram")

    async def test_no_immediate_repeat_when_post_does_not_advance(self):
        posts = []

        async def no_work(route):
            posts.append(route.request.method)
            await route.fulfill(status=204)

        async with self.mobile() as page:
            await page.route("**/lanjut/", no_work)
            async with page.expect_response("**/progres/"):
                await page.locator("#advance").click()
            await expect(page.locator("#advance")).to_be_enabled()
            await self.poll(page)
            self.assertEqual(posts, ["POST"])

    async def test_slow_post_blocks_polling_and_error_recovery_only_reads(self):
        release = Event()

        async def unavailable(route):
            await release.wait()
            await route.fulfill(status=503)

        async with self.mobile() as page:
            await page.route("**/lanjut/", unavailable)
            async with page.expect_request("**/lanjut/"):
                await page.locator("#advance").click()
            try:
                await page.clock.fast_forward(3100)
                await expect(page.locator("#advance")).to_be_disabled()
                await expect(page.locator("#guidance")).to_contain_text("tetap buka", timeout=1000)
                self.assertEqual(self.requests, [("GET", 200)])
            finally:
                release.set()
            await expect(page.locator("#guidance")).to_contain_text("Muat ulang hasil")
            await expect(page.locator("#refresh")).to_contain_text("Layanan sementara tidak tersedia")
            await page.locator("#refresh [hx-get]").click()
            await expect(page.locator("#advance")).to_be_enabled()
            await self.poll(page)
            await expect(page.locator("#advance")).to_be_enabled()

    async def test_revocation_cancels_automatic_retry_even_if_permission_returns(self):
        self.inspect.side_effect = GeminiUnavailable("busy", 30)
        async with self.mobile() as page:
            await page.locator("#advance").click()
            await expect(page.locator("#updates")).to_have_attribute("data-execution", "WAIT")
            self.eligible = False
            await self.poll(page)
            await expect(page.locator("#updates")).to_have_attribute("data-execution", "STOP")
            self.eligible = True
            self.now += timedelta(seconds=30)
            await self.poll(page)
            await self.poll(page)
            await expect(page.locator("#advance")).to_be_enabled()
            self.assertEqual(self.inspect.call_count, 1)


class RecoveryTests(MobileExecutionCase):
    async def two_photos(self):
        await sync_to_async(self.set_views)(["right", "sole"])
        self.storage.side_effect = [DAMAGED_SHOE.read_bytes(), INTACT_SHOE.read_bytes()]
        self.inspect.side_effect = [view("right", defects=[SCRATCH]), view("sole")]

    async def test_lost_response_after_commit_requires_read_then_resume(self):
        await self.two_photos()

        async def lose_reply(route):
            await self.dispatch(route.request)
            await route.abort("connectionreset")

        async with self.mobile() as page:
            await page.route("**/lanjut/", lose_reply, times=1)
            await page.locator("#advance").click()
            await expect(page.locator("#refresh")).to_contain_text("Koneksi terputus")
            await page.clock.fast_forward(6000)
            await expect(page.locator("#refresh [hx-get]")).to_be_visible()
            self.assertEqual(self.requests, [("GET", 200), ("POST", 204)])
            await page.locator("#refresh [hx-get]").click()
            await expect(page.locator("#advance")).to_have_text("Lanjutkan pemeriksaan")
            await self.poll(page)
            await expect(page.locator("#events li")).to_have_count(1)
            await expect(page.locator("#totals")).to_contain_text("1 temuan")
            await page.locator("#advance").click()
            await expect(page.locator("#events li")).to_have_count(2)
            self.assertEqual([call.args[1] for call in self.storage.call_args_list], ["photo-right", "photo-sole"])

    async def test_timeout_and_abort_require_manual_refresh(self):
        async def hold(route):
            return  # Simulate a request that never reaches Django.

        async with self.mobile() as page:
            await page.route("**/lanjut/", hold)
            await page.locator("#refresh form").evaluate(
                """form => form.setAttribute('hx-request', '{"timeout":150}')"""
            )
            await page.locator("#advance").click()
            await expect(page.locator("#refresh")).to_contain_text("Waktu tunggu habis")
            await page.locator("#refresh [hx-get]").click()
            async with page.expect_request("**/lanjut/"):
                await page.locator("#advance").click()
            await page.evaluate("htmx.trigger('#refresh', 'htmx:abort')")
            await expect(page.locator("#refresh")).to_contain_text("Permintaan terhenti")
            await expect(page.locator("#advance")).to_have_count(0)
            self.assertEqual(await self.Step.objects.acount(), 0)

    async def test_stale_tab_refreshes_without_advancing_the_next_photo(self):
        await self.two_photos()
        committed, release = Event(), Event()

        async def delay_reply(route):
            response = await self.dispatch(route.request)
            committed.set()
            await release.wait()
            await route.fulfill(status=response.status_code)

        async with self.mobile() as seller:
            other = await self.open_tab(await seller.context.new_page())
            await seller.route("**/lanjut/", delay_reply, times=1)
            await seller.locator("#advance").evaluate("button => { button.click(); button.click() }")
            try:
                await wait_for(committed.wait(), 5)
                await other.locator("#advance").click()
                await expect(other.locator("#events li")).to_have_count(1)
                await expect(other.locator("#refresh:not(.htmx-settling) #advance")).to_be_enabled()
                await self.poll(other)
                await expect(other.locator("#advance")).to_be_enabled()
                self.assertEqual([s for m, s in self.requests if m == "POST"], [204, 409])
                self.assertEqual(await self.Step.objects.acount(), 1)
            finally:
                release.set()
            await expect(seller.locator("#events li")).to_have_count(2)
            await self.poll(other)
            await expect(other.locator("#events li")).to_have_count(2)
            self.assertEqual(self.inspect.call_count, 2)

    async def test_offline_then_failed_progress_keeps_history_until_manual_refresh(self):
        self.inspect.side_effect = GeminiUnavailable("busy", 30)
        async with self.mobile() as page:
            await page.locator("#advance").click()
            await expect(page.locator("#updates")).to_have_attribute("data-execution", "WAIT")
            await page.context.set_offline(True)
            await expect(page.locator("#refresh")).to_contain_text("Koneksi terputus")
            self.now += timedelta(seconds=30)
            await page.context.set_offline(False)
            await page.route("**/progres/", lambda route: route.abort(), times=1)
            async with page.expect_event("requestfailed"):
                await page.locator("#refresh [hx-get]").click()
            await expect(page.locator("#events li")).to_have_count(1)
            await page.locator("#refresh [hx-get]").click()
            await expect(page.locator("#advance")).to_be_enabled()
            await self.poll(page)
            self.assertEqual(self.inspect.call_count, 1)

    async def test_session_loss_removes_open_photo_and_history(self):
        self.inspect.side_effect = GeminiUnavailable("busy", 90)
        async with self.mobile() as page:
            await page.locator("#advance").click()
            await expect(page.locator("#events li")).to_have_count(1)
            await page.locator("[popovertarget=zoom]:visible").click()
            await expect(page.locator("#zoom")).to_be_visible()
            await sync_to_async(self.client.logout)()
            await page.clock.fast_forward(3100)
            await expect(page.locator("main")).to_have_text("Hasil pemeriksaan tidak tersedia.")
            await expect(page.locator("main img, #zoom, #events, #refresh")).to_have_count(0)
            await page.clock.fast_forward(9000)
            self.assertEqual(self.requests[-2:], [("GET", 200), ("GET", 404)])
            self.assertEqual(self.covers, 1)

    async def test_back_navigation_rechecks_access_before_resuming(self):
        self.inspect.side_effect = GeminiUnavailable("busy", 90)
        async with self.mobile() as page:
            await page.locator("#advance").click()
            await expect(page.locator("#updates")).to_have_attribute("data-execution", "WAIT")
            await page.goto("about:blank")
            await sync_to_async(self.client.logout)()
            self.now += timedelta(seconds=90)
            # Edge treats an empty 404 as a navigation error. Check Django's actual response.
            async with page.expect_event("framenavigated"):
                await page.evaluate("history.back()")
            self.assertEqual(self.requests[-1], ("GET", 404))
            await expect(page.locator("#advance, #events, #zoom")).to_have_count(0)
            self.assertEqual(self.inspect.call_count, 1)

    async def test_buyer_observes_missing_sole_without_executing(self):
        await sync_to_async(self.set_views)(ANGLES[:-1])
        self.inspect.side_effect = [view(angle) for angle in ANGLES[:-1]]
        buyer = Client(enforce_csrf_checks=True)
        await sync_to_async(buyer.force_login)(self.buyer)
        async with self.mobile() as seller:
            observer = await self.open_tab(await seller.context.new_page(), buyer)
            await expect(observer.locator("#advance, [name=execution_token]")).to_have_count(0)
            await seller.locator("#advance").click()
            await expect(seller.locator("#guidance")).to_contain_text("sol sepatu")
            await self.poll(observer)
            await expect(observer.locator("#events li")).to_have_count(5)
            await expect(observer.locator("#guidance")).to_contain_text("sol sepatu")
            self.assertEqual(self.requests.count(("POST", 204)), 5)

    async def test_retry_exhaustion_stops_polling(self):
        self.inspect.side_effect = GeminiUnavailable("busy", 90)
        async with self.mobile() as page:
            await page.locator("#advance").click()
            for count in (1, 2):
                await expect(page.locator("#events li")).to_have_count(count)
                await expect(page.locator("#updates")).to_have_attribute("data-execution", "WAIT")
                self.now += timedelta(seconds=90)
                await self.poll(page)
            await expect(page.locator("#guidance")).to_have_attribute("data-action", "FAILED")
            await page.clock.fast_forward(90000)
            self.assertEqual(self.inspect.call_count, 3)
            await expect(page.locator("#refresh button")).to_have_count(0)
