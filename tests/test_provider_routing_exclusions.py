import unittest

from kxko_runtime.router import provider_order_for


class ProviderRoutingExclusionTests(unittest.TestCase):
    def test_owner_opt_outs_cannot_be_reenabled_by_paid_toggle_or_custom_order(self):
        order = provider_order_for(
            profile="engineering",
            configured_primary="anthropic_reasoning",
            configured_order=[
                "anthropic_fast",
                "deepseek",
                "gemini",
                "openrouter_assist",
            ],
            complex_order=["deepseek_r1", "requesty", "anthropic"],
            has_anthropic_key=True,
            allow_paid=True,
        )
        self.assertIn("openrouter_assist", order)
        self.assertIn("gemini", order)
        self.assertIn("requesty", order)
        self.assertFalse(any(
            "anthropic" in provider.casefold() or "deepseek" in provider.casefold()
            for provider in order
        ))


if __name__ == "__main__":
    unittest.main()
