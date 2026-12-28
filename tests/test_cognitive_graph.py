import json
import os
import sys
import types
import unittest
from unittest.mock import patch

# Build a fake module and call it "database", so imports use this instead of database.py.
# This matters because the real database.py creates a Supabase client when imported.
database_stub = types.ModuleType("database")
 
# Add the database functions that extract.py and services.py expect to import.
# These placeholders accept any inputs and do nothing, so they cannot write to Supabase.
for function_name in (
    "save_entry",
    "save_node",
    "save_edge",
    "save_gap",
    "match_similar_nodes",
    "save_extraction_transaction",
    "save_semantic_edge",
):
    setattr(database_stub, function_name, lambda *args, **kwargs: None)

# Temporarily set a dummy key and make "database" point to our fake module.
# The imports below can then create the Gemini client without a real key or Supabase.
# When this with-block ends, patch.dict restores the original environment and module entry.
with patch.dict(
    os.environ,
    {"GEMINI_API_KEY": "unit-test-key"},
), patch.dict(sys.modules, {"database": database_stub}):
    import api
    import extract
    import services

from fastapi.testclient import TestClient


class ExtractApiTests(unittest.TestCase):
    def setUp(self):
        # Create a test client that calls the app directly; no web server is started.
        self.client = TestClient(api.app)

    def test_extract_timeout_returns_504_without_processing(self):
        # Replace extraction with a fake that raises the same timeout exception as Gemini.
        # Replace processing with a mock spy, so the test can check whether it was called.
        with patch.object(
            api,
            "extract_cognitive_graph",
            side_effect=extract.GeminiExtractionTimeoutError("simulated timeout"),
        ), patch.object(api, "process_extraction") as process:
            response = self.client.post("/extract", json={"text": "test"})

        # The route should translate the timeout to HTTP 504 and skip processing.
        self.assertEqual(response.status_code, 504)
        self.assertEqual(
            response.json(),
            {"detail": "Gemini extraction timed out. Please try again."},
        )
        process.assert_not_called()

    def test_extract_success_returns_result_and_processes_it(self):
        # This dictionary is the fake extraction result that the API receives.
        result = {
            "nodes": [{"id": "N1", "label": "idea", "status": "active"}],
            "forward_question": "next question",
        }
        # Gemini is replaced with a function that returns result; processing is watched.
        with patch.object(
            api, "extract_cognitive_graph", return_value=result
        ), patch.object(api, "process_extraction", return_value={"N1": 1}) as process:
            response = self.client.post(
                "/extract",
                json={
                    "text": "test",
                    "reaction_type": "curious",
                    "reaction_note": "note",
                },
            )

        # Check both the HTTP response and the arguments passed to processing.
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "status": "success",
                "node_count": 1,
                "forward_question": "next question",
            },
        )
        process.assert_called_once_with(
            "test",
            result,
            reaction_type="curious",
            reaction_note="note",
        )


class ExtractionValidationTests(unittest.TestCase):
    # Start with one valid result; each test makes a copy and introduces one bad condition.
    valid_result = {
        "nodes": [{"id": "N1", "label": "idea", "status": "active"}],
        "edges": [],
        "gaps": [],
        "forward_question": "",
    }

    def run_extraction_with_output(self, output_text):
        # Make a small object whose output_text attribute imitates a Gemini response.
        interaction = types.SimpleNamespace(output_text=output_text)
        # Return that object instead of calling Gemini; mute logging because this fake
        # response has no usage data. The real JSON parsing and validation still run.
        with patch.object(
            extract.client.interactions, "create", return_value=interaction
        ), patch.object(extract, "log_usage"):
            return extract.extract_cognitive_graph("test input")

    def test_empty_nodes_are_rejected(self):
        # Copy the valid result, then make nodes empty; the validator should reject it.
        result = dict(self.valid_result, nodes=[])
        with self.assertRaisesRegex(
            extract.ExtractionValidationError,
            "沒有萃取出任何節點，請補充內容後再試。",
        ):
            self.run_extraction_with_output(json.dumps(result))

    def test_duplicate_node_ids_are_rejected(self):
        # Give two otherwise valid nodes the same ID; IDs are required to be unique.
        result = dict(
            self.valid_result,
            nodes=[
                {"id": "N1", "label": "first", "status": "active"},
                {"id": "N1", "label": "second", "status": "pending"},
            ],
        )
        with self.assertRaisesRegex(
            extract.ExtractionValidationError, "duplicates node ID"
        ):
            self.run_extraction_with_output(json.dumps(result))

    def test_missing_required_field_is_rejected(self):
        # Remove edges from a copy of the valid result; the required field is now missing.
        result = dict(self.valid_result)
        del result["edges"]
        with self.assertRaisesRegex(
            extract.ExtractionValidationError, "field 'edges' must be an array"
        ):
            self.run_extraction_with_output(json.dumps(result))

    def test_invalid_json_is_reported_as_validation_error(self):
        # This text is not JSON, so parsing should raise the extraction validation error.
        with self.assertRaisesRegex(
            extract.ExtractionValidationError, "returned invalid JSON"
        ):
            self.run_extraction_with_output("{not valid json")


class EmbeddingCountTests(unittest.TestCase):
    def test_embedding_count_mismatch_does_not_write_to_database(self):
        # The input has one node; the fake embedding call below will return zero vectors.
        result = {
            "nodes": [{"id": "N1", "label": "idea", "status": "active"}],
            "edges": [],
            "gaps": [],
            "forward_question": "",
        }
        # Replace embedding generation and watch the database transaction for a write.
        with patch.object(services, "get_embedding_batch", return_value=[]), patch.object(
            services, "save_extraction_transaction"
        ) as save_transaction:
            with self.assertRaisesRegex(
                ValueError, "expected 1, received 0"
            ):
                services.process_extraction("test input", result)

        # The count mismatch should raise ValueError before any transaction is attempted.
        save_transaction.assert_not_called()


if __name__ == "__main__":
    # Run the tests when this file is started directly; importing it does not run them.
    unittest.main()
