import unittest

from pydantic import ValidationError

from app.schemas import QuestionRequest


class QuestionRequestTests(unittest.TestCase):
    def test_strips_surrounding_whitespace(self):
        request = QuestionRequest(question="  hello  ")

        self.assertEqual(request.question, "hello")

    def test_rejects_empty_or_whitespace_only_questions(self):
        for question in ("", " \t\n "):
            with self.subTest(question=question), self.assertRaises(ValidationError):
                QuestionRequest(question=question)

    def test_accepts_question_at_maximum_length(self):
        request = QuestionRequest(question="a" * 4000)

        self.assertEqual(len(request.question), 4000)

    def test_rejects_question_over_maximum_length(self):
        with self.assertRaises(ValidationError):
            QuestionRequest(question="a" * 4001)

    def test_rejects_non_string_question(self):
        with self.assertRaises(ValidationError):
            QuestionRequest(question=123)


if __name__ == "__main__":
    unittest.main()
