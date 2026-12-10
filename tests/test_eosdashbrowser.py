"""EOSdash in a real (headless) browser.

These tests run only with ``pytest --browser-test`` (marker ``browser``) and need
the browser: ``uv run --extra dev playwright install chromium``. They start EOS
(which starts EOSdash) with temporary directories and check what unit tests
cannot see: that the pages render in a browser, in light and dark mode, without
JavaScript errors. This is also the place for checks of htmx page actions,
BokehJS plots and their dark mode.

Keep these tests few and coarse; test the logic of the pages in unit tests.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any, Iterator, Literal
from urllib.parse import urlsplit

import pytest
import requests

if TYPE_CHECKING:
    from playwright.sync_api import Browser, ConsoleMessage, Page

pytestmark = pytest.mark.browser

# Console messages that are known and not caused by the page under test.
KNOWN_CONSOLE_NOISE = (
    # Tailwind is loaded from its CDN.
    "cdn.tailwindcss.com should not be used in production",
    # The menu tabs include the search box of the Config page in their requests;
    # on the other pages htmx reports that it is missing.
    'The selector "#config-search" on hx-include returned no matches',
)

# Time to wait for EOSdash (started by EOS after EOS is up) [s].
EOSDASH_STARTUP_S = 60
# Time to wait for page actions [ms].
PAGE_TIMEOUT_MS = 30000

# Element the menu tabs swap their content into.
PAGE_CONTENT_SELECTOR = "#page-content"


class DashPage:
    """A browser page on EOSdash that records JavaScript errors."""

    def __init__(self, page: Page, base_url: str) -> None:
        """Wrap a browser page and start recording errors.

        Args:
            page: Browser page to use.
            base_url: Base URL of EOSdash, e.g. ``http://127.0.0.1:8504``.
        """
        self.page = page
        self.base_url = base_url
        self.errors: list[str] = []
        page.set_default_timeout(PAGE_TIMEOUT_MS)
        page.on("pageerror", lambda exc: self.errors.append(f"pageerror: {exc}"))
        page.on("console", self._console)

    def _console(self, message: ConsoleMessage) -> None:
        """Record console errors that are not known noise."""
        if message.type != "error":
            return
        if any(noise in message.text for noise in KNOWN_CONSOLE_NOISE):
            return
        self.errors.append(f"console: {message.text}")

    def open(self) -> None:
        """Open the EOSdash start page and wait until it is loaded."""
        self.page.goto(f"{self.base_url}/", wait_until="networkidle")

    def tab_paths(self) -> list[str]:
        """Return the paths of the menu tabs."""
        paths: list[str] = self.page.eval_on_selector_all(
            "button[hx-get^='/eosdash/']", "buttons => buttons.map(b => b.getAttribute('hx-get'))"
        )
        return paths

    def page_content(self) -> str:
        """Return the HTML of the page content area."""
        return self.page.inner_html(PAGE_CONTENT_SELECTOR)

    def open_tab(self, path: str) -> int:
        """Click a menu tab and wait until its content is swapped in.

        The content area is emptied before the click, so content left over from
        the previous tab cannot be mistaken for the new tab: htmx does not swap
        error responses, which leaves the content area empty.

        htmx swaps the content in after the response has arrived. For a
        successful response this waits until the content area is filled again;
        ``wait_for_load_state()`` would not wait, as the page itself is loaded.

        Args:
            path: Path of the tab, as in its ``hx-get`` attribute.

        Returns:
            HTTP status of the tab request.
        """
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

        self.page.eval_on_selector(PAGE_CONTENT_SELECTOR, "element => element.replaceChildren()")
        # The tabs add query values (e.g. dark=true): compare the path only.
        with self.page.expect_response(
            lambda response: urlsplit(response.url).path == path
        ) as response_info:
            self.page.click(f"button[hx-get='{path}']")
        response = response_info.value
        if response.ok:
            try:
                self.page.wait_for_function(
                    "selector => document.querySelector(selector)?.innerHTML.trim() !== ''",
                    arg=PAGE_CONTENT_SELECTOR,
                )
            except PlaywrightTimeoutError:
                # Nothing was swapped in; the caller's content check reports it.
                pass
        return response.status


def wait_for_eosdash(base_url: str) -> None:
    """Wait until EOSdash answers; EOS starts it after its own startup."""
    deadline = time.monotonic() + EOSDASH_STARTUP_S
    while time.monotonic() < deadline:
        try:
            if requests.get(f"{base_url}/eosdash/health", timeout=2).status_code == 200:
                return
        except requests.RequestException:
            pass
        time.sleep(1)
    pytest.fail(f"EOSdash at {base_url} did not start within {EOSDASH_STARTUP_S} s")


@pytest.fixture(scope="class")
def servers(server_setup_for_class: dict[str, Any]) -> dict[str, Any]:
    """EOS and EOSdash, started with temporary directories for the test class."""
    wait_for_eosdash(str(server_setup_for_class["eosdash_server"]))
    return server_setup_for_class


class TestEOSdashInBrowser:
    """EOSdash pages rendered in headless Chromium."""

    @pytest.fixture
    def dash(
        self, chromium: Browser, servers: dict[str, Any], request: pytest.FixtureRequest
    ) -> Iterator[DashPage]:
        """A fresh page; parametrize ``dash`` indirectly with "light" or "dark" for the color scheme.

        ``chromium`` comes before ``servers`` so that a missing browser fails before EOS is started.
        """
        color_scheme: Literal["light", "dark"] = (
            "dark" if getattr(request, "param", "light") == "dark" else "light"
        )
        context = chromium.new_context(
            viewport={"width": 1400, "height": 1000}, color_scheme=color_scheme
        )
        try:
            page = DashPage(context.new_page(), str(servers["eosdash_server"]))
            page.open()
            yield page
        finally:
            context.close()

    @pytest.mark.parametrize("dash", ["light", "dark"], indirect=True)
    def test_every_tab_renders_without_errors(self, dash: DashPage) -> None:
        """Every menu tab loads successfully and renders content without JavaScript errors."""
        paths = dash.tab_paths()
        assert paths
        for path in paths:
            status = dash.open_tab(path)
            assert status == 200, f"{path}: HTTP {status}"
            assert dash.page_content().strip(), f"{path}: no content rendered"
        assert dash.errors == []

    def test_setup_wizard_stays_on_step_after_config_update(self, dash: DashPage) -> None:
        """A configuration card in the setup wizard updates the value and returns to the wizard."""
        assert dash.open_tab("/eosdash/wizard") == 200
        dash.page.click("#wizard-next")
        dash.page.wait_for_selector("#wizard-back")

        dash.page.click("#wizard summary:has-text('general.latitude')")
        value_input = "#general-latitude-update-form input[type='text']"
        dash.page.fill(value_input, "48.137")
        with dash.page.expect_response(
            lambda response: (
                urlsplit(response.url).path == "/eosdash/configuration"
                and response.request.method == "PUT"
            )
        ) as response_info:
            dash.page.press(value_input, "Enter")
        assert response_info.value.ok
        dash.page.wait_for_function(
            "selector => document.querySelector(selector)?.innerHTML.includes('48.137')",
            arg=PAGE_CONTENT_SELECTOR,
        )

        # Still the location step of the wizard, not the Config page
        assert dash.page.locator("#wizard").count() == 1
        assert "Step 2 of" in dash.page_content()
        assert dash.errors == []

    def test_guided_setup_revisits_edits_in_both_languages(
        self, chromium: Browser, servers: dict[str, Any]
    ) -> None:
        """Switch languages with a draft, revisit it, apply it and save from review."""
        from playwright.sync_api import expect

        with chromium.new_context(locale="de-DE", viewport={"width": 390, "height": 844}) as ctx:
            page = ctx.new_page()
            page.goto(str(servers["eosdash_server"]), wait_until="domcontentloaded")
            page.get_by_role("link", name="Guided setup").click()
            page.get_by_role("button", name="Einrichtung starten").click()
            latitude = page.locator('[id="field-general.latitude"]')
            latitude.fill("48.321")
            page.get_by_role("button", name="Weiter").click()
            page.locator("#language").select_option("en")
            page.get_by_role("button", name="Back", exact=True).click()
            expect(latitude).to_have_value("48.321")
            page.get_by_role("button", name="Apply change").click()
            expect(page.get_by_role("status")).to_have_text("Change applied")
            page.locator("#step-jump").select_option("devices")
            batteries = page.locator('[id="field-devices.batteries"]')
            add = batteries.get_by_role("button", name="Add entry")
            add.click()
            batteries.get_by_label("Device ID").last.fill("duplicate")
            add.click()
            batteries.get_by_label("Device ID").last.fill("duplicate")
            batteries.get_by_label("Battery capacity (Wh)").last.fill("7300")
            page.locator("#language").select_option("de")
            expect(batteries.get_by_label("Geräte-ID").last).to_have_value("duplicate")
            page.locator("#step-jump").select_option("finish")
            expect(page.get_by_role("button", name="Konfiguration speichern")).to_be_disabled()
            page.locator("#step-jump").select_option("devices")
            expect(batteries.get_by_label("Batteriekapazität (Wh)").last).to_have_value("7300")
            assert not batteries.get_by_label("Geräte-ID").last.evaluate("el => el.checkValidity()")
            batteries.locator("..").get_by_role("button", name="Änderung verwerfen").click()
            page.locator("#language").select_option("en")
            page.locator("#step-jump").select_option("finish")
            expect(page.locator(".review-values").get_by_text("48.321", exact=True)).to_be_visible()
            page.get_by_role("button", name="Save configuration").click()
            expect(page.get_by_role("status")).to_have_text("Configuration saved")
            page.reload()
            expect(page.locator("#language")).to_have_value("en")
            expect(page.locator("#step-jump")).to_have_value("finish")
            page.locator("#step-jump").select_option("location")
            expect(latitude).to_have_value("48.321")

    def test_setup_wizard_shows_provider_settings(self, dash: DashPage) -> None:
        """Selecting a provider in the setup wizard shows its settings, which work in the wizard."""
        assert dash.open_tab("/eosdash/wizard") == 200
        dash.page.click("#wizard-step-pv")
        dash.page.wait_for_selector("#wizard[hx-vals*='\"pv\"']")

        dash.page.click("#wizard summary:has-text('pvforecast.provider')")
        dash.page.select_option("#pvforecast-provider-value-select", "PVForecastAkkudoktor")
        dash.page.click("#pvforecast-provider-update-value-form button")
        planes = "#wizard summary:has-text('pvforecast.planes')"
        dash.page.wait_for_selector(planes)

        # The card of a list of items sends its updates to the wizard, too
        dash.page.click(f"{planes} button:has-text('Add item')")
        dash.page.wait_for_selector(f"{planes} >> text=1 item")
        assert dash.page.locator("#wizard[hx-vals*='\"pv\"']").count() == 1
        assert dash.errors == []

    def test_import_home_coordinates_preserves_other_drafts(
        self, chromium: Browser, servers: dict[str, Any]
    ) -> None:
        """Only replace coordinate drafts after a successful Home Assistant import."""
        from playwright.sync_api import expect

        base = str(servers["eosdash_server"])
        state = requests.get(f"{base}/eosdash/setup/state?step=location", timeout=10).json()
        state["canImportHomeLocation"] = True
        with chromium.new_page(locale="de-DE") as page:
            page.route("**/setup/state?*", lambda route: route.fulfill(json=state))
            page.route("**/setup/action", lambda route: route.fulfill(status=502))
            page.goto(f"{base}/eosdash/setup/#location")
            latitude = page.get_by_label("Breitengrad (°)", exact=True)
            longitude = page.get_by_label("Längengrad (°)", exact=True)
            timezone = page.locator('[id="field-general.timezone_override"]')
            latitude.fill("51.222")
            timezone.fill("Europe/Vienna")
            import_button = page.get_by_role(
                "button", name="Standort aus Home Assistant übernehmen"
            )
            page.on("dialog", lambda dialog: dialog.accept())
            import_button.click()
            expect(page.locator("#notice")).to_contain_text("konnte nicht übernommen werden")
            expect(latitude).to_have_value("51.222")

            for field in state["fields"]:
                if field["key"] == "general.latitude":
                    field["value"] = 48.21
                elif field["key"] == "general.longitude":
                    field["value"] = 16.37
            page.route("**/setup/action", lambda route: route.fulfill(json=state))
            with page.expect_request(lambda request: request.method == "POST") as submitted:
                import_button.click()
            assert submitted.value.post_data_json == {
                "action": "import_home_location",
                "step": "location",
            }
            expect(latitude).to_have_value("48.21")
            expect(longitude).to_have_value("16.37")
            expect(timezone).to_have_value("Europe/Vienna")
            latitude.fill("48.2")
            apply_latitude = latitude.locator("..").get_by_role(
                "button", name="Änderung übernehmen"
            )
            expect(apply_latitude).to_be_visible()

    def test_guided_entity_search_matches_the_selected_purpose(
        self, chromium: Browser, servers: dict[str, Any]
    ) -> None:
        """Find compatible suggestions and retain manually entered IDs through submission."""
        from playwright.sync_api import expect

        prefix = "adapter.homeassistant."
        snapshot = {
            "step": "homeassistant",
            "steps": [
                {"id": "homeassistant", "pending": False},
                {"id": "finish", "pending": False},
            ],
            "fields": [
                {
                    "key": prefix + "grid_import_emr_entity_ids",
                    "kind": "multiselect",
                    "value": ["sensor.legacy_meter"],
                },
                {
                    "key": prefix + "device_measurement_entity_ids",
                    "kind": "json",
                    "widget": "map",
                    "value": {"battery_soc_factor": "sensor.legacy_soc"},
                    "keys": [
                        "battery-soc-factor",
                        "battery-power-l1-w",
                        "battery-full-charge-completed",
                        "dishwasher.cycles_completed",
                        "dishwasher.run_started_at",
                        "custom-dishwasher-start",
                        "my_custom_measurement",
                    ],
                    "measurementKinds": {
                        "battery-soc-factor": "soc",
                        "battery-power-l1-w": "power",
                        "battery-full-charge-completed": "counter",
                        "dishwasher.cycles_completed": "counter",
                        "dishwasher.run_started_at": "epoch",
                        "custom-dishwasher-start": "epoch",
                    },
                },
                {
                    "key": prefix + "config_entity_ids",
                    "kind": "json",
                    "widget": "map",
                    "value": {"server/verbose": "sensor.manual"},
                    "targetTypes": {
                        "server/verbose": "boolean",
                        "general/timezone_override": "text",
                        "devices/max_batteries": "integer",
                        "devices/grid_connection/import_limit_w": "number",
                        "prediction/hours": "integer",
                        "devices/batteries/bat1/profile_adjustment/nominal_capacity_wh": "integer",
                    },
                },
                {
                    "key": prefix + "solution_entity_ids",
                    "kind": "multiselect",
                    "value": [],
                    "options": ["sensor.eos_future_solution"],
                },
            ],
            "entities": [
                {"id": f"sensor.meter_{i}", "name": f"Meter {i}", "kind": "energy"}
                for i in range(10)
            ]
            + [
                {"id": "sensor.z1", "name": "Netzbezug Haus", "kind": "energy"},
                {"id": "sensor.z2", "name": "Batterieleistung", "kind": "power"},
                {"id": "sensor.z3", "name": "Ladezustand", "kind": "soc"},
                {"id": "counter.z4", "name": "Zyklen", "kind": "counter"},
                {"id": "sensor.z5", "name": "Startzeit", "kind": "epoch"},
                {"id": "input_boolean.z6", "name": "Debug", "kind": "boolean"},
                {"id": "sensor.z7", "name": "Kapazität", "kind": "positive_integer_wh"},
                {"id": "sensor.z8", "name": "Bruchteile", "kind": "energy_wh"},
                {"id": "sensor.z9", "name": "Leistungsgrenze", "kind": "positive_power"},
            ],
        }
        with chromium.new_page(locale="de-DE") as page:
            page.route("**/setup/state?*", lambda route: route.fulfill(json=snapshot))
            page.route("**/setup/action", lambda route: route.fulfill(json=snapshot))
            page.goto(str(servers["eosdash_server"]) + "/eosdash/setup/#homeassistant")
            meter = page.locator("form").filter(
                has=page.get_by_label("Entitäten der Netzbezugszähler (kWh)")
            )
            meter.locator("summary").click()
            results = meter.locator("details li button")
            expect(results).to_have_count(8)
            expect(results.first).to_contain_text("Netzbezug Haus")
            meter.get_by_role("searchbox").fill("Batterieleistung")
            expect(results).to_have_count(0)
            meter.get_by_role("searchbox").fill("netzbezug")
            expect(results).to_have_count(1)
            meter.get_by_role("searchbox").fill("z1")
            results.first.click()
            value = meter.locator("textarea")
            expect(value).to_have_value("sensor.legacy_meter\nsensor.z1")
            meter.locator("summary").click()
            expect(results.filter(has_text="Netzbezug Haus")).to_have_count(0)
            value.fill("sensor.legacy_meter\nsensor.z1\nsensor.custom")
            with page.expect_request(lambda request: request.method == "POST") as submitted:
                meter.get_by_role("button", name="Änderung übernehmen").click()
            assert submitted.value.post_data_json["value"] == [
                "sensor.legacy_meter",
                "sensor.z1",
                "sensor.custom",
            ]
            mapping = page.locator(
                '[id="field-adapter.homeassistant.device_measurement_entity_ids"]'
            )
            mapping.locator("summary").click()
            expect(mapping.locator("li button")).to_have_count(1)
            expect(mapping.locator("li button")).to_contain_text("Ladezustand")
            mapping.get_by_label("EOS-Schlüssel").fill("battery_power_l1_w")
            mapping.locator("summary").click()
            mapping.get_by_role("button", name="Batterieleistung sensor.z2").click()
            expect(mapping.get_by_label("Entitäts-ID", exact=True)).to_have_value("sensor.z2")
            for key, matching_name in (
                ("battery-full-charge-completed", "Zyklen"),
                ("dishwasher.cycles_completed", "Zyklen"),
                ("dishwasher.run_started_at", "Startzeit"),
                ("custom_dishwasher_start", "Startzeit"),
            ):
                mapping.get_by_label("EOS-Schlüssel").fill(key)
                mapping.locator("summary").click()
                expect(mapping.locator("li button")).to_have_count(1)
                expect(mapping.locator("li button")).to_contain_text(matching_name)
            for key in ("", "unregistered-soc-factor", "my_custom_measurement"):
                mapping.get_by_label("EOS-Schlüssel").fill(key)
                mapping.locator("summary").click()
                expect(mapping.locator("li button")).to_have_count(0)
            mapping.get_by_label("Entitäts-ID", exact=True).fill("sensor.manual_measurement")
            with page.expect_request(lambda request: request.method == "POST") as submitted:
                mapping.locator("..").get_by_role("button", name="Änderung übernehmen").click()
            assert submitted.value.post_data_json["value"] == {
                "my_custom_measurement": "sensor.manual_measurement"
            }
            outputs = page.locator("form").filter(
                has=page.get_by_label("Entitäten für Planungsergebnisse")
            )
            outputs.locator("summary").click()
            expect(outputs.locator("li button")).to_have_text("sensor.eos_future_solution")
            setting = page.locator('[id="field-adapter.homeassistant.config_entity_ids"]')
            setting.locator("summary").click()
            expect(setting.locator("li button")).to_have_text("Debuginput_boolean.z6")
            setting.get_by_label("EOS-Schlüssel").fill("devices/max_batteries")
            setting.locator("summary").click()
            expect(setting.locator("li button")).to_have_text("Zyklencounter.z4")
            setting.get_by_label("EOS-Schlüssel").fill(
                "devices/batteries/bat1/profile_adjustment/nominal_capacity_wh"
            )
            setting.locator("summary").click()
            expect(setting.locator("li button")).to_have_text("Kapazitätsensor.z7")
            setting.get_by_label("EOS-Schlüssel").fill("/devices/grid_connection/import_limit_w/")
            setting.locator("summary").click()
            expect(setting.locator("li button")).to_have_text("Leistungsgrenzesensor.z9")
            expect(setting.get_by_label("EOS-Schlüssel")).to_have_value(
                "/devices/grid_connection/import_limit_w/"
            )
            for path in ("general/timezone_override", "prediction/hours", "custom/path"):
                setting.get_by_label("EOS-Schlüssel").fill(path)
                setting.locator("summary").click()
                expect(setting.locator("li button")).to_have_count(0)
            expect(setting.get_by_label("Entitäts-ID", exact=True)).to_have_value("sensor.manual")
