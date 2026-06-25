"""Stage 4 — task-based MigrationWorkflowRunner + DAG execution."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from boomi_mule_converter.agents.base_plugin import GeneratedArtifact, GenerationContext, GenerationResult
from boomi_mule_converter.workflow.migration_workflow import MigrationWorkflowRunner
from boomi_mule_converter.workflow.workflow_engine import TaskStatus, WorkflowEngine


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
            ProcessModel(
                process_id="p1",
                name="MainFlow",
                steps=[],
                is_test=False,
            )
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


class TestMigrationWorkflowRunner:
    def test_sequential_uses_planner_dag(self):
        ir = _minimal_ir()
        plugin = MagicMock()
        plugin._generator = MagicMock()
        plugin._generator.generate_boomi_flow.return_value = GeneratedArtifact(
            artifact_id="f1",
            artifact_type="flow",
            file_path="src/main/mule/mainflow.xml",
            content="<mule/>",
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
            content="<mule/>",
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

        runner = MigrationWorkflowRunner(plugin=plugin, per_task_validation=False)
        ctx = GenerationContext(target_runtime="mulesoft", template_pack_id="default")
        result = runner.run(ir, ctx, plan=None)

        assert isinstance(result, GenerationResult)
        assert len(result.artifacts) >= 3
        assert hasattr(result, "_workflow_summary")
        plugin._generator.generate_boomi_flow.assert_called_once()
        plugin._generator.generate_boomi_dataweave.assert_called_once()

    def test_planned_run_commits_with_validation(self):
        ir = _minimal_ir()
        art = GeneratedArtifact(
            artifact_id="dw_t1",
            artifact_type="dataweave",
            file_path="src/main/resources/dwl/map1.dwl",
            content="%dw 2.0\n---\npayload",
            confidence=0.7,
        )
        plugin = MagicMock()
        plugin._generator = MagicMock()
        plugin._generator.generate_boomi_dataweave.return_value = art

        validator = MagicMock()
        validator.validate.return_value = MagicMock(valid=True, errors=[])

        plan = {
            "task_specs": [
                {
                    "task_id": "gen_dw_t1",
                    "name": "DW",
                    "dependencies": [],
                    "metadata": {
                        "artifact_type": "dataweave",
                        "transform_id": "t1",
                    },
                }
            ]
        }

        runner = MigrationWorkflowRunner(
            plugin=plugin,
            validator=validator,
            fixer=None,
            per_task_validation=True,
        )
        ctx = GenerationContext(target_runtime="mulesoft", template_pack_id="default")
        result = runner.run(ir, ctx, plan=plan)

        assert len(result.artifacts) == 1
        assert result.artifacts[0].metadata.get("validated_in_workflow") is True

    def test_workflow_engine_respects_dependencies(self):
        order = []

        def make_fn(label):
            return lambda _ctx: order.append(label)

        specs = [
            {"task_id": "a", "name": "A", "fn": make_fn("a"), "dependencies": []},
            {"task_id": "b", "name": "B", "fn": make_fn("b"), "dependencies": ["a"]},
            {"task_id": "c", "name": "C", "fn": make_fn("c"), "dependencies": ["b"]},
        ]
        engine = WorkflowEngine(max_workers=2)
        tasks = engine.build_dag(specs)
        engine.execute_sync(tasks, {})
        assert order == ["a", "b", "c"]
        assert all(t.status == TaskStatus.COMPLETED for t in tasks.values())
