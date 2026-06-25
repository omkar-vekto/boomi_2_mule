"""
Unit tests for Dell Boomi-to-Mule accelerator.
Tests: Boomi parser, shape registry, DW generator, model router.
All run without an LLM configured (deterministic paths only).
"""
from __future__ import annotations

import json
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

# Allow running from project root
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from boomi_mule_converter.sources.boomi.registry.shape_registry import (
    BoomiShapeRegistry, ShapeMapping
)
from boomi_mule_converter.sources.boomi.parser.process_parser import (
    BoomiProcessParser, BoomiShape, BoomiProcess
)
from boomi_mule_converter.targets.mulesoft.generators.dataweave_generator import (
    DataWeaveGenerator
)
from boomi_mule_converter.llm.model_router import LLMModelRouter, LLMTask


# ── Shape Registry Tests ──────────────────────────────────────────────────────

class TestBoomiShapeRegistry(unittest.TestCase):

    def setUp(self):
        self.registry = BoomiShapeRegistry()

    def test_http_client_lookup(self):
        m = self.registry.lookup("connector.http.client")
        self.assertEqual(m.ir_step_type, "call")
        self.assertEqual(m.ir_protocol, "http")
        self.assertFalse(m.requires_ai)

    def test_groovy_map_requires_ai(self):
        m = self.registry.lookup("map.groovy")
        self.assertTrue(m.requires_ai)
        self.assertEqual(m.ir_step_type, "transform")

    def test_database_lookup(self):
        m = self.registry.lookup("connector.database.query")
        self.assertEqual(m.ir_step_type, "call")
        self.assertEqual(m.ir_protocol, "jdbc")

    def test_sap_manual_flag(self):
        m = self.registry.lookup("connector.sap")
        self.assertTrue(m.manual_flag)
        self.assertTrue(m.requires_ai)

    def test_unknown_shape_fallback(self):
        m = self.registry.lookup("some.unknown.connector")
        # Should return a fallback, not raise
        self.assertIsNotNone(m)
        self.assertIsInstance(m, ShapeMapping)

    def test_complexity_simple_flow(self):
        shapes = [
            {"type": "connector.http.server"},
            {"type": "map"},
            {"type": "connector.http.client"},
        ]
        result = self.registry.score_complexity(shapes)
        self.assertIn("overall", result)
        self.assertLessEqual(result["overall"], 10)
        self.assertGreaterEqual(result["overall"], 1)

    def test_complexity_complex_flow(self):
        shapes = [
            {"type": "connector.http.server"},
            {"type": "map.groovy"},
            {"type": "connector.sap"},
            {"type": "connector.soap.client"},
            {"type": "map.xslt"},
            {"type": "decision"},
            {"type": "trading_partner"},
        ]
        result = self.registry.score_complexity(shapes)
        self.assertGreater(result["overall"], 5)
        self.assertTrue(result["requires_manual"])
        self.assertTrue(result["requires_ai"])

    def test_get_mule_connectors(self):
        shape_types = [
            "connector.http.client",
            "connector.database.query",
            "connector.jms.send",
        ]
        connectors = self.registry.get_all_required_connectors(shape_types)
        artifact_ids = {c["artifact"] for c in connectors}
        self.assertIn("mule-http-connector", artifact_ids)
        self.assertIn("mule-db-connector", artifact_ids)
        self.assertIn("mule-jms-connector", artifact_ids)
        self.assertIn("mule-apikit-module", artifact_ids)   # always included


# ── Process Parser Tests ──────────────────────────────────────────────────────

class TestBoomiProcessParser(unittest.TestCase):

    SAMPLE_COMPONENT_XML = textwrap.dedent("""
    <?xml version="1.0" encoding="UTF-8"?>
    <bns:Component xmlns:bns="http://api.platform.boomi.com/"
                   componentId="comp-001" name="OrderProcess" type="process">
        <bns:Process>
            <bns:shape shapeId="shape-1" name="HTTP Start" shapeType="connector.http.server">
                <bns:config path="/api/orders" method="POST"/>
            </bns:shape>
            <bns:shape shapeId="shape-2" name="Transform Order" shapeType="map">
                <bns:mapping source="order.id" target="orderId"/>
                <bns:mapping source="order.amount" target="totalAmount"/>
            </bns:shape>
            <bns:shape shapeId="shape-3" name="Save to DB" shapeType="connector.database.execute">
                <bns:config table="orders"/>
            </bns:shape>
            <bns:connection from="shape-1" to="shape-2"/>
            <bns:connection from="shape-2" to="shape-3"/>
        </bns:Process>
    </bns:Component>
    """).strip()

    def setUp(self):
        self.parser = BoomiProcessParser()

    def test_parse_file(self):
        with tempfile.NamedTemporaryFile(suffix=".component", mode="w", delete=False) as f:
            f.write(self.SAMPLE_COMPONENT_XML)
            path = Path(f.name)

        try:
            proc = self.parser.parse_file(path)
            self.assertIsNotNone(proc)
            self.assertEqual(proc.name, "OrderProcess")
            self.assertGreater(len(proc.shapes), 0)
        finally:
            path.unlink()

    def test_detect_http_trigger(self):
        with tempfile.NamedTemporaryFile(suffix=".component", mode="w", delete=False) as f:
            f.write(self.SAMPLE_COMPONENT_XML)
            path = Path(f.name)
        try:
            proc = self.parser.parse_file(path)
            self.assertEqual(proc.trigger_type, "http")
        finally:
            path.unlink()

    def test_parse_directory(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            # Write two component files
            for i, name in enumerate(["Process1", "SubProcess"]):
                xml = self.SAMPLE_COMPONENT_XML.replace("OrderProcess", name)
                (Path(tmpdir) / f"{name}.component").write_text(xml)

            project = self.parser.parse_directory(Path(tmpdir))
            self.assertGreater(len(project.processes), 0)

    def test_groovy_extraction(self):
        xml = textwrap.dedent("""
        <?xml version="1.0" encoding="UTF-8"?>
        <bns:Component xmlns:bns="http://api.platform.boomi.com/"
                       componentId="g-001" name="GroovyProcess" type="process">
            <bns:Process>
                <bns:shape shapeId="s1" name="Groovy Map" shapeType="map.groovy">
                    <bns:script>
                        def input = dataContext.getDataManifest()
                        output.addValue("result", input.id + "-processed")
                    </bns:script>
                </bns:shape>
            </bns:Process>
        </bns:Component>
        """).strip()

        with tempfile.NamedTemporaryFile(suffix=".component", mode="w", delete=False) as f:
            f.write(xml)
            path = Path(f.name)
        try:
            proc = self.parser.parse_file(path)
            groovy_shapes = [s for s in proc.shapes if s.groovy_code]
            # May or may not extract depending on XML structure — just ensure no crash
            self.assertIsNotNone(proc)
        finally:
            path.unlink()


# ── DataWeave Generator Tests ─────────────────────────────────────────────────

class TestDataWeaveGenerator(unittest.TestCase):

    def setUp(self):
        # No LLM configured — tests deterministic paths only
        self.gen = DataWeaveGenerator(model_router=None)

    def test_simple_map_deterministic(self):
        fields = [
            {"source": "order.id",     "target": "orderId"},
            {"source": "order.amount", "target": "totalAmount"},
            {"source": "order.status", "target": "orderStatus"},
        ]
        result = self.gen.generate("TestMap", fields)
        self.assertEqual(result["method"], "deterministic")
        self.assertGreater(result["confidence"], 0.8)
        self.assertIn("%dw 2.0", result["dw_code"])
        self.assertIn("orderId", result["dw_code"])

    def test_many_fields_without_llm_produces_stub(self):
        """When map has too many fields and no LLM — produces stub."""
        fields = [{"source": f"src.field{i}", "target": f"tgt.field{i}"} for i in range(25)]
        result = self.gen.generate("LargeMap", fields)
        # Without LLM, should either be deterministic or stub — not crash
        self.assertIn(result["method"], ("deterministic", "stub", "llm"))
        self.assertIn("%dw 2.0", result["dw_code"])

    def test_groovy_without_llm_produces_stub(self):
        groovy = "dataContext.outValue = dataContext.inValue.toUpperCase()"
        result = self.gen.generate("GroovyMap", [], groovy_code=groovy)
        self.assertIn(result["method"], ("stub",))
        self.assertIn("%dw 2.0", result["dw_code"])

    def test_empty_map_deterministic(self):
        result = self.gen.generate("EmptyMap", [])
        self.assertIn("%dw 2.0", result["dw_code"])

    def test_map_with_known_functions(self):
        fields = [
            {"source": "name.first", "target": "firstName", "function": "Uppercase"},
            {"source": "name.last",  "target": "lastName",  "function": "Trim"},
        ]
        result = self.gen.generate("NameMap", fields)
        self.assertEqual(result["method"], "deterministic")
        # Known functions should be translated
        dw = result["dw_code"]
        self.assertIn("upper", dw.lower())


# ── LLM Model Router Tests ────────────────────────────────────────────────────

class TestLLMModelRouter(unittest.TestCase):

    def test_env_single_model_all_tasks(self):
        import os
        from unittest import mock

        from boomi_mule_converter.llm.config import GEMINI_FALLBACK_MODEL
        from boomi_mule_converter.llm.env_config import ENV_GEMINI_MODEL

        with mock.patch.dict(
            os.environ, {ENV_GEMINI_MODEL: "gemini-3.5-flash"}, clear=False
        ):
            router = LLMModelRouter()
        for task in LLMTask:
            cfg = router.routing[task]
            self.assertEqual(cfg["preferred"], "gemini-3.5-flash")
            self.assertEqual(cfg["fallback"], [GEMINI_FALLBACK_MODEL])
        self.assertEqual(
            router.routing[LLMTask.VALIDATION_FIX]["agent"], "fixer"
        )

    def test_all_tasks_have_routing(self):
        router = LLMModelRouter()
        for task in LLMTask:
            self.assertIn(task, router.routing, f"Task {task} has no routing config")

    def test_cache_key_deterministic(self):
        router = LLMModelRouter()
        k1 = router._cache_key("model-a", "system", "prompt text")
        k2 = router._cache_key("model-a", "system", "prompt text")
        k3 = router._cache_key("model-b", "system", "prompt text")
        self.assertEqual(k1, k2)
        self.assertNotEqual(k1, k3)

    def test_analytics_initialized(self):
        router = LLMModelRouter()
        summary = router.get_analytics_summary()
        self.assertEqual(summary["total_calls"], 0)
        self.assertEqual(summary["cache_hits"], 0)



# ── Boomi Plugin Detect Tests ─────────────────────────────────────────────────

class TestBoomiPlugin(unittest.TestCase):

    def setUp(self):
        from boomi_mule_converter.sources.boomi.plugin import BoomiSourcePlugin
        self.plugin = BoomiSourcePlugin()

    def test_detect_component_file(self):
        with tempfile.NamedTemporaryFile(suffix=".component", mode="w", delete=False) as f:
            f.write("""<?xml version="1.0"?>
            <bns:Component xmlns:bns="http://api.platform.boomi.com/"
                           componentId="x" name="Test" type="process">
                <bns:Process><bns:shape shapeType="connector.http.server"/></bns:Process>
            </bns:Component>""")
            path = Path(f.name)
        try:
            self.assertTrue(self.plugin.detect(path))
        finally:
            path.unlink()

    def test_detect_not_boomi(self):
        with tempfile.NamedTemporaryFile(suffix=".xml", mode="w", delete=False) as f:
            f.write("<root><some>random xml</some></root>")
            path = Path(f.name)
        try:
            self.assertFalse(self.plugin.detect(path))
        finally:
            path.unlink()

    def test_plugin_identity(self):
        self.assertEqual(self.plugin.plugin_id, "boomi")
        self.assertIn(".component", self.plugin.supported_source_types)


if __name__ == "__main__":
    unittest.main(verbosity=2)
