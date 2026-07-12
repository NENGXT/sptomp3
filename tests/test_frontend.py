import re
import unittest
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
HTML_PATH = ROOT / "frontend" / "index.html"
JS_PATH = ROOT / "frontend" / "app.js"
CSS_PATH = ROOT / "frontend" / "styles.css"


class FrontendParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.elements: list[tuple[str, dict[str, str | None]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.elements.append((tag, dict(attrs)))


class FrontendContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.html = HTML_PATH.read_text(encoding="utf-8")
        cls.javascript = JS_PATH.read_text(encoding="utf-8")
        cls.css = CSS_PATH.read_text(encoding="utf-8")
        cls.parser = FrontendParser()
        cls.parser.feed(cls.html)
        cls.ids = [attrs["id"] for _, attrs in cls.parser.elements if attrs.get("id")]

    def test_element_ids_are_unique(self) -> None:
        duplicates = [element_id for element_id, count in Counter(self.ids).items() if count > 1]
        self.assertEqual(duplicates, [])

    def test_javascript_id_selectors_exist_in_html(self) -> None:
        referenced_ids = set(re.findall(r'querySelector\("#([A-Za-z0-9_-]+)"\)', self.javascript))
        missing = referenced_ids.difference(self.ids)
        self.assertEqual(missing, set())

    def test_form_labels_target_existing_controls(self) -> None:
        labels = [attrs["for"] for tag, attrs in self.parser.elements if tag == "label" and attrs.get("for")]
        missing = set(labels).difference(self.ids)
        self.assertEqual(missing, set())

    def test_every_button_declares_a_safe_type(self) -> None:
        buttons = [attrs for tag, attrs in self.parser.elements if tag == "button"]
        self.assertTrue(buttons)
        self.assertTrue(all(attrs.get("type") in {"button", "submit"} for attrs in buttons))

    def test_progressbar_exposes_accessible_range(self) -> None:
        progressbars = [
            attrs for _, attrs in self.parser.elements
            if attrs.get("role") == "progressbar"
        ]
        self.assertEqual(len(progressbars), 1)
        progressbar = progressbars[0]
        self.assertEqual(progressbar.get("aria-valuemin"), "0")
        self.assertEqual(progressbar.get("aria-valuemax"), "100")
        self.assertEqual(progressbar.get("aria-valuenow"), "0")
        self.assertTrue(progressbar.get("aria-label"))

    def test_status_updates_use_dedicated_live_region(self) -> None:
        status_announcers = [
            attrs for _, attrs in self.parser.elements
            if attrs.get("id") == "status-announcement"
        ]
        self.assertEqual(len(status_announcers), 1)
        self.assertEqual(status_announcers[0].get("role"), "status")
        self.assertEqual(status_announcers[0].get("aria-live"), "polite")
        self.assertNotIn("aria-live=\"polite\" aria-atomic=\"false\"", self.html)

    def test_core_recovery_and_repeat_actions_are_present(self) -> None:
        required_ids = {
            "url-feedback",
            "edit-link-button",
            "elapsed-time",
            "progress-label",
            "new-task-button",
        }
        self.assertTrue(required_ids.issubset(self.ids))
        self.assertIn("回到输入框修改链接", self.html)
        self.assertIn("再处理一首", self.html)

    def test_motion_has_reduced_motion_fallback(self) -> None:
        self.assertIn("prefers-reduced-motion: reduce", self.css)
        self.assertIn("preferredScrollBehavior", self.javascript)

    def test_known_platform_feedback_is_implemented(self) -> None:
        for platform in ("Spotify", "网易云音乐", "YouTube Music", "Deezer"):
            self.assertIn(platform, self.javascript)
        self.assertIn("请换成单曲页面", self.javascript)

    def test_input_keeps_guidance_above_without_clear_control(self) -> None:
        self.assertNotIn('id="clear-button"', self.html)
        self.assertNotIn("clearButton", self.javascript)
        self.assertLess(self.html.index('id="url-hint"'), self.html.index('class="url-control"'))
        self.assertIn(".url-hint-top", self.css)

    def test_active_job_can_be_restored_after_refresh(self) -> None:
        self.assertIn("window.sessionStorage.setItem", self.javascript)
        self.assertIn("window.sessionStorage.getItem", self.javascript)
        self.assertIn("restoreActiveJob();", self.javascript)
        self.assertIn("正在接回刷新前的处理任务", self.javascript)
        self.assertIn("reconnect-button", self.html)
        self.assertIn("正在进行第 ${pollFailureCount} / 3 次重试", self.javascript)

    def test_technical_errors_have_plain_language_summaries(self) -> None:
        self.assertIn("friendlyErrorMessage", self.javascript)
        self.assertIn("FFmpeg（音频转换工具）", self.javascript)
        self.assertIn("详细原因保留在处理记录中", self.javascript)

    def test_frontend_matches_backend_input_limits_and_validation_errors(self) -> None:
        self.assertIn('maxlength="2048"', self.html)
        self.assertIn('maxlength="300"', self.html)
        self.assertIn("apiErrorMessage(data, response.status)", self.javascript)
        self.assertIn("音乐链接过长，请检查是否粘贴了多余内容", self.javascript)
        self.assertIn("补充的歌名和歌手信息过长", self.javascript)

    def test_brand_icon_and_cover_fallback_exist(self) -> None:
        self.assertIn('href="/favicon.svg"', self.html)
        self.assertTrue((ROOT / "frontend" / "favicon.svg").exists())
        self.assertIn("cover-fallback", self.html)
        self.assertIn('cover.addEventListener("error"', self.javascript)

    def test_theme_controls_support_system_light_and_dark(self) -> None:
        for theme in ("system", "light", "dark"):
            self.assertIn(f'data-theme-value="{theme}"', self.html)
        self.assertIn('role="group" aria-label="外观主题"', self.html)
        self.assertIn('localStorage.getItem("dldl.theme")', self.html)
        self.assertIn("prefers-color-scheme: dark", self.css)
        self.assertIn("systemThemeQuery.addEventListener", self.javascript)
        self.assertIn("localStorage.setItem(themeStorageKey, mode)", self.javascript)

    def test_theme_controls_are_accessibly_stateful(self) -> None:
        theme_buttons = [
            attrs for tag, attrs in self.parser.elements
            if tag == "button" and attrs.get("data-theme-value")
        ]
        self.assertEqual(len(theme_buttons), 3)
        self.assertTrue(all(attrs.get("aria-pressed") in {"true", "false"} for attrs in theme_buttons))

    def test_theme_swap_updates_all_component_colors_atomically(self) -> None:
        self.assertIn("beginAtomicThemeSwap", self.javascript)
        self.assertIn('classList.add("is-theme-switching")', self.javascript)
        self.assertIn('classList.remove("is-theme-switching")', self.javascript)
        self.assertIn("html.is-theme-switching .url-control", self.css)
        self.assertIn("html.is-theme-switching button", self.css)
        self.assertIn("transition: none !important", self.css)
        self.assertIn("background-color .42s", self.css)

    def test_expanded_card_remains_vertically_scrollable(self) -> None:
        self.assertRegex(self.css, r"html\s*\{[^}]*overflow-y:\s*auto")
        self.assertRegex(self.css, r"body\s*\{[^}]*overflow-y:\s*auto")
        self.assertRegex(self.css, r"\.app-card\s*\{[^}]*margin-block:\s*auto")
        self.assertIn("min-height: 100dvh", self.css)

    def test_result_replaces_input_with_a_compact_reveal(self) -> None:
        self.assertIn('appCard.classList.add("has-result")', self.javascript)
        self.assertIn('appCard.classList.remove("has-result")', self.javascript)
        self.assertIn(".app-card.has-result .input-deck", self.css)
        self.assertIn("@keyframes result-reveal", self.css)

    def test_result_shows_only_user_facing_track_identity(self) -> None:
        self.assertNotIn("查看匹配验证详情", self.html)
        self.assertNotIn('id="track-meta"', self.html)
        self.assertIn("resultTitle.textContent = result.title", self.javascript)
        self.assertIn('trackTitle.textContent = result.artist || "未知歌手"', self.javascript)
        self.assertIn("text-overflow: ellipsis", self.css)
        self.assertIn('.status-deck[data-status="error"]', self.css)

    def test_primary_action_exposes_real_job_progress(self) -> None:
        self.assertIn('id="button-progress-value"', self.html)
        self.assertIn("button-progress-fill", self.html)
        self.assertIn("setButtonProgress(progress)", self.javascript)
        self.assertIn('submitButton.style.setProperty("--button-progress"', self.javascript)
        self.assertIn("生成进度 ${safeProgress}%", self.javascript)
        self.assertIn(".prepare-button.is-running", self.css)
        self.assertIn("@keyframes progress-wave-animation", self.css)
        self.assertNotIn("progress-sheen", self.css)
        self.assertIn(".prepare-button.is-running .button-progress-fill { opacity: 1; }", self.css)
        self.assertIn('.prepare-button.is-running[data-progress="0"] .button-progress-fill { opacity: 0; }', self.css)
        self.assertIn("animation-play-state: paused", self.css)
        self.assertIn('class="button-progress-indicator"', self.html)
        self.assertIn(".button-progress-indicator", self.css)
        self.assertNotIn('.prepare-button.is-running[data-progress="100"]', self.css)
        self.assertNotIn("clip-path: polygon", self.css)

    def test_primary_action_is_centered_without_decorative_arrow(self) -> None:
        self.assertIn('class="prepare-action-band"', self.html)
        self.assertIn(".prepare-action-band", self.css)
        self.assertIn("place-items: center", self.css)
        self.assertNotIn("button-arrow", self.html)

    def test_footer_uses_a_standard_rights_disclaimer(self) -> None:
        self.assertIn("© 2026 DLDL", self.html)
        self.assertIn("与相关音乐平台无隶属关系", self.html)
        self.assertIn("版权归各自权利人所有", self.html)
        self.assertIn("确保用途合法", self.html)
        self.assertIn("grid-template-columns: 1fr", self.css)

    def test_advanced_audio_options_are_connected_to_real_requests(self) -> None:
        self.assertIn('id="audio-bitrate"', self.html)
        self.assertIn('value="0" selected>智能最高（推荐）', self.html)
        self.assertIn('>320 kbps<', self.html)
        self.assertIn('id="audio-sample-rate"', self.html)
        self.assertIn('>44.1 kHz<', self.html)
        self.assertNotIn('value="96000"', self.html)
        self.assertIn("先读取最终音源规格", self.html)
        self.assertIn('id="source-audio-spec"', self.html)
        self.assertIn('id="output-audio-spec"', self.html)
        self.assertIn("formatSourceAudioSpec(result)", self.javascript)
        self.assertIn("formatOutputAudioSpec(result)", self.javascript)
        self.assertIn('querySelector("#audio-bitrate")', self.javascript)
        self.assertIn('querySelector("#audio-sample-rate")', self.javascript)
        self.assertIn("audio_bitrate_kbps: Number(audioBitrateSelect.value)", self.javascript)
        self.assertIn("audio_sample_rate_hz: Number(audioSampleRateSelect.value)", self.javascript)

    def test_shared_mode_has_invite_gate_and_task_token_flow(self) -> None:
        self.assertIn('id="access-gate"', self.html)
        self.assertIn('id="invite-code"', self.html)
        self.assertNotIn('id="share-badge"', self.html)
        self.assertNotIn("shareBadge", self.javascript)
        self.assertIn('class="access-masthead"', self.html)
        self.assertIn("width: min(100%, 560px)", self.css)
        self.assertIn('fetch("/api/config")', self.javascript)
        self.assertIn('headers.set("X-DLDL-Invite"', self.javascript)
        self.assertIn("jobToken: data.job_token", self.javascript)
        self.assertNotIn("encodeURIComponent(jobToken)", self.javascript)
        self.assertIn('headers["X-DLDL-Job-Token"] = jobToken', self.javascript)
        self.assertIn('apiFetch(`/api/jobs/${jobId}`, { headers })', self.javascript)

    def test_shared_download_uses_protected_post_while_personal_keeps_link(self) -> None:
        self.assertIn('completedDownload?.method !== "POST"', self.javascript)
        self.assertIn('method: "POST"', self.javascript)
        self.assertIn("job_id: completedDownload.jobId", self.javascript)
        self.assertIn("job_token: completedDownload.jobToken", self.javascript)
        self.assertIn("const blob = await response.blob()", self.javascript)
        self.assertIn("URL.createObjectURL(blob)", self.javascript)
        self.assertIn("downloadLink.href = result.download_url", self.javascript)
        self.assertIn('result.download_method === "POST"', self.javascript)

    def test_download_hover_does_not_move_button(self) -> None:
        self.assertIn(".download-button:hover { background: var(--accent-strong); }", self.css)

    def test_prepare_hover_does_not_move_button(self) -> None:
        self.assertIn(".prepare-button:not(:disabled):hover { background: var(--accent-strong); }", self.css)
        self.assertNotIn(".prepare-button:not(:disabled):hover { background: var(--accent-strong); transform", self.css)

    def test_only_advanced_toggle_has_hover_feedback(self) -> None:
        self.assertIn('id="advanced-toggle"', self.html)
        self.assertIn('aria-controls="advanced-body"', self.html)
        self.assertIn('id="advanced-body"', self.html)
        self.assertIn("advancedToggle.addEventListener", self.javascript)
        self.assertIn(".advanced-toggle:hover", self.css)
        self.assertNotIn("summary:hover", self.css)

    def test_download_heading_is_reduced_to_one_clear_instruction(self) -> None:
        self.assertNotIn(">DOWNLOAD<", self.html)
        self.assertNotIn(">粘贴单曲链接<", self.html)
        self.assertIn('id="tool-title" class="deck-intro"', self.html)
        self.assertIn("粘贴音乐链接，生成 MP3", self.html)
        self.assertNotIn("粘贴音乐链接，生成 MP3。", self.html)
        self.assertIn(".deck h2.deck-intro", self.css)
        self.assertIn("margin: 1px 0 10px", self.css)

    def test_advanced_options_use_a_curtain_reveal(self) -> None:
        self.assertIn('class="advanced-body-inner"', self.html)
        self.assertIn("grid-template-rows: 0fr", self.css)
        self.assertIn("grid-template-rows: 1fr", self.css)
        self.assertIn('advancedBody.setAttribute("aria-hidden"', self.javascript)

    def test_theme_aware_canvas_noise_has_accessible_fallbacks(self) -> None:
        self.assertIn('id="ambient-noise"', self.html)
        self.assertIn('document.querySelector("#ambient-noise")', self.javascript)
        self.assertIn("requestAnimationFrame(animateNoise)", self.javascript)
        self.assertIn("buildNoiseGrid", self.javascript)
        self.assertIn("randomizeNoiseGrid", self.javascript)
        self.assertIn("hardwareConcurrency", self.javascript)
        self.assertIn("prefers-reduced-motion: reduce", self.css)
        self.assertIn("reducedMotionQuery.matches", self.javascript)
        self.assertIn("--noise-dot", self.css)
        self.assertIn("--noise-accent", self.css)

    def test_card_uses_theme_aware_frosted_glass(self) -> None:
        self.assertIn("--glass:", self.css)
        self.assertIn("--glass-border:", self.css)
        self.assertIn("backdrop-filter: blur(26px)", self.css)
        self.assertIn("@supports not", self.css)


if __name__ == "__main__":
    unittest.main()
