"""Tests for CTO AI usage pricing, Discord formatting, and providers."""
from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from bigas.providers.usage.base import UsageEvent, usage_provider_enabled
from bigas.providers.usage.cursor import CursorCloudAgentUsageProvider
from bigas.providers.usage.llm_logs import (
    CloudRunLlmUsageProvider,
    _parse_log_payload,
    _usage_project_ids,
)
from bigas.resources.cto.usage.pricing import (
    CursorTokenUsage,
    estimate_cursor_cost_usd,
    resolve_cursor_price_usd_per_mtok,
)
from bigas.resources.cto.usage.service import (
    fetch_ai_usage,
    format_cursor_usage_discord_lines,
    format_weekly_cto_ai_report,
    build_weekly_cfo_ai_report,
    enrich_with_prior_period,
    publish_weekly_cfo_ai_report,
)


class CursorPricingTests(unittest.TestCase):
    def test_composer_standard_price(self):
        prices = resolve_cursor_price_usd_per_mtok("composer-2.5")
        self.assertEqual(prices, (0.50, 2.50, 0.50, 0.20))

    def test_composer_fast_price(self):
        prices = resolve_cursor_price_usd_per_mtok("composer-2.5-fast")
        self.assertEqual(prices, (3.00, 15.00, 3.00, 0.20))

    def test_estimate_includes_cache(self):
        usage = CursorTokenUsage(
            input_tokens=1_000_000,
            output_tokens=1_000_000,
            cache_write_tokens=0,
            cache_read_tokens=1_000_000,
        )
        # 0.50 + 2.50 + 0.20
        cost = estimate_cursor_cost_usd("composer-2.5", usage)
        self.assertEqual(cost, 3.2)

    def test_from_mapping_camel_case(self):
        usage = CursorTokenUsage.from_mapping(
            {
                "inputTokens": 10,
                "outputTokens": 5,
                "cacheWriteTokens": 2,
                "cacheReadTokens": 20,
            }
        )
        self.assertEqual(usage.total_tokens, 37)


class DiscordFormatTests(unittest.TestCase):
    def test_discord_lines(self):
        usage = CursorTokenUsage(
            input_tokens=6320,
            output_tokens=1450,
            cache_write_tokens=7100,
            cache_read_tokens=21300,
        )
        lines = format_cursor_usage_discord_lines(
            usage=usage, model="composer-2.5", est_cost_usd=0.42
        )
        self.assertTrue(any("Cursor usage:" in line for line in lines))
        self.assertTrue(any("0.4200" in line for line in lines))
        self.assertTrue(any("≈$" in line for line in lines))
        self.assertFalse(any("~$" in line for line in lines))

    def test_discord_lines_omit_zero_usage(self):
        lines = format_cursor_usage_discord_lines(
            usage=CursorTokenUsage(),
            model="grok-4.7",
            est_cost_usd=None,
        )
        self.assertEqual(lines, [])

    def test_discord_lines_known_model_without_cost(self):
        usage = CursorTokenUsage(input_tokens=100, output_tokens=20)
        lines = format_cursor_usage_discord_lines(
            usage=usage, model="grok-4.7", est_cost_usd=None
        )
        self.assertTrue(any("Cursor usage:" in line for line in lines))
        self.assertTrue(any("n/a (grok-4.7)" in line for line in lines))
        self.assertFalse(any("unknown model" in line for line in lines))


class WeeklyReportTests(unittest.TestCase):
    def test_format_weekly_report(self):
        report = {
            "days": 7,
            "totals": {
                "est_cost_usd": 12.34,
                "events": 4,
                "by_provider": {"cursor": 8.1, "llm_logs": 4.24},
                "by_feature": {"cto_autofix": 8.1, "cto_pr_review": 4.24, "chat": 1.1},
                "activity_by_feature": {
                    "cto_autofix": 2,
                    "cto_pr_review": 1,
                    "chat": 1,
                },
            },
            "events": [
                {"feature": "cto_autofix"},
                {"feature": "cto_autofix"},
                {"feature": "cto_pr_review"},
                {"feature": "chat"},
            ],
            "top_prs": [
                {"pr_url": "https://github.com/o/r/pull/1", "est_cost_usd": 2.1},
            ],
            "errors": [],
        }
        msg = format_weekly_cto_ai_report(report)
        self.assertIn("Bigas AI + cloud usage", msg)
        self.assertIn("$12.34", msg)
        self.assertIn("≈$", msg)
        self.assertNotIn("~$", msg)
        self.assertIn("Top drivers:", msg)
        self.assertIn("By area:", msg)
        self.assertIn("Engineering (PR + autofix)", msg)
        self.assertIn("cursor:", msg)
        self.assertIn("Top features", msg)
        self.assertIn("cto_autofix:", msg)
        self.assertIn("cto_pr_review:", msg)
        self.assertIn("chat:", msg)
        self.assertIn("/call)", msg)

    def test_format_flags_gcp_billing_blocked(self):
        report = {
            "days": 7,
            "totals": {"est_cost_usd": 1.0, "invoice_cost_usd": 0.0, "events": 1},
            "errors": [
                {
                    "provider": "gcp_billing",
                    "error": "Cloud Billing export table not found in bigas-503008.gcp_billing.",
                }
            ],
        }
        msg = format_weekly_cto_ai_report(report)
        self.assertIn("GCP invoice: unavailable", msg)
        self.assertIn("Standard usage cost export", msg)
        self.assertIn("console.cloud.google.com/billing/", msg)
        self.assertNotIn("Provider errors:", msg)
        self.assertNotIn("~$", msg)

    def test_format_includes_wow_when_prior_present(self):
        report = {
            "days": 7,
            "totals": {"est_cost_usd": 12.0, "events": 2, "by_feature": {}},
            "prior_period": {"days": 7, "totals": {"est_cost_usd": 10.0}},
        }
        msg = format_weekly_cto_ai_report(report)
        self.assertIn("vs prior 7d:", msg)
        self.assertIn("+20%", msg)

    def test_enrich_with_prior_period(self):
        class FakeProvider:
            name = "cursor"
            display_name = "Fake"

            def fetch_usage(self, *, start, end, feature_prefix=None):
                # Prior window (before 2026-08-03) → cheaper; current window higher.
                cost = 1.0 if end.day <= 3 else 2.0
                return [
                    UsageEvent(
                        provider="cursor",
                        source_id="bc-1",
                        started_at=start.isoformat(),
                        feature="cto_autofix",
                        model="composer-2.5",
                        est_cost_usd=cost,
                    )
                ]

        now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
        current = fetch_ai_usage(
            days=7,
            provider="all",
            providers=[FakeProvider()],
            now=now,
        )
        enriched = enrich_with_prior_period(current, providers=[FakeProvider()])
        self.assertIn("prior_period", enriched)
        self.assertEqual(enriched["totals"]["est_cost_usd"], 2.0)
        self.assertEqual(enriched["prior_period"]["totals"]["est_cost_usd"], 1.0)
        msg = format_weekly_cto_ai_report(enriched)
        self.assertIn("vs prior 7d:", msg)
        self.assertIn("+100%", msg)


class FetchAiUsageTests(unittest.TestCase):
    def test_aggregates_providers(self):
        class FakeProvider:
            name = "cursor"
            display_name = "Fake"

            def fetch_usage(self, *, start, end, feature_prefix=None):
                return [
                    UsageEvent(
                        provider="cursor",
                        source_id="bc-1",
                        started_at=start.isoformat(),
                        feature="cto_autofix",
                        model="composer-2.5",
                        input_tokens=1000,
                        output_tokens=100,
                        total_tokens=1100,
                        est_cost_usd=1.25,
                        meta={"pr_url": "https://github.com/o/r/pull/9"},
                    )
                ]

        now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
        report = fetch_ai_usage(
            days=7,
            provider="all",
            feature_prefix="cto_",
            providers=[FakeProvider()],
            now=now,
        )
        self.assertTrue(report["success"])
        self.assertEqual(report["totals"]["events"], 1)
        self.assertEqual(report["totals"]["activity_by_feature"], {"cto_autofix": 1})
        self.assertEqual(report["totals"]["est_cost_usd"], 1.25)
        self.assertEqual(report["totals"]["invoice_cost_usd"], 0.0)
        self.assertEqual(report["totals"]["by_app"]["bigas"], 1.25)
        self.assertEqual(report["top_prs"][0]["pr_url"], "https://github.com/o/r/pull/9")

    def test_aggregates_app_and_model_tier(self):
        class FakeProvider:
            name = "llm_logs"
            display_name = "Fake"

            def fetch_usage(self, *, start, end, feature_prefix=None):
                return [
                    UsageEvent(
                        provider="llm_logs",
                        source_id="v1",
                        started_at=start.isoformat(),
                        feature="llm.living_analysis",
                        model="gemini-2.5-pro",
                        est_cost_usd=1.0,
                        meta={
                            "app": "vcfieldassistant",
                            "model_tier": "judgment",
                            "empty_response": True,
                            "empty_fallback": True,
                        },
                    ),
                    UsageEvent(
                        provider="llm_logs",
                        source_id="v2",
                        started_at=start.isoformat(),
                        feature="llm.living_analysis",
                        model="gemini-2.5-flash",
                        est_cost_usd=0.2,
                        meta={"app": "vcfieldassistant", "model_tier": "helper"},
                    ),
                ]

        now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
        report = fetch_ai_usage(
            days=7,
            provider="all",
            feature_prefix=None,
            providers=[FakeProvider()],
            now=now,
        )
        self.assertEqual(report["totals"]["by_app"]["vcfieldassistant"], 1.2)
        self.assertEqual(report["totals"]["by_model_tier"]["judgment"], 1.0)
        self.assertEqual(report["totals"]["by_model_tier"]["helper"], 0.2)
        self.assertEqual(report["totals"]["empty_response_events"], 1)
        self.assertEqual(report["totals"]["empty_fallback_events"], 1)
        msg = format_weekly_cto_ai_report(report)
        self.assertIn("vcfieldassistant", msg)
        self.assertIn("judgment", msg)

    @patch.dict("os.environ", {"BIGAS_LLM_USAGE_PROJECTS": ""}, clear=False)
    def test_default_usage_projects_include_portfolio(self):
        ids = _usage_project_ids("bigas-503008")
        self.assertEqual(
            ids,
            [
                "bigas-503008",
                "vcfieldassistant",
                "auralearn-491309",
                "multiple-websites-491407",
            ],
        )

    @patch.dict("os.environ", {"BIGAS_LLM_USAGE_PROJECTS": "a, b"}, clear=False)
    def test_usage_projects_env_override_keeps_portfolio_extras(self):
        # Override replaces the default home list, but VFA/AURA/SHARED_VM stay.
        self.assertEqual(
            _usage_project_ids("ignored"),
            [
                "a",
                "b",
                "vcfieldassistant",
                "auralearn-491309",
                "multiple-websites-491407",
            ],
        )

    def test_aggregates_by_board_project(self):
        class FakeProvider:
            name = "mixed"
            display_name = "Fake"

            def fetch_usage(self, *, start, end, feature_prefix=None):
                return [
                    UsageEvent(
                        provider="cursor",
                        source_id="c1",
                        started_at=start.isoformat(),
                        feature="cto_autofix",
                        est_cost_usd=2.0,
                        meta={
                            "repo": "mckort/auralearn",
                            "pr_url": "https://github.com/mckort/auralearn/pull/1",
                        },
                    ),
                    UsageEvent(
                        provider="gcp_billing",
                        source_id="g1",
                        started_at=start.isoformat(),
                        feature="gcp.cloud_run",
                        est_cost_usd=3.0,
                        cost_estimate=False,
                        meta={
                            "app": "vcfieldassistant",
                            "gcp_project": "vcfieldassistant",
                            "cost_kind": "invoice",
                        },
                    ),
                    UsageEvent(
                        provider="llm_logs",
                        source_id="l1",
                        started_at=start.isoformat(),
                        feature="cto_pr_review",
                        est_cost_usd=1.5,
                        meta={"app": "bigas", "gcp_project": "bigas-503008"},
                    ),
                    UsageEvent(
                        provider="tavily",
                        source_id="t1",
                        started_at=start.isoformat(),
                        feature="tavily_search",
                        est_cost_usd=0.4,
                        meta={"app": "vcfieldassistant", "gcp_project": "vcfieldassistant"},
                    ),
                    UsageEvent(
                        provider="cursor",
                        source_id="c2",
                        started_at=start.isoformat(),
                        feature="cto_autofix",
                        est_cost_usd=None,
                        meta={"repo": "mckort/vcfieldassistant"},
                    ),
                ]

        now = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
        report = fetch_ai_usage(
            days=7,
            provider="all",
            providers=[FakeProvider()],
            now=now,
        )
        by_project = report["totals"]["by_project"]
        self.assertEqual(by_project["AURA"], 2.0)
        self.assertEqual(by_project["VFA"], 3.4)
        self.assertEqual(by_project["BIG"], 1.5)
        self.assertEqual(report["totals"]["activity_by_project"]["VFA"], 3)
        self.assertEqual(report["totals"]["activity_by_project"]["AURA"], 1)
        msg = format_weekly_cto_ai_report(report)
        self.assertIn("By board project", msg)
        self.assertIn("AURA:", msg)
        self.assertIn("SHARED_VM", msg)  # legend in heading

    def test_weekly_report_uses_totals_not_truncated_events(self):
        report = {
            "days": 7,
            "totals": {
                "est_cost_usd": 5.0,
                "events": 250,
                "by_feature": {"chat": 3.0, "cto_pr_review": 2.0},
                "activity_by_feature": {"chat": 200, "cto_pr_review": 50},
            },
            "events": [{"feature": "chat"}] * 200,
        }
        msg = format_weekly_cto_ai_report(report)
        self.assertIn("Top features", msg)
        self.assertIn("chat:", msg)
        self.assertIn("200", msg)
        self.assertIn("cto_pr_review:", msg)
        self.assertIn("50", msg)

    def test_cfo_weekly_report_appends_analysis(self):
        report = {
            "days": 7,
            "totals": {"est_cost_usd": 3.0, "events": 2},
            "events": [{"model": "gemini-2.5-pro", "feature": "llm.living_analysis"}],
        }

        class FakeLlm:
            def complete(self, messages, **kwargs):
                return "### Drivers\n- Living analysis led spend.\n### Savings\n- Trim cadence.\n### Model\n- Stay on Pro for judgment."

        with patch(
            "bigas.llm.factory.get_llm_client",
            return_value=(FakeLlm(), "gemini-3.1-pro-preview"),
        ):
            msg = build_weekly_cfo_ai_report(report, include_prior_period=False)
        self.assertIn("CFO: AI + cloud usage", msg)
        self.assertIn("CFO analysis", msg)
        self.assertIn("### Drivers", msg)

    def test_cfo_weekly_report_links_savings_tickets(self):
        class FakeLlm:
            def complete(self, messages, **kwargs):
                return (
                    "### Drivers\n- Firestore reads led the invoice.\n"
                    "### Savings\n- Cut idle reads.\n"
                    "### Model\n- Stay.\n\n"
                    "```actions\n"
                    '[{"id":"firestore-read-ops","title":"Cut idle Firestore reads",'
                    '"detail":"Reads.","impact_usd":140}]\n'
                    "```"
                )

        with patch(
            "bigas.llm.factory.get_llm_client",
            return_value=(FakeLlm(), "gemini-3.1-pro-preview"),
        ), patch(
            "bigas.resources.cto.usage.service.open_cfo_savings_ticket",
            return_value={"key": "BIG-200", "url": "/board?ticket=BIG-200"},
        ) as opener:
            msg = build_weekly_cfo_ai_report(
                {"days": 7, "totals": {"est_cost_usd": 1.0}, "events": []},
                include_prior_period=False,
            )
        opener.assert_called_once()
        self.assertNotIn("```actions", msg)
        self.assertIn("[BIG-200](/board?ticket=BIG-200)", msg)
        self.assertIn("Cut idle Firestore reads", msg)

    def test_cfo_prompt_may_challenge_pro_if_quality_holds(self):
        from bigas.resources.cto.usage.service import CFO_WEEKLY_ANALYSIS_INSTRUCTIONS

        text = CFO_WEEKLY_ANALYSIS_INSTRUCTIONS
        self.assertIn("challenge keeping Gemini Pro", text)
        self.assertIn("must not get worse", text)
        self.assertIn("### Drivers", text)
        self.assertIn("### Savings", text)
        self.assertIn("### Model", text)
        self.assertIn("180 words", text)
        self.assertIn("Invoice SKUs", text)
        self.assertIn("```actions", text)
        self.assertIn("without adding the two figures", text)

    def test_cfo_analysis_complete_heuristic(self):
        from bigas.resources.cto.usage.service import _cfo_analysis_looks_complete

        self.assertTrue(
            _cfo_analysis_looks_complete(
                "### Drivers\n- A.\n### Savings\n- B.\n### Model\n- Stay."
            )
        )
        self.assertTrue(
            _cfo_analysis_looks_complete(
                "### Drivers\n- A.\n### Savings\n- B.\n### Model\n- No changes needed"
            )
        )
        self.assertTrue(
            _cfo_analysis_looks_complete(
                "### Drivers\n- A.\n### Savings\n- B.\n### Model\n10. Keep current stack"
            )
        )
        self.assertFalse(
            _cfo_analysis_looks_complete(
                "### Drivers\n- A.\n### Savings\n- B.\n### Model\nThe model is performi"
            )
        )
        self.assertFalse(
            _cfo_analysis_looks_complete(
                "### Drivers\n- A.\n### Savings\n- B.\n### Model\n### Next section"
            )
        )
        self.assertFalse(
            _cfo_analysis_looks_complete(
                "### Drivers\n* List-price dropped, dominated by `cto_aut"
            )
        )

    def test_cfo_weekly_report_survives_llm_failure(self):
        report = {
            "days": 7,
            "totals": {"est_cost_usd": 1.0, "events": 1},
            "events": [],
        }
        with patch(
            "bigas.llm.factory.get_llm_client",
            side_effect=RuntimeError("no key"),
        ):
            msg = build_weekly_cfo_ai_report(report, include_prior_period=False)
        self.assertIn("CFO: AI + cloud usage", msg)
        self.assertNotIn("CFO analysis", msg)

    def test_weekly_report_names_sku_and_gemini_gap(self):
        report = {
            "days": 7,
            "totals": {"est_cost_usd": 12.0, "events": 2, "invoice_cost_usd": 144.0},
            "events": [
                {
                    "provider": "gcp_billing",
                    "feature": "gcp.firestore",
                    "est_cost_usd": 144.58,
                    "meta": {
                        "gcp_project": "bigas-503008",
                        "gcp_service": "App Engine",
                        "gcp_sku": "Cloud Firestore Read Ops",
                    },
                },
                {
                    "provider": "gcp_billing",
                    "feature": "gcp.gemini_invoice",
                    "est_cost_usd": 235.53,
                    "model": None,
                    "meta": {"gcp_sku": "Gemini 3.8 Flash Output"},
                },
                {
                    "provider": "llm_logs",
                    "feature": "cto_pr_review",
                    "model": "gemini-3.8-flash",
                    "est_cost_usd": 31.43,
                    "input_tokens": 1000,
                    "output_tokens": 400,
                },
            ],
        }
        msg = format_weekly_cto_ai_report(report)
        self.assertIn("Cloud Firestore Read Ops", msg)
        self.assertIn("billed as App Engine", msg)
        self.assertIn("gcp.firestore", msg)
        self.assertIn("invoice ≈$235.53", msg)
        self.assertIn("llm_logs ≈$31.43", msg)
        self.assertIn("in 1,000 / out 400", msg)

    def test_savings_tickets_skip_small_items_and_reuse_open_cards(self):
        from bigas.resources.cto.usage.service import (
            savings_tickets_section,
            split_cfo_actions,
        )

        prose, actions = split_cfo_actions(
            "### Drivers\n- Reads.\n### Savings\n- Cut reads.\n### Model\n- Stay.\n\n"
            "```actions\n"
            "["
            '{"id":"firestore-read-ops","title":"Cut idle Firestore reads","detail":"44M reads.","impact_usd":140},'
            '{"id":"tiny","title":"Ignore noise","detail":"small","impact_usd":2}'
            "]\n"
            "```"
        )
        self.assertIn("### Drivers", prose)
        self.assertNotIn("```actions", prose)
        opened = []

        def opener(action):
            opened.append(action["id"])
            if action["id"] == "firestore-read-ops":
                return {
                    "key": "BIG-200",
                    "url": "/board?ticket=BIG-200",
                    "reused": True,
                }
            return {"key": "BIG-201", "url": "/board?ticket=BIG-201"}

        section = savings_tickets_section(actions, opener=opener)
        self.assertEqual(opened, ["firestore-read-ops"])
        self.assertIn("[BIG-200](/board?ticket=BIG-200)", section)
        self.assertIn("already open", section)
        self.assertNotIn("Ignore noise", section)

    def test_split_cfo_actions_parses_currency_impact_strings(self):
        from bigas.resources.cto.usage.service import split_cfo_actions

        _, actions = split_cfo_actions(
            "### Drivers\n- Reads.\n### Savings\n- Cut reads.\n### Model\n- Stay.\n\n"
            "```actions\n"
            "["
            '{"id":"firestore-read-ops","title":"Cut idle Firestore reads",'
            '"detail":"44M reads.","impact_usd":"$140/week"},'
            '{"id":"log-volume","title":"Drop extra logs","detail":"logs.",'
            '"impact_usd":"1,200"}'
            "]\n"
            "```"
        )
        self.assertEqual(
            [(a["id"], a["impact_usd"]) for a in actions],
            [("firestore-read-ops", 140.0), ("log-volume", 1200.0)],
        )

    def test_savings_section_omits_duplicate_title_without_link(self):
        from bigas.resources.cto.usage.service import savings_tickets_section

        action = {
            "id": "firestore-read-ops",
            "title": "Cut idle Firestore reads",
            "impact_usd": 140,
        }
        section = savings_tickets_section([action], opener=lambda _action: {})
        self.assertEqual(
            section,
            "**Savings tickets**\n- Cut idle Firestore reads (~$140.00/week)",
        )
        self.assertEqual(section.count("Cut idle Firestore reads"), 1)

    def test_savings_section_reports_non_dict_ticket(self):
        from bigas.resources.cto.usage.service import savings_tickets_section

        action = {
            "id": "firestore-read-ops",
            "title": "Cut idle Firestore reads",
            "impact_usd": 140,
        }
        section = savings_tickets_section([action], opener=lambda _action: None)
        self.assertIn("ticket was not created", section)
        self.assertEqual(section.count("Cut idle Firestore reads"), 1)

    def test_slug_from_title_strips_hyphen_left_by_slice(self):
        from bigas.resources.cto.usage.service import _slug_from_title

        self.assertEqual(
            _slug_from_title("Cut idle Firestore reads in productions now"),
            "cut-idle-firestore-reads-in-productions",
        )
        self.assertEqual(
            _slug_from_title("Cut idle Firestore reads"),
            "cut-idle-firestore-reads",
        )

    def test_publish_weekly_goes_to_cfo_not_cto(self):
        with patch(
            "bigas.discord_webhook.post_long_to_discord"
        ) as post:
            publish_weekly_cfo_ai_report("hello cfo")
        post.assert_called_once()
        args, kwargs = post.call_args
        self.assertEqual(kwargs.get("chat_agent_id"), "cfo")
        self.assertEqual(args[1], "hello cfo")


class LlmLogsParseTests(unittest.TestCase):
    def test_parse_json_payload(self):
        entry = {
            "jsonPayload": {
                "event": "llm_usage",
                "feature": "cto_pr_review",
                "prompt_tokens": 10,
            }
        }
        data = _parse_log_payload(entry)
        self.assertEqual(data["feature"], "cto_pr_review")

    def test_parse_text_payload_json(self):
        entry = {
            "textPayload": (
                '{"attempt": "total", "event": "llm_usage", '
                '"feature": "cto_pr_review", "model": "gemini-pro-latest", '
                '"est_cost_usd": 0.18}'
            )
        }
        data = _parse_log_payload(entry)
        self.assertEqual(data["est_cost_usd"], 0.18)

    def test_parse_text_payload_python_logger_prefix(self):
        entry = {
            "textPayload": (
                'INFO:bigas.llm.logging_client:{"app": "bigas", '
                '"event": "llm_usage", "feature": "cto_pr_review", '
                '"model": "gemini-pro-latest", "est_cost_usd": 0.007594}'
            )
        }
        data = _parse_log_payload(entry)
        self.assertEqual(data["app"], "bigas")
        self.assertEqual(data["est_cost_usd"], 0.007594)

    @patch.dict(
        "os.environ",
        {"GOOGLE_CLOUD_PROJECT": "demo-proj", "BIGAS_USAGE_PROVIDERS": "llm_logs"},
        clear=False,
    )
    def test_llm_logs_is_configured(self):
        self.assertTrue(CloudRunLlmUsageProvider.is_configured())

    @patch.dict(
        "os.environ",
        {"GOOGLE_CLOUD_PROJECT": "demo-proj", "BIGAS_USAGE_PROVIDERS": ""},
        clear=False,
    )
    def test_llm_logs_off_unless_listed(self):
        self.assertFalse(CloudRunLlmUsageProvider.is_configured())

    def test_usage_provider_enabled_parses_list(self):
        with patch.dict(
            "os.environ",
            {"BIGAS_USAGE_PROVIDERS": "cursor, llm_logs"},
            clear=False,
        ):
            self.assertTrue(usage_provider_enabled("llm_logs"))
            self.assertTrue(usage_provider_enabled("CURSOR"))
            self.assertFalse(usage_provider_enabled("tavily"))

    @patch.dict(
        "os.environ",
        {
            "GOOGLE_CLOUD_PROJECT": "demo-proj",
            "CURSOR_API_KEY": "k",
            "BIGAS_USAGE_PROVIDERS": "cursor,llm_logs",
        },
        clear=False,
    )
    def test_only_listed_usage_providers_configure(self):
        from bigas.providers.usage.gcp_billing import GcpBillingUsageProvider
        from bigas.providers.usage.tavily import TavilyUsageProvider

        self.assertTrue(CloudRunLlmUsageProvider.is_configured())
        self.assertTrue(CursorCloudAgentUsageProvider.is_configured())
        self.assertFalse(GcpBillingUsageProvider.is_configured())
        self.assertFalse(TavilyUsageProvider.is_configured())

    @patch.dict(
        "os.environ",
        {
            "GOOGLE_CLOUD_PROJECT": "bigas-503008",
            "BIGAS_LLM_USAGE_PROJECTS": "bigas-503008",
        },
        clear=False,
    )
    def test_fetch_raises_when_logging_api_fails(self):
        provider = CloudRunLlmUsageProvider()
        with patch.object(
            provider, "_list_entries", side_effect=RuntimeError("403")
        ):
            with self.assertRaises(RuntimeError) as ctx:
                provider.fetch_usage(
                    start=datetime(2026, 8, 17, tzinfo=timezone.utc),
                    end=datetime(2026, 8, 24, tzinfo=timezone.utc),
                )
        self.assertIn("bigas-503008", str(ctx.exception))

    @patch.dict(
        "os.environ",
        {
            "GOOGLE_CLOUD_PROJECT": "bigas-503008",
            "BIGAS_LLM_USAGE_PROJECTS": "bigas-503008",
        },
        clear=False,
    )
    def test_fetch_reestimates_undercounted_thinking(self):
        provider = CloudRunLlmUsageProvider()
        entry = {
            "timestamp": "2026-08-21T12:00:00Z",
            "insertId": "abc",
            "textPayload": (
                'INFO:bigas.llm.logging_client:{"event": "llm_usage", '
                '"feature": "cto_pr_review", "model": "gemini-pro-latest", '
                '"prompt_tokens": 3131, "candidates_tokens": 286, '
                '"thoughts_tokens": null, "total_tokens": 10737, '
                '"est_cost_usd": 0.009694}'
            ),
        }

        def list_entries(body):
            # Portfolio projects are always scanned. The fixture belongs to home.
            project = body["resourceNames"][0]
            if project != "projects/bigas-503008":
                return {"entries": []}
            return {"entries": [entry]}

        with patch.object(provider, "_list_entries", side_effect=list_entries):
            events = provider.fetch_usage(
                start=datetime(2026, 8, 17, tzinfo=timezone.utc),
                end=datetime(2026, 8, 24, tzinfo=timezone.utc),
            )
        self.assertEqual(len(events), 1)
        billed_out = 10737 - 3131
        expected = round(3131 / 1_000_000.0 * 2.00 + billed_out / 1_000_000.0 * 12.00, 6)
        self.assertEqual(events[0].est_cost_usd, expected)
        self.assertEqual(events[0].output_tokens, billed_out)

    @patch.dict(
        "os.environ",
        {
            "GOOGLE_CLOUD_PROJECT": "bigas-503008",
            "BIGAS_LLM_USAGE_PROJECTS": "bigas-503008,vcfieldassistant",
        },
        clear=False,
    )
    def test_fetch_keeps_events_when_one_project_fails(self):
        provider = CloudRunLlmUsageProvider()
        good_entry = {
            "timestamp": "2026-08-21T12:00:00Z",
            "insertId": "abc",
            "jsonPayload": {
                "event": "llm_usage",
                "feature": "chat",
                "model": "gemini-2.5-flash",
                "prompt_tokens": 10,
                "candidates_tokens": 5,
                "total_tokens": 15,
            },
        }

        def list_entries(body):
            project = body["resourceNames"][0]
            if project == "projects/vcfieldassistant":
                raise RuntimeError("403 forbidden")
            # Other always-scanned portfolio projects have no rows in this window.
            if project != "projects/bigas-503008":
                return {"entries": []}
            return {"entries": [good_entry]}

        with patch.object(provider, "_list_entries", side_effect=list_entries):
            events = provider.fetch_usage(
                start=datetime(2026, 8, 17, tzinfo=timezone.utc),
                end=datetime(2026, 8, 24, tzinfo=timezone.utc),
            )
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].feature, "chat")

    @patch.dict(
        "os.environ",
        {
            "GOOGLE_CLOUD_PROJECT": "bigas-503008",
            "BIGAS_LLM_USAGE_PROJECTS": "bigas-503008,auralearn-491309,vcfieldassistant",
        },
        clear=False,
    )
    def test_fetch_succeeds_when_peers_have_no_events(self):
        provider = CloudRunLlmUsageProvider()

        def list_entries(body):
            project = body["resourceNames"][0]
            if project == "projects/vcfieldassistant":
                raise RuntimeError("403 forbidden")
            return {"entries": []}

        with patch.object(provider, "_list_entries", side_effect=list_entries):
            events = provider.fetch_usage(
                start=datetime(2026, 8, 17, tzinfo=timezone.utc),
                end=datetime(2026, 8, 24, tzinfo=timezone.utc),
            )
        self.assertEqual(events, [])

    @patch.dict(
        "os.environ",
        {
            "GOOGLE_CLOUD_PROJECT": "bigas-503008",
            "BIGAS_LLM_USAGE_PROJECTS": "vcfieldassistant",
        },
        clear=False,
    )
    def test_fetch_raises_when_all_projects_fail(self):
        provider = CloudRunLlmUsageProvider()

        def list_entries(_body):
            raise RuntimeError("403 forbidden")

        with patch.object(provider, "_list_entries", side_effect=list_entries):
            with self.assertRaises(RuntimeError) as ctx:
                provider.fetch_usage(
                    start=datetime(2026, 8, 17, tzinfo=timezone.utc),
                    end=datetime(2026, 8, 24, tzinfo=timezone.utc),
                )
        self.assertIn("vcfieldassistant", str(ctx.exception))
        self.assertIn("403 forbidden", str(ctx.exception))


class CursorProviderTests(unittest.TestCase):
    @patch.dict(
        "os.environ",
        {
            "CURSOR_API_KEY": "test-key",
            "BIGAS_CTO_AUTOFIX_MODEL": "composer-2.5",
            "BIGAS_JIRA_IMPLEMENT_MODEL": "claude-4.6-sonnet-thinking",
        },
    )
    def test_fetch_filters_bigas_autofix_and_window(self):
        client = MagicMock()
        client.list_agents.return_value = {
            "items": [
                {
                    "id": "bc-new",
                    "name": "Bigas autofix acme/app#12 (1/5)",
                    "createdAt": "2026-08-09T10:00:00.000Z",
                    "url": "https://cursor.com/agents/bc-new",
                    "latestRunId": "run-1",
                },
                {
                    "id": "bc-impl",
                    "name": "Bigas implement BIG-12 Fix login",
                    "createdAt": "2026-08-09T12:00:00.000Z",
                    "url": "https://cursor.com/agents/bc-impl",
                    "latestRunId": "run-2",
                },
                {
                    "id": "bc-other",
                    "name": "Manual agent",
                    "createdAt": "2026-08-09T11:00:00.000Z",
                },
                {
                    "id": "bc-old",
                    "name": "Bigas autofix acme/app#1 (1/5)",
                    "createdAt": "2026-07-01T10:00:00.000Z",
                },
            ]
        }
        client.get_usage.return_value = {
            "totalUsage": {
                "inputTokens": 1000,
                "outputTokens": 200,
                "cacheWriteTokens": 0,
                "cacheReadTokens": 500,
                "totalTokens": 1700,
            }
        }
        client.get_run.side_effect = lambda agent_id, run_id: {
            "id": run_id,
            "status": "FINISHED",
            "durationMs": 1_800_000 if run_id == "run-1" else 3_600_000,
        }

        provider = CursorCloudAgentUsageProvider(api_key="test-key")
        provider._client = client
        start = datetime(2026, 8, 3, tzinfo=timezone.utc)
        end = datetime(2026, 8, 10, tzinfo=timezone.utc)
        events = provider.fetch_usage(start=start, end=end, feature_prefix="cto_")
        by_id = {ev.source_id: ev for ev in events}
        self.assertEqual(set(by_id), {"bc-new", "bc-impl"})
        self.assertEqual(by_id["bc-new"].feature, "cto_autofix")
        self.assertEqual(by_id["bc-new"].meta.get("repo"), "acme/app")
        self.assertEqual(by_id["bc-impl"].feature, "cto_implement")
        self.assertEqual(by_id["bc-impl"].model, "claude-4.6-sonnet-thinking")
        self.assertEqual(by_id["bc-new"].model, "composer-2.5")
        self.assertIsNotNone(by_id["bc-new"].est_cost_usd)
        self.assertEqual(by_id["bc-new"].duration_ms, 1_800_000)
        self.assertEqual(by_id["bc-impl"].duration_ms, 3_600_000)
        called_with_run = False
        for call in client.get_usage.call_args_list:
            args, kwargs = call
            if kwargs.get("run_id") in {"run-1", "run-2"}:
                called_with_run = True
            elif len(args) >= 2 and args[1] in {"run-1", "run-2"}:
                called_with_run = True
        self.assertTrue(called_with_run, msg=str(client.get_usage.call_args_list))
        self.assertGreaterEqual(client.get_run.call_count, 2)

    @patch.dict("os.environ", {"CURSOR_API_KEY": "test-key", "BIGAS_CTO_AUTOFIX_MODEL": "composer-2.5"})
    def test_fetch_retries_empty_metering_then_prices(self):
        client = MagicMock()
        client.list_agents.return_value = {
            "items": [
                {
                    "id": "bc-lag",
                    "name": "Bigas autofix acme/app#9 (1/5)",
                    "createdAt": "2026-08-09T10:00:00.000Z",
                    "latestRunId": "run-lag",
                }
            ]
        }
        empty = {"totalUsage": {}, "runs": []}
        filled = {
            "totalUsage": {
                "inputTokens": 2000,
                "outputTokens": 400,
                "cacheWriteTokens": 0,
                "cacheReadTokens": 0,
                "totalTokens": 2400,
            }
        }
        # run-scoped empty → agent-scoped empty → retry run-scoped filled
        client.get_usage.side_effect = [empty, empty, filled]

        provider = CursorCloudAgentUsageProvider(api_key="test-key")
        provider._client = client
        with patch("bigas.providers.usage.cursor.time.sleep"):
            events = provider.fetch_usage(
                start=datetime(2026, 8, 3, tzinfo=timezone.utc),
                end=datetime(2026, 8, 10, tzinfo=timezone.utc),
            )
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].total_tokens, 2400)
        self.assertIsNotNone(events[0].est_cost_usd)
        self.assertGreaterEqual(client.get_usage.call_count, 2)

    def test_usage_from_payload_prefers_matching_run(self):
        from bigas.providers.usage.cursor import _usage_from_payload

        usage = _usage_from_payload(
            {
                "totalUsage": {},
                "runs": [
                    {
                        "id": "run-other",
                        "usage": {"inputTokens": 10, "outputTokens": 1},
                    },
                    {
                        "id": "run-wanted",
                        "usage": {
                            "inputTokens": 500,
                            "outputTokens": 50,
                            "cacheReadTokens": 100,
                        },
                    },
                ],
            },
            run_id="run-wanted",
        )
        self.assertEqual(usage.input_tokens, 500)
        self.assertEqual(usage.output_tokens, 50)
        self.assertEqual(usage.cache_read_tokens, 100)

    def test_usage_from_payload_run_id_beats_total_usage(self):
        from bigas.providers.usage.cursor import _usage_from_payload

        usage = _usage_from_payload(
            {
                "totalUsage": {
                    "inputTokens": 9000,
                    "outputTokens": 900,
                    "totalTokens": 9900,
                },
                "runs": [
                    {
                        "id": "run-other",
                        "usage": {"inputTokens": 4000, "outputTokens": 400},
                    },
                    {
                        "id": "run-wanted",
                        "usage": {"inputTokens": 500, "outputTokens": 50},
                    },
                ],
            },
            run_id="run-wanted",
        )
        self.assertEqual(usage.input_tokens, 500)
        self.assertEqual(usage.output_tokens, 50)

        cumulative = _usage_from_payload(
            {
                "totalUsage": {
                    "inputTokens": 9000,
                    "outputTokens": 900,
                },
                "runs": [
                    {
                        "id": "run-other",
                        "usage": {"inputTokens": 4000, "outputTokens": 400},
                    },
                ],
            },
            run_id="run-missing",
        )
        self.assertEqual(cumulative.input_tokens, 9000)
        self.assertEqual(cumulative.output_tokens, 900)


class GcpBillingTests(unittest.TestCase):
    @patch.dict(
        "os.environ",
        {"GOOGLE_CLOUD_PROJECT": "demo-proj", "BIGAS_USAGE_PROVIDERS": "gcp_billing"},
        clear=False,
    )
    def test_is_configured_when_listed(self):
        from bigas.providers.usage.gcp_billing import GcpBillingUsageProvider

        self.assertTrue(GcpBillingUsageProvider.is_configured())

    def test_service_feature_mapping(self):
        from bigas.providers.usage.gcp_billing import service_feature

        self.assertEqual(service_feature("Cloud Firestore"), "gcp.firestore")
        self.assertEqual(service_feature("Cloud Run"), "gcp.cloud_run")
        self.assertEqual(service_feature("Vertex AI"), "gcp.gemini_invoice")
        self.assertEqual(service_feature("Generative Language API"), "gcp.gemini_invoice")

    def test_invoice_feature_prefers_firestore_sku_over_app_engine(self):
        from bigas.providers.usage.gcp_billing import invoice_feature

        self.assertEqual(
            invoice_feature("App Engine", "Cloud Firestore Read Ops"),
            "gcp.firestore",
        )
        self.assertEqual(
            invoice_feature("App Engine", "Frontend Instances"),
            "gcp.app_engine",
        )

    def test_net_cost_sql_converts_account_currency_to_usd(self):
        from bigas.providers.usage.gcp_billing import _net_cost_usd_sql

        sql = _net_cost_usd_sql()
        self.assertIn("cost / currency_conversion_rate", sql)
        self.assertIn("c.amount / currency_conversion_rate", sql)
        self.assertNotIn("SUM(cost) +", sql)

    def test_rows_to_events(self):
        from bigas.providers.usage.gcp_billing import _rows_to_events

        events = _rows_to_events(
            [
                {
                    "project_id": "bigas-503008",
                    "service": "Cloud Firestore",
                    "net_cost": "1.25",
                },
                {
                    "project_id": "vcfieldassistant",
                    "service": "Cloud Run",
                    "net_cost": "0.4",
                },
            ],
            started_at="2026-08-17T00:00:00+00:00",
        )
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0].feature, "gcp.firestore")
        self.assertFalse(events[0].cost_estimate)
        self.assertEqual(events[0].meta["app"], "bigas-503008")
        self.assertEqual(events[1].meta["app"], "vcfieldassistant")

    def test_long_sku_source_ids_stay_unique(self):
        from bigas.providers.usage.gcp_billing import _rows_to_events

        central = "Compute Engine Custom Instance Core running in us-central1"
        east = "Compute Engine Custom Instance Core running in us-east1"
        events = _rows_to_events(
            [
                {
                    "project_id": "bigas-503008",
                    "service": "Compute Engine",
                    "sku": central,
                    "net_cost": "1.0",
                },
                {
                    "project_id": "bigas-503008",
                    "service": "Compute Engine",
                    "sku": east,
                    "net_cost": "2.0",
                },
                {
                    "project_id": "bigas-503008",
                    "service": "Cloud Firestore",
                    "sku": "Cloud Firestore Read Ops",
                    "net_cost": "3.0",
                },
            ],
            started_at="2026-08-17T00:00:00+00:00",
        )
        self.assertEqual(len(events), 3)
        self.assertNotEqual(events[0].source_id, events[1].source_id)
        self.assertIn("us-central1", events[0].source_id)
        self.assertIn("us-east1", events[1].source_id)
        self.assertEqual(
            events[2].source_id,
            "gcp:bigas-503008:gcp.firestore:cloud-firestore-read-ops",
        )

    @patch.dict(
        "os.environ",
        {
            "GOOGLE_CLOUD_PROJECT": "demo-proj",
            "BIGAS_USAGE_PROVIDERS": "gcp_billing",
            "BIGAS_GCP_BILLING_DATASET": "gcp_billing",
            "BIGAS_GCP_BILLING_PROJECTS": "demo-proj",
            "BIGAS_BILLING_ACCOUNT": "011097-9C6611-22F8ED",
        },
        clear=False,
    )
    def test_resolve_table_falls_back_to_other_dataset(self):
        from bigas.providers.usage.gcp_billing import GcpBillingUsageProvider

        provider = GcpBillingUsageProvider()
        with patch.object(provider, "_list_table_ids", side_effect=lambda ds, project=None: (
            [] if ds == "gcp_billing" else ["gcp_billing_export_v1_011097_9C6611_22F8ED"]
        )), patch.object(
            provider, "_list_dataset_ids", return_value=["gcp_billing", "billing_export"]
        ):
            table = provider._resolve_table()
        self.assertEqual(
            table,
            "demo-proj.billing_export.gcp_billing_export_v1_011097_9C6611_22F8ED",
        )

    @patch.dict(
        "os.environ",
        {
            "GOOGLE_CLOUD_PROJECT": "demo-proj",
            "BIGAS_USAGE_PROVIDERS": "gcp_billing",
            "BIGAS_GCP_BILLING_DATASET": "gcp_billing",
            "BIGAS_GCP_BILLING_PROJECTS": "demo-proj",
            "BIGAS_BILLING_ACCOUNT": "",
        },
        clear=False,
    )
    def test_resolve_tables_unions_all_export_accounts(self):
        from bigas.providers.usage.gcp_billing import GcpBillingUsageProvider

        provider = GcpBillingUsageProvider()
        names = [
            "gcp_billing_export_v1_011097_9C6611_22F8ED",
            "gcp_billing_export_v1_015106_B9A502_8317B4",
            "cloud_pricing_export",
        ]
        with patch.object(provider, "_list_table_ids", return_value=names), patch.object(
            provider, "_list_dataset_ids", return_value=["gcp_billing"]
        ):
            tables = provider._resolve_tables()
        self.assertEqual(
            tables,
            [
                "demo-proj.gcp_billing.gcp_billing_export_v1_011097_9C6611_22F8ED",
                "demo-proj.gcp_billing.gcp_billing_export_v1_015106_B9A502_8317B4",
            ],
        )

    @patch.dict(
        "os.environ",
        {
            "GOOGLE_CLOUD_PROJECT": "demo-proj",
            "BIGAS_USAGE_PROVIDERS": "gcp_billing",
            "BIGAS_GCP_BILLING_DATASET": "gcp_billing",
            "BIGAS_GCP_BILLING_PROJECTS": "",
            "BIGAS_BILLING_ACCOUNT": "",
        },
        clear=False,
    )
    def test_resolve_tables_includes_shared_vm_export_project(self):
        from bigas.providers.usage.gcp_billing import GcpBillingUsageProvider

        provider = GcpBillingUsageProvider()

        def tables_for(dataset, project=None):
            if project == "multiple-websites-491407" and dataset == "gcp_billing":
                return ["gcp_billing_export_v1_015106_B9A502_8317B4"]
            if (project in (None, "demo-proj")) and dataset == "gcp_billing":
                return ["gcp_billing_export_v1_011097_9C6611_22F8ED"]
            return []

        with patch.object(provider, "_list_table_ids", side_effect=tables_for), patch.object(
            provider, "_list_dataset_ids", return_value=["gcp_billing"]
        ):
            tables = provider._resolve_tables()
        self.assertEqual(
            tables,
            [
                "demo-proj.gcp_billing.gcp_billing_export_v1_011097_9C6611_22F8ED",
                "multiple-websites-491407.gcp_billing.gcp_billing_export_v1_015106_B9A502_8317B4",
            ],
        )

    @patch.dict(
        "os.environ",
        {
            "GOOGLE_CLOUD_PROJECT": "demo-proj",
            "BIGAS_USAGE_PROVIDERS": "gcp_billing",
            "BIGAS_GCP_BILLING_DATASET": "gcp_billing",
            "BIGAS_GCP_BILLING_PROJECTS": "demo-proj",
            "BIGAS_BILLING_ACCOUNT": "",
        },
        clear=False,
    )
    def test_resolve_tables_prefers_one_export_per_billing_account(self):
        """Standard and resource exports of one account must not both be summed."""
        from bigas.providers.usage.gcp_billing import GcpBillingUsageProvider

        provider = GcpBillingUsageProvider()
        names = [
            "gcp_billing_export_resource_v1_011097_9C6611_22F8ED",
            "gcp_billing_export_v1_011097_9C6611_22F8ED",
            "gcp_billing_export_resource_v1_015106_B9A502_8317B4",
            "cloud_pricing_export",
        ]
        with patch.object(provider, "_list_table_ids", return_value=names), patch.object(
            provider, "_list_dataset_ids", return_value=["gcp_billing"]
        ):
            tables = provider._resolve_tables()
        self.assertEqual(
            tables,
            [
                "demo-proj.gcp_billing.gcp_billing_export_v1_011097_9C6611_22F8ED",
                "demo-proj.gcp_billing.gcp_billing_export_resource_v1_015106_B9A502_8317B4",
            ],
        )

    @patch.dict(
        "os.environ",
        {
            "GOOGLE_CLOUD_PROJECT": "demo-proj",
            "BIGAS_USAGE_PROVIDERS": "gcp_billing",
            "BIGAS_GCP_BILLING_DATASET": "gcp_billing",
            "BIGAS_GCP_BILLING_PROJECTS": "demo-proj",
            "BIGAS_BILLING_ACCOUNT": "011097-9C6611-22F8ED",
        },
        clear=False,
    )
    def test_resolve_tables_suffix_skips_resource_duplicate(self):
        from bigas.providers.usage.gcp_billing import GcpBillingUsageProvider

        provider = GcpBillingUsageProvider()
        names = [
            "gcp_billing_export_resource_v1_011097_9C6611_22F8ED",
            "gcp_billing_export_v1_011097_9C6611_22F8ED",
            "gcp_billing_export_v1_015106_B9A502_8317B4",
        ]
        with patch.object(provider, "_list_table_ids", return_value=names):
            tables = provider._find_export_tables(
                "gcp_billing", suffixes=["011097_9C6611_22F8ED"]
            )
        self.assertEqual(
            tables,
            ["demo-proj.gcp_billing.gcp_billing_export_v1_011097_9C6611_22F8ED"],
        )

    @patch.dict(
        "os.environ",
        {
            "GOOGLE_CLOUD_PROJECT": "demo-proj",
            "BIGAS_USAGE_PROVIDERS": "gcp_billing",
            "BIGAS_GCP_BILLING_DATASET": "gcp_billing",
            "BIGAS_GCP_BILLING_PROJECTS": "",
            "BIGAS_BILLING_ACCOUNT": "011097-9C6611-22F8ED",
        },
        clear=False,
    )
    def test_single_billing_account_keeps_shared_vm_export(self):
        """A lone home account must not hide the Shared VM billing export."""
        from bigas.providers.usage.gcp_billing import GcpBillingUsageProvider

        provider = GcpBillingUsageProvider()

        def tables_for(dataset, project=None):
            if project == "multiple-websites-491407" and dataset == "gcp_billing":
                return [
                    "gcp_billing_export_resource_v1_015106_B9A502_8317B4",
                    "gcp_billing_export_v1_015106_B9A502_8317B4",
                ]
            if (project in (None, "demo-proj")) and dataset == "gcp_billing":
                return [
                    "gcp_billing_export_v1_011097_9C6611_22F8ED",
                    "gcp_billing_export_v1_015106_B9A502_8317B4",
                    "gcp_billing_export_resource_v1_011097_9C6611_22F8ED",
                ]
            return []

        with patch.object(provider, "_list_table_ids", side_effect=tables_for), patch.object(
            provider, "_list_dataset_ids", return_value=["gcp_billing"]
        ):
            tables = provider._resolve_tables()
        self.assertEqual(
            tables,
            [
                "demo-proj.gcp_billing.gcp_billing_export_v1_011097_9C6611_22F8ED",
                "multiple-websites-491407.gcp_billing.gcp_billing_export_v1_015106_B9A502_8317B4",
            ],
        )

    @patch.dict(
        "os.environ",
        {
            "GOOGLE_CLOUD_PROJECT": "demo-proj",
            "BIGAS_USAGE_PROVIDERS": "gcp_billing",
            "BIGAS_GCP_BILLING_DATASET": "gcp_billing",
            "BIGAS_GCP_BILLING_PROJECTS": "",
            "BIGAS_BILLING_ACCOUNT": "011097-9C6611-22F8ED,015106-B9A502-8317B4",
        },
        clear=False,
    )
    def test_multiple_billing_accounts_filter_every_export_project(self):
        from bigas.providers.usage.gcp_billing import GcpBillingUsageProvider

        provider = GcpBillingUsageProvider()

        def tables_for(dataset, project=None):
            if project == "multiple-websites-491407" and dataset == "gcp_billing":
                return [
                    "gcp_billing_export_v1_015106_B9A502_8317B4",
                    "gcp_billing_export_v1_999999_AAAAAA_BBBBBB",
                    "gcp_billing_export_resource_v1_015106_B9A502_8317B4",
                ]
            if (project in (None, "demo-proj")) and dataset == "gcp_billing":
                return [
                    "gcp_billing_export_resource_v1_011097_9C6611_22F8ED",
                    "gcp_billing_export_v1_011097_9C6611_22F8ED",
                    "gcp_billing_export_v1_999999_AAAAAA_BBBBBB",
                ]
            return []

        with patch.object(provider, "_list_table_ids", side_effect=tables_for), patch.object(
            provider, "_list_dataset_ids", return_value=["gcp_billing"]
        ):
            tables = provider._resolve_tables()
        self.assertEqual(
            tables,
            [
                "demo-proj.gcp_billing.gcp_billing_export_v1_011097_9C6611_22F8ED",
                "multiple-websites-491407.gcp_billing.gcp_billing_export_v1_015106_B9A502_8317B4",
            ],
        )

    @patch.dict(
        "os.environ",
        {
            "GOOGLE_CLOUD_PROJECT": "demo-proj",
            "BIGAS_GCP_BILLING_PROJECTS": "demo-proj",
        },
        clear=False,
    )
    def test_shared_vm_not_monitored_when_billing_projects_omit_it(self):
        from bigas.providers.usage.gcp_billing import shared_vm_billing_monitored

        self.assertFalse(shared_vm_billing_monitored())

    @patch.dict(
        "os.environ",
        {
            "GOOGLE_CLOUD_PROJECT": "demo-proj",
            "BIGAS_GCP_BILLING_PROJECTS": "",
        },
        clear=False,
    )
    def test_shared_vm_monitored_by_default(self):
        from bigas.providers.usage.gcp_billing import shared_vm_billing_monitored

        self.assertTrue(shared_vm_billing_monitored())


class TavilyUsageTests(unittest.TestCase):
    def test_merge_skips_gemini_and_keeps_tavily_features(self):
        from bigas.providers.usage.tavily import events_for_day, merge_tavily_shards

        shards = [
            {
                "byProvider": {"gemini": 6.32, "tavily": 6.9},
                "byFeature": {
                    "llm.living_analysis": 6.32,
                    "tavily.company_news_weekly": 6.9,
                },
            }
        ]
        by_feature, leftover = merge_tavily_shards(shards)
        self.assertEqual(by_feature, {"tavily.company_news_weekly": 6.9})
        self.assertEqual(leftover, 0.0)
        events = events_for_day("2026-08-19", shards, project="vcfieldassistant")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].provider, "tavily")
        self.assertEqual(events[0].est_cost_usd, 6.9)

    def test_leftover_provider_total_becomes_tavily_search(self):
        from bigas.providers.usage.tavily import events_for_day

        shards = [{"byProvider": {"tavily": 0.04}, "byFeature": {}}]
        events = events_for_day("2026-08-18", shards, project="vcfieldassistant")
        self.assertEqual(events[0].feature, "tavily.search")
        self.assertEqual(events[0].est_cost_usd, 0.04)


class InvoiceVsListPriceTests(unittest.TestCase):
    def test_gcp_invoice_is_not_in_list_price_total(self):
        class FakeLlm:
            name = "llm_logs"

            def fetch_usage(self, *, start, end, feature_prefix=None):
                return [
                    UsageEvent(
                        provider="llm_logs",
                        source_id="a",
                        started_at=start.isoformat(),
                        feature="cto_pr_review",
                        est_cost_usd=10.0,
                        cost_estimate=True,
                    )
                ]

        class FakeGcp:
            name = "gcp_billing"

            def fetch_usage(self, *, start, end, feature_prefix=None):
                return [
                    UsageEvent(
                        provider="gcp_billing",
                        source_id="b",
                        started_at=start.isoformat(),
                        feature="gcp.firestore",
                        est_cost_usd=2.0,
                        cost_estimate=False,
                        meta={"cost_kind": "invoice", "app": "bigas"},
                    )
                ]

        now = datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc)
        report = fetch_ai_usage(
            days=7,
            provider="all",
            providers=[FakeLlm(), FakeGcp()],
            now=now,
        )
        self.assertEqual(report["totals"]["est_cost_usd"], 10.0)
        self.assertEqual(report["totals"]["invoice_cost_usd"], 2.0)
        msg = format_weekly_cto_ai_report(report)
        self.assertIn("GCP invoice", msg)
        self.assertIn("gcp.firestore", msg)


if __name__ == "__main__":
    unittest.main()
