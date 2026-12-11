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

import re
import time
from typing import TYPE_CHECKING, Any, Iterator, Literal
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

if TYPE_CHECKING:
    from playwright.sync_api import Browser, ConsoleMessage, Page, Route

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

    def test_guided_setup_reviews_automatic_preselection_before_applying(
        self, chromium: Browser, servers: dict[str, Any]
    ) -> None:
        """Show progress, preserve manual edits, and prefill values as editable drafts."""
        from playwright.sync_api import expect

        import_key = "adapter.homeassistant.grid_import_emr_entity_ids"
        export_key = "adapter.homeassistant.grid_export_emr_entity_ids"
        mapping_key = "adapter.homeassistant.device_measurement_entity_ids"
        existing_mapping = {"battery-temperature": "sensor.temperature"}
        fields: dict[str, list[dict[str, Any]]] = {
            "start": [],
            "location": [
                {"key": "general.latitude", "kind": "number", "value": None},
                {"key": "general.longitude", "kind": "number", "value": None},
            ],
            "homeassistant": [
                {"key": import_key, "kind": "multiselect", "value": []},
                {"key": export_key, "kind": "multiselect", "value": []},
                {"key": mapping_key, "kind": "json", "widget": "map", "value": existing_mapping},
            ],
            "finish": [],
        }
        suggestions: list[dict[str, Any]] = [
            {"step": "location", "key": "general.latitude", "value": 0, "expectedValue": None},
            {"step": "location", "key": "general.longitude", "value": 16.37, "expectedValue": None},
            {
                "step": "homeassistant",
                "key": import_key,
                "value": ["sensor.import"],
                "expectedValue": [],
            },
            {
                "step": "homeassistant",
                "key": export_key,
                "value": ["sensor.export"],
                "expectedValue": [],
            },
            {
                "step": "homeassistant",
                "key": mapping_key,
                "value": {**existing_mapping, "battery-soc-factor": "sensor.soc"},
                "expectedValue": existing_mapping,
            },
        ]
        responses = iter([{"available": False}, {"available": True, "suggestions": suggestions}])
        writes: list[object] = []

        def route_state(route: Route) -> None:
            step = parse_qs(urlsplit(route.request.url).query)["step"][0]
            route.fulfill(
                json={
                    "step": step,
                    "steps": [{"id": key, "pending": False} for key in fields],
                    "fields": fields[step],
                }
            )

        with chromium.new_page(locale="de-DE") as page:

            def route_suggestions(route: Route) -> None:
                expect(page.locator("#step")).to_have_attribute("aria-busy", "true")
                expect(page.locator("#notice .setup-spinner")).to_be_visible()
                route.fulfill(json=next(responses))

            def route_action(route: Route) -> None:
                writes.append(route.request.post_data_json)
                route.fulfill(status=409, json={"error": "suggestion_conflict"})

            page.route("**/setup/state?*", route_state)
            page.route("**/setup/suggestions", route_suggestions)
            page.route("**/setup/action", route_action)
            page.goto(f"{servers['eosdash_server']}/eosdash/setup/#homeassistant")

            exports = page.locator("form").filter(has=page.locator(f'[id="field-{export_key}"]'))
            exports.locator("summary").click()
            exports.get_by_label("Entitäts-ID manuell eingeben").fill("sensor.keep")
            exports.get_by_role("button", name="Entität hinzufügen").click()
            navigation = page.locator("#navigation")
            navigation.get_by_role("link", name="Willkommen").click()

            automatic = page.get_by_role("button", name="Automatische Vorauswahl")
            automatic.click()
            expect(page.locator("#notice")).to_contain_text("konnten nicht geladen werden")
            automatic.click()
            review = page.get_by_role("region", name="Vorauswahl prüfen")
            expect(review).to_contain_text("Kontrolliere die vorgeschlagenen Werte")
            expect(page.locator("#notice .setup-spinner")).to_have_count(0)
            expect(page.locator("#step")).to_have_attribute("aria-busy", "false")
            review.get_by_role("link", name="Standort").click()
            latitude = page.get_by_label("Breitengrad (°)", exact=True)
            longitude = page.get_by_label("Längengrad (°)", exact=True)
            expect(latitude).to_have_value("0")
            expect(longitude).to_have_value("16.37")
            location_source = longitude.locator("..").get_by_text(
                "Vorschlag aus dem Standort in Home Assistant."
            )
            expect(location_source).to_be_visible()
            longitude.fill("17.2")
            expect(location_source).to_have_count(0)
            navigation.get_by_role("link", name="Home Assistant").click()
            expect(page.locator(f'[id="field-{import_key}"]')).to_contain_text("sensor.import")
            mapping = page.locator(f'[id="field-{mapping_key}"]')
            suggested_row = mapping.locator("fieldset").filter(has_text="sensor.soc")
            saved_row = mapping.locator("fieldset").filter(has_text="sensor.temperature")
            expect(
                page.get_by_text("Vorschlag aus dem Energie-Dashboard in Home Assistant.")
            ).to_be_visible()
            device_source = "Vorschlag aus dem Geräteregister in Home Assistant."
            expect(suggested_row.get_by_text(device_source)).to_be_visible()
            expect(saved_row.get_by_text(device_source)).to_have_count(0)
            suggested_row.get_by_label("EOS-Schlüssel").fill("edited-soc-factor")
            expect(suggested_row.get_by_text(device_source)).to_have_count(0)
            expect(exports.locator(".selected-entity")).to_have_count(1)
            expect(exports.locator(".selected-entity")).to_contain_text("sensor.keep")
            assert writes == []

            navigation.get_by_role("link", name="Standort").click()
            expect(longitude).to_have_value("17.2")
            expect(location_source).to_have_count(0)
            longitude_form = longitude.locator("..")
            with page.expect_request("**/setup/action") as submitted:
                longitude_form.get_by_role("button", name="Änderung übernehmen").click()
            assert submitted.value.post_data_json == {
                "action": "update",
                "step": "location",
                "key": "general.longitude",
                "value": 17.2,
                "expectedValue": None,
            }
            expect(longitude_form.get_by_role("status")).to_contain_text(
                "wurde inzwischen geändert"
            )
            expect(longitude).to_have_value("17.2")

            reset_requests: list[str] = []
            page.on("request", lambda request: reset_requests.append(request.method))
            reset = page.get_by_role("button", name="Entwürfe zurücksetzen")
            page.once("dialog", lambda dialog: dialog.dismiss())
            reset.click()
            expect(page).to_have_url(re.compile(r"#location$"))
            expect(longitude).to_have_value("17.2")

            page.once("dialog", lambda dialog: dialog.accept())
            reset.click()
            expect(automatic).to_be_visible()
            expect(page).to_have_url(re.compile(r"#start$"))
            expect(review).to_have_count(0)
            navigation.get_by_role("link", name="Standort").click()
            expect(latitude).to_have_value("")
            expect(longitude).to_have_value("")
            navigation.get_by_role("link", name="Home Assistant").click()
            expect(saved_row).to_be_visible()
            expect(exports.locator(".selected-entity")).to_have_count(0)
            expect(page.locator(f'[id="field-{import_key}"] .selected-entity')).to_have_count(0)
            expect(mapping.locator(".selected-entity")).to_have_count(1)
            assert reset_requests and set(reset_requests) == {"GET"}

    def test_guided_device_discovery_prepares_a_reviewable_mapping(
        self, chromium: Browser, servers: dict[str, Any]
    ) -> None:
        """Discover HA and network devices and review a suggested mapping before applying it."""
        from playwright.sync_api import expect

        mapping_key = "adapter.homeassistant.device_measurement_entity_ids"
        steps = ["start", "devices", "homeassistant", "finish"]
        fields = {
            "homeassistant": [{"key": mapping_key, "kind": "json", "widget": "map", "value": {}}]
        }
        ha_device: dict[str, Any] = {
            "id": "homeassistant:ha-battery",
            "name": "Garage battery",
            "manufacturer": "KOSTAL",
            "model": "PLENTICORE plus",
            "source": "homeassistant",
            "host": None,
            "entities": [{"id": "sensor.garage_charge", "name": "Charge level", "kind": "soc"}],
            "profiles": [{"kind": "inverter", "name": "KOSTAL PLENTICORE plus"}],
        }
        network_device: dict[str, Any] = {
            "id": "network:192.168.1.55",
            "name": "Solar inverter",
            "manufacturer": "Fronius",
            "model": "Symo",
            "source": "network",
            "host": "192.168.1.55",
            "entities": [],
            "profiles": [],
        }
        actions: list[object] = []

        def route_state(route: Route) -> None:
            step = parse_qs(urlsplit(route.request.url).query)["step"][0]
            route.fulfill(
                json={
                    "step": step,
                    "steps": [{"id": key, "pending": False} for key in steps],
                    "fields": fields.get(step, []),
                }
            )

        def route_devices(route: Route) -> None:
            if route.request.method == "GET":
                devices = [ha_device]
            else:
                assert route.request.method == "POST"
                body = route.request.post_data_json
                assert body in ({"include_network": True}, {"host": "192.168.1.55"})
                devices = [network_device] if "host" in body else [ha_device, network_device]
            route.fulfill(json={"devices": devices, "targets": ["garage"]})

        def route_action(route: Route) -> None:
            actions.append(route.request.post_data_json)
            route.fulfill(
                json={
                    "available": True,
                    "suggestions": [
                        {
                            "key": mapping_key,
                            "step": "homeassistant",
                            "value": {"garage-soc-factor": "sensor.garage_charge"},
                            "expectedValue": {},
                        }
                    ],
                }
            )

        with chromium.new_page(locale="de-DE") as page:
            page.route("**/setup/state?*", route_state)
            page.route("**/setup/devices", route_devices)
            page.route("**/setup/action", route_action)
            page.goto(f"{servers['eosdash_server']}/eosdash/setup/#start")
            page.get_by_role("link", name="Geräte finden").click()
            discovery = page.get_by_role("region", name="Geräte finden")
            discovery.get_by_role("button", name="Home Assistant durchsuchen", exact=True).click()
            expect(discovery.get_by_text("Garage battery")).to_be_visible()
            expect(
                discovery.get_by_text("Passende EOS-Profile: KOSTAL PLENTICORE plus")
            ).to_be_visible()
            discovery.get_by_text("Entitäten anzeigen").click()
            expect(discovery.get_by_text("sensor.garage_charge")).to_contain_text("Ladezustand")
            expect(discovery.get_by_text("Solar inverter")).to_have_count(0)

            discovery.get_by_role(
                "button", name="Home Assistant und lokales Netzwerk durchsuchen"
            ).click()
            expect(discovery.get_by_text("Solar inverter")).to_be_visible()
            discovery.get_by_label("Private IPv4-Adresse").fill("192.168.1.55")
            discovery.get_by_role("button", name="IP prüfen").click()
            expect(discovery.get_by_text("192.168.1.55", exact=False)).to_be_visible()
            expect(discovery.get_by_text("Garage battery")).to_be_visible()
            discovery.get_by_label("Vorhandenes EOS-Gerät auswählen").select_option("garage")
            discovery.get_by_role("button", name="Messzuordnung vorschlagen").click()
            discovery.get_by_role("link", name="Messzuordnung prüfen").click()
            expect(page.locator(f'[id="field-{mapping_key}"]')).to_contain_text(
                "sensor.garage_charge"
            )
            assert actions == [
                {
                    "action": "suggest_device",
                    "step": "devices",
                    "deviceId": "homeassistant:ha-battery",
                    "targetId": "garage",
                }
            ]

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

    def test_guided_entity_search_filters_and_updates_selections(
        self, chromium: Browser, servers: dict[str, Any]
    ) -> None:
        """Combine entity type and name filters, then update read-only selections."""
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
                    "keys": ["battery-soc-factor", "battery-power-l1-w"],
                    "measurementKinds": {
                        "battery-soc-factor": "soc",
                        "battery-power-l1-w": "power",
                    },
                },
                {
                    "key": prefix + "config_entity_ids",
                    "kind": "json",
                    "widget": "map",
                    "value": {"general/timezone_override": "sensor.legacy_timezone"},
                    "targetTypes": {"general/timezone_override": "text"},
                },
                {
                    "key": prefix + "solution_entity_ids",
                    "kind": "multiselect",
                    "value": [],
                    "options": ["sensor.eos_future_solution"],
                },
            ],
            "entities": [
                {"id": "sensor.import", "name": "Netzbezug Haus", "kind": "energy"},
                {"id": "sensor.power", "name": "Batterieleistung", "kind": "power"},
                {"id": "input_number.limit", "name": "Batteriegrenze", "kind": "positive_power"},
                {"id": "input_text.timezone", "name": "Zeitzone", "kind": "state"},
            ],
        }
        with chromium.new_page(locale="de-DE") as page:
            page.route("**/setup/state?*", lambda route: route.fulfill(json=snapshot))
            page.route("**/setup/action", lambda route: route.fulfill(json=snapshot))
            page.goto(str(servers["eosdash_server"]) + "/eosdash/setup/#homeassistant")
            meter = page.locator("form").filter(
                has=page.locator(f'[id="field-{prefix}grid_import_emr_entity_ids"]')
            )
            picker = meter.get_by_text("Entität suchen", exact=True)
            picker.click()
            results = meter.locator("details li button")
            entity_type = meter.get_by_label("Entitätstyp")
            search = meter.get_by_role("searchbox", name="Name oder Entitäts-ID")
            expect(entity_type).to_have_value("")
            search.fill("BATTERIE")
            expect(results).to_have_count(2)
            entity_type.select_option("input_number")
            expect(results).to_have_count(1)
            expect(results.first).to_contain_text("Batteriegrenze")
            search.fill("Zeitzone")
            expect(results).to_have_count(0)
            entity_type.select_option("sensor")
            search.fill("sensor.import")
            expect(results.first).to_contain_text("Netzbezug Haus")
            results.first.click()
            selected = meter.locator(".selected-entity")
            expect(selected).to_have_count(2)
            expect(selected.filter(has_text="Netzbezug Haus")).to_contain_text("sensor.import")
            expect(meter.locator("textarea")).to_have_count(0)
            meter.get_by_role("button", name="sensor.legacy_meter entfernen").click()
            expect(selected).to_have_count(1)
            picker.click()
            expect(results.filter(has_text="Netzbezug Haus")).to_have_count(0)
            manual = meter.get_by_label("Entitäts-ID manuell eingeben")
            manual.fill("sensor.custom")
            manual.press("Enter")
            expect(selected.filter(has_text="sensor.custom")).to_be_visible()
            with page.expect_request(lambda request: request.method == "POST") as submitted:
                meter.get_by_role("button", name="Änderung übernehmen").click()
            assert submitted.value.post_data_json == {
                "action": "update",
                "step": "homeassistant",
                "key": prefix + "grid_import_emr_entity_ids",
                "value": ["sensor.import", "sensor.custom"],
            }
            mapping = page.locator(f'[id="field-{prefix}device_measurement_entity_ids"]')
            mapping.get_by_role("button", name="sensor.legacy_soc entfernen").click()
            expect(mapping.get_by_label("EOS-Schlüssel")).to_have_count(0)
            mapping.get_by_role("button", name="Eintrag hinzufügen").click()
            mapping.get_by_text("Entität suchen", exact=True).click()
            mapping.get_by_label("Entitätstyp").select_option("sensor")
            power = mapping.get_by_role("button", name="Batterieleistung sensor.power")
            expect(power).to_be_visible()
            key = mapping.get_by_label("EOS-Schlüssel")
            key.fill("battery-power-l1-w")
            expect(key).to_have_js_property(
                "validationMessage", "Wähle eine Entität aus oder gib ihre ID ein."
            )
            power.click()
            expect(mapping.locator(".selected-entity")).to_contain_text("Batterieleistung")
            expect(key).to_have_js_property("validationMessage", "")
            with page.expect_request(lambda request: request.method == "POST") as submitted:
                mapping.locator("..").get_by_role("button", name="Änderung übernehmen").click()
            assert submitted.value.post_data_json == {
                "action": "update",
                "step": "homeassistant",
                "key": prefix + "device_measurement_entity_ids",
                "value": {"battery-power-l1-w": "sensor.power"},
            }
            outputs = page.locator("form").filter(
                has=page.locator(f'[id="field-{prefix}solution_entity_ids"]')
            )
            outputs.locator("summary").click()
            expect(outputs.locator("details li button")).to_have_text("sensor.eos_future_solution")

            setting = page.locator(f'[id="field-{prefix}config_entity_ids"]')
            setting.get_by_text("Entität suchen", exact=True).click()
            setting.get_by_label("Entitätstyp").select_option("input_text")
            setting.get_by_role("button", name="Zeitzone input_text.timezone").click()
            expect(setting.get_by_label("EOS-Schlüssel")).to_have_value("general/timezone_override")
            expect(setting.locator(".selected-entity")).to_have_count(1)
            expect(setting.locator(".selected-entity")).to_contain_text("Zeitzone")
