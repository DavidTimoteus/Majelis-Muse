"""Static browser-contract tests for the dependency-free monochrome UI."""

import unittest
from pathlib import Path

STATIC = Path(__file__).parent.parent / "app" / "static"


class UiContractTests(unittest.TestCase):
    def setUp(self):
        self.html = (STATIC / "index.html").read_text(encoding="utf-8")
        self.css = (STATIC / "styles.css").read_text(encoding="utf-8")
        self.js = (STATIC / "app.js").read_text(encoding="utf-8")

    def test_three_column_layout_exists(self):
        for token in ("panel-left", "chat", "panel-right", "workspace"):
            self.assertIn(token, self.html)
        self.assertIn("display: flex", self.css)
        self.assertIn(".panel-left", self.css)
        self.assertIn(".panel-right", self.css)

    def test_no_overlapping_sidebars_on_narrow_screens(self):
        # The old build stacked both sidebars in the same grid row and overlapped.
        self.assertIn(".workspace { flex-direction: column;", self.css)
        self.assertNotIn("grid-row: 3", self.css)

    def test_model_text_uses_textcontent(self):
        self.assertIn("textContent", self.js)
        self.assertNotIn("innerHTML", self.js)
        self.assertNotIn("outerHTML", self.js)

    def test_no_inline_event_handlers_under_csp(self):
        self.assertNotIn("onclick=", self.html)
        self.assertNotIn("onload=", self.html)

    def test_csrf_header_is_sent_on_mutations(self):
        self.assertIn('headers["X-CSRF-Token"]', self.js)
        self.assertIn('credentials: "include"', self.js)

    def test_provider_state_is_visible_outside_settings(self):
        self.assertIn('id="providerPills"', self.html)
        self.assertIn('id="providerBanner"', self.html)
        self.assertIn("renderProviderPills", self.js)
        self.assertIn("renderBanner", self.js)

    def test_task_progress_is_visible(self):
        self.assertIn('id="taskPanel"', self.html)
        self.assertIn('id="taskList"', self.html)
        self.assertIn("renderTaskPanel", self.js)

    def test_logout_is_reachable(self):
        self.assertIn('id="logoutBtn"', self.html)
        self.assertIn("async logout()", self.js)

    def test_rooms_can_be_created_edited_and_deleted_in_ui(self):
        self.assertIn('id="roomModal"', self.html)
        self.assertIn('id="manageRoomBtn"', self.html)
        self.assertIn('id="deleteRoomBtn"', self.html)
        self.assertIn("async openRoomManager()", self.js)
        self.assertIn("async deleteRoom()", self.js)
        self.assertIn("room-system", self.css)

    def test_member_and_room_names_are_editable(self):
        self.assertIn('id="renameRoomBtn"', self.html)
        self.assertIn("beginSeatEdit", self.js)
        self.assertIn("async renameRoom()", self.js)
        self.assertIn("/api/seats/${encodeURIComponent(seat.id)}", self.js)
        self.assertIn(".seat-edit-input", self.css)
        self.assertIn(".mini-btn", self.css)

    def test_theme_avoids_ai_slop_patterns(self):
        self.assertNotIn("background-clip: text", self.css)
        self.assertNotIn("backdrop-filter", self.css)
        self.assertNotIn("border-left: 3px", self.css)
        self.assertIn("--accent: #6b74d6", self.css)
        self.assertIn("prefers-reduced-motion", self.css)

    def test_modal_focus_management(self):
        self.assertIn("trapFocus", self.js)
        self.assertIn('event.key === "Escape"', self.js)
        self.assertIn("lastFocus", self.js)

    def test_svg_icons_instead_of_emoji(self):
        self.assertIn("createElementNS", self.js)
        self.assertNotIn("➤", self.html)
        self.assertNotIn("🗑", self.html)

    def test_visible_focus_and_loading_states(self):
        self.assertIn(":focus-visible", self.css)
        self.assertIn('aria-busy', self.js)
        self.assertIn('role="alert"', self.html)
        self.assertIn('role="status"', self.html)
        self.assertIn('aria-relevant="additions"', self.html)
        self.assertIn('id="charCount"', self.html)
        self.assertIn("near-limit", self.css)

    def test_polling_respects_hidden_tab_and_uses_cursor(self):
        self.assertIn("document.hidden", self.js)
        self.assertIn("after_id=", self.js)
        self.assertIn("1500", self.js)

    def test_responsive_breakpoints_present(self):
        self.assertIn("@media (max-width: 1180px)", self.css)
        self.assertIn("@media (max-width: 900px)", self.css)
        self.assertIn("@media (max-width: 620px)", self.css)

    def test_reduced_motion_respected(self):
        self.assertIn("prefers-reduced-motion", self.css)

    def test_accessibility_labels_present(self):
        self.assertIn('aria-label="Kirim pesan"', self.html)
        self.assertIn('role="dialog"', self.html)
        self.assertIn('aria-live="polite"', self.html)

    def test_auth_pages_exist_and_are_external_script_only(self):
        for name in ("setup.html", "login.html"):
            content = (STATIC / name).read_text(encoding="utf-8")
            self.assertIn('/static/auth.js', content)
            self.assertNotIn("<script>", content)

    def test_auth_form_controls_are_styled(self):
        self.assertIn(".auth-card input", self.css)
        self.assertIn(".auth-card button[type=\"submit\"]", self.css)
        self.assertIn("body.auth-page", self.css)

    def test_no_fake_telemetry_or_demo_avatar(self):
        self.assertNotIn("demo", self.html.lower())
        self.assertNotIn("placeholder response", self.js.lower())


if __name__ == "__main__":
    unittest.main()
