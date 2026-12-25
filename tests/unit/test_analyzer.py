import json
import unittest
from unittest.mock import Mock

from bugbot.core.errors import ModelError
from bugbot.diagnosis.analyzer import analyze_bug
from bugbot.models.gateway import ModelResponse


def response(data):
    return ModelResponse(
        content=json.dumps(data),
        model="test-model",
        prompt_tokens=10,
        completion_tokens=20,
        total_tokens=30,
        finish_reason="stop",
    )


class AnalyzerTests(unittest.TestCase):
    def setUp(self):
        self.gateway = Mock()
        self.files = {"src/app.py": "def calculate(): return 0"}

    def test_valid_diagnosis(self):
        self.gateway.complete.return_value = response({
            "root_cause": "Incorrect return value",
            "affected_files": ["src/app.py"],
            "explanation": "Function returns zero.",
            "proposed_fix": "Correct the return value.",
        })
        result = analyze_bug(self.gateway, "Calculation is wrong", self.files)
        self.assertEqual(result.affected_files, ["src/app.py"])

    def test_rejects_empty_description(self):
        with self.assertRaises(ValueError):
            analyze_bug(self.gateway, " ", self.files)

    def test_rejects_invalid_json(self):
        self.gateway.complete.return_value = ModelResponse(
            "Not JSON", "test", None, None, None, "stop"
        )
        with self.assertRaises(ModelError):
            analyze_bug(self.gateway, "Bug", self.files)

    def test_unknown_files_fall_back_to_evidence(self):
        self.gateway.complete.return_value = response({
            "root_cause": "Error",
            "affected_files": ["secret.py"],
            "explanation": "Evidence",
            "proposed_fix": "Fix",
        })
        result = analyze_bug(self.gateway, "Bug", self.files)
        self.assertTrue(result.affected_files)

    def test_rejects_missing_fields(self):
        self.gateway.complete.return_value = response({
            "root_cause": "Error",
            "affected_files": [],
        })
        with self.assertRaises(ModelError):
            analyze_bug(self.gateway, "Bug", self.files)


if __name__ == "__main__":
    unittest.main()
