"""JSON config registries — connectors_mapping + boomi_palette_mapping."""
from __future__ import annotations

import unittest

from boomi_mule_converter.services.registry_loader import (
    boomi_shape_to_mule_connector,
    default_base_connectors,
    load_connectors_mapping,
    mule_runtime_version,
)


class TestJsonConfig(unittest.TestCase):

    def test_connectors_mapping_loads(self):
        data = load_connectors_mapping()
        self.assertEqual(data["muleRuntimeVersion"], "4.9.0")
        self.assertGreater(len(data["connectors"]), 20)

    def test_http_connector_mapping(self):
        dep = boomi_shape_to_mule_connector("connector.http.client")
        self.assertIsNotNone(dep)
        self.assertEqual(dep["artifact"], "mule-http-connector")

    def test_default_base_includes_apikit(self):
        arts = {d["artifact"] for d in default_base_connectors()}
        self.assertIn("mule-http-connector", arts)
        self.assertIn("mule-apikit-module", arts)

    def test_runtime_version(self):
        self.assertEqual(mule_runtime_version(), "4.9.0")


if __name__ == "__main__":
    unittest.main()
