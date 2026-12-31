import os
import runpy
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("GEMINI_API_KEY", "test-api-key")
os.environ.setdefault("DB_USER", "test-user")
os.environ.setdefault("DB_PASSWORD", "test-password")
os.environ.setdefault("DB_HOST", "localhost")
os.environ.setdefault("DB_PORT", "5432")
os.environ.setdefault("DB_NAME", "test-database")

from google.genai import types

from app import context


class ConversationPromptTests(unittest.TestCase):
    def test_token_counting_omits_config_and_includes_latest_user_message(self):
        counter = Mock(return_value=SimpleNamespace(total_tokens=17))

        prompt = context.build_conversation_prompt([], "What is AI?", counter)

        self.assertEqual(set(counter.call_args.kwargs), {"model", "contents"})
        self.assertEqual(counter.call_args.kwargs["model"], context.MODEL_NAME)
        self.assertEqual(prompt.included_history_turns, 0)
        self.assertEqual(prompt.total_tokens, 17)
        self.assertEqual(len(prompt.contents), 1)
        self.assertEqual(prompt.contents[0].role, "user")
        self.assertEqual(prompt.contents[0].parts[0].text, "What is AI?")

    def test_follow_up_context_is_structured_as_user_and_model_messages(self):
        prompt = context.build_conversation_prompt(
            [
                context.ConversationTurn(
                    question="What is Machine Learning?",
                    answer="A field of AI.",
                )
            ],
            "Explain its types.",
            Mock(return_value=SimpleNamespace(total_tokens=41)),
        )

        self.assertEqual(
            [(item.role, item.parts[0].text) for item in prompt.contents],
            [
                ("user", "What is Machine Learning?"),
                ("model", "A field of AI."),
                ("user", "Explain its types."),
            ],
        )

    def test_oldest_history_turns_are_removed_until_token_limit_is_met(self):
        token_counter = Mock(
            side_effect=[
                SimpleNamespace(total_tokens=90),
                SimpleNamespace(total_tokens=70),
                SimpleNamespace(total_tokens=25),
            ]
        )

        with patch.object(context, "MAX_CONTEXT_TOKENS", 75):
            prompt = context.build_conversation_prompt(
                [
                    context.ConversationTurn("old question", "old answer"),
                    context.ConversationTurn("new question", "new answer"),
                ],
                "latest question",
                token_counter,
            )

        self.assertEqual(prompt.included_history_turns, 1)
        self.assertEqual(
            [item.parts[0].text for item in prompt.contents],
            ["new question", "new answer", "latest question"],
        )
        self.assertEqual(token_counter.call_count, 2)

    def test_very_large_old_turn_is_removed_before_token_counting(self):
        count = Mock(return_value=SimpleNamespace(total_tokens=12))
        large_turn = context.ConversationTurn("old", "x" * context.MAX_CONTEXT_CHARS)

        prompt = context.build_conversation_prompt([large_turn], "latest", count)

        self.assertEqual(prompt.included_history_turns, 0)
        self.assertEqual(prompt.contents[-1].parts[0].text, "latest")
        self.assertEqual(count.call_count, 1)

    def test_latest_question_over_character_budget_is_rejected(self):
        with (
            patch.object(context, "MAX_CONTEXT_CHARS", 4),
            self.assertRaises(context.ContextWindowExceeded),
        ):
            context.build_conversation_prompt([], "12345", Mock())

    def test_latest_question_over_token_budget_is_rejected(self):
        with (
            patch.object(context, "MAX_CONTEXT_TOKENS", 10),
            self.assertRaises(context.ContextWindowExceeded),
        ):
            context.build_conversation_prompt(
                [],
                "long latest question",
                Mock(return_value=SimpleNamespace(total_tokens=11)),
            )

    def test_token_count_response_must_include_exact_count(self):
        with self.assertRaisesRegex(context.PromptTokenCountError, "token count"):
            context.build_conversation_prompt(
                [], "question", Mock(return_value=types.CountTokensResponse())
            )

    def test_negative_and_boolean_token_counts_are_rejected(self):
        for token_count in (-1, False, True):
            with (
                self.subTest(token_count=token_count),
                self.assertRaises(context.PromptTokenCountError),
            ):
                context.build_conversation_prompt(
                    [],
                    "question",
                    Mock(return_value=SimpleNamespace(total_tokens=token_count)),
                )

    def test_nonpositive_context_limits_fail_during_module_initialization(self):
        limits = {
            "AI_CONTEXT_MAX_TURNS": "8",
            "AI_CONTEXT_MAX_TOKENS": "6000",
            "AI_CONTEXT_MAX_CHARS": "18000",
        }

        for setting in limits:
            for value in ("0", "-1"):
                with self.subTest(setting=setting, value=value):
                    environment = limits.copy()
                    environment[setting] = value
                    with (
                        patch.dict(os.environ, environment),
                        self.assertRaisesRegex(
                            RuntimeError, "AI context limits must be positive integers"
                        ),
                    ):
                        runpy.run_path(context.__file__)


if __name__ == "__main__":
    unittest.main()
