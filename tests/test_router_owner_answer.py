import unittest

from kxko_runtime.router import provider_order_for, route_profile_for


class OwnerAnswerRoutingTests(unittest.TestCase):
    def test_owner_reply_schema_uses_answer_profile_even_for_technical_text(self):
        profile = route_profile_for(
            "answer system",
            {"owner_message": "Please fix the Python code and explain the result."},
            ("goal", "summary", "phone_reply"),
        )
        self.assertEqual(profile, "owner_answer")

    def test_semantic_intent_schema_uses_owner_answer_profile_for_any_topic(self):
        profile = route_profile_for(
            "semantic intent router",
            {"latest_owner_message": "I want a miniature observatory."},
            ("intent", "confidence", "reason"),
        )
        self.assertEqual(profile, "owner_answer")

    def test_owner_answer_prefers_hosted_reasoning_then_configured_local_model(self):
        order = provider_order_for(
            profile="owner_answer",
            configured_primary="ollama",
            configured_order=["ollama_decision", "ollama_coder"],
            complex_order=["ollama"],
            has_anthropic_key=False,
            allow_paid=False,
        )
        self.assertEqual(order[0], "openrouter_assist")
        self.assertLess(order.index("ollama"), order.index("ollama_decision"))

    def test_owner_answer_keeps_paid_providers_disabled_without_opt_in(self):
        order = provider_order_for(
            profile="owner_answer",
            configured_primary="anthropic",
            configured_order=["openai", "ollama"],
            complex_order=[],
            has_anthropic_key=True,
            allow_paid=False,
        )
        self.assertNotIn("anthropic", order)
        self.assertNotIn("openai", order)
        self.assertEqual(order[0], "openrouter_assist")


if __name__ == "__main__":
    unittest.main()
