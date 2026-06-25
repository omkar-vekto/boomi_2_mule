"""Stage 5 — LangGraph workflow engine."""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from boomi_mule_converter.agents.base_plugin import GeneratedArtifact, GenerationContext
from boomi_mule_converter.workflow.migration_graph import (
    build_migration_graph,
    langgraph_available,
    route_after_validate,
    topological_task_order,
)
from boomi_mule_converter.workflow.workflow_factory import create_migration_runner


def _minimal_ir():
    from boomi_mule_converter.ir.schema import (
        ArchitectureStyle,
        GenerationHints,
        IntermediateRepresentation,
        MigrationMode,
        ProcessModel,
        Provenance,
        SolutionModel,
        TransformationModel,
        TransformType,
    )

    return IntermediateRepresentation(
        solution=SolutionModel(
            name="TestApp",
            architecture_style=ArchitectureStyle.LIFT_SHIFT,
        ),
        provenance=Provenance(
            source_technology="boomi",
            migration_mode=MigrationMode.BROWNFIELD,
        ),
        generation_hints=GenerationHints(
            generate_api_spec=False,
            generate_tests=False,
        ),
        processes=[
            ProcessModel(process_id="p1", name="MainFlow", steps=[], is_test=False)
        ],
        transformations=[
            TransformationModel(
                transform_id="t1",
                name="Map1",
                transform_type=TransformType.MAPPING,
                raw_source="[]",
            )
        ],
    )


@pytest.mark.skipif(not langgraph_available(), reason="langgraph not installed")
class TestLangGraphMigration:
    def test_graph_compiles(self):
        g = build_migration_graph(checkpoint_backend="memory")
        assert g is not None

    def test_topological_order_respects_deps(self):
        specs = [
            {"task_id": "b", "dependencies": ["a"]},
            {"task_id": "a", "dependencies": []},
            {"task_id": "c", "dependencies": ["b"]},
        ]
        ordered = topological_task_order(specs)
        ids = [t["task_id"] for t in ordered]
        assert ids.index("a") < ids.index("b") < ids.index("c")

    def test_route_after_validate_prefers_fix(self):
        state = {
            "validation_passed": False,
            "fix_attempts": 0,
            "max_fix_attempts": 3,
            "context_options": {"has_fixer": True},
        }
        assert route_after_validate(state) == "fix"

    def test_langgraph_runner_end_to_end(self):
        from boomi_mule_converter.workflow.langgraph_runner import LangGraphMigrationRunner

        ir = _minimal_ir()
        plugin = MagicMock()
        plugin._generator = MagicMock()
        plugin._generator.generate_boomi_flow.return_value = GeneratedArtifact(
            artifact_id="f1",
            artifact_type="flow",
            file_path="src/main/mule/mainflow.xml",
            content='<?xml version="1.0"?><mule xmlns="http://www.mulesoft.org/schema/mule/core"/>',
            confidence=0.9,
        )
        plugin._generator.generate_boomi_dataweave.return_value = GeneratedArtifact(
            artifact_id="d1",
            artifact_type="dataweave",
            file_path="src/main/resources/dwl/map1.dwl",
            content="%dw 2.0\n---\npayload",
            confidence=0.8,
        )
        plugin._cfg_gen.generate.return_value = GeneratedArtifact(
            artifact_id="cfg",
            artifact_type="global_config",
            file_path="src/main/mule/common/global-config.xml",
            content='<?xml version="1.0"?><mule xmlns="http://www.mulesoft.org/schema/mule/core"/>',
            confidence=1.0,
        )
        plugin._pom_gen.generate.return_value = GeneratedArtifact(
            artifact_id="pom",
            artifact_type="pom",
            file_path="pom.xml",
            content="<project/>",
            confidence=1.0,
        )
        plugin._gen_artifact_json.return_value = GeneratedArtifact(
            artifact_id="aj",
            artifact_type="artifact_json",
            file_path="mule-artifact.json",
            content="{}",
            confidence=1.0,
        )
        plugin._gen_error_handler.return_value = GeneratedArtifact(
            artifact_id="eh",
            artifact_type="error_handler",
            file_path="src/main/mule/common/global-error-handler.xml",
            content="<mule/>",
            confidence=1.0,
        )
        plugin._gen_properties.side_effect = lambda _ir, env, _app: GeneratedArtifact(
            artifact_id=f"props_{env}",
            artifact_type="properties",
            file_path=f"src/main/resources/config/{env}.yaml",
            content=f"env: {env}",
            confidence=1.0,
        )

        from boomi_mule_converter.agents.planner_agent import PlannerAgent

        plan = PlannerAgent().plan(ir)
        runner = LangGraphMigrationRunner(plugin=plugin, fixer=None)
        ctx = GenerationContext(target_runtime="mulesoft", template_pack_id="default")
        result = runner.run(ir, ctx, plan=plan)

        assert len(result.artifacts) >= 3
        assert getattr(result, "_workflow_summary", {}).get("engine") == "langgraph"
        assert len(getattr(result, "_graph_trace", [])) > 0

    def test_factory_selects_dag_engine(self):
        ir = _minimal_ir()
        plugin = MagicMock()
        plugin._generator = MagicMock()
        runner = create_migration_runner(plugin, engine="dag")
        from boomi_mule_converter.workflow.migration_workflow import MigrationWorkflowRunner

        assert isinstance(runner, MigrationWorkflowRunner)
