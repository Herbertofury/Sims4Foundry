"""Capability reports are detached data, not mutable semantic authority."""
from copy import deepcopy
import json
import unittest

from sims4foundry_cli.catalog import CATALOG, capabilities, get_operation
from sims4foundry_cli.errors import FoundryError


class CapabilityIsolationTests(unittest.TestCase):
    def test_public_arguments_cannot_disable_typed_operation_validation(self):
        operation = get_operation("build.move")
        original = dict(operation.arguments)
        report = capabilities("simulation")
        view = next(row for row in report["operations"] if row["operation"] == operation.name)
        self.addCleanup(self.restore_arguments, operation, original)
        view["arguments"].clear()
        with self.assertRaises(FoundryError) as missing:
            operation.validate({})
        self.assertEqual(missing.exception.code, "invalid_schema")
        valid = {"object_id": "fixture-object", "x": 2, "y": -1, "floor": 0, "rotation": 90}
        operation.validate(valid)
        with self.assertRaises(FoundryError) as invalid:
            operation.validate(dict(valid, x=True))
        self.assertEqual(invalid.exception.code, "invalid_argument")
        self.assertEqual(operation.arguments, original)
        self.assertEqual(
            next(row for row in capabilities()["operations"] if row["operation"] == operation.name)["arguments"],
            original,
        )

    @staticmethod
    def restore_arguments(operation, original):
        # A failing baseline must not taint later tests in the same process.
        operation.arguments.clear()
        operation.arguments.update(original)

    @classmethod
    def mutate_mutable_values(cls, value):
        if isinstance(value, dict):
            for child in list(value.values()):
                cls.mutate_mutable_values(child)
            value.clear()
            value["synthetic-injected-field"] = True
        elif isinstance(value, list):
            for child in value:
                cls.mutate_mutable_values(child)
            value.clear()
        elif isinstance(value, tuple):
            for child in value:
                cls.mutate_mutable_values(child)

    def test_all_nested_public_snapshots_are_detached_from_future_reports(self):
        for backend in ("windows", "simulation"):
            with self.subTest(backend=backend):
                originals = [(operation, dict(operation.arguments)) for operation in CATALOG.values()]
                try:
                    expected = deepcopy(capabilities(backend, source_details=True))
                    view = capabilities(backend, source_details=True)
                    self.assertEqual(json.dumps(view, sort_keys=True), json.dumps(expected, sort_keys=True))
                    self.mutate_mutable_values(view)
                    observed = capabilities(backend, source_details=True)
                    self.assertEqual(json.dumps(observed, sort_keys=True), json.dumps(expected, sort_keys=True))
                    for operation in CATALOG.values():
                        self.assertNotIn("synthetic-injected-field", operation.arguments)
                finally:
                    for operation, original in originals:
                        self.restore_arguments(operation, original)


if __name__ == "__main__":
    unittest.main()
